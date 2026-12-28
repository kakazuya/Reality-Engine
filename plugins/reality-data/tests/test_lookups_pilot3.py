"""Fixture tests for plugins/reality-data/server/lookups_pilot3.py and the pilot3_* MCP tools (T-049 F).

Run from the repo root:
    python -m unittest plugins/reality-data/tests/test_lookups_pilot3.py

A tiny pilot3.db is built under ``.tmp/`` from the real DDL (``reality_engine.pilot3.schema``, ``kpi.SCHEMA``,
``transcripts.SCHEMA``) and ``REALITY_PILOT3_DB`` points at it: no production database, network or model.
"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
import unittest

import pytest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
SERVER_DIR = Path(__file__).resolve().parents[1] / "server"
SERVER = SERVER_DIR / "server.py"
TMP = ROOT / ".tmp"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(SERVER_DIR))

import core  # noqa: E402
import lookups_pilot3 as p3  # noqa: E402
from reality_engine.pilot3 import kpi as kpi_mod, schema, transcripts  # noqa: E402

DB = TMP / "pilot3_fixture.db"
TOOLS = {"pilot3_fact", "pilot3_kpi", "pilot3_fin", "pilot3_ratio", "pilot3_holding", "pilot3_statements",
         "pilot3_docs", "pilot3_search", "pilot3_topic", "pilot3_guidance", "pilot3_sql", "pilot3_cells"}


@pytest.fixture(autouse=True)
def fixture_history(monkeypatch):
    """The pilot fixtures are isolated from the live exchange snapshot."""
    original = core.resolve_one

    def resolve(key, as_of=None, **kw):
        owners = {"KEC": "INE389H01022", "R19": "INE999R01019"}
        if as_of and key in owners:
            return {"isin": owners[key], "nse_symbol": key}
        return original(key, as_of, **kw)

    monkeypatch.setattr(core, "resolve_one", resolve)


def build_fixture() -> None:
    TMP.mkdir(exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        Path(str(DB) + suffix).unlink(missing_ok=True)
    c = sqlite3.connect(DB)
    schema.create(c, list(schema.TABLES))
    c.executescript(kpi_mod.SCHEMA + transcripts.SCHEMA)
    c.execute(schema.FTS)
    # T-113 row verdicts: a figure the checker quarantined is still held (T-165)
    c.execute("CREATE TABLE row_check (tbl TEXT, row_id INTEGER, symbol TEXT, metric TEXT, canon TEXT, sector TEXT, "
              "doc_type TEXT, rule TEXT, status TEXT, corroborated INTEGER, checker TEXT)")
    c.execute("CREATE TABLE row_check_fail (tbl TEXT, row_id INTEGER, check_name TEXT, hard INTEGER, why TEXT)")
    c.execute("INSERT INTO company VALUES ('KEC','INE389H01022',NULL,NULL,'t','532714','KEC International Limited')")
    c.executemany("INSERT INTO doc VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", [
        ("pdfs/KEC/deck1.pdf", "KEC", "INE389H01022", "deck", "deck", "Investor Presentation", "2026-02-10",
         "2026-02-10T17:00:00", 2, "sha", "pages.db", "D:/raw/deck1.pdf"),
        ("pdfs/KEC/deck2.pdf", "KEC", "INE389H01022", "deck", "deck", "Investor Presentation", "2026-08-10",
         "2026-08-10T17:00:00", 1, "sha2", "pages.db", "D:/raw/deck2.pdf"),
        ("KEC:old/call.pdf", "KEC", "INE389H01022", "transcript", "transcript", "Conference Call Q3 FY26",
         "2026-02-12", "2026-02-14T10:00:00", 1, None, "sandbox", "k"),
        # no filing record at all: pilot3_search must not crash on it (it has no known_at to sort on)
        ("KEC:undated/call.pdf", "KEC", "INE389H01022", "transcript", "transcript", "Undated call", None,
         None, 1, None, "sandbox", "k2")])
    c.execute("INSERT INTO doc_alias VALUES ('KEC','old/deck.pdf','pdfs/KEC/deck1.pdf')")
    pages = [("pdfs/KEC/deck1.pdf", 1, "Order book stood at Rs 40,000 crore as on 31 Dec 2025", "2026-02-10T17:00:00"),
             ("pdfs/KEC/deck1.pdf", 2, "Transmission and distribution revenue grew strongly", "2026-02-10T17:00:00"),
             ("pdfs/KEC/deck2.pdf", 1, "Order book reached Rs 45,000 crore in June 2026", "2026-08-10T17:00:00"),
             # same words as page 1 of deck1 but printing the quarter: the period boost must lift it
             ("pdfs/KEC/deck2.pdf", 2, "Q3 FY26 update. The order book is discussed together with revenue, margins, "
                                       "capex, demand, capacity and working capital in the presentation.",
              "2026-08-10T17:00:00"),
             # a call page with a topic no statement tag carries: pilot3_statements falls back to it
             ("KEC:old/call.pdf", 1, "Power transmission capacity is being expanded across the country.",
              "2026-02-14T10:00:00"),
             # the undated call page: no filing record, no known_at
             ("KEC:undated/call.pdf", 1, "A special undated page about tariffs.", None)]
    for i, (dk, pg, text, k) in enumerate(pages):
        c.execute("INSERT INTO doc_page VALUES (?,?,?,?,?,?,?,?)", (dk, "KEC", pg, text, "script_text", len(text), k, None))
    c.execute("INSERT INTO doc_page_fts(rowid, text) SELECT rowid, text FROM doc_page")
    # T-189: the page reader's cells; verified and unverified are served, quarantined never is
    c.execute("CREATE TABLE page_cell (doc_key TEXT, page INTEGER, symbol TEXT, known_at TEXT, reader TEXT, "
              "table_title TEXT, row_label TEXT, col_header TEXT, value_text TEXT, unit_text TEXT, status TEXT, "
              "conflict TEXT, x0 REAL, y0 REAL, x1 REAL, y1 REAL)")
    c.executemany(
        "INSERT INTO page_cell VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL,NULL,NULL,NULL,NULL)", [
            ("pdfs/KEC/deck1.pdf", 1, "KEC", "2026-02-10T17:00:00", "dots", "Order Book", "Order book", "Q3FY26",
             "40,000", "Rs crore", "verified"),
            ("pdfs/KEC/deck1.pdf", 2, "KEC", "2026-02-10T17:00:00", "dots", "", "Order book", "Q3FY26",
             "41,500", "Rs crore", "unverified"),
            ("pdfs/KEC/deck2.pdf", 1, "KEC", "2026-08-10T17:00:00", "dots", "Order Book", "Order book", "Q1FY27",
             "45,000", "Rs crore", "verified"),
            ("pdfs/KEC/deck2.pdf", 1, "KEC", "2026-08-10T17:00:00", "dots", "Order Book", "Order book", "Q2FY27",
             "99,999", "Rs crore", "quarantined"),
            ("pdfs/KEC/deck2.pdf", 2, "KEC", "2026-08-10T17:00:00", "dots", "", "Gross written premium", "Q2FY27",
             "2,100", "Rs crore", "verified")])
    # T-227: the script reader's cells, served beside page_cell as script_rows
    from reality_engine.v2 import script_cells as _sc
    c.executescript(_sc.SCHEMA)
    c.executemany(f"INSERT INTO script_cell VALUES ({','.join('?' * 28)})", [
        ("pdfs/KEC/res1.pdf", 2, "KEC", "2025-11-10", "script", "t", "Statement of results", "", "Revenue from operations",
         "Quarter ended 30.09.2025", "5,120.40", 5120.40e7, 1e7, "2025-09-30", "quarter", "consolidated", 0, 0,
         "verified", "xbrl", "single_filing", None, None, None, None, "revenue_from_operations", "xbrl", "Q2FY26"),
        ("pdfs/KEC/res2.pdf", 2, "KEC", "2026-05-10", "script", "t", "Statement of results", "", "Revenue from operations",
         "Year ended 31.03.2026", "21,000.00", 21000e7, 1e7, "2026-03-31", "year", "consolidated", 0, 1,
         "unverified", "cross", "pass", None, None, None, None, "revenue_from_operations", "lexicon", "FY26")])
    c.executemany(
        "INSERT INTO guidance(id,symbol,isin,metric,target_period,low,high,unit,direction,said_on,doc_key,page,quote,"
        "speaker,known_at,known_at_source,revision_of,extractor_rule) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'t')", [
            (1, "KEC", "INE389H01022", "revenue_growth", "FY27", 12.0, 15.0, "pct", "up", "2026-02-10",
             "pdfs/KEC/deck1.pdf", 1, "We expect revenue growth of 12% to 15% for FY27.", None,
             "2026-02-10T17:00:00", "doc.known_at", None),
            (2, "KEC", "INE389H01022", "revenue_growth", "FY27", 12.0, 15.0, "pct", "up", "2026-08-10",
             "pdfs/KEC/deck2.pdf", 1, "We still expect revenue growth of 12% to 15% for FY27.", "Vimal Kejriwal",
             "2026-08-10T17:00:00", "doc.known_at", 1),
            (3, "KEC", "INE389H01022", "ebitda_margin", "FY26", 7.0, 7.5, "pct", "down", "2026-02-12",
             "KEC:old/call.pdf", 1, "We have cut our margin guidance for the year to 7% to 7.5%.", "Vimal Kejriwal",
             "2026-02-14T10:00:00", "doc.known_at", None)])
    ins = ("INSERT INTO kpi_series(symbol,metric,dimension,value,unit,scale,period_type,fiscal_period,as_of_date,basis,"
           "doc_key,page,quote,known_at,known_at_source,is_reported,extractor_rule) "
           "VALUES ('KEC',?,?,?,?,1,'Q',?,?, 'consolidated',?,1,?,?,'docs.known_at',1,'t')")
    c.execute(ins, ("order_book", "total", 40000.0, "inr_cr", "Q3FY26", "2025-12-31", "old/deck.pdf",
                    "Order book Rs 40,000 crore", "2026-02-10T17:00:00"))
    c.execute(ins, ("order_book", "total", 45000.0, "inr_cr", "Q1FY27", "2026-06-30", "pdfs/KEC/deck2.pdf",
                    "Order book Rs 45,000 crore", "2026-08-10T17:00:00"))
    c.execute(ins, ("order_book", "total", 1.0, "inr_cr", "Q2FY27", "2026-09-30", "pdfs/KEC/deck2.pdf", "undated", None))
    # same KPI, two sources and confidence tiers: the deck row (better evidence) must come first
    c.execute(ins, ("order_intake", "total", 100.0, "inr_cr", "Q1FY27", "2026-06-30",
                    "old/call.pdf", "call remark", "2026-08-11T10:00:00"))
    c.execute(ins, ("order_intake", "total", 200.0, "inr_cr", "Q1FY27", "2026-06-30", "pdfs/KEC/deck2.pdf",
                    "deck table", "2026-08-10T17:00:00"))
    # T-165: the KPI words investors use (NIM / net interest margin, credit cost, cost of funds) resolve to these
    c.execute(ins, ("nim_pct", "total", 8.2, "pct", "Q1FY27", "2026-06-30", "pdfs/KEC/deck2.pdf", "NIM 8.2%",
                    "2026-08-10T17:00:00"))
    c.execute(ins, ("credit_cost_bps", "total", 140.0, "bps", "Q1FY27", "2026-06-30", "pdfs/KEC/deck2.pdf",
                    "Credit cost 140 bps", "2026-08-10T17:00:00"))
    c.execute(ins, ("cost_of_funds_pct", "total", 6.7, "pct", "Q1FY27", "2026-06-30", "pdfs/KEC/deck2.pdf",
                    "Cost of funds 6.7%", "2026-08-10T17:00:00"))
    c.execute(ins, ("gnpa_pct", "total", 4.2, "pct", "Q1FY27", "2026-06-30", "pdfs/KEC/deck2.pdf", "GNPA 4.2",
                    "2026-08-10T17:00:00"))
    gid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
    c.execute("INSERT INTO row_check VALUES ('kpi_series',?,'KEC','gnpa_pct','gnpa','nbfc','deck','table_v1',"
              "'quarantined',0,'t')", (gid,))
    c.execute("INSERT INTO row_check_fail VALUES ('kpi_series',?,'unit_kind',1,'pct row without % at the number')",
              (gid,))
    # one segment figure filed on both bases, standalone later: no basis asked must give the group figure first
    seg = ins.replace("'consolidated'", "?")
    c.execute(seg, ("segment_ebit", "beauty", 1235.0, "inr_cr", "Q2FY27", "2026-09-30", "consolidated", "c.xml",
                    "", "2026-10-28T19:24:48"))
    c.execute(seg, ("segment_ebit", "beauty", 1242.0, "inr_cr", "Q2FY27", "2026-09-30", "standalone", "s.xml",
                    "", "2026-10-28T23:11:55"))
    c.execute("UPDATE kpi_series SET conf_rank=1 WHERE metric='order_intake' AND value=100.0")
    c.execute("UPDATE kpi_series SET conf_rank=4 WHERE metric='order_intake' AND value=200.0")
    c.executemany("INSERT INTO fin_annual_line VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", [
        ("KEC", "INE389H01022", "FY25", "2025-03-31", "consolidated", "PL", "pat", "PAT", 4.0e9, "inr", 1.0, "f.xml",
         None, "ProfitLoss = 4e9", "results_xbrl.db", "facts", "f.xml#1", "2025-05-20T10:00:00", "x", 1, 0,
         "xbrl_reported", "FY"),
        # the same measure filed standalone and consolidated: no basis asked must mean the group statement
        ("KEC", "INE389H01022", "FY25", "2025-03-31", "standalone", "PL", "eps_diluted", "Diluted EPS", 45.31,
         "inr_per_share", 1.0, "s.xml", None, "Diluted EPS 45.31", "results_xbrl.db", "facts", "s.xml#1",
         "2025-05-20T10:00:00", "x", 1, 0, "xbrl_reported", "FY"),
        ("KEC", "INE389H01022", "FY25", "2025-03-31", "consolidated", "PL", "eps_diluted", "Diluted EPS", 60.20,
         "inr_per_share", 1.0, "c.xml", None, "Diluted EPS 60.20", "results_xbrl.db", "facts", "c.xml#1",
         "2025-05-20T10:00:00", "x", 1, 0, "xbrl_reported", "FY")])
    c.execute("INSERT INTO fin_quarter_xbrl (symbol, isin, period_start, period_end, fiscal_period, basis, audited, "
              "statement, line_item, xbrl_tag, value, unit, scale, source_file, source_db, source_table, source_rowid, "
              "known_at, known_at_source, is_reported) VALUES ('KEC','INE389H01022','2025-10-01','2025-12-31','Q3FY26',"
              "'consolidated','a','PL','pat','Tag',1.5e9,'inr',1.0,'q.xml','results_xbrl.db','quarterly','q.xml',"
              "'2026-02-05T10:00:00','x',1)")
    c.execute("INSERT INTO formula VALUES ('F_ROE','roe','100*pat/net_worth','[]','pct',1,'n')")
    c.execute("INSERT INTO ratio_panel VALUES ('KEC','I','FY25','FY','2024-04-01','2025-03-31','consolidated','roe',"
              "12.5,'pct',1,'F_ROE','[\"a\"]','2025-05-20T10:00:00','x',1)")
    c.execute("INSERT INTO valuation_daily VALUES ('KEC','I','2026-03-30','consolidated',500,1e8,5e10,25,2.5e9,1e10,"
              "1e9,3e9,20,5,12,0.5,'2026-03-30','x','{}')")
    c.executemany("INSERT INTO shp_category VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", [
        ("KEC", "I", "2025-09-30", "promoter", "Promoter", 1.0e8, 52.0, 10, "pct", "xbrl", "shp0.xml", "db", "t", "0",
         None, "2025-10-20T10:00:00", "x", 1, 1.0e9, "total_shares"),
        ("KEC", "I", "2025-12-31", "promoter", "Promoter", 1.0e8, 51.5, 10, "pct", "xbrl", "shp.xml", "db", "t", "1",
         None, "2026-01-20T10:00:00", "x", 1, 1.0e9, "total_shares"),
        ("KEC", "I", "2025-12-31", "fpi_total", "InstitutionsForeign (FII/FPI line)", 8.5e7, 8.5, None, "pct", "xbrl",
         "shp.xml", "db", "t", "2", None, "2026-01-20T10:00:00", "x", 1, 1.0e9, "total_shares"),
        ("KEC", "I", "2025-12-31", "mutual_funds", "MutualFundsOrUTI", 9.5e7, 9.5, 20, "pct", "xbrl", "shp.xml", "db",
         "t", "3", None, "2026-01-20T10:00:00", "x", 1, 1.0e9, "total_shares"),
        ("KEC", "I", "2026-03-31", "promoter", "Promoter", 1.0e8, 52.0, 10, "pct", "xbrl", "shp2.xml", "db", "t", "4",
         None, "2026-04-20T10:00:00", "x", 1, 1.0e9, "total_shares"),
        # the shp_index copy of promoter/public: one value per category and quarter, the XBRL row wins
        ("KEC", "I", "2026-03-31", "promoter", "promoter", None, 52.0, None, "pct", "index", "shp_index",
         "equity_intelligence.db", "shp_index", "9", None, "2026-04-20T10:00:00", "x", 1, None, None),
        ("KEC", "I", "2026-03-31", "fpi_total", "InstitutionsForeign (FII/FPI line)", 8.0e7, 8.0, None, "pct", "xbrl",
         "shp2.xml", "db", "t", "5", None, "2026-04-20T10:00:00", "x", 1, 1.0e9, "total_shares"),
        ("KEC", "I", "2026-03-31", "mutual_funds", "MutualFundsOrUTI", 9.0e7, 9.0, 20, "pct", "xbrl", "shp2.xml", "db",
         "t", "6", None, "2026-04-20T10:00:00", "x", 1, 1.0e9, "total_shares"),
        ("KEC", "I", "2026-02-10", "promoter", "Promoter", 1.0e8, 51.8, 10, "pct", "xbrl", "shp1b.xml", "db", "t",
         "11", None, "2026-02-20T10:00:00", "x", 1, 1.0e9, "total_shares"),
        # T-165: the Government of India line (Vodafone Idea's 49%) and a newest quarter that holds only the
        # shp_index promoter row, before its XBRL categories arrive
        ("KEC", "I", "2026-03-31", "central_government_or_president_of_india", "CentralGovernmentOrPresidentOfIndia",
         2.6e8, 26.0, 1, "pct", "xbrl", "shp2.xml", "db", "t", "7", None, "2026-04-20T10:00:00", "x", 1, 1.0e9,
         "total_shares"),
        ("KEC", "I", "2026-06-30", "promoter", "promoter", None, 52.0, None, "pct", "index", "shp_index",
         "equity_intelligence.db", "shp_index", "10", None, "2026-07-05T10:00:00", "x", 1, None, None)])
    # T-088: the named holders and the promoter encumbrance block of the latest quarter
    c.executemany("INSERT INTO shp_holder VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", [
        ("KEC", "I", "2026-03-31", "promoter_individuals", "A Promoter", 2.0e7, 20.0, 1, None, None, None,
         "shp2.xml", "db", "xml.gz", "2026-04-20T10:00:00", "x"),
        ("KEC", "I", "2026-03-31", "pac_public", "A Promoter", 2.0e7, 20.0, 1, "A Concert Party", 20.0, None,
         "shp2.xml", "db", "xml.gz", "2026-04-20T10:00:00", "x")])
    c.execute("INSERT INTO shp_pledge VALUES ('KEC','I','2026-03-31',1,0,0,1.0e8,1.25e7,12.5,0.0,1.25e7,"
              "'shp2.xml','2026-04-20T10:00:00','x')")
    # T-108: the quarter before states a nil pledge (flag 0, no counts printed)
    c.execute("INSERT INTO shp_pledge VALUES ('KEC','I','2025-12-31',0,0,0,1.0e8,NULL,NULL,NULL,NULL,"
              "'shp1.xml','2026-01-20T10:00:00','x')")
    c.execute("INSERT INTO share_capital VALUES ('KEC','I','2025-12-31','consolidated',NULL,NULL,2.6e8,5e8,2,'inr',1,"
              "'2026-01-30T10:00:00','x','db','t','1',NULL,NULL,'derived_from_capital')")
    c.execute("INSERT INTO transcript_statement(symbol,doc_key,call_date,call_period,page,seq,speaker,role,section,"
              "topics,period_discussed,period_source,numbers_json,statement,quote,is_fragment,known_at,known_at_source,"
              "extractor_rule) VALUES ('KEC','old/call.pdf','2026-02-12','Q3FY26',2,1,'A B','ceo','prepared',"
              "'margin,guidance','Q3FY26','t','[]','We expect margin to improve','We expect margin to improve by 50 bps.',"
              "0,'2026-02-14T10:00:00','x','t')")
    # a newer call with the same topic but not the asked words: relevance and period outrank recency
    c.execute("INSERT INTO transcript_statement(symbol,doc_key,call_date,call_period,page,seq,speaker,role,section,"
              "topics,period_discussed,period_source,numbers_json,statement,quote,is_fragment,known_at,known_at_source,"
              "extractor_rule) VALUES ('KEC','KEC:old/call.pdf','2026-08-01','Q1FY27',3,2,'C D','md','prepared',"
              "'margin','Q1FY27','t','[]','Margins were steady this quarter','Margins were steady this quarter.',"
              "0,'2026-08-02T10:00:00','x','t')")
    # T-194 search: the money amount in both printings, plus a "$4 billion" decoy from another business
    for dk, pg, text, known in (
            ("pdfs/KEC/deck1.pdf", 3, "Zentiva sales crossed $4 billion in the year.", "2026-02-10T17:00:00"),
            ("pdfs/KEC/deck2.pdf", 3, "US$2 bn of revenue came from the US business.", "2026-08-10T17:00:00"),
            ("pdfs/KEC/deck2.pdf", 4, "The company delivered 2 billion doses during the year.",
             "2026-08-10T17:00:00")):
        c.execute("INSERT INTO doc_page VALUES (?,?,?,?,?,?,?,?)",
                  (dk, "KEC", pg, text, "script_text", len(text), known, None))
    c.execute("INSERT INTO doc_page_fts(doc_page_fts) VALUES ('rebuild')")
    c.commit()
    c.close()


def build_topic_fixture() -> None:
    """T-194: the base fixture plus a theme spread over three calls (tagged ``other``, as 38% of the real store's
    statements are) and the numbers and event beside it -- added here so the statements of one test never change
    another test's newest-call answers."""
    build_fixture()
    c = sqlite3.connect(DB)
    stmt = ("INSERT INTO transcript_statement(symbol,doc_key,call_date,call_period,page,seq,speaker,role,section,"
            "topics,period_discussed,period_source,numbers_json,statement,quote,is_fragment,known_at,known_at_source,"
            "extractor_rule) VALUES ('KEC',?,?,?,?,1,'A B','ceo','qa',?,'Q2FY26','t','[]',?,?,0,?,'x','t')")
    for doc, day, period, topics, quote, known in (
            ("KEC:pen/callA.pdf", "2026-03-10", "Q3FY26", "other", "Pen-G volumes for the US market were in line.",
             "2026-03-12T10:00:00"),
            ("KEC:pen/callB.pdf", "2026-04-15", "Q4FY26", "other", "Pen-G pricing held up in the March quarter.",
             "2026-04-17T10:00:00"),
            ("KEC:pen/callC.pdf", "2026-06-01", "Q1FY27", "usfda_inspection,price_erosion",
             "The USFDA inspection at Unit VII ended with a Form 483; Pen-G price erosion continued.",
             "2026-06-03T10:00:00")):
        c.execute(stmt, (doc, day, period, 4, topics, quote, quote, known))
    c.execute("INSERT INTO guidance(id,symbol,isin,metric,target_period,low,high,unit,direction,said_on,doc_key,page,"
              "quote,speaker,known_at,known_at_source,revision_of,extractor_rule) VALUES (4,'KEC','INE389H01022',"
              "'other','FY27',NULL,NULL,'mn','up','2026-04-15','KEC:pen/callB.pdf',3,"
              "'Pen-G volumes should grow towards 2 billion doses.','A B','2026-04-17T10:00:00','doc.known_at',NULL,'t')")
    ins = ("INSERT INTO kpi_series(symbol,metric,dimension,value,unit,scale,period_type,fiscal_period,as_of_date,basis,"
           "doc_key,page,quote,known_at,known_at_source,is_reported,extractor_rule) "
           "VALUES ('KEC',?,?,?,?,1,'Q',?,?, 'consolidated',?,1,?,?,'docs.known_at',1,'t')")
    c.execute(ins, ("pen_g_volume", "total", 2000.0, "count_mn", "Q3FY26", "2026-03-10", "KEC:pen/callA.pdf",
                    "Pen-G volume 2 billion doses", "2026-03-12T10:00:00"))
    c.execute("INSERT INTO page_cell VALUES ('KEC:pen/callA.pdf',4,'KEC','2026-03-12T10:00:00','dots','Pen-G',"
              "'Pen-G volume','Q3FY26','2,000','million doses','verified',NULL,NULL,NULL,NULL,NULL)")
    c.execute("INSERT INTO event (symbol, isin, kind, event_date, end_date, announced, unit, outcome, subject, "
              "doc_key, page, quote, known_at, known_at_source, source, extractor_rule, doc_type, title, "
              "body_excerpt) VALUES ('KEC','INE389H01022','inspection','2026-02-02','2026-02-06','2026-02-10',"
              "'Unit VII','Form 483','USFDA inspection at Unit VII','pdfs/KEC/deck1.pdf',3,"
              "'The USFDA inspection at Unit VII ended with a Form 483.','2026-02-10T17:00:00','doc.known_at',"
              "'doc.title+doc_page','pilot3.events','announcement','USFDA inspection at Unit VII',"
              "'The inspection concluded with a Form 483 carrying two observations.')")
    c.commit()
    c.close()


