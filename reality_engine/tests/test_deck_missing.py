"""Tests for missing-presentation classification, company linking, twins and fetch order."""

import csv
import json
import os

import pytest

from reality_engine.scripts import deck_catalogue as dc
from reality_engine.scripts import deck_missing as dm


def test_filing_type_and_quarter_fields():
    assert dm.filing_type("Investor Presentation | X Limited has informed the Exchange about Investor Presentation") == "presentation"
    assert dm.filing_type("Announcement under Regulation 30 (LODR)-Investor Presentation | Earnings Presentation Q1FY26") == "presentation"
    assert dm.filing_type("Announcement under Regulation 30 (LODR)-Investor Presentation | Transcript of Investor conference call") == "not_presentation"
    assert dm.filing_type("Announcement under Regulation 30 (LODR)-Investor Presentation | Schedule of Analyst / Institutional Investor Meetings") == "not_presentation"
    assert dm.filing_type("Updates | X Limited has informed the Exchange regarding Outcome of Board Meeting") == "unclear"
    assert dm.filing_type("Announcement under Regulation 30 (LODR)-Investor Presentation | Press & Media Release") == "not_presentation"
    assert dm.quarter_fields("Investor Presentation Q2 FY26", "2025-11-14T10:00:00", "presentation") == ("Q2FY26", "title", "yes")
    assert dm.quarter_fields("Investor Presentation", "2025-11-14T10:00:00", "presentation") == ("Q2FY26", "filing_date", "no")
    assert dm.quarter_fields("Transcript of Investor conference call", "2025-11-14T10:00:00", "not_presentation") == ("", "unclear", "no")
    assert dm.quarter_fields("Investor Presentation for quarter ended December 31, 2024", "2024-02-14T10:00:00", "presentation") == ("Q3FY24", "filing_date", "no")


def _company(isin, sym, code, name, sector=""):
    return {"isin": isin, "nse_symbol": sym, "bse_code": code, "company_name": name, "sector": sector, "industry": ""}


def _deck(isin, symbol, date, title, sha, exchange="BSE", company="Announcement under Regulation 30 (LODR)-Investor Presentation", scrip="500001", url=None):
    return {"key": exchange + ":" + sha, "exchange": exchange, "source_id": sha, "symbol": symbol,
            "scrip": scrip if exchange == "BSE" else None, "isin": isin, "isin_source": None,
            "company": company, "known_at": date, "title": title, "url": url or "https://example.invalid/" + sha + ".pdf",
            "sha256": sha, "drive": "x/" + sha + ".pdf", "size": 100, "filings": []}


def _filing(key, symbol, isin, company, date, title, exchange="NSE", url="https://example.invalid/x.pdf"):
    return {"key": key, "exchange": exchange, "source_id": key, "symbol": symbol, "scrip": None,
            "isin": isin, "company": company, "known_at": date, "title": title, "url": url}


COMPANIES = [
    _company("INE1", "ALPHA", "500001", "Alpha Limited", "Tech"),
    _company("INE3", "GAMMA", "500003", "Gamma Limited", "Auto"),
]


def test_link_companies_symbol_name_earlier_symbol_own_isin_clusters_and_open():
    raw_decks = [
        _deck("INE1", "ALPHA", "2025-11-14T10:00:00", "Investor Presentation Q2 FY26", "h1"),
        _deck(None, "NEWCO", "2026-01-10T10:00:00", "Investor Presentation", "h2", exchange="NSE",
              company="New Co Limited", scrip=None),
        _deck(None, "ONLY", "2026-01-11T10:00:00", "Investor Presentation", "h3", exchange="NSE",
              company="ONLY", scrip=None),
    ]
    held_rows = dc.build_rows(raw_decks, COMPANIES)
    miss = [
        _filing("m_old", "GAM", "INE0GOLD", "Gamma Limited", "2020-05-01T10:00:00", "Investor Presentation"),
        _filing("m_new", "GAMMA", "INE3", "Gamma Limited", "2026-05-01T10:00:00", "Investor Presentation"),
        _filing("m_no", "NEWCO", None, "New Co Limited", "2026-02-01T10:00:00", "Investor Presentation"),
        _filing("m_conflict", "ALPHA", None, "Different Limited", "2026-02-02T10:00:00", "Investor Presentation"),
        _filing("m_own", "XYZ", "INE9", "Zed Limited", "2026-02-03T10:00:00", "Investor Presentation"),
        _filing("m_oldison", "ALPHA", "INE1OLD", "Alpha Limited", "2026-02-04T10:00:00", "Investor Presentation"),
    ]
    cid_info, records, stats, raw_basis = dm.link_companies(COMPANIES, raw_decks, held_rows, miss)
    bykey = {r["rec"].get("key"): r for r in records if r["src"] == "missing"}
    assert bykey["m_old"]["company_id"] == "INE3" and "earlier_symbol" in bykey["m_old"]["link_basis"]
    assert bykey["m_new"]["company_id"] == "INE3" and bykey["m_new"]["link_basis"] == "master_isin"
    assert bykey["m_oldison"]["company_id"] == "INE1" and bykey["m_oldison"]["link_basis"] == "old_isin_symbol_name_master"
    assert bykey["m_own"]["company_id"] == "INE9" and bykey["m_own"]["company_name"] == "Zed Limited"
    assert bykey["m_conflict"]["company_id"] == "" and "conflicts" in bykey["m_conflict"]["open_reason"]
    held = {r["row_id"]: r for r in records if r["src"] == "held"}
    assert held["h2"]["company_id"].startswith("NOISIN:NEWCO:")
    assert held["h2"]["company_id"] == bykey["m_no"]["company_id"]
    assert held["h2"]["link_basis"] == "symbol_name_cluster" == bykey["m_no"]["link_basis"]
    assert held["h3"]["company_id"] == "" and "no company name" in held["h3"]["open_reason"]


