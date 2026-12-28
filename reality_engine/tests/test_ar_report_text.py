"""Tests for ar_text and the sixth ar_ask tool, report_text, on small local PDFs (no network)."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import time

import pymupdf
import pytest

from reality_engine.scripts import ar_ask, ar_side, ar_text

ISIN = "INE168A01041"
CID = "SEC_INE168A"
DOC_ID = 9001


def _make_pdf(pages: list[str], fontsize: float = 9.0) -> bytes:
    """Create a small in-memory PDF with one text block per entry in ``pages``."""
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page(width=595, height=842)
        if text:
            rc = page.insert_textbox(pymupdf.Rect(40, 40, 555, 800), text, fontsize=fontsize, fontname="helv")
            assert rc >= 0, f"text overflowed test PDF page (rc={rc})"
    data = doc.tobytes()
    doc.close()
    return data


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


STANDALONE_CARO = (
    "Annexure A to the Independent Auditor's Report on the Standalone Financial Statements\n"
    "Companies (Auditor's Report) Order, 2020 (CARO 2020)\n\n"
    "(i) Property, Plant and Equipment: The Company has maintained proper records showing full particulars.\n\n"
    "(vii) Statutory dues: According to the records, undisputed statutory dues including provident fund, "
    "goods and services tax, and income tax have been regularly deposited with the appropriate authorities.\n\n"
    "(ix) Borrowings: (d) On an overall examination of the financial statements, funds raised on short-term "
    "basis have, prima facie, not been used during the year for long-term purposes by the Company.\n\n"
    "(xvii) Cash losses: The Company has not incurred cash losses in the current financial year and in the "
    "immediately preceding financial year.\n\n"
    "(xviii) Resignation of statutory auditors: There has been no resignation of the statutory auditors "
    "during the year and accordingly reporting under this clause is not applicable."
)

CONSOLIDATED_CARO = (
    "Annexure A to the Independent Auditor's Report on the Consolidated Financial Statements\n"
    "Companies (Auditor's Report) Order, 2020 (CARO 2020)\n\n"
    "(vii) Statutory dues: For the consolidated group, undisputed statutory dues have been regularly "
    "deposited except for minor delays at one subsidiary.\n\n"
    "(xvii) Cash losses: The Holding Company and its subsidiaries have not incurred cash losses during "
    "the current financial year.\n\n"
    "(xxi) Qualifications or adverse remarks: There have been no qualifications or adverse remarks by the "
    "respective auditors in the Companies (Auditor's Report) Order (CARO) reports of the companies "
    "included in the consolidated financial statements."
)

NARRATIVE_PAGE = (
    "Directors' Report and Risk Overview\n\n"
    "During the year under review, the Company expanded its retail lending book while maintaining asset quality. "
    "Under section 45-IA of the Reserve Bank of India Act, the subsidiary holds a valid certificate of registration. "
    "The coupon rate on the secured debentures was revised to 2.50 percent above the benchmark yield, payable "
    "quarterly in arrears. Board replies noted that the delay in filing the return arose due to migration of the "
    "legacy accounting platform and was rectified before the end of the quarter. "
    "All statu-\ntory dues relating to indirect taxes were reconciled against portal statements and found current. "
    "Management monitors raw material price swings through quarterly hedging reviews and diversified suppliers "
    "across three coastal states to protect operating margins in adverse cycles."
)

SKIPPED_PAGE = (
    "Auditor Note on Contingent Claims\n\n"
    "The Board considered the penalty demand raised by the excise department and recorded a detailed reply. "
    "Legal counsel advised that the demand is unsustainable on merits because the exemption notification "
    "applied retrospectively to the plant located in Gujarat. Security in the form of a fixed deposit lien "
    "of Rs 4.20 crore was furnished pending final disposal of the appeal before the tribunal. "
    "Management therefore continues to disclose the amount as a contingent liability rather than a provision."
)

SPLIT_CARO_P1 = (
    "Annexure B to the Independent Auditor's Report on the Standalone Financial Statements\n"
    "Companies (Auditor's Report) Order, 2020\n\n"
    "(xiv) Internal audit: The Company has an internal audit system commensurate with the size and nature of its business.\n"
)
SPLIT_CARO_P2 = (
    "The reports of the internal auditors for the period under audit were considered by us.\n\n"
    "(xv) Non-cash transactions: The Company has not entered into any non-cash transactions with directors."
)


@pytest.fixture
def env_stores(tmp_path, monkeypatch):
    pdf_bytes = _make_pdf([
        "Annual Report FY2025\nDemo Bank Limited",  # page 1
        "",                                          # page 2 (scanned/blank)
        NARRATIVE_PAGE,                              # page 3
        SKIPPED_PAGE,                                # page 4 (skipped as repeat in ar_skipped_pages)
        STANDALONE_CARO,                             # page 5
        CONSOLIDATED_CARO,                           # page 6
        SPLIT_CARO_P1,                               # page 7
        SPLIT_CARO_P2,                               # page 8
    ])
    digest = _sha(pdf_bytes)

    facts = tmp_path / "ar_facts.db"
    side = tmp_path / "ar_side.db"
    ids = tmp_path / "ids.sqlite"
    locs = tmp_path / "doc_locations.db"
    cache = tmp_path / "text_cache"

    con = sqlite3.connect(facts)
    con.executescript(
        "CREATE TABLE ar_docs(doc_id INTEGER PRIMARY KEY, filed_at TEXT, n_pages INT, n_text_pages INT, status TEXT, sha256 TEXT);"
        "CREATE TABLE ar_facts(doc_id INT, page INT, category TEXT, item TEXT, value_raw TEXT, value REAL, unit TEXT,"
        " period TEXT, basis TEXT, quote TEXT, value_check TEXT);"
        "CREATE TABLE ar_pieces(doc_id INT, page_from INT, page_to INT, status TEXT);"
        "CREATE TABLE ar_skipped_pages(doc_id INT, page INT, ref_doc_id INT);"
        f"INSERT INTO ar_docs VALUES({DOC_ID},'2025-07-15T10:00:00',8,7,'done','{digest}');"
        f"INSERT INTO ar_skipped_pages VALUES({DOC_ID},4,8001);"
        f"INSERT INTO ar_facts VALUES({DOC_ID},3,'debt','Coupon spread','2.50',2.5,'%','FY25','standalone',"
        "'revised to 2.50 percent above benchmark','page');"
        f"INSERT INTO ar_facts VALUES({DOC_ID},3,'debt','Other number','2',2.0,'%','FY25','standalone',"
        "'2 years and 50 branches','page');"
        f"INSERT INTO ar_facts VALUES({DOC_ID},3,'regulatory','RBI registration','yes',NULL,'','FY25','standalone',"
        "'registered under section 45-IA of the RBI Act','page');"
        f"INSERT INTO ar_facts VALUES({DOC_ID},3,'regulatory','Unrelated section','yes',NULL,'','FY25','standalone',"
        "'item 45 in IA review','page');"
    )
    con.commit()
    con.close()

    con = sqlite3.connect(side)
    con.executescript(ar_side.SCHEMA)
    con.execute("INSERT INTO document(doc_id,isin,symbol,fiscal_year,filed_at,kind) VALUES(?,?,?,?,?,?)",
                (DOC_ID, ISIN, "DEMOBANK", 2025, "2025-07-15T10:00:00", "annual_report"))
    con.execute("INSERT INTO company_year(isin,symbol,fiscal_year,doc_id,counts,valid_from) VALUES(?,?,?,?,1,?)",
                (ISIN, "DEMOBANK", 2025, DOC_ID, "2025-07-15T10:00:00"))
    con.commit()
    con.close()

    con = sqlite3.connect(ids)
    con.execute("CREATE TABLE alias(company_id TEXT, kind TEXT, value TEXT, valid_from TEXT, valid_to TEXT, name_today TEXT)")
    con.executemany("INSERT INTO alias VALUES(?,?,?,?,NULL,?)", [
        (CID, "name", "Demo Bank Limited", None, "Demo Bank Limited"),
        (CID, "nse_symbol", "DEMOBANK", "2020-01-01", "Demo Bank Limited"),
        (CID, "symbol_today", "DEMOBANK", None, "Demo Bank Limited"),
        (CID, "isin", ISIN, None, "Demo Bank Limited"),
    ])
    con.commit()
    con.close()

    con = sqlite3.connect(locs)
    con.execute("CREATE TABLE doc_location(source_table TEXT, doc_id INT, drive_path TEXT)")
    con.execute("INSERT INTO doc_location VALUES('corporate_documents',?,?)",
                (DOC_ID, "pdfs/DEMOBANK/ANNUAL_REPORT/demo.pdf"))
    con.commit()
    con.close()

    monkeypatch.setenv("AR_FACTS_DB", str(facts))
    monkeypatch.setenv("REALITY_AR_SIDE", str(side))
    monkeypatch.setenv("AR_IDENTITY_DB", str(ids))
    monkeypatch.setenv("AR_LOCATIONS_DB", str(locs))
    monkeypatch.setenv("AR_TEXT_CACHE", str(cache))
    calls = {"count": 0}

    def fake_fetch(drive_path: str) -> bytes:
        calls["count"] += 1
        return pdf_bytes

    monkeypatch.setattr(ar_text, "fetch_pdf", fake_fetch)
    ar_ask.reset()
    yield {"pdf": pdf_bytes, "sha": digest, "cache": cache, "calls": calls, "locs": locs, "facts": facts}
    ar_ask.reset()


def test_rclone_cmd_maps_archive_and_arch17():
    cmd_pdfs = ar_text.rclone_cmd("pdfs/ABC/ANNUAL_REPORT/a.pdf", exe="rclone")
    assert cmd_pdfs == ["rclone", "cat", "gdrive:InfoDiffusion_archive/pdfs/ABC/ANNUAL_REPORT/a.pdf"]
    cmd_d = ar_text.rclone_cmd("D_pdfs/ABC/ANNUAL_REPORT/b.pdf", exe="rclone")
    assert cmd_d == ["rclone", "cat", "gdrive:InfoDiffusion_archive/D_pdfs/ABC/ANNUAL_REPORT/b.pdf"]
    cmd_arch = ar_text.rclone_cmd("arch17/pdfs/ABC/ANNUAL_REPORT/c.pdf", exe="rclone")
    assert cmd_arch[0:3] == ["rclone", "cat", "gdrive_ro:pdfs/ABC/ANNUAL_REPORT/c.pdf"]
    assert cmd_arch[3].startswith("--drive-root-folder-id=")


def test_pages_cache_hit_and_hash_verification(env_stores, monkeypatch):
    pgs1 = ar_text.pages(DOC_ID)
    assert len(pgs1) == 8
    assert env_stores["calls"]["count"] == 1
    assert ar_text.cache_path(DOC_ID).is_file()
    # Second call served strictly from zlib cache
    pgs2 = ar_text.pages(DOC_ID)
    assert pgs2 == pgs1
    assert env_stores["calls"]["count"] == 1
    # Corrupt PDF bytes fail SHA-256 check and raise TextFetchError
    ar_text.cache_path(DOC_ID).unlink()
    monkeypatch.setattr(ar_text, "fetch_pdf", lambda _p: b"%PDF-bad")
    with pytest.raises(ar_text.TextFetchError, match="SHA-256 mismatch"):
        ar_text.pages(DOC_ID)
    assert not ar_text.cache_path(DOC_ID).exists()


def test_cache_lru_eviction(tmp_path):
    cache = tmp_path / "lru"
    cache.mkdir()
    now = time.time()
    p1, p2, p3 = cache / "1.zlib", cache / "2.zlib", cache / "3.zlib"
    for idx, p in enumerate((p1, p2, p3)):
        p.write_bytes(b"x" * 100)
        os.utime(p, (now - 30 + idx * 10, now - 30 + idx * 10))
    remaining = ar_text.prune_cache(cache, max_bytes=220, keep=p3)
    assert remaining <= 220
    assert not p1.exists() and p2.exists() and p3.exists()


def test_fetch_failure_is_refusal_not_not_found(env_stores, monkeypatch):
    def boom(_drive_path):
        raise ar_text.TextFetchError("Drive fetch timed out after 120s")

    monkeypatch.setattr(ar_text, "fetch_pdf", boom)
    out = ar_ask.dispatch("report_text", {"company": "DEMOBANK", "year": 2025, "words": "cash losses"})
    assert out["refused"] is True and out["fetch_failed"] is True
    assert "not found" not in out["message"].lower()


def test_fetch_pdf_timeout_uses_no_window(monkeypatch):
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        seen["kwargs"] = kwargs
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(ar_text.subprocess, "run", fake_run)
    monkeypatch.setattr(ar_text, "_rclone_exe", lambda: "rclone")
    with pytest.raises(ar_text.TextFetchError, match="timed out"):
        ar_text.fetch_pdf("pdfs/X/a.pdf", timeout_s=120)
    assert seen["kwargs"]["timeout"] == 120
    assert seen["kwargs"]["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)


def test_report_text_pages_mode_and_blank_page_note(env_stores):
    out = ar_ask.dispatch("report_text", {"company": "DEMOBANK", "year": 2025, "pages": [1, 3]})
    assert out["found"] is True
    assert out["year"] == "FY2025" and out["filed"] == "2025-07-15"
    assert out["pdf_on_drive"] == "pdfs/DEMOBANK/ANNUAL_REPORT/demo.pdf"
    assert 2 in out["pages_without_text"]
    assert "silence is no proof" in out["pages_without_text_note"]
    assert "45-IA" in out["pages"][1]["text"]
    # Max 3 pages enforced
    ref = ar_ask.dispatch("report_text", {"company": "DEMOBANK", "year": 2025, "pages": [1, 2, 3, 4]})
    assert ref["refused"] is True


def test_report_text_finds_skipped_page_and_dehyphenates(env_stores):
    out = ar_ask.dispatch("report_text", {"company": "DEMOBANK", "year": 2025, "words": "penalty demand excise"})
    assert out["found"] is True
    assert out["hits"][0]["page"] == 4
    assert "fixed deposit lien" in out["hits"][0]["text"]
    # Line-end hyphenated word matches for lookup, text remains verbatim
    out_hyph = ar_ask.dispatch("report_text", {"company": "DEMOBANK", "year": 2025, "words": "statutory dues portal"})
    assert out_hyph["found"] is True
    assert out_hyph["hits"][0]["page"] == 3
    assert "statu-" in out_hyph["hits"][0]["text"] or "statutory" in out_hyph["hits"][0]["text"]


def test_report_text_caro_clauses_standalone_and_consolidated(env_stores):
    # Cash losses returns both standalone and consolidated with clause (xvii)
    out = ar_ask.dispatch("report_text", {"company": "DEMOBANK", "year": 2025, "words": "cash losses"})
    assert out["found"] is True
    top = out["hits"][:2]
    assert {(h["clause"], h["basis"]) for h in top} == {("(xvii)", "standalone"), ("(xvii)", "consolidated")}
    assert all("cash losses" in h["text"].lower() for h in top)

    # Resignation of the statutory auditors -> (xviii) standalone
    res = ar_ask.dispatch("report_text", {"company": "DEMOBANK", "year": 2025,
                                          "words": "resignation of the statutory auditors"})
    assert res["found"] is True
    assert res["hits"][0]["clause"] == "(xviii)" and res["hits"][0]["basis"] == "standalone"

    # Short-term funds long-term purposes -> (ix) standalone
    stf = ar_ask.dispatch("report_text", {"company": "DEMOBANK", "year": 2025,
                                          "words": "short-term funds long-term purposes"})
    assert stf["found"] is True
    assert stf["hits"][0]["clause"] == "(ix)" and stf["hits"][0]["basis"] == "standalone"

    # Clause spanning page boundary (page 7 -> page 8)
    span = ar_ask.dispatch("report_text", {"company": "DEMOBANK", "year": 2025, "words": "internal audit system"})
    assert span["found"] is True
    assert span["hits"][0]["clause"] == "(xiv)"
    assert "considered by us" in span["hits"][0]["text"]


def test_report_text_absent_words_return_no_false_passage(env_stores):
    for bad in ("quantumxyz", "helicopter banana", "cryptocurrency mining"):
        out = ar_ask.dispatch("report_text", {"company": "DEMOBANK", "year": 2025, "words": bad})
        assert out["found"] is False and "hits" not in out


def test_how_names_report_text_on_zero_hit_and_skipped_pages(env_stores):
    s_zero = ar_ask.dispatch("search_report", {"company": "DEMOBANK", "year": 2025, "words": "zzzzmissing"})
    assert not s_zero["found"] and "report_text" in s_zero["how"]
    s_hit = ar_ask.dispatch("search_report", {"company": "DEMOBANK", "year": 2025, "words": "coupon"})
    assert s_hit["found"] and "report_text" in s_hit["how"]
    r_skip = ar_ask.dispatch("read_page", {"company": "DEMOBANK", "year": 2025, "page": 4})
    assert not r_skip["found"] and "report_text" in r_skip["how"]
    f_miss = ar_ask.dispatch("follow_item", {"company": "DEMOBANK", "words": "zzzzmissing"})
    assert not f_miss["found"] and "report_text" in f_miss["how"]


def test_company_id_accepted_by_all_tools(env_stores):
    assert ar_ask.dispatch("list_reports", {"company": CID})["found"] is True
    assert ar_ask.dispatch("search_report", {"company": CID, "year": 2025, "words": "coupon"})["found"] is True
    assert ar_ask.dispatch("read_page", {"company": CID, "year": 2025, "page": 3})["found"] is True
    assert ar_ask.dispatch("follow_item", {"company": CID, "words": "coupon"})["found"] is True
    assert ar_ask.dispatch("report_text", {"company": CID, "year": 2025, "words": "cash losses"})["found"] is True


def test_decimal_and_section_number_match_as_one_token(env_stores):
    dec = ar_ask.dispatch("search_report", {"company": "DEMOBANK", "year": 2025, "words": "2.50"})
    assert dec["found"] is True
    vals = [r["value"] for h in dec["hits"] for r in h["rows"]]
    assert vals == ["2.50"]

    sec = ar_ask.dispatch("search_report", {"company": "DEMOBANK", "year": 2025, "words": "45-IA"})
    assert sec["found"] is True
    items = [r["topic"] for h in sec["hits"] for r in h["rows"]]
    assert items == ["RBI registration"]

    f_sec = ar_ask.dispatch("follow_item", {"company": "DEMOBANK", "words": "45-IA"})
    assert f_sec["found"] is True
    assert [ln["topic"] for ln in f_sec["years"][0]["lines"]] == ["RBI registration"]


def test_cli_report_text(env_stores, capsys):
    rc = ar_ask.main(["report_text", json.dumps({"company": "DEMOBANK", "year": 2025, "words": "cash losses"})])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["found"] is True and out["hits"][0]["clause"] == "(xvii)"


def _make_twocol_pdf(pages: list[tuple[str, str, str]]) -> bytes:
    """Create a PDF with (header, left_column, right_column) per page."""
    doc = pymupdf.open()
    for header, left, right in pages:
        page = doc.new_page(width=595, height=842)
        if header:
            page.insert_textbox(pymupdf.Rect(40, 30, 555, 110), header, fontsize=9, fontname="helv")
        if left:
            page.insert_textbox(pymupdf.Rect(40, 120, 285, 790), left, fontsize=9, fontname="helv")
        if right:
            page.insert_textbox(pymupdf.Rect(310, 120, 555, 790), right, fontsize=9, fontname="helv")
    data = doc.tobytes()
    doc.close()
    return data


def _install_pdf(tmp_path, monkeypatch, pdf_bytes: bytes, doc_id: int = 9002,
                 company: str = "TWOCOL", isin: str = "INE999Z01011", cid: str = "SEC_INE999Z",
                 year: int = 2025):
    digest = _sha(pdf_bytes)
    facts = tmp_path / f"ar_facts_{doc_id}.db"
    side = tmp_path / f"ar_side_{doc_id}.db"
    ids = tmp_path / f"ids_{doc_id}.sqlite"
    locs = tmp_path / f"doc_locations_{doc_id}.db"
    cache = tmp_path / f"text_cache_{doc_id}"
    n_pages = len(pymupdf.open(stream=pdf_bytes, filetype="pdf"))

    con = sqlite3.connect(facts)
    con.executescript(
        "CREATE TABLE ar_docs(doc_id INTEGER PRIMARY KEY, filed_at TEXT, n_pages INT, n_text_pages INT, status TEXT, sha256 TEXT);"
        "CREATE TABLE ar_facts(doc_id INT, page INT, category TEXT, item TEXT, value_raw TEXT, value REAL, unit TEXT,"
        " period TEXT, basis TEXT, quote TEXT, value_check TEXT);"
        "CREATE TABLE ar_pieces(doc_id INT, page_from INT, page_to INT, status TEXT);"
        "CREATE TABLE ar_skipped_pages(doc_id INT, page INT, ref_doc_id INT);"
        f"INSERT INTO ar_docs VALUES({doc_id},'{year}-07-15T10:00:00',{n_pages},{n_pages},'done','{digest}');"
    )
    con.commit()
    con.close()

    con = sqlite3.connect(side)
    con.executescript(ar_side.SCHEMA)
    con.execute("INSERT INTO document(doc_id,isin,symbol,fiscal_year,filed_at,kind) VALUES(?,?,?,?,?,?)",
                (doc_id, isin, company, year, f"{year}-07-15T10:00:00", "annual_report"))
    con.execute("INSERT INTO company_year(isin,symbol,fiscal_year,doc_id,counts,valid_from) VALUES(?,?,?,?,1,?)",
                (isin, company, year, doc_id, f"{year}-07-15T10:00:00"))
    con.commit()
    con.close()

    con = sqlite3.connect(ids)
    con.execute("CREATE TABLE alias(company_id TEXT, kind TEXT, value TEXT, valid_from TEXT, valid_to TEXT, name_today TEXT)")
    con.executemany("INSERT INTO alias VALUES(?,?,?,?,NULL,?)", [
        (cid, "name", f"{company} Limited", None, f"{company} Limited"),
        (cid, "nse_symbol", company, "2020-01-01", f"{company} Limited"),
        (cid, "symbol_today", company, None, f"{company} Limited"),
        (cid, "isin", isin, None, f"{company} Limited"),
    ])
    con.commit()
    con.close()

    con = sqlite3.connect(locs)
    con.execute("CREATE TABLE doc_location(source_table TEXT, doc_id INT, drive_path TEXT)")
    con.execute("INSERT INTO doc_location VALUES('corporate_documents',?,?)",
                (doc_id, f"pdfs/{company}/ANNUAL_REPORT/demo.pdf"))
    con.commit()
    con.close()

    monkeypatch.setenv("AR_FACTS_DB", str(facts))
    monkeypatch.setenv("REALITY_AR_SIDE", str(side))
    monkeypatch.setenv("AR_IDENTITY_DB", str(ids))
    monkeypatch.setenv("AR_LOCATIONS_DB", str(locs))
    monkeypatch.setenv("AR_TEXT_CACHE", str(cache))
    monkeypatch.setattr(ar_text, "fetch_pdf", lambda _p: pdf_bytes)
    ar_ask.reset()
    return {"doc_id": doc_id, "sha": digest, "cache": cache, "company": company, "year": year}


def test_two_column_pdf_reading_order_and_dot_marker(tmp_path, monkeypatch):
    left = (
        "(i) (a) The Company has maintained proper records showing full particulars.\n"
        "(c) The title deeds of all the immovable properties including investment properties "
        "held by the Company are held in the name of the Company.\n\n"
        "(v) The Company has not accepted any deposits from the public."
    )
    right = (
        "vii. (a) According to the records, undisputed statutory dues including provident fund "
        "and goods and services tax have generally been regularly deposited by the Company "
        "with the appropriate authorities though there has been a slight delay in a few cases.\n\n"
        "(xi) (a) No fraud by the Company or no material fraud on the Company has been noticed "
        "or reported during the year.\n\n"
        "(xvii) The Company has not incurred cash losses in the current financial year "
        "and in the immediately preceding financial year.\n\n"
        "(xviii) There has been no resignation of the statutory auditors during the year."
    )
    pdf = _make_twocol_pdf([(
        "Annexure A to the Independent Auditor's Report on the Standalone Financial Statements\n"
        "Companies (Auditor's Report) Order, 2020 (CARO 2020)",
        left, right,
    )])
    env = _install_pdf(tmp_path, monkeypatch, pdf)
    try:
        td = ar_ask.dispatch("report_text", {"company": env["company"], "year": 2025,
                                             "words": "title deeds immovable properties"})
        assert td["found"] is True
        txt = " ".join(td["hits"][0]["text"].split())
        assert "are held in the name of the Company" in txt
        assert "statutory dues" not in txt
        assert "slight delay" not in txt

        dues = ar_ask.dispatch("report_text", {"company": env["company"], "year": 2025,
                                               "words": "undisputed statutory dues"})
        assert dues["found"] is True
        assert dues["hits"][0].get("clause") == "(vii)"
        assert "regularly deposited" in " ".join(dues["hits"][0]["text"].split())
        assert "slight delay" in " ".join(dues["hits"][0]["text"].split())

        cl = ar_ask.dispatch("report_text", {"company": env["company"], "year": 2025, "words": "cash losses"})
        assert cl["found"] is True
        assert cl["hits"][0].get("clause") == "(xvii)"
        assert "has not incurred cash losses" in " ".join(cl["hits"][0]["text"].split())
    finally:
        ar_ask.reset()


def test_clause_except_the_following_not_cut_same_and_next_page(tmp_path, monkeypatch):
    # Same-page exception list
    p1 = (
        "Annexure A to the Independent Auditor's Report on the Standalone Financial Statements\n"
        "Companies (Auditor's Report) Order, 2020\n\n"
        "(i) (c) According to the information and explanations given to us, the title deeds, "
        "comprising all the immovable properties of land and buildings, are held in the name "
        "of the Company as at the balance sheet date, except the following:\n"
        "4 residential flats at Mundra Port | 10 | Pending dispute\n"
        "3 residential flats at Ranchi | 11 | Pending dispute\n"
        "114.77 acres Land in Gujarat | 285 | Under possession\n\n"
        "(ii) Physical verification of inventory was conducted by management."
    )
    # Next-page exception list
    p2 = (
        "(vii) (a) Undisputed statutory dues have been regularly deposited.\n"
        "(b) Details of statutory dues which have not been deposited on account of disputes, "
        "except the following:"
    )
    p3 = (
        "Income Tax Act 1961 | Rs 42 crore | AY 2018-19 | CIT Appeals\n"
        "Goods and Services Tax | Rs 18 crore | FY 2020-21 | High Court\n\n"
        "(viii) There were no transactions not recorded in the books of account."
    )
    # Oversized clause ending with exception table -> must extend or mark continues
    long_filler = " ".join(["All records of property plant and equipment were verified."] * 35)
    p4 = (
        "(ix) (a) The Company has not defaulted in repayment of loans.\n"
        f"(b) {long_filler} Details are as follows:\n"
        "Lender Alpha | Rs 50 crore | Delayed 12 days\n"
        "Lender Beta | Rs 30 crore | Delayed 5 days\n"
    )
    pdf = _make_pdf([p1, p2, p3, p4])
    env = _install_pdf(tmp_path, monkeypatch, pdf, doc_id=9003, company="EXCPCO",
                       isin="INE998Z01011", cid="SEC_INE998Z")
    try:
        r1 = ar_ask.dispatch("report_text", {"company": "EXCPCO", "year": 2025,
                                             "words": "title deeds immovable properties"})
        assert r1["found"] is True
        t1 = r1["hits"][0]["text"]
        assert "Mundra Port" in t1 and "114.77 acres" in t1

        r2 = ar_ask.dispatch("report_text", {"company": "EXCPCO", "year": 2025,
                                             "words": "statutory dues not deposited disputes"})
        assert r2["found"] is True
        t2 = r2["hits"][0]["text"]
        assert "CIT Appeals" in t2 and "High Court" in t2

        r3 = ar_ask.dispatch("report_text", {"company": "EXCPCO", "year": 2025,
                                             "words": "defaulted repayment loans Lender Alpha"})
        assert r3["found"] is True
        h3 = r3["hits"][0]
        assert ("Lender Alpha" in h3["text"] and "Lender Beta" in h3["text"]) or h3.get("continues") is True
    finally:
        ar_ask.reset()


def test_clause_number_only_when_marker_heads_or_unbroken_carryover(tmp_path, monkeypatch):
    p1 = (
        "Annexure A to the Independent Auditor's Report on the Standalone Financial Statements\n"
        "Companies (Auditor's Report) Order, 2020\n\n"
        "(ix) (a) The Company has not defaulted in repayment of loans.\n"
        "(b) The Company has not been declared a wilful defaulter.\n"
        "(c) Term loans were applied for the purpose for which they were obtained."
    )
    p2_left = (
        "(d) On an overall examination of the financial statements, funds raised on short-term "
        "basis have been used for long-term purposes aggregating to Rs 200 million."
    )
    p2_right = (
        "(xi) (a) No fraud by the Company or no material fraud on the Company has been noticed "
        "or reported during the year.\n\n"
        "(xvii) The Company has incurred cash losses of Rs 150 million during the year."
    )
    p3 = (
        "Management Discussion and Analysis\n\n"
        "During the review we checked reference clause (xx) in an old filing note and confirmed "
        "all capital expenditure projects remained on track with no delays across divisions."
    )
    pdf = _make_pdf([p1])
    pdf2 = pymupdf.open(stream=pdf, filetype="pdf")
    pg = pdf2.new_page(width=595, height=842)
    pg.insert_textbox(pymupdf.Rect(40, 60, 285, 790), p2_left, fontsize=9, fontname="helv")
    pg.insert_textbox(pymupdf.Rect(310, 60, 555, 790), p2_right, fontsize=9, fontname="helv")
    pg3 = pdf2.new_page(width=595, height=842)
    pg3.insert_textbox(pymupdf.Rect(40, 60, 555, 790), p3, fontsize=9, fontname="helv")
    data = pdf2.tobytes()
    pdf2.close()

    env = _install_pdf(tmp_path, monkeypatch, data, doc_id=9004, company="CLCHECK",
                       isin="INE997Z01011", cid="SEC_INE997Z")
    try:
        stf = ar_ask.dispatch("report_text", {"company": "CLCHECK", "year": 2025,
                                              "words": "short-term funds long-term purposes"})
        assert stf["found"] is True
        assert stf["hits"][0].get("clause") == "(ix)"

        fraud = ar_ask.dispatch("report_text", {"company": "CLCHECK", "year": 2025,
                                                "words": "fraud noticed or reported"})
        assert fraud["found"] is True
        assert fraud["hits"][0].get("clause") == "(xi)"

        cl = ar_ask.dispatch("report_text", {"company": "CLCHECK", "year": 2025, "words": "cash losses"})
        assert cl["found"] is True
        assert cl["hits"][0].get("clause") == "(xvii)"

        mda = ar_ask.dispatch("report_text", {"company": "CLCHECK", "year": 2025,
                                              "words": "capital expenditure projects"})
        assert mda["found"] is True
        assert "clause" not in mda["hits"][0]
    finally:
        ar_ask.reset()


def test_basis_ignores_tab_bar_and_requires_proven_heading(tmp_path, monkeypatch):
    tab_bar = "Overview   |   Statutory Reports   |   Standalone   |   Consolidated"
    p1 = (
        f"{tab_bar}\n\n"
        "Notes to the Consolidated Financial Statements\n\n"
        "The cash flow hedging reserve represents the cumulative effective portion of gains or losses "
        "arising on changes in fair value of designated hedging instruments."
    )
    p2 = (
        f"{tab_bar}\n\n"
        "Corporate Social Responsibility Overview\n\n"
        "The company planted twelve thousand saplings near its manufacturing unit during the monsoon."
    )
    p3 = (
        "Annexure A to the Independent Auditor's Report on the Standalone Financial Statements\n"
        "Companies (Auditor's Report) Order, 2020\n\n"
        "(xvii) The Company has not incurred cash losses in the current financial year."
    )
    p4 = (
        "Annexure A to the Independent Auditor's Report on the Consolidated Financial Statements\n"
        "Companies (Auditor's Report) Order, 2020\n\n"
        "(xxi) There have been no qualifications or adverse remarks in CARO reports of subsidiaries."
    )
    pdf = _make_pdf([p1, p2, p3, p4])
    _install_pdf(tmp_path, monkeypatch, pdf, doc_id=9005, company="BASISCO",
                 isin="INE996Z01011", cid="SEC_INE996Z")
    try:
        cons = ar_ask.dispatch("report_text", {"company": "BASISCO", "year": 2025,
                                               "words": "cash flow hedging reserve"})
        assert cons["found"] is True
        assert cons["hits"][0].get("basis") == "consolidated"

        csr = ar_ask.dispatch("report_text", {"company": "BASISCO", "year": 2025,
                                              "words": "twelve thousand saplings"})
        assert csr["found"] is True
        assert "basis" not in csr["hits"][0]

        st = ar_ask.dispatch("report_text", {"company": "BASISCO", "year": 2025, "words": "cash losses"})
        assert st["found"] is True
        assert st["hits"][0].get("basis") == "standalone"

        co = ar_ask.dispatch("report_text", {"company": "BASISCO", "year": 2025,
                                             "words": "qualifications adverse remarks"})
        assert co["found"] is True
        assert co["hits"][0].get("basis") == "consolidated"
    finally:
        ar_ask.reset()


def test_word_forms_shared_stem_exact_first_and_zero_hit_note(tmp_path, monkeypatch):
    p1 = (
        "Independent Auditor's Report\n\n"
        "There has been no resignation of the statutory auditors during the year under review. "
        "Note on security: the facility is mortgaged against Mittal Towers office premises."
    )
    p2 = (
        "Risk Factors\n\n"
        "Significant delays in procedures related to acquiring land and obtaining approvals are common."
    )
    p3 = (
        "Board Note\n\n"
        "The company plans to review its capital allocation with industry peers before expansion."
    )
    p4 = (
        "Auditor Confirmation\n\n"
        "The statutory auditor confirmed he did not resign during the entire reporting period."
    )
    pdf = _make_pdf([p1, p2, p3, p4])
    _install_pdf(tmp_path, monkeypatch, pdf, doc_id=9006, company="STEMCO",
                 isin="INE995Z01011", cid="SEC_INE995Z")
    try:
        # resign matches resignation, but exact "resign" on p4 ranks ahead of "resignation" on p1
        res = ar_ask.dispatch("report_text", {"company": "STEMCO", "year": 2025, "words": "auditor resign"})
        assert res["found"] is True
        pages = [h["page"] for h in res["hits"]]
        assert 4 in pages and 1 in pages
        assert pages.index(4) < pages.index(1)

        # mortgage matches mortgaged
        mort = ar_ask.dispatch("report_text", {"company": "STEMCO", "year": 2025,
                                               "words": "mortgage Mittal Towers"})
        assert mort["found"] is True and mort["hits"][0]["page"] == 1

        # acquisition matches acquiring
        acq = ar_ask.dispatch("report_text", {"company": "STEMCO", "year": 2025,
                                              "words": "land acquisition delays"})
        assert acq["found"] is True and acq["hits"][0]["page"] == 2

        # Zero hit says "not proof of absence" and names pages
        zero = ar_ask.dispatch("report_text", {"company": "STEMCO", "year": 2025, "words": "quantumxyz"})
        assert zero["found"] is False
        assert "not proof of absence" in zero["message"].lower()
        assert "pages" in zero["message"].lower()

        # False positive guard: shared prefix <5 or non-suffix remainder does not match
        for bad in ("comparable", "capacity"):
            no_fp = ar_ask.dispatch("report_text", {"company": "STEMCO", "year": 2025, "words": bad})
            assert no_fp["found"] is False
    finally:
        ar_ask.reset()


def test_cache_v2_rebuilds_old_v1_and_prunes_stale_tmp(env_stores):
    import zlib
    target = ar_text.cache_path(DOC_ID)
    target.parent.mkdir(parents=True, exist_ok=True)
    old_blob = zlib.compress(json.dumps(
        {"v": 1, "doc_id": DOC_ID, "sha256": env_stores["sha"], "pages": ["GARBLE"]}
    ).encode("utf-8"))
    target.write_bytes(old_blob)
    stale_tmp = target.parent / f".{DOC_ID}.999.1.tmp"
    fresh_tmp = target.parent / f".{DOC_ID}.999.2.tmp"
    stale_tmp.write_bytes(b"old")
    fresh_tmp.write_bytes(b"new")
    old_t = time.time() - 7200
    os.utime(stale_tmp, (old_t, old_t))

    assert ar_text.CACHE_FORMAT >= 2
    pgs = ar_text.pages(DOC_ID)
    assert pgs[0] != "GARBLE"
    assert env_stores["calls"]["count"] == 1
    assert not stale_tmp.exists() and fresh_tmp.exists()
    saved = json.loads(zlib.decompress(target.read_bytes()).decode("utf-8"))
    assert saved["v"] == ar_text.CACHE_FORMAT


def test_fetch_failed_does_not_set_invalid_input(env_stores, monkeypatch):
    def boom(_drive_path):
        raise ar_text.TextFetchError("Drive fetch timed out after 120s")

    monkeypatch.setattr(ar_text, "fetch_pdf", boom)
    out = ar_ask.dispatch("report_text", {"company": "DEMOBANK", "year": 2025, "words": "cash losses"})
    assert out["refused"] is True and out["fetch_failed"] is True
    assert not out.get("invalid_input")
    assert "not found" not in out["message"].lower()


def test_narrative_not_cut_mid_sentence_and_dehyphen_offsets(tmp_path, monkeypatch):
    hyph = " ".join(["This trans-\naction and obli-\ngation were duly re-\ncorded."] * 18)
    tail = (
        "The Board reviewed the long-term water recycling commitment across three coastal factories "
        "and approved a dedicated reserve for effluent treatment upgrades during the next fiscal year."
    )
    pdf = _make_pdf([hyph + "\n\n" + tail], fontsize=8.0)
    _install_pdf(tmp_path, monkeypatch, pdf, doc_id=9007, company="HYPHCO",
                 isin="INE994Z01011", cid="SEC_INE994Z")
    try:
        out = ar_ask.dispatch("report_text", {"company": "HYPHCO", "year": 2025,
                                              "words": "water recycling effluent treatment"})
        assert out["found"] is True
        txt = out["hits"][0]["text"]
        assert "effluent treatment upgrades" in " ".join(txt.split())
        assert txt.rstrip().endswith((".", "!", "?", ":")) or out["hits"][0].get("continues") is True
    finally:
        ar_ask.reset()


def test_landscape_spread_four_columns_and_clause_marker_guard(tmp_path, monkeypatch):
    doc = pymupdf.open()
    pg = doc.new_page(width=1190, height=842)
    pg.insert_textbox(pymupdf.Rect(30, 30, 560, 80),
                      "Annexure B to the Independent Auditor's Report (Contd.)", fontsize=9, fontname="helv")
    pg.insert_textbox(pymupdf.Rect(30, 100, 280, 760),
                      "(viii) There were no unrecorded transactions surrendered in tax assessments.\n\n"
                      "(ix) (a) The Company has not defaulted in repayment of loans.", fontsize=9, fontname="helv")
    pg.insert_textbox(pymupdf.Rect(305, 100, 560, 760),
                      "(d) On an overall examination, funds raised on short-term basis have not been "
                      "used for long-term purposes by the Company.", fontsize=9, fontname="helv")
    pg.insert_textbox(pymupdf.Rect(625, 100, 880, 760),
                      "(x) (a) The Company has not raised moneys by way of initial public offer.\n\n"
                      "(xi) (a) No fraud by the Company or no material fraud on the Company has been "
                      "noticed or reported during the year.", fontsize=9, fontname="helv")
    pg.insert_textbox(pymupdf.Rect(905, 100, 1160, 760),
                      "(xvii) The Company has not incurred cash losses during the financial year.\n\n"
                      "(xviii) There has been no resignation of the statutory auditors.", fontsize=9, fontname="helv")
    data = doc.tobytes()
    doc.close()
    _install_pdf(tmp_path, monkeypatch, data, doc_id=9008, company="SPREADCO",
                 isin="INE993Z01011", cid="SEC_INE993Z")
    try:
        cl = ar_ask.dispatch("report_text", {"company": "SPREADCO", "year": 2025, "words": "cash losses"})
        assert cl["found"] is True and cl["hits"][0].get("clause") == "(xvii)"
        fr = ar_ask.dispatch("report_text", {"company": "SPREADCO", "year": 2025, "words": "fraud noticed or reported"})
        assert fr["found"] is True and fr["hits"][0].get("clause") == "(xi)"
        st = ar_ask.dispatch("report_text", {"company": "SPREADCO", "year": 2025,
                                             "words": "short-term funds long-term purposes"})
        assert st["found"] is True and st["hits"][0].get("clause") == "(ix)"
        # Clean clause label guard: mixed chunk with another marker (iv..xxi) gets None
        assert ar_text._clean_clause_label("(x) foo\n\n(xvii) cash losses", "(x)") is None
        assert ar_text._clean_clause_label("(xvii) cash losses", "(xvii)") == "(xvii)"
        # Tight spacing "(xvii)The" and marker-alone-on-line "(xi)\t\nTo"
        hits = list(ar_text._iter_caro_markers("(xi)\t\nTo the best\n(xvii)The Company"))
        assert [(r, p) for _, r, p in hits] == [("xi", 11), ("xvii", 17)]
    finally:
        ar_ask.reset()


def test_repair1_fullwidth_table_before_twocol_clauses_not_swallowed(tmp_path, monkeypatch):
    """IDEA p188 pattern: dues table sits ABOVE (viii)/(ix) visually but is written AFTER them in PDF stream."""
    doc = pymupdf.open()
    pg = doc.new_page(width=595, height=842)
    # Intentionally insert the lower 2-column CARO clauses FIRST in the PDF content stream
    pg.insert_textbox(
        pymupdf.Rect(40, 340, 285, 760),
        "(viii) The Company has not surrendered or disclosed any unrecorded transaction in tax assessments.\n\n"
        "(ix) (a) The Company has not defaulted in repayment of loans.\n"
        "(d) On overall examination, funds raised on short term basis aggregating to Rs 208,086 million "
        "have been used for long-term purposes.",
        fontsize=9, fontname="helv",
    )
    pg.insert_textbox(
        pymupdf.Rect(310, 340, 555, 760),
        "(x) (a) The Company has not raised any money by way of initial public offer.\n\n"
        "(xi) (a) No fraud by the Company has been noticed or reported during the year.",
        fontsize=9, fontname="helv",
    )
    # Insert the FULL-WIDTH dues table and footnote visually ABOVE the columns, AFTER them in stream order
    pg.insert_textbox(
        pymupdf.Rect(40, 80, 555, 220),
        "Name of Statute   Type of Tax   Forum where Dispute is Pending   Amount involved\n"
        "Uttar Pradesh VAT Act   Entry Tax   Additional Commissioner Appeals   2,102\n"
        "Total of Entry Tax   2,102",
        fontsize=9, fontname="helv",
    )
    pg.insert_textbox(
        pymupdf.Rect(40, 235, 555, 290),
        "Of the above cases, total amount deposited in respect of Income tax is Rs 40,594 million "
        "and Entry tax is Rs 775 million.",
        fontsize=9, fontname="helv",
    )
    # Also add a KSCL/APOLLOTYRE-style page where narrow heading sits above a wide table (written after in stream)
    pg2 = doc.new_page(width=595, height=842)
    pg2.insert_textbox(
        pymupdf.Rect(40, 140, 555, 250),
        "Particulars   For the year ended March 31, 2024   For the year ended March 31, 2023\n"
        "For audit and quarterly reviews   84.60   70.76\nTotal   96.61   73.36",
        fontsize=9, fontname="helv",
    )
    pg2.insert_textbox(
        pymupdf.Rect(40, 95, 280, 125),
        "16. STATUTORY AUDITOR'S REMUNERATION",
        fontsize=9, fontname="helv",
    )
    data = doc.tobytes()
    doc.close()
    _install_pdf(tmp_path, monkeypatch, data, doc_id=9011, company="ORDERCO",
                 isin="INE992Z01011", cid="SEC_INE992Z")
    try:
        pgs = ar_text.pages(9011)
        assert pgs[0].find("Total of Entry Tax") < pgs[0].find("(viii)")
        assert pgs[0].find("amount deposited") < pgs[0].find("(viii)")
        assert pgs[1].find("16. STATUTORY AUDITOR'S REMUNERATION") < pgs[1].find("For audit and quarterly reviews")
        # Now check CARO clause (ix) via search_pages
        res = ar_text.search_pages(
            ["Annexure A to the Independent Auditor's Report on the Standalone Financial Statements\n"
             "Companies (Auditor's Report) Order, 2020\n\n(vii) Undisputed statutory dues deposited.", pgs[0]],
            ["short-term funds long-term purposes"], [], {}, offset=0, limit=4,
            max_chars=24000, jlen=lambda d: len(json.dumps(d)),
        )
        assert res["found"] is True
        h = res["hits"][0]
        assert h.get("clause") == "(ix)"
        assert "Total of Entry Tax" not in h["text"]
        assert "amount deposited" not in h["text"]
    finally:
        ar_ask.reset()


def test_repair2_basis_only_from_heading_lines_and_page_heading(tmp_path, monkeypatch):
    p1 = (
        "DIRECTORS' REPORT\n\n"
        "Also, particulars of investments made by the Company are provided in the notes to "
        "standalone financial statements.\n\n"
        "VIGIL MECHANISM - SPEAK UP POLICY\n"
        "Your Company has in place a vigil mechanism for directors and employees to report concerns."
    )
    p2 = (
        "Corporate Social Responsibility (CSR)\n\n"
        "The details of loans, guarantees and investments covered under section 186(4) of the Act "
        "are given in the notes to the Audited Standalone Financial Statements.\n\n"
        "7. CONSOLIDATED FINANCIAL STATEMENTS\n"
        "The details are provided in Form AOC-1 as Annexure-2, which form part of the "
        "Consolidated Financial Statements of the Company for the year ended March 31, 2025."
    )
    p3 = (
        "Board Reply on Insider Trading\n\n"
        "The Company noted a slight delay in reporting one trade by a designated person during the quarter."
    )
    p4 = (
        "Notes to the Consolidated Financial Statements\n\n"
        "The Group measures lease liabilities at the present value of remaining lease payments."
    )
    p5 = (
        "Report on the Audit of the Consolidated Financial Statements\n\n"
        "Opinion\nWe have audited the accompanying consolidated financial statements of the Group."
    )
    p6 = (
        "Overview\nAnnexures to the Board's Report\nConsolidated Financial Statements\n\n"
        "We have reviewed the subsidiary register and verified all statutory filings for the year."
    )
    pdf = _make_pdf([p1, p2, p3, p4, p5, p6])
    _install_pdf(tmp_path, monkeypatch, pdf, doc_id=9012, company="HEADCO",
                 isin="INE991Z01011", cid="SEC_INE991Z")
    try:
        r1 = ar_ask.dispatch("report_text", {"company": "HEADCO", "year": 2025, "words": "vigil mechanism speak up"})
        assert r1["found"] is True and "basis" not in r1["hits"][0]
        assert r1["hits"][0].get("page_heading") == "DIRECTORS' REPORT"

        r2 = ar_ask.dispatch("report_text", {"company": "HEADCO", "year": 2025, "words": "corporate social responsibility"})
        assert r2["found"] is True and "basis" not in r2["hits"][0]

        r3 = ar_ask.dispatch("report_text", {"company": "HEADCO", "year": 2025, "words": "insider trading slight delay"})
        assert r3["found"] is True and "basis" not in r3["hits"][0]

        r4 = ar_ask.dispatch("report_text", {"company": "HEADCO", "year": 2025, "words": "lease liabilities present value"})
        assert r4["found"] is True and r4["hits"][0].get("basis") == "consolidated"
        assert r4["hits"][0].get("page_heading") == "Notes to the Consolidated Financial Statements"

        r5 = ar_ask.dispatch("report_text", {"company": "HEADCO", "year": 2025, "words": "audited accompanying consolidated"})
        assert r5["found"] is True and r5["hits"][0].get("basis") == "consolidated"

        r6 = ar_ask.dispatch("report_text", {"company": "HEADCO", "year": 2025, "words": "subsidiary register statutory filings"})
        assert r6["found"] is True and "basis" not in r6["hits"][0]
    finally:
        ar_ask.reset()


def test_repair3_midsentence_block_break_and_running_footer_stripped():
    lead = " ".join(["Padding sentence describing company operations and compliance."] * 25)
    body = (
        "vii. (a) In our opinion and according to the information\n\n"
        "and explanations given to us, amounts deducted in respect of undisputed statutory dues "
        "including Goods and Services Tax have generally been regularly deposited though there "
        "has been a slight delay in a few cases.\n\n"
        "HCLTech Annual Report 2022-23\n214\n\n"
        "of which the requisite information is as below."
    )
    pages = [
        f"Overview page {i}\n\nSome content for page {i}.\n\nHCLTech Annual Report 2022-23\n{200 + i}"
        for i in range(6)
    ]
    pages[3] = lead + "\n\n" + body + "\n\nHCLTech Annual Report 2022-23\n203"
    # Mid-sentence break must not start the hit at "and explanations"
    res = ar_text.search_pages(pages, ["undisputed statutory dues slight delay"], [], {},
                               offset=0, limit=3, max_chars=24000, jlen=lambda d: len(json.dumps(d)))
    assert res["found"] is True
    txt = res["hits"][0]["text"]
    assert not txt.lstrip().startswith("and explanations")
    assert "In our opinion and according to the information" in txt
    assert "slight delay" in txt
    assert "HCLTech Annual Report 2022-23" not in txt


def test_repair4_exception_list_inside_window_extends_and_next_page():
    rows = "\n\n".join(
        f"Freehold Land Plot {i} | {10 + i}.50 crore | Prior Subsidiary {i} | Title deed name change pending"
        for i in range(1, 20)
    )
    intro = (
        "Annexure B to Independent Auditors' Report\n"
        "Referred to in paragraph 13 on the standalone financial statements.\n\n"
        "(i) (c) The title deeds of all the immovable properties are held in the name of the Company, "
        "except for the following:\n\n"
    )
    page = intro + rows
    res = ar_text.search_pages([page, "Following page content."], ["title deeds immovable properties"], [], {},
                               offset=0, limit=3, max_chars=24000, jlen=lambda d: len(json.dumps(d)))
    assert res["found"] is True
    h = res["hits"][0]
    assert "Plot 1 " in h["text"] and "Plot 15 " in h["text"], f"cut early at len={len(h['text'])}"
    # Oversized list (> _MAX_EXTENDED) must set continues=True AND next_page
    big_rows = "\n\n".join(
        f"Freehold Land Plot {i} | {10 + i}.50 crore | Earlier Entity Name Number {i} Limited | "
        f"For properties acquired through amalgamation/merger the name change in the title deeds is pending."
        for i in range(1, 45)
    )
    res_big = ar_text.search_pages([intro + big_rows, "Continuation of table on next page."],
                                   ["title deeds immovable properties"], [], {},
                                   offset=0, limit=3, max_chars=24000, jlen=lambda d: len(json.dumps(d)))
    h_big = res_big["hits"][0]
    assert h_big.get("continues") is True
    assert h_big.get("next_page") in (1, 2)


def test_repair5_column_ordering_and_spread_split_required(tmp_path, monkeypatch):
    # 1. Interleaved two-column layout (RIGHT column written FIRST in stream, overlapping y with LEFT column)
    doc = pymupdf.open()
    pg = doc.new_page(width=595, height=842)
    pg.insert_textbox(pymupdf.Rect(310, 80, 555, 190),
                      "Second right paragraph discussing receivables and credit risk controls.", fontsize=9, fontname="helv")
    pg.insert_textbox(pymupdf.Rect(40, 120, 285, 220),
                      "First left continued sentence finishing the factory capacity note clearly.", fontsize=9, fontname="helv")
    pg.insert_textbox(pymupdf.Rect(310, 210, 555, 320),
                      "Third right paragraph covering treasury investments and hedging policies.", fontsize=9, fontname="helv")
    pg.insert_textbox(pymupdf.Rect(40, 40, 285, 110),
                      "Opening left paragraph describing plant operations across Gujarat units.", fontsize=9, fontname="helv")
    # 2. Landscape 2-page spread: each half-page has a half-page-wide header above two columns,
    # with the RIGHT half-page inserted first and higher y. Without spread split, the half-page
    # headers cross the inner column gutters so _order_columns falls back to y-order and interleaves pages.
    sp = doc.new_page(width=1190, height=842)
    sp.insert_textbox(pymupdf.Rect(625, 35, 1150, 80),
                      "Right page title on consolidated disclosures, financial guarantees, borrowings and commitments across all subsidiaries.", fontsize=9, fontname="helv")
    sp.insert_textbox(pymupdf.Rect(625, 110, 880, 260),
                      "Right col one covering subsidiary borrowing covenants and waivers.", fontsize=9, fontname="helv")
    sp.insert_textbox(pymupdf.Rect(905, 110, 1150, 260),
                      "Right col two covering contingent claims and bank guarantees.", fontsize=9, fontname="helv")
    sp.insert_textbox(pymupdf.Rect(35, 60, 560, 105),
                      "Left page title on standalone independent auditors report, scope of audit verification, and regulatory requirements.", fontsize=9, fontname="helv")
    sp.insert_textbox(pymupdf.Rect(35, 130, 280, 195),
                      "Left col one paragraph A about inventory verification and physical counts.", fontsize=9, fontname="helv")
    sp.insert_textbox(pymupdf.Rect(305, 155, 560, 260),
                      "Left col two paragraph C about statutory dues and timely deposit records.", fontsize=9, fontname="helv")
    sp.insert_textbox(pymupdf.Rect(35, 220, 280, 290),
                      "Left col one paragraph B finishing inventory discrepancy notes clearly.", fontsize=9, fontname="helv")
    data = doc.tobytes()
    doc.close()
    pgs = ar_text.extract_pages(data)
    p0, p1 = pgs[0], pgs[1]
    assert p0.find("Opening left") < p0.find("First left continued") < p0.find("Second right") < p0.find("Third right")
    assert (p1.find("Left page title") < p1.find("paragraph A") < p1.find("paragraph B")
            < p1.find("paragraph C") < p1.find("Right page title") < p1.find("Right col one")
            < p1.find("Right col two"))


def test_smaller_cash_losses_or_auditor_resignation_finds_caro_page():
    toc = (
        "Contents\nPage No.\nStandalone Cash Flow Statement 101\n"
        "Statement of Profit and Loss 100\nIndependent Auditor's Report 92\n"
    )
    opin1 = (
        "Independent Auditor's Report\nOpinion\nWe have audited the Standalone Cash Flow Statement "
        "and the Statement of Profit and Loss. Key auditor attention matters are noted."
    )
    opin2 = (
        "Report on the Audit of the Consolidated Financial Statements\nOpinion\nWe have audited "
        "the Consolidated Cash Flow Statement and Profit and Loss with other auditors."
    )
    caro = (
        "Annexure A to the Independent Auditor's Report on the Standalone Financial Statements\n"
        "Companies (Auditor's Report) Order, 2020\n\n"
        "(xvii) The Company has not incurred any cash losses in the current financial year.\n\n"
        "(xviii) There has been no resignation of the statutory auditors during the year."
    )
    res = ar_text.search_pages([toc, opin1, opin2, caro], ["cash losses or auditor resignation"], [], {},
                               offset=0, limit=5, max_chars=24000, jlen=lambda d: len(json.dumps(d)))
    assert res["found"] is True
    assert 4 in [h["page"] for h in res["hits"]], f"CARO p4 missing; got {[(h['page'], h.get('clause')) for h in res['hits']]}"


def test_table_line_balance_sheet_date_does_not_end_a_clause():
    from reality_engine.scripts import ar_text as T
    body = ("(iii)\n(a) The Company has granted intercorporate deposits as below:\n\nBalance outstanding as at \n"
            "balance sheet date - Others\n\n2,602 crores\n\nBalance Sheet date total\n\n(b)\nThe terms are not prejudicial to the interest of the company.\n")
    out = T._caro_clauses([body + "\nStandalone Balance Sheet\nas at March 31, 2023\nAssets 100"], [True], [False], ["standalone"])
    text = out[0][0]["text"]
    assert "2,602 crores" in text and "not prejudicial" in text and "Assets 100" not in text