def payload(result) -> Any:
    data = getattr(result, "structured_content", None) or getattr(result, "structuredContent", None)
    if data is None:
        for block in result.content:
            if getattr(block, "type", None) == "text":
                return json.loads(block.text)
    return data


class Pilot3ToolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build_fixture()
        os.environ["REALITY_PILOT3_DB"] = str(DB)
        p3.close()

    @classmethod
    def tearDownClass(cls):
        p3.close()
        os.environ.pop("REALITY_PILOT3_DB", None)

    def assertProvenance(self, rows):
        self.assertTrue(rows)
        for row in rows:
            prov = row["provenance"]
            self.assertTrue(prov["table"] and prov["source"], row)
            self.assertIn("known_at", prov)

    def test_symbol_resolution_and_rejection(self):
        self.assertEqual(p3.resolve_symbol("kec"), "KEC")
        self.assertEqual(p3.resolve_symbol("532714"), "KEC")
        self.assertEqual(p3.resolve_symbol("INE389H01022"), "KEC")
        with self.assertRaises(core.DataError) as ctx:
            p3.resolve_symbol("TCS")
        self.assertEqual(ctx.exception.code, "not_pilot3")

    def test_period_normaliser(self):
        for text, want in (("Q3 FY2026", ("Q", "Q3FY26")), ("FY2025-26", ("FY", "FY26")), ("2025-26", ("FY", "FY26")),
                           ("H1FY26", ("H1", "H1FY26")), ("fy26", ("FY", "FY26")), ("2025-12-31", ("Q", "Q3FY26")),
                           ("2026-05-01", ("Q", "Q1FY27")), (None, (None, None))):
            self.assertEqual(p3.norm_period(text), want, text)

    def test_kpi_provenance_alias_and_point_in_time(self):
        out = p3.kpi("KEC", "order book", "Q3FY26")
        self.assertEqual(out["rows"][0]["value"], 40000.0)
        self.assertProvenance(out["rows"])
        self.assertEqual(out["rows"][0]["provenance"]["source"], "pdfs/KEC/deck1.pdf p1")  # alias -> pilot3 doc key
        early = p3.kpi("KEC", "order_book", as_of="2026-03-01")
        self.assertEqual([r["value"] for r in early["rows"]], [40000.0])  # later deck and undated row hidden
        late = p3.kpi("KEC", "order_book", as_of="2026-12-31")
        self.assertEqual({r["value"] for r in late["rows"]}, {40000.0, 45000.0})  # undated row never shown
        miss = p3.kpi("KEC", "order_book", "Q2FY26")
        self.assertFalse(miss["found"])
        self.assertIn("Q1FY27 / total (1 rows)", miss["held_period_dimension"])
        self.assertIn("order_book", p3.kpi("KEC", "nonsense")["available"])

    def test_fin_annual_and_quarterly(self):
        annual = p3.fin("KEC", "pat", "FY25", basis="consolidated")
        self.assertEqual(annual["rows"][0]["value_inr"], 4.0e9)
        self.assertProvenance(annual["rows"])
        quarter = p3.fin("KEC", "pat", "Q3FY26")
        self.assertEqual(quarter["rows"][0]["provenance"]["table"], "fin_quarter_xbrl")
        self.assertFalse(p3.fin("KEC", "pat", "FY25", as_of="2025-05-01")["found"])
        both = p3.fin("KEC", "pat")
        self.assertEqual({r["provenance"]["table"] for r in both["rows"]}, {"fin_annual_line", "fin_quarter_xbrl"})

    def test_kpi_gives_the_consolidated_figure_first(self):
        rows = p3.kpi("KEC", "segment_ebit", "Q2FY27")["rows"]
        self.assertEqual([(r["value"], r["basis"]) for r in rows], [(1235.0, "consolidated"), (1242.0, "standalone")])

    def test_fin_defaults_to_consolidated_and_labels_basis(self):
        """No basis asked means the group statement (HINDALCO FY26 diluted EPS: consolidated 60.20, not 45.31),
        and every row says which basis it is."""
        out = p3.fin("KEC", "eps_diluted", "FY25")
        self.assertEqual([(r["basis"], r["value"]) for r in out["rows"]], [("consolidated", 60.20)])
        self.assertEqual(out["basis_assumed"], "consolidated")
        self.assertProvenance(out["rows"])
        standalone = p3.fin("KEC", "eps_diluted", "FY25", basis="standalone")
        self.assertEqual([(r["basis"], r["value"]) for r in standalone["rows"]], [("standalone", 45.31)])
        self.assertIsNone(standalone["basis_assumed"])
        self.assertEqual(p3.fin("KEC", "pat", "FY25")["rows"][0]["basis"], "consolidated")  # single-basis measure

    def test_fin_printed_comparative_when_xbrl_lacks_the_quarter(self):
        """T-057: a quarter fin_quarter_xbrl does not hold comes back from the printed results columns."""
        c = sqlite3.connect(DB)
        c.execute("INSERT INTO fin_quarter_printed (symbol, isin, period_start, period_end, fiscal_period, period_type, "
                  "column_role, basis, statement, line_item, caption, value, unit, scale, raw_token, quote, doc_key, "
                  "page, known_at, known_at_source, check_status, check_detail, is_reported) "
                  "VALUES ('KEC','INE389H01022','2025-07-01','2025-09-30','Q2FY26',"
                  "'quarter','year_ago','consolidated','P&L','revenue_from_operations','Revenue from operations',"
                  "6.09156e10,'inr',1.0,'6,091.56','1 Revenue from operations 6,091.56 5,023.54','pdfs/KEC/results.pdf',"
                  "6,'2026-11-02T20:55:39','doc.known_at','sum_ok',NULL,1)")
        c.commit()
        c.close()
        try:
            out = p3.fin("KEC", "revenue", "Q2FY26", "consolidated")
            row = next(r for r in out["rows"] if r["period"] == "Q2FY26")
            self.assertEqual(row["definition"], "printed_comparative")
            self.assertEqual(row["provenance"]["table"], "fin_quarter_printed")
            self.assertEqual(row["value_inr"], 6.09156e10)
            self.assertEqual(row["column_role"], "year_ago")
            early = p3.fin("KEC", "revenue", "Q2FY26", "consolidated", as_of="2025-10-01")
            self.assertFalse([r for r in early["rows"] if r["definition"] == "printed_comparative"])
        finally:
            c = sqlite3.connect(DB)
            c.execute("DELETE FROM fin_quarter_printed")
            c.commit()
            c.close()

    def test_fin_arm_b_script_cell_replaces_a_differing_printed_quarter(self):
        """T-227 option 2 arm B (REALITY_SCRIPT_PRECEDENCE=1): a verified script cell replaces a printed row that
        differs and keeps one that agrees; the switch off serves exactly what it served before."""
        c = sqlite3.connect(DB)
        ins = ("INSERT INTO fin_quarter_printed (symbol, isin, period_start, period_end, fiscal_period, period_type, "
               "column_role, basis, statement, line_item, caption, value, unit, scale, raw_token, quote, doc_key, "
               "page, known_at, known_at_source, check_status, check_detail, is_reported) "
               "VALUES ('KEC','INE389H01022','2025-07-01','2025-09-30','Q2FY26','quarter','current','consolidated',"
               "'P&L','revenue_from_operations','Revenue from operations',?,'inr',1.0,'x','q','pdfs/KEC/results.pdf',"
               "6,'2025-11-10T20:55:39','doc.known_at','sum_ok',NULL,1)")
        c.execute(ins, (6.09156e10,))
        c.commit()
        c.close()
        try:
            off = p3.fin("KEC", "revenue_from_operations", "Q2FY26", "consolidated")
            self.assertEqual(off["rows"][0]["provenance"]["table"], "fin_quarter_printed")
            os.environ["REALITY_SCRIPT_PRECEDENCE"] = "1"
            on = p3.fin("KEC", "revenue_from_operations", "Q2FY26", "consolidated")
            row = on["rows"][0]
            self.assertEqual((row["provenance"]["table"], row["definition"]), ("script_cell", "script_verified"))
            self.assertEqual(row["value_inr"], 5120.40e7)
            self.assertEqual(row["replaced_printed"]["value"], 6.09156e10)
            c = sqlite3.connect(DB)
            c.execute("UPDATE fin_quarter_printed SET value=?", (5120.40e7,))
            c.commit()
            c.close()
            same = p3.fin("KEC", "revenue_from_operations", "Q2FY26", "consolidated")
            self.assertEqual(same["rows"][0]["provenance"]["table"], "fin_quarter_printed")
        finally:
            os.environ.pop("REALITY_SCRIPT_PRECEDENCE", None)
            c = sqlite3.connect(DB)
            c.execute("DELETE FROM fin_quarter_printed")
            c.commit()
            c.close()

    def test_ratio_panel_and_valuation(self):
        roe = p3.ratio("KEC", "ROE", "FY25")
        self.assertEqual(roe["rows"][0]["formula"], "100*pat/net_worth")
        self.assertProvenance(roe["rows"])
        pe = p3.ratio("KEC", "pe", as_of="2026-04-30")
        self.assertEqual(pe["rows"][0]["value"], 20)
        self.assertProvenance(pe["rows"])
        self.assertFalse(p3.ratio("KEC", "pe", as_of="2026-03-01")["found"])

    def test_holding_is_point_in_time(self):
        a = p3.holding("KEC", "2026-02-01")
        promoter = next(r for r in a["rows"] if r["category"] == "promoter")
        self.assertEqual((a["quarter_end"], promoter["pct"]), ("2025-12-31", 51.5))
        self.assertEqual(a["share_capital"]["shares_outstanding"], 2.6e8)
        self.assertProvenance(a["rows"])
        b = p3.holding("KEC", "2026-06-01")
        promoter = next(r for r in b["rows"] if r["category"] == "promoter")
        self.assertEqual((b["quarter_end"], promoter["pct"]), ("2026-03-31", 52.0))
        self.assertFalse(p3.holding("KEC", "2025-06-01")["found"])
        with self.assertRaises(core.DataError):
            p3.holding("KEC", "")

    def test_holding_names_holders_the_pledge_block_and_what_it_covers(self):
        """T-088: the named holders of the quarter, the filing's own pledge answer and the coverage."""
        out = p3.holding("KEC", "2026-06-01")
        self.assertEqual(out["quarters_held"], {"first": "2025-09-30", "last": "2026-03-31", "count": 4})
        self.assertIn("promoter", out["categories_held"])
        # default: the named holders, the persons-in-concert twin left out so it never doubles a sum
        self.assertEqual([(h["holder"], h["category"], h["shares"], h["pct"]) for h in out["holders"]],
                         [("A Promoter", "promoter_individuals", 2.0e7, 20.0)])
        full = p3.holding("KEC", "2026-06-01", all_holders=True)
        self.assertEqual({h["category"] for h in full["holders"]}, {"promoter_individuals", "pac_public"})
        self.assertEqual(next(h for h in full["holders"] if h["category"] == "pac_public")["pac_name"], "A Concert Party")
        pledge = out["promoter_pledge"]
        self.assertTrue(pledge["pledge_flag"])
        self.assertEqual(pledge["pledged_pct_of_promoter_holding"], 12.5)      # the filing's own percentage
        self.assertIn("12.5% of the promoter holding is pledged", pledge["answer"])
        self.assertEqual(pledge["provenance"]["table"], "shp_pledge")
        # T-108: the quarter before is carried for "has it changed?"
        self.assertTrue(pledge["previous_quarter"]["nil"])
        self.assertEqual(pledge["previous_quarter"]["pledged_pct_of_promoter_holding"], 0.0)
        self.assertTrue(pledge["changed"])
        # a quarter filed before the holder table reached it says so, it does not claim there is no holder
        early = p3.holding("KEC", "2026-02-01")
        nil = early["promoter_pledge"]                                          # nil is a fact, not 'not found'
        self.assertTrue(nil["nil"])
        self.assertEqual((nil["pledged_shares"], nil["pledged_pct_of_promoter_holding"]), (0.0, 0.0))
        self.assertTrue(nil["answer"].startswith("nil:"))
        self.assertEqual(early["holders"], [])
        self.assertIn("no named holder row", early["holders_note"])

    def test_holding_returns_every_category_with_its_basis(self):
        """T-165: every filed shp_category row of the quarter, not promoter/public only, each with its basis."""
        out = p3.holding("KEC", "2026-06-01")
        got = {r["category"]: r for r in out["rows"]}
        self.assertEqual(got["promoter"]["pct"], 52.0)
        self.assertEqual(got["fpi_total"]["pct"], 8.0)
        self.assertEqual(got["mutual_funds"]["pct"], 9.0)
        self.assertEqual(got["central_government_or_president_of_india"]["pct"], 26.0)
        self.assertEqual(got["promoter"]["pct_basis"], "total_shares")
        self.assertEqual(got["promoter"]["pct_base_shares"], 1.0e9)
        # one value per category and quarter: the XBRL parse, never the shp_index copy beside it
        self.assertEqual([r["source_kind"] for r in out["rows"] if r["category"] == "promoter"], ["xbrl"])
        self.assertProvenance(out["rows"])

    def test_holding_category_words_and_government(self):
        """T-165: GoI maps to central_government_or_president_of_india; FPI/MF filter; a miss lists what exists."""
        goi = p3.holding("KEC", "2026-06-01", category="GoI")
        self.assertEqual([(r["category"], r["pct"]) for r in goi["rows"]],
                         [("central_government_or_president_of_india", 26.0)])
        self.assertEqual(goi["matched_categories"], ["central_government_or_president_of_india"])
        self.assertEqual(p3.holding("KEC", "2026-06-01", category="government")["rows"][0]["pct"], 26.0)
        both = p3.holding("KEC", "2026-06-01", category="FPI, MF")
        self.assertEqual([(r["category"], r["pct"]) for r in both["rows"]],
                         [("fpi_total", 8.0), ("mutual_funds", 9.0)])
        miss = p3.holding("KEC", "2026-06-01", category="sovereign")
        self.assertFalse(miss["found"])
        self.assertIn("central_government_or_president_of_india", miss["categories_held"])
        self.assertIn("no filed category matches", miss["hint"])

    def test_holding_quarters_series_and_the_latest_complete_filing(self):
        """T-165: quarters=N gives the path in one call; a newest quarter holding only the index promoter row does
        not hide the last complete XBRL quarter (Vodafone Idea's GoI 49% sat behind exactly that)."""
        out = p3.holding("KEC", "2026-07-10", category="promoter, fpi", quarters=2)
        self.assertEqual([(r["quarter_end"], r["category"], r["pct"]) for r in out["rows"]],
                         [("2026-03-31", "fpi_total", 8.0), ("2026-03-31", "promoter", 52.0),
                          ("2025-12-31", "fpi_total", 8.5), ("2025-12-31", "promoter", 51.5)])
        self.assertEqual(out["quarters_returned"], ["2026-03-31", "2025-12-31"])
        # a filing dated inside a quarter is not a trend point; the quarter ends stay comparable
        trend = p3.holding("KEC", "2026-06-01", category="promoter", quarters=3)
        self.assertEqual(trend["quarters_returned"], ["2026-03-31", "2025-12-31", "2025-09-30"])
        latest = p3.holding("KEC", "2026-07-10")           # 2026-06-30 has only its shp_index promoter row
        self.assertEqual(latest["quarter_end"], "2026-03-31")
        self.assertIn("mutual_funds", {r["category"] for r in latest["rows"]})

    def test_kpi_matches_the_words_investors_use(self):
        """T-165: NIM / net interest margin, credit cost and cost of funds resolve to the stored metric names."""
        for word, metric, value in (("NIM", "nim_pct", 8.2), ("net interest margin", "nim_pct", 8.2),
                                    ("credit cost", "credit_cost_bps", 140.0),
                                    ("losses and provisions to assets", "credit_cost_bps", 140.0),
                                    ("cost of funds", "cost_of_funds_pct", 6.7),
                                    ("cost of borrowings", "cost_of_funds_pct", 6.7)):
            out = p3.kpi("KEC", word, "Q1FY27")
            self.assertTrue(out["found"], word)
            self.assertEqual(out["metrics_matched"], [metric], word)
            self.assertEqual(out["rows"][0]["value"], value, word)

    def test_kpi_reports_a_quarantined_row_held_not_served(self):
        """T-113/T-165: a deliberate hide is never read as "not in data"; the standing ruling (8 Nov) is that a
        quarantined row is NEVER served.  ``held_quarantined`` says it is held and how to show it."""
        out = p3.kpi("KEC", "GNPA", "Q1FY27")
        self.assertFalse(out["found"])
        self.assertEqual(out["rows"], [])
        held = " ".join(out.get("held_quarantined") or [])
        self.assertIn("Q1FY27", held)
        self.assertIn("include_quarantined=true", held)
        shown = p3.kpi("KEC", "GNPA", "Q1FY27", include_quarantined=True)
        self.assertEqual(shown["rows"][0]["check_status"], "quarantined")
        self.assertEqual(shown["rows"][0]["value"], 4.2)

    def test_cells_serve_verified_and_unverified_and_hide_quarantined(self):
        """T-189: unverified cells are served labelled (recall), quarantined cells never are."""
        out = p3.cells("KEC", "order book")
        self.assertTrue(out["found"])
        self.assertEqual({r["status"] for r in out["rows"]}, {"verified", "unverified"})
        self.assertNotIn("99,999", [r["value_text"] for r in out["rows"]])
        self.assertProvenance(out["rows"])
        verified = p3.cells("KEC", "order book", include_unverified=False)
        self.assertEqual({r["status"] for r in verified["rows"]}, {"verified"})

    def test_cells_serve_script_rows_beside_page_cells(self):
        """T-227: script-read cells come back labelled, with resolved period, basis, unit and witness."""
        out = p3.cells("KEC", "revenue from operations")
        self.assertTrue(out["found"])
        got = {r["period_end"]: r for r in out["script_rows"]}
        self.assertEqual(got["2025-09-30"]["witness"], "xbrl")
        self.assertEqual(got["2026-03-31"]["inferred"], "basis")
        self.assertEqual({r["reader"] for r in out["script_rows"]}, {"script"})
        self.assertEqual([r["value_text"] for r in p3.cells("KEC", "revenue from operations", period="Q2FY26")
                          ["script_rows"]], ["5,120.40"])
        self.assertEqual(len(p3.cells("KEC", "revenue from operations", as_of="2026-01-01")["script_rows"]), 1)
        self.assertEqual({r["status"] for r in p3.cells("KEC", "revenue from operations",
                                                         include_unverified=False)["script_rows"]}, {"verified"})

    def test_cells_are_point_in_time(self):
        out = p3.cells("KEC", "order book", as_of="2026-06-01")
        self.assertEqual(sorted(r["value_text"] for r in out["rows"]), ["40,000", "41,500"])

    def test_cells_period_narrows_the_column(self):
        out = p3.cells("KEC", "order book", period="Q1FY27")
        self.assertEqual([r["value_text"] for r in out["rows"]], ["45,000"])

    def test_fact_falls_back_to_cells(self):
        out = p3.fact("KEC", "gross written premium")
        self.assertTrue(out["found"])
        self.assertEqual(out["route"], "cells")
        self.assertEqual(out["answer"]["source"]["table"], "page_cell")
        self.assertEqual(out["answer"]["value"], "2,100")
        self.assertEqual(out["answer"]["check_status"], "verified")

    def test_statements_exact_quote(self):
        out = p3.statements("KEC", topic="margin", terms="improve 50")
        self.assertEqual(out["rows"][0]["quote"], "We expect margin to improve by 50 bps.")
        self.assertTrue(out["topic_matched"])
        self.assertProvenance(out["rows"])
        self.assertFalse(p3.statements("KEC", topic="margin", as_of="2026-02-01")["found"])
        # a tag nothing carries is a ranking preference, not a filter: the rows come with topic_matched=false
        untagged = p3.statements("KEC", topic="capex")
        self.assertTrue(untagged["found"])
        self.assertFalse(untagged["topic_matched"])

    def test_guidance_rows_and_revision_chain(self):
        out = p3.guidance("KEC", metric="revenue")
        self.assertTrue(out["found"])
        # T-105: the default view is the current target per metric+period; the February row is superseded
        self.assertEqual([r["said_on"] for r in out["rows"]], ["2026-08-10"])
        self.assertEqual(out["rows"][0]["superseded_rows"], 1)
        history = p3.guidance("KEC", metric="revenue", history=True)
        self.assertEqual([r["said_on"] for r in history["rows"]], ["2026-08-10", "2026-02-10"])
        latest = out["rows"][0]
        self.assertEqual((latest["low"], latest["high"], latest["period"], latest["unit"]),
                         (12.0, 15.0, "FY27", "pct"))
        self.assertEqual(latest["revision_of"], 1)
        self.assertEqual(latest["previous"]["said_on"], "2026-02-10")
        self.assertFalse(latest["changed"])               # the same 12-15% repeated: nothing changed
        self.assertProvenance(out["rows"])
        margins = p3.guidance("KEC", metric="margin", period="FY26")
        self.assertEqual((margins["rows"][0]["low"], margins["rows"][0]["high"], margins["rows"][0]["direction"]),
                         (7.0, 7.5, "down"))
        self.assertFalse(p3.guidance("KEC", metric="margin", as_of="2026-02-01")["found"])   # not public yet
        miss = p3.guidance("KEC", metric="nonsense")
        self.assertFalse(miss["found"])
        self.assertIn("revenue_growth", miss["available"])

    def test_statements_falls_back_to_the_call_page_text(self):
        """A topic no statement tag carries is searched in the calls' own page text, not answered with nothing."""
        out = p3.statements("KEC", topic="power")
        self.assertTrue(out["found"])
        self.assertFalse(out["topic_matched"])
        self.assertEqual(out["fallback"], "doc_page_bm25")
        self.assertEqual(out["rows"][0]["provenance"]["table"], "doc_page")
        self.assertIn("transmission", out["rows"][0]["quote"].lower())
        # a topic the tagger does carry keeps using the tagged statements, with no fallback
        tagged = p3.statements("KEC", topic="margin")
        self.assertIsNone(tagged["fallback"])

    def test_analyst_questions_view(self):
        # the view exists and serves rows inserted into transcript_question
        import sqlite3
        c = sqlite3.connect(DB)
        c.execute("INSERT INTO transcript_question(symbol,doc_key,call_date,call_period,page,analyst,firm,question,topics,entities,answer_turn,known_at,known_at_source,extractor_rule) "
                  "VALUES ('KEC','pdfs/KEC/call.pdf','2026-02-12','Q3FY26',1,'Ravi Kumar','Axis Capital','Could you explain the safeguard duty?','trade_policy','safeguard',1,'2026-02-14T10:00:00','docs.known_at','t')")
        c.commit()
        c.close()
        out = p3.analyst_questions("KEC", n_calls=4)
        self.assertTrue(out["found"])
        self.assertEqual(out["rows"][0]["analyst"], "Ravi Kumar")
        self.assertEqual(out["rows"][0]["firm"], "Axis Capital")
        self.assertIn("safeguard", out["rows"][0]["question"])
        # the view is queryable directly
        c = sqlite3.connect(DB)
        v = c.execute("SELECT COUNT(*) FROM analyst_questions WHERE symbol='KEC'").fetchone()[0]
        c.close()
        self.assertGreaterEqual(v, 1)

    def test_statements_whole_turn_with_entities_filter(self):
        # whole_turn=True must not crash when an entities filter is supplied (T-164 E)
        out = p3.statements("KEC", entities="transmission", whole_turn=True)
        self.assertIn("found", out)
        out2 = p3.statements("KEC", whole_turn=True)
        self.assertIn("found", out2)

    def test_statements_whole_turn_limit_counts_turns_not_rows(self):
        """Step 5 (T-164 r7): limit=1 returns one answer turn (all its sentences), not 1 matching row plus
        its siblings from several turns."""
        c = sqlite3.connect(DB)
        cols = ("symbol,doc_key,call_date,call_period,page,seq,speaker,role,section,topics,period_discussed,"
                "period_source,numbers_json,statement,quote,is_fragment,entities,answer_turn,known_at,"
                "known_at_source,extractor_rule")
        for turn, seq0 in ((101, 1), (102, 4)):
            for k in range(3):
                stmt = f"Turnword sentence {turn}.{k}."
                c.execute(f"INSERT INTO transcript_statement({cols}) VALUES ('KEC','r7/turns.pdf','2026-09-01',"
                          "'Q2FY27',2,?,'A B','ceo','qa','margin','Q2FY27','t','[]',?,?,0,'',?,'2026-09-02T10:00:00',"
                          "'x','t')", (seq0 + k, stmt, stmt, turn))
        c.commit()
        c.close()
        out = p3.statements("KEC", terms="turnword", limit=1, whole_turn=True)
        rows = out["rows"]
        self.assertEqual(len({r["answer_turn"] for r in rows}), 1)
        self.assertEqual(len(rows), 3)          # the whole turn, not just the matched sentence
        self.assertEqual(rows[0]["answer_turn"], 101)   # seq order inside the same call

    def test_whole_turn_is_keyed_by_document_and_never_sweeps_prepared_remarks(self):
        """Step 2 (T-164 r8): answer-turn ids collide across two calls of one company and prepared remarks carry
        negative ids.  limit=2 returns exactly two (document, turn) groups; a prepared-remarks turn appears only
        when the match itself selected it."""
        c = sqlite3.connect(DB)
        cols = ("symbol,doc_key,call_date,call_period,page,seq,speaker,role,section,topics,period_discussed,"
                "period_source,numbers_json,statement,quote,is_fragment,entities,answer_turn,known_at,"
                "known_at_source,extractor_rule")
        for doc, day, seq0 in (("r8/crossA.pdf", "2026-09-03", 20), ("r8/crossB.pdf", "2026-09-04", 20)):
            for k in range(2):
                stmt = f"Crossdoc answer {doc[-6]}.{k}."
                c.execute(f"INSERT INTO transcript_statement({cols}) VALUES ('KEC',?,?,'Q2FY27',2,?,"
                          "'A B','ceo','qa','margin','Q2FY27','t','[]',?,?,0,'',7,'2026-09-05T10:00:00','x','t')",
                          (doc, day, seq0 + k, stmt, stmt))
        for k in range(2):
            stmt = f"Preparedword remark {k}."
            c.execute(f"INSERT INTO transcript_statement({cols}) VALUES ('KEC','r8/crossA.pdf','2026-09-03',"
                      "'Q2FY27',2,?,'A B','ceo','prepared','margin','Q2FY27','t','[]',?,?,0,'',-1,"
                      "'2026-09-05T10:00:00','x','t')", (30 + k, stmt, stmt))
        c.commit()
        c.close()
        out = p3.statements("KEC", terms="crossdoc", limit=2, whole_turn=True)
        rows = out["rows"]
        groups = {(r["provenance"]["source"], r["answer_turn"]) for r in rows}
        self.assertEqual(len(groups), 2, groups)          # two documents, not one id seen twice
        self.assertEqual(len(rows), 4)                    # both turns in full
        self.assertFalse(any("Preparedword" in r["quote"] for r in rows))
        prep = p3.statements("KEC", terms="preparedword", limit=1, whole_turn=True)["rows"]
        self.assertEqual({r["answer_turn"] for r in prep}, {-1})
        self.assertEqual(len(prep), 2)                    # selected prepared remarks expand as their own turn

    def test_statements_entity_search(self):
        out = p3.statements("KEC", entities="transmission")
        # no entity named transmission in fixture; ensure no crash and found flag sensible
        self.assertIn("found", out)

        out = p3.docs("KEC", "decks")
        self.assertEqual([r["filing_date"] for r in out["rows"]], ["2026-08-10", "2026-02-10"])
        self.assertEqual(out["counts_by_type"], {"deck": 2})
        self.assertEqual(len(p3.docs("KEC", as_of="2026-03-01")["rows"]), 2)
        self.assertProvenance(out["rows"])

    def test_kpi_orders_by_confidence_then_source_type(self):
        """The extractor's confidence decides first, then a deck table beats a call remark."""
        out = p3.kpi("KEC", "order_intake", "Q1FY27")
        self.assertEqual([r["value"] for r in out["rows"]], [200.0, 100.0])
        self.assertEqual(out["rows"][0]["provenance"]["doc_type"], "deck")

    def test_statements_latest_keeps_the_newest_call(self):
        out = p3.statements("KEC", latest=True)
        self.assertEqual({r["call_date"] for r in out["rows"]}, {"2026-08-01"})
        early = p3.statements("KEC", latest=True, as_of="2026-07-01")   # the newer call is not held by then
        self.assertEqual({r["call_date"] for r in early["rows"]}, {"2026-02-12"})

    def test_statements_rank_by_period_and_question_words(self):
        """A newer call does not bury the statement that answers: the period and the question's words rank."""
        latest = p3.statements("KEC", topic="margin")
        self.assertEqual(latest["rows"][0]["call_date"], "2026-08-01")          # no signal: newest call first
        asked = p3.statements("KEC", topic="margin", period="Q3FY26", rank_terms="50 bps improve")
        self.assertEqual(asked["rows"][0]["quote"], "We expect margin to improve by 50 bps.")
        words = p3.statements("KEC", topic="margin", rank_terms="50 bps improve")
        self.assertEqual(words["rows"][0]["quote"], "We expect margin to improve by 50 bps.")

    def test_search_period_boost_lifts_the_page_that_prints_the_quarter(self):
        plain = p3.search("KEC", "order book")
        lifted = p3.search("KEC", "order book", period="Q3FY26")
        self.assertEqual(lifted["rows"][0]["provenance"]["source"], "pdfs/KEC/deck2.pdf p2")
        self.assertEqual(plain["rows"][0]["provenance"]["source"], "pdfs/KEC/deck2.pdf p1")   # bm25 alone
        self.assertEqual(lifted["period"], "Q3FY26")

    def test_search_period_is_normalised_never_prefixed_twice(self):
        """A period of FY26 / Q3 FY2026 goes through norm_period: the reply echoes FY26 / Q3FY26, never FYFY26."""
        for asked, want in (("FY26", "FY26"), ("Q3 FY2026", "Q3FY26"), ("2025-26", "FY26")):
            out = p3.search("KEC", "order book", period=asked)
            self.assertEqual(out["period"], want, asked)
            self.assertNotIn("FYFY", json.dumps(out))
        # an unrecognised period is not a label: the query's own period is used instead
        out = p3.search("KEC", "order book Q3FY26", period="next year")
        self.assertEqual(out["period"], "Q3FY26")

    def test_search_survives_a_document_without_a_filing_date(self):
        """The ranker used to read a 'known_at' column the SELECT did not return: a page under an undated document
        raised IndexError.  It now falls back to the page's known_at / the document's."""
        out = p3.search("KEC", "special undated tariffs")
        self.assertTrue(out["found"])
        self.assertEqual(out["rows"][0]["filing_date"], None)
        self.assertProvenance(out["rows"])

    def test_search_fts_and_as_of(self):
        out = p3.search("KEC", "order book crore")
        self.assertGreaterEqual(len(out["rows"]), 2)
        crore = [r for r in out["rows"] if "crore" in (r["snippet"] or "")]
        self.assertEqual({r["provenance"]["source"] for r in crore[:2]},
                         {"pdfs/KEC/deck1.pdf p1", "pdfs/KEC/deck2.pdf p1"})   # all words first
        self.assertIn("[Order]", out["rows"][0]["snippet"])
        self.assertProvenance(out["rows"])
        early = p3.search("KEC", "order book", as_of="2026-03-01")
        self.assertEqual([r["page"] for r in early["rows"]], [1])
        self.assertEqual(early["rows"][0]["provenance"]["source"], "pdfs/KEC/deck1.pdf p1")
        fallback = p3.search("KEC", "order nonexistentword")  # AND finds nothing, OR does
        self.assertEqual(fallback["match_mode"], "or")

    def test_sql_as_of_hides_later_pages_and_rows(self):
        # T-156: a dated question read a transcript filed after its date through sql; as_of shadows the tables
        q = "SELECT d.doc_key, p.page FROM doc_page p JOIN doc d ON d.doc_key = p.doc_key WHERE p.symbol='KEC'"
        everything = {tuple(r) for r in p3.sql(q)["rows"]}
        early = p3.sql(q, as_of="2026-03-01")
        self.assertEqual(early["as_of"], "2026-03-01")
        keys = {r[0] for r in early["rows"]}
        self.assertIn("pdfs/KEC/deck1.pdf", keys)
        self.assertNotIn("pdfs/KEC/deck2.pdf", keys)             # filed 2026-08-10
        self.assertNotIn("KEC:undated/call.pdf", keys)           # no known_at: never served for a dated question
        self.assertGreater(len(everything), len(early["rows"]))
        docs = p3.sql("SELECT COUNT(*) FROM doc", as_of="2026-03-01")["rows"][0][0]
        self.assertLess(docs, p3.sql("SELECT COUNT(*) FROM doc")["rows"][0][0])
        self.assertEqual(p3.sql("SELECT COUNT(*) FROM doc")["rows"], [[4]])   # shared connection untouched after

    def test_sql_is_read_only_and_bounded(self):
        out = p3.sql("select doc_type, count(*) n from doc group by 1", limit=1)
        self.assertEqual(out["row_count"], 1)
        self.assertTrue(out["truncated"])
        for bad in ("delete from doc", "select 1; select 2", "pragma table_info(doc)", "insert into doc select * from doc",
                    "attach database 'x' as y"):
            with self.assertRaises(core.DataError, msg=bad):
                p3.sql(bad)
        with self.assertRaises(core.DataError) as ctx:
            p3.sql("select * from nope")
        self.assertIn("Tables:", ctx.exception.message)
        self.assertLessEqual(p3.sql("select * from doc_page", limit=10_000)["row_count"], 500)

    def test_sql_max_chars_widens_text_and_is_capped(self):
        """A text cell is cut at 400 by default; max_chars widens it to a hard cap of 8000 (T-049, 4 Nov 2026)."""
        default = p3.sql("select hex(zeroblob(400)) as t")["rows"][0][0]
        self.assertEqual(len(default), 402)                    # 400 + " …"
        self.assertEqual(default[-2:], " …")
        wide = p3.sql("select hex(zeroblob(400)) as t", max_chars=8000)
        self.assertEqual((len(wide["rows"][0][0]), wide["max_chars"]), (800, 8000))
        capped = p3.sql("select hex(zeroblob(5000)) as t", max_chars=99_999)
        self.assertEqual((len(capped["rows"][0][0]), capped["max_chars"]), (8002, 8000))
        with self.assertRaises(core.DataError) as ctx:
            p3.sql("select 1", max_chars="lots")
        self.assertEqual(ctx.exception.code, "bad_max_chars")

    def test_missing_db_is_a_clean_error(self):
        os.environ["REALITY_PILOT3_DB"] = str(TMP / "nope.db")
        try:
            with self.assertRaises(core.DataError) as ctx:
                p3.connect()
            self.assertEqual(ctx.exception.code, "pilot3_db_missing")
        finally:
            os.environ["REALITY_PILOT3_DB"] = str(DB)
            p3.close()