def test_status_twins_twin_missing_fetch_order_and_gap_fill():
    companies = [
        _company("INE_A", "AAA", "500011", "A Limited", "Tech"),
        _company("INE_B", "BBB", "500012", "B Limited", "Auto"),
        _company("INE_C", "CCC", "500013", "C Limited", "Fin"),
        _company("INE_D", "DDD", "500014", "D Limited", "Pharma"),
    ]
    raw_decks = [
        _deck("INE_A", "AAA", "2025-05-01T10:00:00", "Investor Presentation Q4 FY25", "a4", scrip="500011"),
        _deck("INE_A", "AAA", "2025-08-01T10:00:00", "Investor Presentation Q1 FY26", "a1", scrip="500011"),
        _deck("INE_A", "AAA", "2025-11-01T10:00:00", "Investor Presentation Q2 FY26", "a2", scrip="500011"),
        _deck("INE_A", "AAA", "2026-05-01T10:00:00", "Investor Presentation Q4 FY26", "a4b", scrip="500011"),
        _deck("INE_A", "AAA", "2026-08-01T10:00:00", "Investor Presentation Q1 FY27", "a1b", scrip="500011"),
        _deck("INE_B", "BBB", "2026-01-10T10:00:00", "Investor Presentation Q3 FY26", "b1", scrip="500012"),
    ]
    held_rows = dc.build_rows(raw_decks, companies)
    miss = [
        # fills A's missing Q3FY26 gap
        _filing("gap", "AAA", "INE_A", "A Limited", "2026-02-04T10:00:00", "Investor Presentation Q3 FY26"),
        # twin of held b1 on NSE
        _filing("twin", "BBB", "INE_B", "B Limited", "2026-01-11T10:00:00", "Investor Presentation"),
        # both copies missing -> one group, NSE kept as fetch target
        _filing("tm_nse", "CCC", "INE_C", "C Limited", "2026-02-01T10:00:00", "Earnings Presentation Q1 FY27",
                url="https://nsearchives.example/c.pdf"),
        _filing("tm_bse", "CCC", "INE_C", "C Limited", "2026-02-02T10:00:00", "Earnings Presentation Q1 FY27",
                exchange="BSE", url="bse:abc.pdf"),
        # company we hold nothing of
        _filing("newco", "DDD", "INE_D", "D Limited", "2026-03-01T10:00:00", "Investor Presentation Q4 FY26"),
        # company held but quarter not a gap
        _filing("held_nongap", "AAA", "INE_A", "A Limited", "2026-08-05T10:00:00", "Investor Presentation Q1 FY27"),
        _filing("notp", "AAA", None, "A Limited", "2026-02-10T10:00:00", "Transcript of Investor conference call"),
        _filing("unclear", "DDD", None, "D Limited", "2026-04-01T10:00:00", "Outcome of Board Meeting"),
    ]
    cid_info, records, _, _ = dm.link_companies(companies, raw_decks, held_rows, miss)
    miss_recs, gap_map, gap_total, held_keys = dm.assign_status_and_order(records, held_rows, cid_info)
    bykey = {r["rec"]["key"]: r for r in miss_recs}
    assert gap_total == 1
    assert bykey["twin"]["status"] == "twin" and bykey["twin"]["twin_ref"] == "b1"
    assert bykey["tm_nse"]["status"] == bykey["tm_bse"]["status"] == "twin_missing"
    assert bykey["tm_nse"]["twin_group"] == bykey["tm_bse"]["twin_group"]
    assert bykey["tm_nse"]["keep"] == "yes" and bykey["tm_bse"]["keep"] == "no"
    assert bykey["tm_nse"]["fetch"] == "yes" and bykey["tm_bse"]["fetch"] == "no"
    assert bykey["notp"]["status"] == "not_presentation"
    assert bykey["unclear"]["status"] == "unclear"
    assert bykey["gap"]["status"] == "missing" and bykey["gap"]["fills_gap"] == "yes"
    assert bykey["newco"]["fills_gap"] == "no"
    # fetch order: gap filler first, then new-company presentations newest first, then held non-gap
    order = {k: int(bykey[k]["fetch_order"]) for k in ("gap", "newco", "tm_nse", "held_nongap")}
    assert order["gap"] == 1
    assert order["newco"] < order["held_nongap"]
    assert order["tm_nse"] < order["held_nongap"]
    assert order["newco"] < order["tm_nse"]  # 2026-03 newer than 2026-02
    # only one distinct gap filled by fetchable rows
    filled = {(r["_held_key"], dc.quarter_index(r["quarter"])) for r in miss_recs
              if r["fetch"] == "yes" and r["fills_gap"] == "yes"}
    assert len(filled) == 1


