"""Tests for company-quarter coverage table and summary."""
import csv
import hashlib

from reality_engine.scripts import deck_catalogue as dc
from reality_engine.scripts import deck_fetch_missing as F
from reality_engine.scripts import deck_quarter_coverage as C


def _write_csv(path, fields, rows):
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def _cat_row(isin, sym, name, known_at, quarter):
    return {"sha256": hashlib.sha256((isin + known_at + quarter).encode()).hexdigest(),
            "group": "G" + isin[-3:], "exchange": "BSE", "symbol": sym, "isin": isin,
            "company_name": name, "known_at": known_at, "title": "Investor Presentation " + quarter,
            "kind": "results_presentation", "quarter": quarter, "quarter_source": "title",
            "quarter_certain": "yes"}


def test_coverage_statuses_summary_and_csv(tmp_path):
    # Four observed quarters + one gap for each of three companies.
    quarters = [("Q1FY25", "2024-08-01T10:00:00"), ("Q2FY25", "2024-11-01T10:00:00"),
                ("Q4FY25", "2025-05-01T10:00:00"), ("Q1FY26", "2025-08-01T10:00:00")]
    rows = []
    for isin, sym, name in (("INE1", "AAA", "Alpha Ltd"), ("INE2", "BBB", "Beta Ltd"),
                            ("INE3", "CCC", "Gamma Ltd")):
        for q, dt in quarters:
            rows.append(_cat_row(isin, sym, name, dt, q))
    cat_fields = list(rows[0].keys())
    _write_csv(tmp_path / "old.csv", cat_fields, rows)
    _write_csv(tmp_path / "v2.csv", cat_fields, rows)
    _write_csv(tmp_path / "companies.csv",
               ["isin", "nse_symbol", "bse_code", "company_name", "sector", "industry"],
               [{"isin": "INE1", "nse_symbol": "AAA", "bse_code": "500001", "company_name": "Alpha Ltd", "sector": "Tech", "industry": ""},
                {"isin": "INE2", "nse_symbol": "BBB", "bse_code": "500002", "company_name": "Beta Ltd", "sector": "Tech", "industry": ""},
                {"isin": "INE3", "nse_symbol": "CCC", "bse_code": "500003", "company_name": "Gamma Ltd", "sector": "Tech", "industry": ""}])
    miss = [
        {"key": "BSE:a1", "exchange": "BSE", "symbol": "AAA", "isin": "INE1", "company_isin": "INE1",
         "company_name": "Alpha Ltd", "known_at": "2025-02-01T10:00:00", "title": "IP Q3FY25",
         "fetch": "yes", "quarter": "Q3FY25", "url": "bse:a1.pdf"},
        {"key": "BSE:b1", "exchange": "BSE", "symbol": "BBB", "isin": "INE2", "company_isin": "INE2",
         "company_name": "Beta Ltd", "known_at": "2025-02-02T10:00:00", "title": "IP Q3FY25",
         "fetch": "yes", "quarter": "Q3FY25", "url": "bse:b1.pdf"},
        {"key": "BSE:c1", "exchange": "BSE", "symbol": "CCC", "isin": "INE3", "company_isin": "INE3",
         "company_name": "Gamma Ltd", "known_at": "2025-02-03T10:00:00", "title": "Press Release",
         "fetch": "yes", "quarter": "Q3FY25", "url": "bse:c1.pdf"},
    ]
    # company row has more columns in real file; coverage only needs fetch/quarter/company_isin
    _write_csv(tmp_path / "missing.csv", list(miss[0].keys()), miss)
    lp = tmp_path / "ledger.db"
    led = F.Ledger(str(lp))
    for r in miss:
        led.ensure_item({"key": r["key"], "url": r["url"], "exchange": "BSE", "fetch_order": 1,
                         "known_at": r["known_at"], "title": r["title"], "company_name": r["company_name"]})
    led.update("BSE:a1", result="uploaded", sha256="a" * 64, slide_like="yes", bytes=100, pages=10)
    led.update("BSE:c1", result="skipped_title", reason="press_release")
    # Beta b1 stays pending ('')
    out = tmp_path / "coverage.csv"
    summ = tmp_path / "summary.txt"
    table, summary, stats = C.coverage(str(tmp_path / "v2.csv"), str(tmp_path / "old.csv"),
                                       str(tmp_path / "missing.csv"), str(lp),
                                       str(tmp_path / "companies.csv"), str(out), str(summ))
    assert stats["old_total"] == 3
    assert stats["old_status"] == {"fetched": 1, "still_missing": 1, "no_presentation_found": 1}
    assert len(table) == 15  # 3 companies x 4 held quarters = 12 plus 3 gap pairs = 15
    by = {(r["company_key"], r["quarter"]): r for r in table}
    assert by[("INE1", "Q3FY25")]["status"] == "fetched"
    assert by[("INE2", "Q3FY25")]["status"] == "still_missing"
    assert by[("INE3", "Q3FY25")]["status"] == "no_presentation_found"
    assert by[("INE1", "Q1FY25")]["status"] == "held"
    lines = summ.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) <= 40 and len(summary) <= 40
    assert any("Original" in x and "3 total; filled=1" in x for x in lines)
    got = list(csv.DictReader(out.open(encoding="utf-8", newline="")))
    assert list(got[0].keys()) == C.FIELDS