class Pilot3McpTests(unittest.TestCase):
    """The real server over stdio: tools are listed, routed in the instructions, and answer with provenance."""

    @classmethod
    def setUpClass(cls):
        build_fixture()

    def test_server_starts_and_serves_pilot3_tools(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        async def scenario():
            env = {**os.environ, "REALITY_PILOT3_DB": str(DB)}
            params = StdioServerParameters(command=sys.executable, args=[str(SERVER)], env=env)
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    init = await session.initialize()
                    self.assertIn("PILOT3 FIRST", init.instructions or "")
                    self.assertIn("company table", init.instructions or "")
                    for sym in ("KEC", "BAJFINANCE", "HINDALCO"):
                        self.assertNotIn(sym, init.instructions or "")   # T-090: coverage is never a fixed company list
                    names = {t.name for t in (await session.list_tools()).tools}
                    self.assertTrue(TOOLS <= names)
                    calls = {
                        "pilot3_kpi": {"symbol": "KEC", "kpi": "order_book", "period": "Q3FY26"},
                        "pilot3_fin": {"symbol": "KEC", "measure": "pat", "period": "FY25"},
                        "pilot3_ratio": {"symbol": "KEC", "ratio": "roe", "period": "FY25"},
                        "pilot3_holding": {"symbol": "KEC", "as_of": "2026-06-01"},
                        "pilot3_statements": {"symbol": "KEC", "topic": "margin"},
                        "pilot3_guidance": {"symbol": "KEC", "metric": "revenue"},
                        "pilot3_docs": {"symbol": "KEC", "doc_type": "deck"},
                        "pilot3_search": {"symbol": "KEC", "query": "order book"},
                    }
                    for name, args in calls.items():
                        out = payload(await session.call_tool(name, args, read_timeout_seconds=60))
                        self.assertTrue(out["found"], name)
                        self.assertTrue(all(r["provenance"]["source"] for r in out["rows"]), name)
                    topic = payload(await session.call_tool("pilot3_topic", {"symbol": "KEC", "topic": "order book"},
                                                            read_timeout_seconds=60))
                    self.assertTrue(topic["found"])
                    self.assertTrue(all(i["provenance"]["source"] for g in topic["groups"] for i in g["items"]))
                    one = payload(await session.call_tool("pilot3_fact", {"symbol": "KEC", "metric": "pat",
                                                                          "period": "FY25"},
                                                          read_timeout_seconds=60)) or {}
                    self.assertTrue(one.get("found"))
                    self.assertEqual((one.get("answer") or {}).get("period"), "FY25")
                    self.assertEqual(((one.get("answer") or {}).get("source") or {}).get("table"), "fin_annual_line")
                    sql = payload(await session.call_tool("pilot3_sql", {"query": "select count(*) from doc"},
                                                          read_timeout_seconds=60))
                    self.assertEqual(sql["rows"], [[4]])  # fixture has 4 docs since the undated-document test (T-049 guidance)
                    bad = payload(await session.call_tool("pilot3_sql", {"query": "drop table doc"},
                                                          read_timeout_seconds=60))
                    self.assertFalse(bad["ok"])
                    other = payload(await session.call_tool("pilot3_kpi", {"symbol": "TCS", "kpi": "x"},
                                                            read_timeout_seconds=60))
                    self.assertEqual(other["error"]["code"], "not_pilot3")

        try:
            asyncio.run(asyncio.wait_for(scenario(), 120))
        except PermissionError as exc:
            # a confined dsh worker cannot create child-process pipes (the same skip McpStdioTests uses)
            self.skipTest(f"the sandbox denies child-process pipes: {exc}")


class EvAllInvestmentsTests(unittest.TestCase):
    """MARUTI-083: EV/EBITDA also served on net debt after non-current investments, with a note when they differ."""

    def test_ev_ebitda_gives_the_all_investments_variant(self):
        build_fixture()
        c = sqlite3.connect(DB)
        c.execute("INSERT INTO fin_annual_line VALUES ('KEC','I','FY26','2026-03-31','consolidated','BS',"
                  "'net_debt_all_investments','c',-2.0e10,'inr',1.0,'f.xml',NULL,'q','d','t','r',"
                  "'2026-03-01T10:00:00','x',1,1,'xbrl_derived','FY')")
        c.commit()
        c.close()
        os.environ["REALITY_PILOT3_DB"] = str(DB)
        p3.close()
        try:
            got = p3.ratio("KEC", "ev_ebitda", as_of="2026-03-31")
        finally:
            p3.close()
            os.environ.pop("REALITY_PILOT3_DB", None)
        inputs = got["rows"][0]["inputs"]
        self.assertEqual(inputs["net_debt_all_investments"], -2.0e10)
        self.assertAlmostEqual(inputs["ev_ebitda_all_investments"], (5e10 - 2.0e10) / 3e9, places=2)
        self.assertIn("non-current investments", got["note"])


class FactTests(unittest.TestCase):
    """T-186: one call returns the preferred figure with the source, the period, the basis and the formula inputs."""

    @classmethod
    def setUpClass(cls):
        build_fixture()
        c = sqlite3.connect(DB)
        c.execute("INSERT INTO fin_annual_line VALUES ('KEC','INE389H01022','FY26','2026-03-31','consolidated',"
                  "'PL','revenue_from_operations','Revenue from operations',1.234e11,'inr',1.0,'rev.pdf',7,"
                  "'Revenue from operations 12,340 crore','results','t','r','2026-05-20T10:00:00','x',1,0,"
                  "'reported','FY')")
        # T-186: a later annual-report page must not replace the XBRL filing's figure
        c.executemany("INSERT INTO fin_annual_line VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", [
            ("KEC", "INE389H01022", "FY25", "2025-03-31", "consolidated", "PL", "revenue_from_operations",
             "Revenue from operations", 9.5e10, "inr", 1.0, "ar.pdf", 13, "Revenue 95,130 crore",
             "ar_facts.db", "ar_facts", "9703", "2026-08-28T15:25:34", "x", 1, 0, "reported", "FY"),
            ("KEC", "INE389H01022", "FY25", "2025-03-31", "consolidated", "PL", "revenue_from_operations",
             "Revenue from operations", 2.1794e11, "inr", 1.0, "rev_xbrl.xml", None, "Revenue 21,794 crore",
             "results_xbrl.db", "facts", "rev_xbrl.xml#1", "2025-05-30T22:45:53", "x", 1, 0, "xbrl_reported", "FY")])
        # T-186: a row the independent checker quarantined is never the answer
        c.execute("INSERT INTO fin_annual_line VALUES ('KEC','INE389H01022','FY25','2025-03-31','consolidated',"
                  "'BS','borrowings','Borrowings',3.0e10,'inr',1.0,'bor.pdf',4,'Borrowings 30,000 crore',"
                  "'results_xbrl.db','facts','bor.xml#1','2025-05-20T10:00:00','x',1,0,'xbrl_reported','FY')")
        rid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
        c.execute("INSERT INTO row_check VALUES ('fin_annual_line',?,'KEC','borrowings','borrowings','infra',"
                  "'results','table_v1','quarantined',0,'t')", (rid,))
        c.commit()
        c.close()
        os.environ["REALITY_PILOT3_DB"] = str(DB)
        p3.close()

    @classmethod
    def tearDownClass(cls):
        p3.close()
        os.environ.pop("REALITY_PILOT3_DB", None)

    def test_a_reported_line_is_one_answer_with_doc_page_quote_and_known_at(self):
        out = p3.fact("KEC", "revenue", period="FY26")
        self.assertTrue(out["found"])
        self.assertEqual(out["route"], "fin")
        answer = out["answer"]
        self.assertEqual(answer["value"], 1.234e11)
        self.assertEqual(answer["unit"], "inr")
        self.assertEqual(answer["scale_word"], "rupee")
        self.assertEqual(answer["period"], "FY26")
        self.assertEqual(answer["basis"], "consolidated")
        self.assertEqual(answer["source"]["table"], "fin_annual_line")
        self.assertEqual(answer["source"]["doc_key"], "rev.pdf")
        self.assertEqual(answer["source"]["page"], 7)
        self.assertIn("12,340", answer["source"]["quote"])
        self.assertEqual(answer["known_at"], "2026-05-20T10:00:00")
        self.assertIsNone(answer["computed"])
        self.assertTrue(out["why_this_one"])

    def test_basis_asked_is_respected(self):
        consolidated = p3.fact("KEC", "eps diluted", "FY25")["answer"]
        self.assertEqual((consolidated["value"], consolidated["basis"]), (60.20, "consolidated"))
        standalone = p3.fact("KEC", "eps diluted", "FY25", basis="standalone")["answer"]
        self.assertEqual((standalone["value"], standalone["basis"]), (45.31, "standalone"))
        self.assertEqual(standalone["unit"], "inr_per_share")

    def test_a_ratio_carries_its_formula_and_inputs(self):
        out = p3.fact("KEC", "roe", "FY25")
        self.assertTrue(out["found"])
        self.assertEqual(out["route"], "ratio")
        answer = out["answer"]
        self.assertEqual(answer["value"], 12.5)
        self.assertEqual((answer["unit"], answer["scale_word"]), ("pct", "percent"))
        self.assertEqual(answer["computed"]["formula"], "100*pat/net_worth")
        self.assertEqual(answer["computed"]["inputs"][0]["name"], "a")

    def test_as_of_before_the_filing_is_not_found_with_the_search_list(self):
        out = p3.fact("KEC", "pat", period="FY25", as_of="2025-01-01")
        self.assertFalse(out["found"])
        self.assertTrue(out["searched"])
        self.assertTrue(any(row["names_matched"] for row in out["searched"]))
        self.assertIn("filed after", out["hint"])
        self.assertTrue(any("pat" in row["names_matched"] for row in out["searched"]))

    def test_an_unknown_metric_returns_the_nearest_rows(self):
        out = p3.fact("KEC", "roa")
        self.assertFalse(out["found"])
        self.assertTrue(out["nearest"])
        self.assertTrue(out["nearest"][0]["nearest"])
        self.assertEqual(out["nearest"][0]["metric"], "roe")
        self.assertEqual(out["nearest"][0]["table"], "ratio_panel")

    def test_a_holding_word_asks_the_filing_in_force(self):
        out = p3.fact("KEC", "promoter holding", as_of="2026-06-01")
        self.assertTrue(out["found"])
        self.assertEqual(out["route"], "holding")
        answer = out["answer"]
        self.assertEqual(answer["value"], 52.0)
        self.assertEqual((answer["unit"], answer["period"]), ("pct", "2026-03-31"))
        self.assertEqual(answer["source"]["table"], "shp_category")
        self.assertIsNotNone(answer["known_at"])

    def test_a_company_stated_kpi_is_one_call(self):
        out = p3.fact("KEC", "order book", "Q3FY26")
        self.assertTrue(out["found"])
        self.assertEqual(out["route"], "kpi")
        answer = out["answer"]
        self.assertEqual(answer["value"], 40000.0)
        self.assertEqual((answer["unit"], answer["scale_word"]), ("inr_cr", "crore"))
        self.assertEqual(answer["period"], "Q3FY26")
        self.assertEqual(answer["source"]["page"], 1)
        self.assertIn("40,000", answer["source"]["quote"])

    def test_a_share_count_comes_from_share_capital(self):
        out = p3.fact("KEC", "shares outstanding", as_of="2026-06-01")
        self.assertTrue(out["found"])
        self.assertEqual(out["route"], "shares")
        answer = out["answer"]
        self.assertEqual(answer["value"], 2.6e8)
        self.assertEqual((answer["unit"], answer["period"]), ("shares", "2025-12-31"))
        self.assertEqual(answer["source"]["table"], "share_capital")
        self.assertEqual(answer["source"]["known_at_source"], "x")
        self.assertIn("2026-01-30", answer["warning"])
        self.assertIn("later share issue", answer["warning"])

    def test_an_annual_line_prefers_the_xbrl_filing_over_a_later_report_page(self):
        out = p3.fact("KEC", "revenue", period="FY25")
        self.assertTrue(out["found"])
        self.assertEqual(out["answer"]["value"], 2.1794e11)
        self.assertNotEqual(out["answer"]["value"], 9.5e10)
        self.assertTrue(any(a.get("value") == 9.5e10 for a in out.get("alternatives", [])), out)

    def test_a_quarantined_row_is_never_the_answer(self):
        out = p3.fact("KEC", "borrowings", period="FY25")
        answer = out.get("answer") or {}
        self.assertNotEqual(answer.get("value"), 3.0e10, out)

    def test_a_holding_asked_for_a_fiscal_year_says_what_it_returned(self):
        out = p3.fact("KEC", "promoter holding", period="FY25", as_of="2026-06-01")
        if out.get("found"):
            self.assertTrue(out["answer"].get("mismatch"), out)


class TopicTests(unittest.TestCase):
    """T-194: a theme comes back whole -- every call, the numbers and the event -- in one call."""

    @classmethod
    def setUpClass(cls):
        build_topic_fixture()
        os.environ["REALITY_PILOT3_DB"] = str(DB)
        p3.close()

    @classmethod
    def tearDownClass(cls):
        p3.close()
        os.environ.pop("REALITY_PILOT3_DB", None)

    def items(self, out, kind=None):
        return [item for group in out["groups"] for item in group["items"]
                if kind is None or item["kind"] == kind]

    def test_a_theme_returns_every_call_with_the_quote_verbatim(self):
        out = p3.topic("KEC", "Pen-G")
        self.assertTrue(out["found"])
        self.assertTrue({"KEC:pen/callA.pdf", "KEC:pen/callB.pdf"} <= {g["doc_key"] for g in out["groups"]})
        quotes = [i["quote"] for i in self.items(out, "statement")]
        self.assertIn("Pen-G volumes for the US market were in line.", quotes)
        self.assertIn("Pen-G pricing held up in the March quarter.", quotes)
        for item in self.items(out):
            self.assertTrue(item["provenance"]["source"])
            self.assertIn("known_at", item["provenance"])

    def test_a_theme_brings_its_guidance_kpi_cells_and_events(self):
        out = p3.topic("KEC", "Pen-G")
        kinds = {i["kind"] for i in self.items(out)}
        self.assertTrue({"statement", "guidance", "kpi", "cell"} <= kinds, kinds)
        insp = p3.topic("KEC", "USFDA inspection")
        event = self.items(insp, "event")[0]
        self.assertEqual((event["event"], event["unit"], event["outcome"]), ("inspection", "Unit VII", "Form 483"))
        self.assertEqual(event["end_date"], "2026-02-06")
        # T-197: the event carries the sentences that answer it, and its group names the document type and title
        self.assertIn("two observations", event["body_excerpt"])
        group = next(g for g in insp["groups"] if any(i["kind"] == "event" for i in g["items"]))
        self.assertTrue(group["doc_type"])
        self.assertTrue(group["title"])

    def test_the_ask_expands_to_the_sector_vocabulary(self):
        """'Form 483' selects the form_483 tag, whose patterns also find the OAI/VAI wording the ask never printed."""
        out = p3.topic("KEC", "Form 483")
        self.assertIn("form_483", out["tags_matched"])
        quotes = [i["quote"] for i in self.items(out)]
        self.assertTrue(any("Form 483" in (q or "") for q in quotes), quotes)
        self.assertIn("usfda_inspection", p3.topic("KEC", "USFDA inspection")["tags_matched"])

    def test_as_of_never_uses_a_later_document_and_says_so(self):
        out = p3.topic("KEC", "Pen-G", as_of="2026-03-31")
        statement_groups = {g["doc_key"] for g in out["groups"]
                            if any(i["kind"] == "statement" for i in g["items"])}
        self.assertEqual(statement_groups, {"KEC:pen/callA.pdf"})
        self.assertEqual(out["as_of"], "2026-03-31")
        self.assertIn("2026-03-31", out["as_of_note"])

    def test_the_limit_states_what_it_cut_and_the_reply_stays_small(self):
        out = p3.topic("KEC", "Pen-G", limit=1)
        self.assertEqual(out["counts"]["shown"], 1)
        self.assertGreater(out["counts"]["cut"], 0)
        self.assertIn("cut by the limit", out["text"])
        self.assertLess(len(json.dumps(out)), 20_000)


class SearchPhraseTests(unittest.TestCase):
    """T-194: the exact phrase first, money normalised, the count always stated, hits grouped by document."""

    @classmethod
    def setUpClass(cls):
        build_fixture()
        os.environ["REALITY_PILOT3_DB"] = str(DB)
        p3.close()

    @classmethod
    def tearDownClass(cls):
        p3.close()
        os.environ.pop("REALITY_PILOT3_DB", None)

    def test_the_exact_phrase_ranks_first_and_the_count_is_stated(self):
        out = p3.search("KEC", "2 billion")
        self.assertEqual(out["match_mode"], "phrase")
        self.assertEqual(out["pages_matched"], 1)              # "2 billion doses"
        self.assertEqual(out["pages_short"], 1)                # "US$2 bn" printed short
        self.assertIn("match", out["text"])
        self.assertIn("shown", out["text"])
        top = {r["provenance"]["source"] for r in out["rows"][:2]}
        self.assertEqual(top, {"pdfs/KEC/deck2.pdf p3", "pdfs/KEC/deck2.pdf p4"})
        self.assertNotIn("$4 billion", " ".join(r["snippet"] for r in out["rows"][:2]))

    def test_a_money_amount_is_normalised_both_ways(self):
        for query in ("2 billion", "US$2 bn", "$2 billion"):
            out = p3.search("KEC", query)
            self.assertEqual(out["pages_matched"] + out["pages_short"], 2, query)
            self.assertEqual(out["match_mode"], "phrase", query)

    def test_hits_are_grouped_by_document(self):
        out = p3.search("KEC", "order book")
        self.assertTrue(out["documents"])
        self.assertEqual({d["doc_key"] for d in out["documents"]},
                         {r["provenance"]["source"].split(" p")[0] for r in out["rows"]})

    def test_as_of_says_how_many_matches_it_hid(self):
        out = p3.search("KEC", "order book", as_of="2026-03-01")
        self.assertGreater(out["hidden_after_as_of"], 0)
        self.assertIn("hidden by as_of", out["text"])
        self.assertEqual(out["as_of"], "2026-03-01")

    def test_the_page_reader_refuses_a_document_known_after_as_of_and_says_so(self):
        """T-194 evidence 5: four T-189 answers read a document filed after the question's as_of through page."""
        from reality_engine.scripts import p3ask

        out = p3ask._page(p3, "pdfs/KEC/deck2.pdf", 1, as_of="2026-03-01")
        self.assertEqual(out["rows"], [])
        self.assertEqual(out["as_of"], "2026-03-01")
        self.assertIn("cannot answer a point-in-time question", out["note"])


class T197ReplyShapeTests(unittest.TestCase):
    """T-197: every text reply says what it searched, what it could not see, what it cut and where the rest is.

    The fixture is the topic fixture plus (a) one deck page whose theme no transcript tag carries -- the full-text
    reach must bring it back labelled ``match: text`` -- and (b) a results table whose row label and value are two
    cells, as the page reader stores them."""

    @classmethod
    def setUpClass(cls):
        build_topic_fixture()
        c = sqlite3.connect(DB)
        c.execute("INSERT INTO doc_page VALUES ('pdfs/KEC/deck1.pdf','KEC',4,'Foocorp exited the FooRock contract "
                  "from next year.','script_text',66,'2026-02-10T17:00:00',NULL)")
        c.execute("INSERT INTO doc_page_fts(doc_page_fts) VALUES ('rebuild')")
        c.execute("INSERT INTO doc VALUES ('pdfs/KEC/results1.pdf','KEC','INE389H01022','results','results',"
                  "'Q3 FY26 results','2026-02-05','2026-02-05T18:00:00',3,'sha3','pages.db','D:/raw/results1.pdf')")
        c.executemany("INSERT INTO page_cell VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL,NULL,NULL,NULL,NULL)", [
            ("pdfs/KEC/results1.pdf", 1, "KEC", "2026-02-05T18:00:00", "dots", "Segment results",
             "Revenue from operations", "Q3FY26", None, None, "verified"),
            ("pdfs/KEC/results1.pdf", 1, "KEC", "2026-02-05T18:00:00", "dots", "Segment results",
             "", "Q3FY26", "1,234", "Rs crore", "verified")])
        c.commit()
        c.close()
        os.environ["REALITY_PILOT3_DB"] = str(DB)
        p3.close()

    @classmethod
    def tearDownClass(cls):
        p3.close()
        os.environ.pop("REALITY_PILOT3_DB", None)

    def replies(self):
        return {
            "topic": p3.topic("KEC", "Pen-G"),
            "statements": p3.statements("KEC", topic="margin"),
            "search": p3.search("KEC", "order book"),
            "cells": p3.cells("KEC", "order book"),
            "docs": p3.docs("KEC"),
        }

    def test_every_text_reply_carries_a_coverage_block_and_an_honest_first_line(self):
        for tool, out in self.replies().items():
            cov = out["coverage"]
            for key in ("searched", "not_searched", "matched_total", "shown", "cut", "offset", "documents",
                        "matched_documents"):
                self.assertIn(key, cov, tool)
            self.assertTrue(cov["searched"], tool)
            self.assertTrue(cov["not_searched"], tool)          # every text tool names what it cannot see
            self.assertGreaterEqual(cov["shown"], 1, tool)
            self.assertGreaterEqual(cov["matched_total"], cov["shown"], tool)
            self.assertIn(f"{cov['matched_total']}", out["text"], tool)
            self.assertIn("shown", out["text"], tool)
            self.assertLess(len(json.dumps(out, default=str)), 20_000, tool)
            if "documents_not_listed" in cov:      # T-204: the count always matches the list
                self.assertEqual(cov["matched_documents"] - len(cov["documents"]),
                                 cov["documents_not_listed"], tool)

    def test_topic_and_statements_reach_page_text_no_transcript_tag_carries(self):
        out = p3.topic("KEC", "FooRock")
        self.assertTrue(out["found"])
        pages = [item for group in out["groups"] for item in group["items"] if item["kind"] == "page"]
        self.assertTrue(pages)
        self.assertEqual(pages[0]["match"], "text")
        self.assertIn("pdfs/KEC/deck1.pdf", {g["doc_key"] for g in out["groups"] if g["doc_type"] == "deck"})
        st = p3.statements("KEC", terms="FooRock")
        self.assertTrue(st["found"])
        self.assertEqual(st["rows"][0]["match"], "text")
        self.assertEqual(st["rows"][0]["provenance"]["table"], "doc_page")
        self.assertEqual(st["rows"][0]["doc_type"], "deck")

    def test_offset_pages_every_matched_item(self):
        def sources(out):
            return [(r["provenance"]["source"], r["snippet"]) for r in out["rows"]]

        full = p3.search("KEC", "order book", limit=50)
        first = p3.search("KEC", "order book", limit=1)
        second = p3.search("KEC", "order book", limit=1, offset=1)
        self.assertEqual(first["coverage"]["shown"], 1)
        self.assertNotEqual(sources(first), sources(second))
        self.assertEqual(sources(first)[0], sources(full)[0])
        self.assertEqual(second["coverage"]["offset"], 1)
        if first["coverage"]["cut"]:
            self.assertEqual(first["coverage"]["next"]["offset"], 1)

        topic0 = p3.topic("KEC", "Pen-G", limit=1)
        topic1 = p3.topic("KEC", "Pen-G", limit=1, offset=1)
        sig = lambda out: (out["groups"][0]["doc_key"], out["groups"][0]["items"][0]["quote"])
        self.assertNotEqual(sig(topic0), sig(topic1))
        self.assertEqual(topic0["coverage"]["next"]["offset"], 1)

        cells0 = p3.cells("KEC", "order book", limit=1)
        cells1 = p3.cells("KEC", "order book", limit=1, offset=1)
        self.assertNotEqual([r["value_text"] for r in cells0["rows"]],
                            [r["value_text"] for r in cells1["rows"]])

        docs0 = p3.docs("KEC", limit=1)
        docs1 = p3.docs("KEC", limit=1, offset=1)
        self.assertNotEqual([r["doc_key"] for r in docs0["rows"]], [r["doc_key"] for r in docs1["rows"]])
        self.assertEqual(docs0["coverage"]["next"]["offset"], 1)

        stmt0 = p3.statements("KEC", topic="margin", limit=1)
        stmt1 = p3.statements("KEC", topic="margin", limit=1, offset=1)
        self.assertNotEqual([r["quote"] for r in stmt0["rows"]], [r["quote"] for r in stmt1["rows"]])

    def test_read_next_names_the_quoted_page_and_its_neighbours(self):
        for out in (p3.search("KEC", "order book"), p3.statements("KEC", topic="margin"),
                    p3.topic("KEC", "Pen-G")):
            self.assertTrue(out["read_next"])
            for item in out["read_next"]:
                self.assertTrue({"doc_key", "page", "reason"} <= set(item), item)
                self.assertGreaterEqual(int(item["page"]), 1)

    def test_as_of_reports_the_hidden_documents_on_every_document_tool(self):
        outs = {
            "kpi": p3.kpi("KEC", "order_book", as_of="2026-03-01"),
            "fin": p3.fin("KEC", "pat", as_of="2026-03-01"),
            "ratio": p3.ratio("KEC", "roe", as_of="2026-03-01"),
            "guidance": p3.guidance("KEC", as_of="2026-03-01"),
            "cells": p3.cells("KEC", "order book", as_of="2026-03-01"),
            "statements": p3.statements("KEC", topic="margin", as_of="2026-03-01"),
            "docs": p3.docs("KEC", as_of="2026-03-01"),
            "search": p3.search("KEC", "order book", as_of="2026-03-01"),
            "topic": p3.topic("KEC", "Pen-G", as_of="2026-03-01"),
        }
        for tool, out in outs.items():
            cov = out.get("coverage") or {}
            hidden = cov.get("hidden_documents") or out.get("hidden_documents")
            self.assertGreaterEqual(cov.get("hidden_after_as_of", out.get("hidden_after_as_of", 0)), 1, tool)
            self.assertTrue(hidden, tool)
            self.assertTrue(all(d.get("known_at") for d in hidden), tool)
            if cov:
                self.assertNotIn("hidden_documents", out, tool)     # inside coverage only (T-204)
        self.assertIn("2026-03-01", outs["topic"]["as_of_note"])

    def test_a_date_filter_lists_what_it_excluded_instead_of_hiding_it(self):
        st = p3.statements("KEC", terms="Pen-G", date_from="2026-05-01")
        outside = st["coverage"]["outside_date_filter"]
        self.assertTrue(outside)
        self.assertLessEqual({"2026-03-10", "2026-04-15"}, {o["date"] for o in outside})
        self.assertTrue(all(o["count"] >= 1 and "doc_type" in o for o in outside))
        tp = p3.topic("KEC", "Pen-G", date_from="2026-05-01")
        self.assertLessEqual({"2026-03-10", "2026-04-15"},
                             {o["date"] for o in tp["coverage"]["outside_date_filter"]})

    def test_cells_a_label_only_row_carries_the_values_printed_beside_it(self):
        out = p3.cells("KEC", "revenue")
        row = next(r for r in out["rows"] if r["row_label"] == "Revenue from operations")
        self.assertEqual(row["values"], [{"column": "Q3FY26", "value": "1,234", "unit": "Rs crore"}])
        self.assertIn("value_missing_note", row)

    def test_a_theme_names_every_matching_document_even_when_its_items_are_cut(self):
        out = p3.topic("KEC", "Pen-G", limit=1)
        cov = out["coverage"]
        self.assertGreaterEqual(cov["matched_documents"], 3)
        keys = {d["doc_key"] for d in cov["documents"]}
        self.assertLessEqual({"KEC:pen/callA.pdf", "KEC:pen/callB.pdf"}, keys)
        self.assertGreater(cov["cut"], 0)
        self.assertEqual(cov["next"]["offset"], 1)


class T204ThemeSizeTests(unittest.TestCase):
    """T-204: a two-item topic reply does not pay for the whole document list -- coverage.documents is capped at
    max(limit*3, 10) and documents_not_listed states the rest, unless the caller asks for ``documents='all'``."""

    DOCS = 60

    @classmethod
    def setUpClass(cls):
        build_topic_fixture()
        c = sqlite3.connect(DB)
        for i in range(cls.DOCS):
            key = f"pdfs/KEC/theme{i:02d}.pdf"
            c.execute("INSERT INTO doc VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (key, "KEC", "INE389H01022", "deck", "deck", f"Widget deck {i}", "2026-05-01",
                       "2026-05-01T17:00:00", 1, f"sha_w{i}", "pages.db", f"D:/raw/theme{i:02d}.pdf"))
            c.execute("INSERT INTO doc_page VALUES (?,?,?,?,?,?,?,?)",
                      (key, "KEC", 1, "Widgetcycle volume was 2,000 in the quarter.", "script_text", 46,
                       "2026-05-01T17:00:00", None))
        c.execute("INSERT INTO doc_page_fts(doc_page_fts) VALUES ('rebuild')")
        c.commit()
        c.close()
        os.environ["REALITY_PILOT3_DB"] = str(DB)
        p3.close()

    @classmethod
    def tearDownClass(cls):
        p3.close()
        os.environ.pop("REALITY_PILOT3_DB", None)

    def test_a_two_item_theme_lists_ten_documents_and_names_the_rest(self):
        out = p3.topic("KEC", "Widgetcycle", limit=2)
        cov = out["coverage"]
        self.assertEqual(cov["matched_documents"], self.DOCS)
        self.assertEqual(len(cov["documents"]), 10)           # max(limit*3, 10)
        self.assertEqual(cov["documents_not_listed"], self.DOCS - 10)
        self.assertTrue(cov["summarised_documents"])
        self.assertLess(len(json.dumps(out, default=str).encode("utf-8")), 6_000)

    def test_documents_all_lists_every_matching_document(self):
        cov = p3.topic("KEC", "Widgetcycle", limit=2, documents="all")["coverage"]
        self.assertEqual(len(cov["documents"]), self.DOCS)
        self.assertNotIn("documents_not_listed", cov)

    def test_documents_all_reaches_docs_and_search_too(self):
        docs = p3.docs("KEC", limit=1, documents="all")["coverage"]
        self.assertEqual(len(docs["documents"]), docs["matched_documents"])
        searched = p3.search("KEC", "Widgetcycle", limit=1, documents="all")["coverage"]
        self.assertEqual(len(searched["documents"]), searched["matched_documents"])