def test_symbol_conflict_leaves_company_empty_and_quarter_certain_no():
    companies = [
        _company("INE751R01014", "RAJPUTANA", "539090", "Rajputana Investment and Finance Ltd", ""),
    ]
    raw_decks = [
        _deck(None, "RAJPUTANA", "2025-08-10T10:00:00", "Investor Presentation Q1 FY26", "h1",
              exchange="NSE", company="Rajputana Biodiesel Limited", scrip=None),
    ]
    held_rows = dc.build_rows(raw_decks, companies)
    assert held_rows[0]["company_name"] == "" and held_rows[0]["isin"] == ""
    assert held_rows[0]["quarter"] == "Q1FY26" and held_rows[0]["quarter_certain"] == "no"
    miss = [
        _filing("m1", "RAJPUTANA", None, "Rajputana Biodiesel Limited", "2025-08-11T10:00:00",
                "Investor Presentation Q1 FY26", exchange="NSE"),
    ]
    cid_info, records, stats, _ = dm.link_companies(companies, raw_decks, held_rows, miss)
    held = next(r for r in records if r["src"] == "held")
    assert held["company_id"] == "" and held["company_name"] == ""
    assert "conflict" in held["open_reason"]
    miss_recs, _, _, _ = dm.assign_status_and_order(records, held_rows, cid_info)
    m = next(r for r in miss_recs if r["rec"]["key"] == "m1")
    assert m["company_id"] == "" and m["company_name"] == ""
    assert m["quarter_certain"] == "no"


def test_dec_year_company_missing_quarter_uses_catalogue_calendar_and_fills_gap():
    companies = [_company("INE_ABB", "ABBTEST", "500100", "ABB Test Limited", "Tech")]
    raw_decks = [
        _deck("INE_ABB", "ABBTEST", "2025-05-01T10:00:00",
              "Q1 Investor Presentation for the quarter ended March 31, 2025", "d1", scrip="500100"),
        _deck("INE_ABB", "ABBTEST", "2025-08-01T10:00:00",
              "Q2 Investor Presentation for the quarter ended June 30, 2025", "d2", scrip="500100"),
        _deck("INE_ABB", "ABBTEST", "2026-02-01T10:00:00",
              "Q4 Investor Presentation for the quarter ended December 31, 2025", "d4", scrip="500100"),
        _deck("INE_ABB", "ABBTEST", "2026-05-01T10:00:00",
              "Q1 Investor Presentation for the quarter ended March 31, 2026", "d5", scrip="500100"),
    ]
    held_rows = dc.build_rows(raw_decks, companies)
    assert {r["quarter"] for r in held_rows} == {"Q1CY25", "Q2CY25", "Q4CY25", "Q1CY26"}
    assert all(r["fiscal_calendar"] == "Dec" for r in held_rows)
    assert dm.quarter_fields("Investor Presentation for the quarter ended September 30, 2025",
                             "2025-11-01T10:00:00", "presentation", 12) == ("Q3CY25", "title", "yes")
    miss = [
        _filing("gap", "ABBTEST", "INE_ABB", "ABB Test Limited", "2025-11-01T10:00:00",
                "Investor Presentation for the quarter ended September 30, 2025"),
    ]
    cid_info, records, _, _ = dm.link_companies(companies, raw_decks, held_rows, miss)
    miss_recs, gap_map, gap_total, _ = dm.assign_status_and_order(records, held_rows, cid_info)
    m = next(r for r in miss_recs if r["rec"]["key"] == "gap")
    assert gap_total == 1
    assert m["quarter"] == "Q3CY25" and m["quarter_source"] == "title" and m["quarter_certain"] == "yes"
    assert m["fills_gap"] == "yes"
    assert dc.quarter_index("Q3CY25") in gap_map["INE_ABB"]