def test_coverage_dec_calendar_normalizes_missing_and_baseline_rows(tmp_path):
    companies = [{"isin": "INE_ABB", "nse_symbol": "ABBTEST", "bse_code": "500100",
                  "company_name": "ABB Test Limited", "sector": "Tech", "industry": ""}]
    fields = ["sha256", "group", "exchange", "symbol", "isin", "company_name", "known_at",
              "title", "kind", "quarter", "quarter_source", "quarter_certain", "fiscal_calendar"]
    dec_rows = [
        ("d1", "2025-05-01T10:00:00", "Q1 Investor Presentation for the quarter ended March 31, 2025",
         "Q1CY25", "Q4FY25"),
        ("d2", "2025-08-01T10:00:00", "Q2 Investor Presentation for the quarter ended June 30, 2025",
         "Q2CY25", "Q1FY26"),
        ("d4", "2026-02-01T10:00:00", "Q4 Investor Presentation for the quarter ended December 31, 2025",
         "Q4CY25", "Q3FY26"),
        ("d5", "2026-05-01T10:00:00", "Q1 Investor Presentation for the quarter ended March 31, 2026",
         "Q1CY26", "Q4FY26"),
    ]
    v2_rows = []
    old_rows = []
    for sha, dt, title, cyq, oldq in dec_rows:
        base = {"sha256": sha, "group": "G1", "exchange": "BSE", "symbol": "ABBTEST",
                "isin": "INE_ABB", "company_name": "ABB Test Limited", "known_at": dt,
                "title": title, "kind": "results_presentation", "quarter_source": "title",
                "quarter_certain": "yes", "fiscal_calendar": "Dec"}
        v2_rows.append({**base, "quarter": cyq})
        old_rows.append({**base, "quarter": oldq, "fiscal_calendar": ""})
    _write_csv(tmp_path / "v2.csv", fields, v2_rows)
    _write_csv(tmp_path / "old.csv", fields, old_rows)
    _write_csv(tmp_path / "companies.csv",
               ["isin", "nse_symbol", "bse_code", "company_name", "sector", "industry"], companies)
    miss = [
        {"key": "BSE:gap", "exchange": "BSE", "symbol": "ABBTEST", "isin": "INE_ABB",
         "company_isin": "INE_ABB", "company_name": "ABB Test Limited",
         # deliberately stale Mar-calendar label like an old missing CSV
         "known_at": "2025-11-01T10:00:00", "quarter": "Q2FY26",
         "title": "Investor Presentation for the quarter ended September 30, 2025",
         "fetch": "yes", "url": "bse:gap.pdf"},
    ]
    _write_csv(tmp_path / "missing.csv", list(miss[0].keys()), miss)
    lp = tmp_path / "ledger.db"
    led = F.Ledger(str(lp))
    led.ensure_item({"key": "BSE:gap", "url": "bse:gap.pdf", "exchange": "BSE", "fetch_order": 1,
                     "known_at": miss[0]["known_at"], "title": miss[0]["title"],
                     "company_name": "ABB Test Limited"})
    led.update("BSE:gap", result="uploaded", sha256="x" * 64, slide_like="yes", bytes=100, pages=10)
    table, summary, stats = C.coverage(
        str(tmp_path / "v2.csv"), str(tmp_path / "old.csv"), str(tmp_path / "missing.csv"),
        str(lp), str(tmp_path / "companies.csv"), str(tmp_path / "out.csv"))
    assert stats["old_total"] == stats["v2_total"] == 1
    gap = [r for r in table if r["old_2099_gap"] == 1 and r["v2_gap"] == 1]
    assert len(gap) == 1
    assert gap[0]["quarter_index"] == dc.quarter_index("Q3CY25")
    assert gap[0]["status"] == "fetched"
    assert gap[0]["fetched_uploaded"] == 1