class T204MissingTableTests(unittest.TestCase):
    """T-204: a source the store has no table for goes only to not_searched, never also to searched."""

    @classmethod
    def setUpClass(cls):
        build_topic_fixture()
        c = sqlite3.connect(DB)
        c.execute("DROP TABLE page_cell")
        c.commit()
        c.close()
        os.environ["REALITY_PILOT3_DB"] = str(DB)
        p3.close()

    @classmethod
    def tearDownClass(cls):
        p3.close()
        os.environ.pop("REALITY_PILOT3_DB", None)

    def test_a_source_is_in_exactly_one_list(self):
        cov = p3.topic("KEC", "Pen-G")["coverage"]
        searched = {name.split(" ")[0] for name in cov["searched"]}
        not_searched = {name.split(" ")[0] for name in cov["not_searched"]}
        self.assertFalse(searched & not_searched)
        self.assertIn("page_cell", not_searched)
        self.assertNotIn("page_cell", searched)





class T199AtomServeTests(unittest.TestCase):
    """T-199: the serving tools read the resolved ``page_atom`` rows beside the existing tables.

    The atoms below name the same figures the fixture's raw cells hold (order book), plus one KPI no extractor
    table holds (gross written premium) and one change marker that is never served as a level."""

    @classmethod
    def setUpClass(cls):
        build_fixture()
        c = sqlite3.connect(DB)
        now = "2026-08-10T17:00:00"
        rows = [
            ("KEC", "INE389H01022", "pdfs/KEC/deck1.pdf", "deck", 1, "2026-02-10T17:00:00", "Order Book",
             "Order book", "Q3FY26", "q3fy26", "", "inr", 1e7, 40000.0, "40,000", "", None, None, None, None,
             "haiku_sub", "verified", "", now),
            ("KEC", "INE389H01022", "pdfs/KEC/deck2.pdf", "deck", 1, now, "Order Book",
             "Order book", "Q1FY27", "q1fy27", "", "inr", 1e7, 45000.0, "45,000", "", None, None, None, None,
             "haiku_sub", "verified", "", now),
            ("KEC", "INE389H01022", "pdfs/KEC/deck2.pdf", "deck", 2, now, "", "Gross written premium",
             "Q1FY27", "q1fy27", "", "inr", 1e7, 2100.0, "2,100", "", None, None, None, None,
             "haiku_sub", "verified", "", now),
            ("KEC", "INE389H01022", "pdfs/KEC/deck2.pdf", "deck", 2, now, "", "Order book growth",
             "", "q1fy27", "", "change", 1.0, 12.5, "12.5%", "", None, None, None, None,
             "haiku_sub", "unverified", "change_not_level", now),
            ("KEC", "INE389H01022", "pdfs/KEC/deck2.pdf", "deck", 2, now, "", "Margin",
             "", "q1fy27", "", "pct", 1.0, 18.4, "18.4%", "", None, None, None, None,
             "haiku_sub", "unverified", "period_from_document", now),
        ]
        c.executemany("INSERT INTO page_atom VALUES (" + ",".join("?" * 24) + ")", rows)
        c.commit()
        c.close()
        os.environ["REALITY_PILOT3_DB"] = str(DB)
        p3.close()

    @classmethod
    def tearDownClass(cls):
        p3.close()
        os.environ.pop("REALITY_PILOT3_DB", None)

    def test_cells_serve_the_resolved_atom_fields_and_status(self):
        out = p3.cells("KEC", "order book")
        self.assertTrue(out["found"])
        periods = {row["period"] for row in out["rows"]}
        self.assertEqual(periods, {"q3fy26", "q1fy27"})
        row = next(r for r in out["rows"] if r["period"] == "q1fy27")
        self.assertEqual((row["value"], row["unit"], row["scale"]), (45000.0, "inr", 1e7))
        self.assertEqual(row["status"], "verified")
        self.assertEqual(row["provenance"]["table"], "page_atom")
        self.assertNotIn("99,999", [r["value_text"] for r in out["rows"]])     # the quarantined cell has no atom

    def test_cells_period_filters_the_resolved_column(self):
        out = p3.cells("KEC", "order book", period="Q1FY27")
        self.assertEqual({row["period"] for row in out["rows"]}, {"q1fy27"})
        self.assertTrue(any(row["value"] == 45000.0 for row in out["rows"]))
        self.assertFalse(any(row["period"] == "q3fy26" for row in out["rows"]))
        out = p3.cells("KEC", "order book", include_unverified=False)
        self.assertEqual({row["status"] for row in out["rows"]}, {"verified"})

    def test_fact_serves_a_page_atom_when_no_table_holds_the_metric(self):
        out = p3.fact("KEC", "gross written premium")
        self.assertTrue(out["found"])
        self.assertEqual(out["route"], "atoms")
        self.assertEqual(out["answer"]["source"]["table"], "page_atom")
        self.assertEqual(out["answer"]["value"], 2100.0)
        self.assertEqual(out["answer"]["period"], "q1fy27")
        self.assertEqual(out["answer"]["check_status"], "verified")

    def test_fact_never_serves_a_change_marker_as_the_level(self):
        out = p3.fact("KEC", "order book growth")
        self.assertFalse(out["found"])

    def test_topic_lists_atoms_and_names_page_atom_in_searched_only(self):
        out = p3.topic("KEC", "order book")
        self.assertGreaterEqual(out["counts"]["cell"], 1)
        cells = [item for group in out["groups"] for item in group["items"] if item["kind"] == "cell"]
        self.assertTrue(cells)
        self.assertEqual({item["source"] for item in cells}, {"page_atom"})
        self.assertIn("inr", {item["unit"] for item in cells})
        self.assertTrue(all(item.get("check_status") for item in cells))
        cov = out["coverage"]
        searched = {name.split(" ")[0] for name in cov["searched"]}
        not_searched = {name.split(" ")[0] for name in cov["not_searched"]}
        self.assertIn("page_atom", searched)
        self.assertNotIn("page_cell", searched)
        self.assertIn("page_cell", not_searched)
        self.assertFalse(searched & not_searched)