def test_download_target_and_browser_headers():
    assert dm.download_target("https://nsearchives.nseindia.in/corporate/x.pdf") == "https://nsearchives.nseindia.in/corporate/x.pdf"
    assert dm.download_target("bse:abc.pdf") == "https://www.bseindia.com/xml-data/corpfiling/AttachHis/abc.pdf"
    assert dm.download_target("") == ""
    h = dm.browser_headers("https://nsearchives.nseindia.in/corporate/x.pdf")
    assert "Mozilla" in h["User-Agent"] and h["Referer"].startswith("https://www.nseindia.com")
    hb = dm.browser_headers("https://www.bseindia.com/xml-data/corpfiling/AttachHis/abc.pdf")
    assert hb["Referer"].startswith("https://www.bseindia.com")


def test_fetch_try_stops_at_403_without_writing(monkeypatch, tmp_path):
    rows = [
        {"status": "missing", "fetch_order": 1, "rec": {"key": "k1", "url": "https://example.invalid/1.pdf"}},
        {"status": "missing", "fetch_order": 2, "rec": {"key": "k2", "url": "https://example.invalid/2.pdf"}},
    ]

    class Resp:
        status = 429
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def getcode(self): return 429
        def read(self): return b""

    calls = []
    def fake_urlopen(req, timeout=45):
        calls.append(req.full_url)
        raise dm.urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, None)
    monkeypatch.setattr(dm.urllib.request, "urlopen", fake_urlopen)
    log, stopped = dm.fetch_try(rows, 2, str(tmp_path))
    assert len(calls) == 1 and stopped[0] == 1 and stopped[2] == "429"
    assert log[0]["result"] == "refused_429"
    assert (tmp_path / "fetch_try_log.csv").exists()


def test_cli_writes_csv_and_links(tmp_path):
    companies = COMPANIES
    msi = {"built": "", "done_text": [], "decks": [
        _deck("INE1", "ALPHA", "2025-11-14T10:00:00", "Investor Presentation Q2 FY26", "h1"),
        _deck(None, "ONLY", "2026-01-11T10:00:00", "Investor Presentation", "h2", exchange="NSE",
              company="ONLY", scrip=None),
    ]}
    hp = {"built": "", "done_text": [], "decks": []}
    miss = [
        _filing("m1", "ALPHA", "INE1", "Alpha Limited", "2025-11-15T10:00:00", "Investor Presentation"),
        _filing("m2", "GAMMA", "INE3", "Gamma Limited", "2026-02-01T10:00:00", "Investor Presentation Q3 FY26"),
    ]
    (tmp_path / "msi.json").write_text(json.dumps(msi), encoding="utf-8")
    (tmp_path / "hp.json").write_text(json.dumps(hp), encoding="utf-8")
    (tmp_path / "miss.json").write_text(json.dumps(miss), encoding="utf-8")
    with open(tmp_path / "companies.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["isin", "nse_symbol", "bse_code", "company_name", "sector", "industry"])
        w.writeheader()
        w.writerows(companies)
    out = tmp_path / "out" / "missing.csv"
    links = tmp_path / "out" / "links.csv"
    args = [str(tmp_path / "miss.json"), str(tmp_path / "msi.json"), str(tmp_path / "hp.json"),
            str(tmp_path / "companies.csv"), str(out), "--links-out", str(links)]
    assert dm.main(args) == 0
    rows = list(csv.DictReader(out.open(encoding="utf-8", newline="")))
    assert len(rows) == 2 and list(rows[0].keys()) == dm.FIELDS
    assert {r["key"]: r["status"] for r in rows}["m1"] == "twin"
    assert {r["key"]: r["status"] for r in rows}["m2"] == "missing"
    lrows = list(csv.DictReader(links.open(encoding="utf-8", newline="")))
    assert any(r["src"] == "held" and r["open_reason"] for r in lrows)