def test_coverage_uses_shared_calendar_labels_june_december_and_reconciles_rows(tmp_path):
    companies = [
        {"isin": "INE_DEC", "nse_symbol": "DECTEST", "bse_code": "500201",
         "company_name": "Dec Test Limited", "sector": "Tech", "industry": ""},
        {"isin": "INE_JUN", "nse_symbol": "JUNTEST", "bse_code": "500202",
         "company_name": "Jun Test Limited", "sector": "Tech", "industry": ""},
    ]
    fields = ["sha256", "group", "exchange", "symbol", "isin", "company_name", "known_at",
              "title", "kind", "quarter", "quarter_source", "quarter_certain", "fiscal_calendar"]
    v2_rows = []
    dec = [
        ("d1", "2025-05-01T10:00:00", "Q1 Investor Presentation for the quarter ended March 31, 2025", "Q1CY25"),
        ("d2", "2025-08-01T10:00:00", "Q2 Investor Presentation for the quarter ended June 30, 2025", "Q2CY25"),
        ("d4", "2026-02-01T10:00:00", "Q4 Investor Presentation for the quarter ended December 31, 2025", "Q4CY25"),
        ("d5", "2026-05-01T10:00:00", "Q1 Investor Presentation for the quarter ended March 31, 2026", "Q1CY26"),
    ]
    for sha, dt, title, q in dec:
        v2_rows.append({"sha256": sha, "group": "G1", "exchange": "BSE", "symbol": "DECTEST",
                        "isin": "INE_DEC", "company_name": "Dec Test Limited", "known_at": dt,
                        "title": title, "kind": "results_presentation", "quarter": q,
                        "quarter_source": "title", "quarter_certain": "yes", "fiscal_calendar": "Dec"})
    v2_rows.append({"sha256": "j1", "group": "G2", "exchange": "BSE", "symbol": "JUNTEST",
                    "isin": "INE_JUN", "company_name": "Jun Test Limited",
                    "known_at": "2025-11-01T10:00:00",
                    "title": "Q1 Investor Presentation for the quarter ended September 30, 2025",
                    "kind": "results_presentation", "quarter": "Q1FY26", "quarter_source": "title",
                    "quarter_certain": "yes", "fiscal_calendar": "Jun"})
    _write_csv(tmp_path / "v2.csv", fields, v2_rows)
    _write_csv(tmp_path / "companies.csv",
               ["isin", "nse_symbol", "bse_code", "company_name", "sector", "industry"], companies)
    miss = [
        # June-year company, December filing, stale Mar-calendar quarter label in CSV
        {"key": "BSE:jun1", "exchange": "BSE", "symbol": "JUNTEST", "isin": "INE_JUN",
         "company_isin": "INE_JUN", "company_name": "Jun Test Limited",
         "known_at": "2026-02-01T10:00:00", "quarter": "Q3FY26",
         "title": "Investor Presentation for the quarter ended December 31, 2025",
         "fetch": "yes", "url": "bse:jun1.pdf"},
        # unmappable row must be listed with a reason, not silently dropped
        {"key": "BSE:bad", "exchange": "BSE", "symbol": "UNKNOWN", "isin": "",
         "company_isin": "", "company_name": "", "known_at": "2026-02-01T10:00:00",
         "quarter": "Q1FY26", "title": "Investor Presentation", "fetch": "yes", "url": "bse:bad.pdf"},
    ]
    _write_csv(tmp_path / "missing.csv", list(miss[0].keys()), miss)
    lp = tmp_path / "ledger.db"
    F.Ledger(str(lp))
    out = tmp_path / "coverage.csv"
    table, summary, stats = C.coverage(
        str(tmp_path / "v2.csv"), str(tmp_path / "no_baseline.csv"), str(tmp_path / "missing.csv"),
        str(lp), str(tmp_path / "companies.csv"), str(out))
    by = {(r["company_key"], r["quarter"]): r for r in table}
    # Dec calendar label preserved (not turned into Q3FY25)
    assert ("INE_DEC", "Q3CY25") in by
    assert by[("INE_DEC", "Q3CY25")]["v2_gap"] == 1
    # June-year December filing present, labelled Q2FY26, pending row counted
    assert ("INE_JUN", "Q2FY26") in by
    assert by[("INE_JUN", "Q2FY26")]["status"] == "still_missing"
    assert by[("INE_JUN", "Q2FY26")]["pending_rows"] == 1
    # reconciliation: rows in = rows out + rows listed with a reason
    assert stats["rows_in"] == stats["rows_out"] + stats["unmapped_rows"]
    assert stats["unmapped_rows"] == 1
    side = list(csv.DictReader((tmp_path / "coverage.csv.unmapped.csv").open(encoding="utf-8", newline="")))
    assert len(side) == 1 and side[0]["key"] == "BSE:bad" and side[0]["reason"]