class T199NoAtomTests(unittest.TestCase):
    """T-199: a store with no ``page_atom`` rows still answers from the raw ``page_cell`` rows (the fallback)."""

    @classmethod
    def setUpClass(cls):
        build_fixture()
        os.environ["REALITY_PILOT3_DB"] = str(DB)
        p3.close()

    @classmethod
    def tearDownClass(cls):
        p3.close()
        os.environ.pop("REALITY_PILOT3_DB", None)

    def test_cells_fall_back_to_page_cell(self):
        out = p3.cells("KEC", "order book")
        self.assertTrue(out["found"])
        self.assertEqual({row["provenance"]["table"] for row in out["rows"]}, {"page_cell"})
        self.assertEqual({row["status"] for row in out["rows"]}, {"verified", "unverified"})

    def test_fact_falls_back_through_cells_to_page_cell(self):
        out = p3.fact("KEC", "gross written premium")
        self.assertTrue(out["found"])
        self.assertEqual(out["answer"]["source"]["table"], "page_cell")


class T199AtomUnitFamilyTests(unittest.TestCase):
    """T-199 round 2: an atom whose unit is not the family its metric's definition carries is never served.

    Two metrics no extractor table holds: AUM (money) is printed both in crore and as a pct, and interest
    coverage (a multiple, ``x``) both as a multiple and as rupees.  The store's own order would serve the wrong
    one first (verified, newest, lowest page): only the definition's unit family keeps it out."""

    @classmethod
    def setUpClass(cls):
        build_fixture()
        c = sqlite3.connect(DB)
        now = "2026-08-10T17:00:00"
        later = "2026-09-10T17:00:00"
        rows = [
            ("KEC", "INE389H01022", "pdfs/KEC/deck2.pdf", "deck", 3, now, "Key metrics", "AUM",
             "Q1FY27", "q1fy27", "", "inr", 1e7, 45000.0, "45,000", "", None, None, None, None,
             "haiku_sub", "verified", "", now),
            ("KEC", "INE389H01022", "pdfs/KEC/deck2.pdf", "deck", 4, later, "Key metrics", "AUM",
             "Q1FY27", "q1fy27", "", "pct", 1.0, 12.5, "12.5%", "", None, None, None, None,
             "haiku_sub", "verified", "", now),
            ("KEC", "INE389H01022", "pdfs/KEC/deck2.pdf", "deck", 5, now, "Key metrics", "Interest coverage",
             "Q1FY27", "q1fy27", "", "inr", 1e7, 999.0, "999", "", None, None, None, None,
             "haiku_sub", "verified", "", now),
            ("KEC", "INE389H01022", "pdfs/KEC/deck2.pdf", "deck", 6, now, "Key metrics", "Interest coverage",
             "Q1FY27", "q1fy27", "", "x", 1.0, 3.4, "3.4x", "", None, None, None, None,
             "haiku_sub", "verified", "", now),
            ("KEC", "INE389H01022", "pdfs/KEC/deck2.pdf", "deck", 7, now, "Key metrics", "EBITDA margin",
             "Q1FY27", "q1fy27", "", "inr", 1e7, 1234.0, "1,234", "", None, None, None, None,
             "haiku_sub", "verified", "", now),
            ("KEC", "INE389H01022", "pdfs/KEC/deck2.pdf", "deck", 8, now, "Key metrics", "EBITDA margin",
             "Q1FY27", "q1fy27", "", "pct", 1.0, 18.4, "18.4%", "", None, None, None, None,
             "haiku_sub", "verified", "", now),
        ]
        c.executemany("INSERT INTO page_atom VALUES (" + ",".join("?" * 24) + ")", rows)
        c.commit()
        c.close()
        os.environ["REALITY_PILOT3_DB"] = str(DB)
        p3.close()

    @classmethod
    def tearDownClass(cls):
        p3.close()
        os.environ.pop("REALITY_PILOT3_DB", None)

    def test_an_amount_metric_is_never_served_a_pct_atom(self):
        out = p3.fact("KEC", "aum")
        self.assertTrue(out["found"])
        self.assertEqual(out["route"], "atoms")
        self.assertEqual(out["answer"]["value"], 45000.0)
        self.assertEqual(out["answer"]["unit"], "inr")
        self.assertNotIn("pct", {alt["unit"] for alt in out["alternatives"]})

    def test_a_ratio_metric_is_never_served_a_money_atom(self):
        out = p3.fact("KEC", "interest coverage")
        self.assertTrue(out["found"])
        self.assertEqual(out["route"], "atoms")
        self.assertEqual(out["answer"]["value"], 3.4)
        self.assertEqual(out["answer"]["unit"], "x")
        self.assertNotIn("inr", {alt["unit"] for alt in out["alternatives"]})

    def test_a_percent_metric_is_never_served_a_money_atom(self):
        out = p3.fact("KEC", "ebitda margin")
        self.assertTrue(out["found"])
        self.assertEqual(out["route"], "atoms")
        self.assertEqual(out["answer"]["value"], 18.4)
        self.assertEqual(out["answer"]["unit"], "pct")
        self.assertNotIn("inr", {alt["unit"] for alt in out["alternatives"]})


class T223R019ReplyClarityTests(unittest.TestCase):
    """T-223 (R-019): money value_inr/value_cr, guidance superseded_by/is_latest, holding category-first + part_of,
    tech BSE fallback, and fact routing to fin_quarter_printed."""

    @classmethod
    def setUpClass(cls):
        build_fixture()
        c = sqlite3.connect(DB)
        c.execute("INSERT INTO company VALUES ('R19','INE999R01019',NULL,NULL,'t','599999','R19 Test Ltd')")
        c.execute(
            "INSERT INTO fin_annual_line VALUES ('R19','INE999R01019','FY26','2026-03-31','consolidated','BS',"
            "'net_worth','Total equity',52676.0,'inr_lakh',100000.0,'ar.pdf',176,'Total equity 52,676','ar_facts',"
            "'ar_facts','1','2026-09-07T17:29:24','doc',1,0,'reported','FY')"
        )
        c.execute(
            "INSERT INTO guidance(id,symbol,isin,metric,target_period,low,high,unit,direction,said_on,doc_key,page,"
            "quote,speaker,known_at,known_at_source,revision_of,extractor_rule) VALUES "
            "(20,'R19','INE999R01019','capex','FY27',100.0,150.0,'inr_cr','up','2026-06-01','pdfs/KEC/deck1.pdf',1,"
            "'Capex 100-150 cr','MD','2026-06-01T10:00:00','doc.known_at',NULL,'t')"
        )
        c.executemany("INSERT INTO shp_category VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", [
            ("R19", "INE999R01019", "2026-09-30", "aif", "AIF", 1000.0, 0.1, 1, "pct", "xbrl", "s.xml", "db", "t", "1",
             None, "2026-10-16T12:00:00", "x", 1, 1000000.0, "total_shares"),
            ("R19", "INE999R01019", "2026-09-30", "promoter", "PromoterGroup", 742900.0, 74.29, 3, "pct", "xbrl",
             "s.xml", "db", "t", "2", None, "2026-10-16T12:00:00", "x", 1, 1000000.0, "total_shares"),
            ("R19", "INE999R01019", "2026-09-30", "promoter_individuals", "Individuals", 737200.0, 73.72, 2, "pct",
             "xbrl", "s.xml", "db", "t", "3", None, "2026-10-16T12:00:00", "x", 1, 1000000.0, "total_shares"),
        ])
        c.executemany("INSERT INTO shp_holder VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", [
            ("R19", "INE999R01019", "2026-09-30", "promoter_individuals", "Promoter A", 470500.0, 47.05, 1,
             None, None, None, "s.xml", "db", "xml.gz", "2026-10-16T12:00:00", "x"),
            ("R19", "INE999R01019", "2026-09-30", "promoter_individuals", "Promoter B", 266700.0, 26.67, 1,
             None, None, None, "s.xml", "db", "xml.gz", "2026-10-16T12:00:00", "x"),
        ])
        c.executemany(
            "INSERT INTO price_delivery (symbol,exchange,date,open,high,low,close,prev_close,volume,delivery_pct,"
            "adj_factor,adj_close,known_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                ("R19", "BSE", "2020-01-02", 10.0, 11.0, 9.5, 10.5, 10.0, 1000.0, 50.0, 1.0, 10.5, "2020-01-02"),
                ("R19", "BSE", "2020-06-01", 12.0, 15.0, 11.5, 14.0, 10.5, 2000.0, 60.0, 1.0, 14.0, "2020-06-01"),
                ("R19", "NSE", "2024-04-01", 50.0, 52.0, 49.0, 51.0, 50.0, 5000.0, 40.0, 1.0, 51.0, "2024-04-01"),
            ],
        )
        # Printed-only quarterly revenue (like HYPERSOFT, no fin_quarter_xbrl row)
        c.execute(
            "INSERT INTO fin_quarter_printed (symbol, isin, period_start, period_end, fiscal_period, period_type, "
            "column_role, basis, statement, line_item, caption, value, unit, scale, raw_token, quote, doc_key, "
            "page, known_at, known_at_source, check_status, check_detail, is_reported) "
            "VALUES ('R19','INE999R01019','2026-07-01','2026-09-30','Q2FY27','quarter','current','consolidated',"
            "'P&L','revenue_from_operations','Revenue from Operations',822911000.0,'inr',1.0,'8,229.11',"
            "'Revenue from Operations 8,229.11','pdfs/KEC/deck2.pdf',10,'2026-10-23T19:00:00','doc.known_at','sum_ok',NULL,1)"
        )
        c.execute(
            "INSERT INTO kpi_series(symbol,metric,dimension,value,unit,scale,period_type,fiscal_period,as_of_date,basis,"
            "doc_key,page,quote,known_at,known_at_source,is_reported,extractor_rule) "
            "VALUES ('R19','revenue','total',82.67,'inr_cr',1e7,'FY','FY24','2024-03-31','not_stated',"
            "'pdfs/KEC/deck1.pdf',5,'Revenue 82.67','2024-05-29T18:00:00','doc',1,'t')"
        )
        c.commit()
        c.close()
        os.environ["REALITY_PILOT3_DB"] = str(DB)
        p3.close()

    @classmethod
    def tearDownClass(cls):
        p3.close()
        os.environ.pop("REALITY_PILOT3_DB", None)

    def test_money_figures_carry_value_inr_and_value_cr_while_non_money_do_not(self):
        fin_nw = p3.fin("R19", "net_worth", period="FY26")
        row = fin_nw["rows"][0]
        self.assertEqual(row["value_inr"], 5267600000.0)
        self.assertEqual(row["value_cr"], 526.76)

        fact_nw = p3.fact("R19", "net_worth", period="FY26")
        self.assertEqual(fact_nw["answer"]["value_inr"], 5267600000.0)
        self.assertEqual(fact_nw["answer"]["value_cr"], 526.76)

        kpi_ob = p3.kpi("KEC", "order_book", period="Q3FY26")["rows"][0]
        self.assertEqual(kpi_ob["value_inr"], 4e11)
        self.assertEqual(kpi_ob["value_cr"], 40000.0)

        # Non-money and per-share units must get neither value_inr nor value_cr
        for non_money in (
            p3.kpi("KEC", "nim", period="Q1FY27")["rows"][0],
            p3.kpi("KEC", "credit_cost", period="Q1FY27")["rows"][0],
            p3.fin("KEC", "eps_diluted", period="FY25")["rows"][0],
            p3.ratio("KEC", "roe", period="FY25")["rows"][0],
            p3.fact("KEC", "roe", period="FY25")["answer"],
            p3.fact("KEC", "promoter holding", as_of="2026-06-01")["answer"],
            p3.fact("KEC", "shares outstanding", as_of="2026-06-01")["answer"],
        ):
            self.assertNotIn("value_inr", non_money, non_money)
            self.assertNotIn("value_cr", non_money, non_money)

    def test_guidance_marks_superseded_by_and_is_latest_and_keeps_history(self):
        hist = p3.guidance("KEC", metric="revenue", history=True)
        self.assertEqual([r["said_on"] for r in hist["rows"]], ["2026-08-10", "2026-02-10"])
        latest, old = hist["rows"]
        self.assertTrue(latest["is_latest"])
        self.assertIsNone(latest["superseded_by"])
        self.assertFalse(old["is_latest"])
        self.assertEqual(old["superseded_by"]["row_id"], 2)
        self.assertEqual(old["superseded_by"]["said_on"], "2026-08-10")
        self.assertNotIn("low_cr", latest)

        capex = p3.guidance("R19", metric="capex")["rows"][0]
        self.assertEqual(capex["low_cr"], 100.0)
        self.assertEqual(capex["high_cr"], 150.0)
        self.assertEqual(capex["low_inr"], 1.0e9)
        self.assertTrue(capex["is_latest"])

    def test_holding_puts_category_total_first_and_labels_holders_part_of(self):
        out = p3.holding("R19", as_of="2026-10-19")
        self.assertEqual(out["rows"][0]["category"], "promoter")
        self.assertEqual(out["rows"][0]["pct"], 74.29)
        self.assertEqual([h["holder"] for h in out["holders"]], ["Promoter A", "Promoter B"])
        for h in out["holders"]:
            self.assertEqual(h["part_of"]["category"], "promoter_individuals")
            self.assertEqual(h["part_of"]["pct"], 73.72)
            self.assertEqual(h["part_of"]["parent_category"], "promoter")
            self.assertEqual(h["part_of"]["parent_pct"], 74.29)

    def test_tech_falls_back_to_bse_when_nse_has_no_rows_before_date(self):
        import lookups_tech as tech_mod
        from unittest import mock

        out = tech_mod.tech("R19", "range", as_of="2020-07-01")
        self.assertTrue(out["found"])
        self.assertEqual(out["source"], "bse")
        self.assertEqual(out["rows"][0]["last_close"], 14.0)
        self.assertEqual(out["rows"][0]["provenance"]["source"], "BSE 2020-06-01")

        # Market-table fallback when store price_delivery has no BSE rows for the symbol
        with mock.patch.object(tech_mod, "_sessions", return_value=[]), \
             mock.patch.object(tech_mod.core, "resolve_one", return_value={
                 "isin": "INE999R01019", "nse_symbol": "R19", "bse_code": "599999", "isin_history": []
             }), \
             mock.patch.object(tech_mod.core, "_price_table", return_value=(
                 ["date", "open", "high", "low", "close", "prev_close", "volume", "delivery_pct", "adj_close"],
                 [{"date": "2019-01-01", "open": 0.19, "high": 0.19, "low": 0.19, "close": 0.19,
                   "prev_close": 0.19, "volume": 900.0, "delivery_pct": 100.0, "adj_close": 0.19}]
             )):
            mkt = tech_mod.tech("R19", "range", as_of="2019-06-01")
        self.assertTrue(mkt["found"])
        self.assertEqual(mkt["source"], "bse")
        self.assertEqual(mkt["rows"][0]["last_close"], 0.19)
        self.assertEqual(mkt["rows"][0]["provenance"]["table"], "px_bse_adj")

    def test_fact_routes_printed_quarterly_lines_to_fin_when_xbrl_absent(self):
        out = p3.fact("R19", "revenue", period="Q2FY27")
        self.assertTrue(out["found"])
        self.assertEqual(out["route"], "fin")
        self.assertEqual(out["answer"]["value_cr"], 82.29)
        self.assertEqual(out["answer"]["basis"], "consolidated")
        self.assertEqual(out["answer"]["source"]["table"], "fin_quarter_printed")

        latest = p3.fact("R19", "revenue")
        self.assertEqual(latest["route"], "fin")
        self.assertEqual(latest["answer"]["period"], "Q2FY27")
        self.assertEqual(latest["answer"]["value_cr"], 82.29)

    def test_sub_cent_crore_figures_omit_cr_fields_and_keep_inr(self):
        c = sqlite3.connect(DB)
        c.execute(
            "INSERT INTO guidance(id,symbol,isin,metric,target_period,low,high,unit,direction,said_on,doc_key,page,"
            "quote,speaker,known_at,known_at_source,revision_of,extractor_rule) VALUES "
            "(23,'R19','INE999R01019','ebitda','FY27',1739.82,2500.0,'inr','flat','2026-08-01','pdfs/KEC/deck2.pdf',1,"
            "'Rs.1739.82 to Rs.2500.0 (Rs.- In Million)','MD','2026-08-01T10:00:00','doc.known_at',NULL,'t')"
        )
        c.commit()
        c.close()

        g = p3.guidance("R19", metric="ebitda")["rows"][0]
        self.assertEqual(g["low_inr"], 1739.82)
        self.assertEqual(g["high_inr"], 2500.0)
        self.assertNotIn("low_cr", g)
        self.assertNotIn("high_cr", g)

        small = p3._add_money({"value": 50000.0, "unit": "inr"}, 50000.0, "inr", 1.0)
        self.assertEqual(small["value_inr"], 50000.0)
        self.assertNotIn("value_cr", small)

        edge = p3._add_money({"value": 100000.0, "unit": "inr"}, 100000.0, "inr", 1.0)
        self.assertEqual(edge["value_inr"], 100000.0)
        self.assertEqual(edge["value_cr"], 0.01)

    def test_ref_input_ltm_lakh_quarter_series_does_not_rescale_cr(self):
        c = sqlite3.connect(DB)
        quarters = [
            ("2025-07-01", "2025-09-30", "Q2FY26", 100.0),
            ("2025-10-01", "2025-12-31", "Q3FY26", 120.0),
            ("2026-01-01", "2026-03-31", "Q4FY26", 130.0),
            ("2026-04-01", "2026-06-30", "Q1FY27", 150.0),
        ]
        for start, end, fp, val in quarters:
            c.execute(
                "INSERT INTO fin_quarter_xbrl (symbol, isin, period_start, period_end, fiscal_period, basis, audited, "
                "statement, line_item, xbrl_tag, value, unit, scale, source_file, source_db, source_table, source_rowid, "
                "known_at, known_at_source, is_reported) VALUES "
                "('R19','INE999R01019',?,?,?,'consolidated','u','PL','pat','Tag',?,'inr_lakh',100000.0,"
                "'q.xml','results_xbrl.db','quarterly','q.xml','2026-08-01T10:00:00','x',1)",
                (start, end, fp, val),
            )
        c.commit()
        c.close()

        ref = p3._ref_input("R19", "fq:R19:ltm:consolidated:pat@2026-06-30", "consolidated", "2026-08-15")
        self.assertEqual(ref["value"], 50000000.0)
        self.assertEqual(ref["unit"], "inr")
        self.assertEqual(ref["value_inr"], 50000000.0)
        self.assertEqual(ref["value_cr"], 5.0)


class ServerFixTests(unittest.TestCase):
    """T-239: the server fixes for the trial-2 misses -- nearest pages on an empty reply, the synonym expansion, a
    ratio that names its definition and inputs, P/B on the latest balance sheet, and the stored prior-period base.
    Each test is one of the trial-2 failure cases (NAVKARCORP, KRYSTAL, RAMKY, NSIL, ALICON)."""

    @classmethod
    def setUpClass(cls):
        build_fixture()
        c = sqlite3.connect(DB)
        # the truth pages: the Gati Shakti order annexure (NAVKARCORP) and the collagen press release (NITTAGELA)
        c.executemany("INSERT INTO doc VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", [
            ("KEC:gct/filing.pdf", "KEC", "INE389H01022", "announcement", "announcement",
             "Reg 30 order win - Gati Shakti terminal", "2025-12-19", "2025-12-19T17:00:00", 2, "sha3", "pages.db",
             "D:/raw/gct.pdf"),
            ("KEC:cp/release.pdf", "KEC", "INE389H01022", "press_release", "press_release",
             "Collagen Peptide Expansion Project", "2025-06-01", "2025-06-01T10:00:00", 2, "sha4", "pages.db",
             "D:/raw/cp.pdf")])
        for dk, pg, text, known in (
                ("KEC:gct/filing.pdf", 2, "Gati Shakti Multi-Modal Cargo Terminal at Somathane: the project cost is "
                                          "approx Rs 63,21,92,373. Railway land is licensed for 35 years.",
                 "2025-12-19T17:00:00"),
                ("KEC:gct/filing.pdf", 1, "The terminal is developed on Indian Railways land at Somathane.",
                 "2025-12-19T17:00:00"),
                ("KEC:cp/release.pdf", 2, "Commissioning of the Collagen Peptide Expansion Project is expected by "
                                          "mid-2025; the quartzite mine is held on a 25-year lease.",
                 "2025-06-01T10:00:00")):
            c.execute("INSERT INTO doc_page VALUES (?,?,?,?,?,?,?,?)",
                      (dk, "KEC", pg, text, "script_text", len(text), known, None))
        # ROCE, ROE and ROEV are three series: no lookup may serve one under another's label (RAMKY q268)
        ins = ("INSERT INTO kpi_series(symbol,metric,dimension,value,unit,scale,period_type,fiscal_period,as_of_date,"
               "basis,doc_key,page,quote,known_at,known_at_source,is_reported,extractor_rule) "
               "VALUES ('KEC',?,?,?,?,1,'Q',?,?, 'consolidated',?,1,?,?,'docs.known_at',1,'t')")
        for metric, value, quote in (("roce_pct", 31.0, "ROCE 31%"), ("roe_pct", 12.0, "ROE 12%"),
                                     ("roev", 18.8, "ROEV 18.8%")):
            c.execute(ins, (metric, "total", value, "pct", "Q2FY27", "2026-09-30", "pdfs/KEC/deck2.pdf", quote,
                            "2026-10-20T10:00:00"))
        # the stored prior-period revenue (ALICON: 428.18) and the growth row that names it as its denominator
        for fp, start, end, val, src, known in (
                ("Q2FY26", "2025-07-01", "2025-09-30", 428.18, "kec_q2fy26.xml", "2025-11-01T10:00:00"),
                ("Q2FY27", "2026-07-01", "2026-09-30", 649.84, "kec_q2fy27.xml", "2026-11-01T10:00:00")):
            c.execute("INSERT INTO fin_quarter_xbrl (symbol, isin, period_start, period_end, fiscal_period, basis, "
                      "audited, statement, line_item, xbrl_tag, value, unit, scale, source_file, source_db, "
                      "source_table, source_rowid, known_at, known_at_source, is_reported) VALUES "
                      "('KEC','INE389H01022',?,?,?,'consolidated','a','PL','revenue_from_operations','Tag',?,'inr',"
                      "1e7,?,'results_xbrl.db','quarterly','q',?,'x',1)", (start, end, fp, val, src, known))
        c.execute("INSERT INTO formula VALUES ('F_REV_YOY','revenue_growth_yoy','100*(revenue_from_operations/"
                  "revenue_from_operations_lag1-1)','revenue_from_operations,revenue_from_operations_lag1','pct',1,'t')")
        c.execute("INSERT INTO ratio_panel VALUES ('KEC','I','Q2FY27','Q','2026-07-01','2026-09-30','consolidated',"
                  "'revenue_growth_yoy_pct',51.8,'pct',1,'F_REV_YOY',"
                  "'[\"fq:KEC:Q2FY27:consolidated:revenue_from_operations\","
                  "\"fq:KEC:Q2FY26:consolidated:revenue_from_operations\"]','2026-11-01T10:00:00','x',1)")
        # P/B: the stored figure is on the FY26 book, the row's net_worth is the H1FY27 book (NSIL q4627)
        c.execute("INSERT INTO valuation_daily (symbol, isin, date, basis, close, shares_outstanding, market_cap, "
                  "trailing_eps, trailing_pat, net_worth, net_debt, trailing_ebitda, pe, pb, ev_ebitda, "
                  "dividend_yield_pct, known_at, known_at_source, input_refs) VALUES "
                  "('KEC','INE389H01022','2026-11-09','consolidated',?,?,?,NULL,NULL,?,NULL,NULL,NULL,0.1658,NULL,"
                  "NULL,'2026-11-09T18:00:00','x',?)",
                  (4898.10, 5136163.0, 4898.10 * 5136163.0, 33001.55 * 5136163.0,
                   '{"net_worth": "bs 2026-09-30 H1 known 2026-11-02"}'))
        c.execute("INSERT INTO doc_page_fts(doc_page_fts) VALUES ('rebuild')")
        c.commit()
        c.close()
        os.environ["REALITY_PILOT3_DB"] = str(DB)
        p3.close()

    @classmethod
    def tearDownClass(cls):
        p3.close()
        os.environ.pop("REALITY_PILOT3_DB", None)

    # 1. nearest pages ---------------------------------------------------------------------------------
    def test_an_empty_fact_reply_names_the_pages_to_read(self):
        out = p3.fact("KEC", "gati shakti terminal licence terms")
        self.assertFalse(out["found"])
        pages = [row for row in out["nearest"] if row.get("kind") == "page"]
        self.assertTrue(pages)
        self.assertIn(("KEC:gct/filing.pdf", 2), [(row["doc_key"], row["page"]) for row in pages])
        self.assertEqual(pages[0]["note"], "not a stored row: read the page")
        self.assertTrue(all(len(row["snippet"]) <= 320 for row in pages))   # snippets only, never a page dump
        self.assertTrue(any("63,21,92,373" in row["snippet"] for row in pages))

    def test_an_empty_kpi_reply_names_the_pages_to_read(self):
        out = p3.kpi("KEC", "collagen peptide expansion project")
        self.assertFalse(out["found"])
        self.assertIn("KEC:cp/release.pdf", [row["doc_key"] for row in out["nearest"]])

    def test_nearest_respects_as_of(self):
        out = p3.kpi("KEC", "gati shakti terminal", as_of="2025-06-01")
        self.assertFalse(out["found"])
        self.assertNotIn("KEC:gct/filing.pdf", [row.get("doc_key") for row in out.get("nearest") or []])

    # 2. synonym expansion -----------------------------------------------------------------------------
    def test_a_synonym_finds_the_page_and_is_never_required(self):
        out = p3.search("KEC", "licence")            # the page says "25-year lease", never "licence"
        self.assertTrue(out["found"])
        self.assertIn("lease", out["expansions_matched"] or [])
        self.assertIn("KEC:cp/release.pdf", [row["provenance"]["source"].split(" p")[0] for row in out["rows"]])
        self.assertTrue(p3.statements("KEC", terms="licence")["rows"])   # the page fallback widens too

    def test_expansion_maps_the_question_words_to_the_page_words(self):
        expansions, matched = p3._expansion("capital outlay and MDO contracts")
        self.assertIn("capital outlay", matched)
        self.assertIn("project cost", expansions)
        self.assertIn("mine developer", expansions)

    # 3. ROE / ROCE / ROEV are separate series ----------------------------------------------------------
    def test_roe_and_roce_never_share_a_series_label(self):
        self.assertEqual(p3._pick("kpi_series", "metric", "KEC", "roe")[0], ["roe_pct"])   # not roev
        roe = p3.ratio("KEC", "roe")
        self.assertTrue(roe["found"])
        self.assertTrue(all(row["ratio"] in ("roe", "roe_pct") for row in roe["rows"]))
        self.assertFalse([row for row in roe["rows"] if row["value"] in (31.0, 18.8)])
        roce = p3.ratio("KEC", "roce")
        self.assertTrue(roce["found"])
        self.assertTrue(all(row["metric"] == "roce_pct" for row in roce["rows"]))
        self.assertEqual(roce["rows"][0]["value"], 31.0)

    # 4. ratio definition, inputs and the prior-period base ---------------------------------------------
    def test_a_ratio_names_its_definition_numerator_denominator_and_inputs(self):
        row = p3.ratio("KEC", "revenue_growth_yoy", period="Q2FY27")["rows"][0]
        self.assertEqual(row["definition"], "derived")
        self.assertIn("revenue_from_operations", row["definition_text"])
        self.assertEqual(row["numerator"], "revenue_from_operations")
        self.assertEqual(row["denominator"], "revenue_from_operations")
        self.assertEqual([item["role"] for item in row["inputs"]], ["numerator", "denominator"])
        self.assertEqual([item["period"] for item in row["inputs"]], ["Q2FY27", "Q2FY26"])
        base = row["inputs"][1]                      # ALICON: the stored base, never an invented 429.92
        self.assertEqual(base["value"], 428.18e7)
        self.assertEqual(base["source"]["table"], "fin_quarter_xbrl")
        self.assertEqual(base["source"]["doc_key"], "kec_q2fy26.xml")

    # 5. P/B on the latest book -------------------------------------------------------------------------
    def test_pb_is_computed_on_the_latest_book_and_names_that_balance_sheet(self):
        row = p3.ratio("KEC", "pb", as_of="2026-11-09")["rows"][0]
        self.assertEqual(row["stored_value"], 0.1658)                 # the stored P/B on the earlier book
        self.assertAlmostEqual(row["value"], round(4898.10 / 33001.55, 4))   # NSIL: 0.148, not 0.166
        self.assertIn("2026-09-30", row["definition"])
        self.assertEqual(row["inputs"]["book_value_per_share"], 33001.55)
        bvps = p3.ratio("KEC", "book value per share", as_of="2026-11-09")["rows"][0]
        self.assertEqual((bvps["ratio"], bvps["value"]), ("book_value_per_share", 33001.55))

    # 6. T-242 retrieval fix 1: measure normalization, aliases, pilot-store safety, INSTRUCTIONS ------
    def test_measure_matching_splits_dots_strips_new_and_keeps_pilot_exact_names(self):
        self.assertTrue(p3._same_series("aum.value", "aum"))
        self.assertTrue(p3._same_series("capacity.utilisation", "capacity_utilisation"))
        self.assertTrue(p3._same_series("NEW:gross_written_premium", "gross_written_premium"))
        self.assertFalse(p3._same_series("roev", "roe"))
        # synonyms.json includes pbt / gwp / capacity utilisation expansions
        exps, matched = p3._expansion("pbt and gwp and capacity utilisation")
        self.assertIn("profit before tax", exps)
        self.assertIn("gross written premium", exps)
        self.assertIn("capacity utilization", exps)
        self.assertTrue(matched)

    def test_pilot_store_without_obs_fact_answers_as_before(self):
        # KEC fixture has no obs_fact table: fact still falls back to page_cell and exact kpi/guidance keep working
        out = p3.fact("KEC", "gross written premium")
        self.assertTrue(out["found"])
        self.assertEqual(out["route"], "cells")
        self.assertEqual(out["answer"]["source"]["table"], "page_cell")
        # gwp alias also resolves page_cell when no kpi/obs_fact exists
        out_gwp = p3.fact("KEC", "GWP")
        self.assertTrue(out_gwp["found"])
        self.assertEqual(out_gwp["answer"]["value"], "2,100")
        self.assertEqual(p3.kpi("KEC", "order book", "Q3FY26")["rows"][0]["value"], 40000.0)

    def test_server_instructions_name_pilot3_obs_and_obs_fact(self):
        import server as srv
        self.assertIn("pilot3_obs", srv.INSTRUCTIONS)
        self.assertIn("obs_fact", srv.INSTRUCTIONS)


if __name__ == "__main__":
    unittest.main()
