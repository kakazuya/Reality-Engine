"""Tests for the held investor-presentation catalogue (title/metadata rules only)."""

import csv
import datetime
import json
import os

import pytest

from reality_engine.scripts import deck_catalogue as C


@pytest.mark.parametrize("title,expected", [
    ("Announcement under Regulation 30 (LODR)-Investor Presentation | Investor Presentation Q2 FY26", "Q2FY26"),
    ("Investor Presentation Q1 FY 2025-26", "Q1FY26"),
    ("Investor Presentation Q1 FY''27", "Q1FY27"),
    ("Investor Presentation Q1 FY 2025 26", "Q1FY26"),
    ("Investor Presentation on Financial Results for the quarter and half year ended September 30, 2025", "Q2FY26"),
    ("Presentation for the quarter ended 31st December 2025", "Q3FY26"),
    ("Investor Presentation for the quarter ended on 30-06-2022", "Q1FY23"),
    ("Financial results for nine months ended 31.12.2024", "Q3FY25"),
    ("Q4 & FY 2025-26 Earnings Presentation", "Q4FY26"),
    ("Q1FY2027", "Q1FY27"),
    ("Investor Presentation Q1CY2026 Results", "Q4FY26"),
    ("Investor Presentation Q2 and Half year CY 2021 Results", "Q1FY22"),
    ("Rain Industries - Third Quarter ended September 30, 2024", "Q2FY25"),
    ("Investor Presentation Q1 & 9M F24", "Q1FY24"),
    ("Investor Presentation FY 2020-21 (9M)", "Q3FY21"),
    ("Investor Presentation Q4 results for period ended March 31, 2025", "Q4FY25"),
    ("Investor Presentation for Q2 ended 30.09.2023", "Q2FY24"),
    ("Copy of Investor Presentation for the quarter ended 30-Sep-23", "Q2FY24"),
    ("Investor Presentation stating key highlights of H1FY26 performance", "Q2FY26"),
    ("Investor Presentation - Q42025-26", "Q4FY26"),
    ("REVISED INVESTORS PRESENTATION ON AUDITED FINANCIAL RESULTS FOR QUARTER/F.Y. ENDED 31ST MARCH, 2022", "Q4FY22"),
    ("Investor Presentation for Q3&9MFY26", "Q3FY26"),
])
def test_parse_quarter_title(title, expected):
    q, src, _ = C.parse_quarter_title(title)
    assert q == expected
    if expected:
        assert src == "title"


@pytest.mark.parametrize("date,expected", [
    ("2026-01-15T10:00:00", "Q3FY26"),
    ("2026-04-20T10:00:00", "Q4FY26"),
    ("2026-07-15T10:00:00", "Q1FY27"),
    ("2025-11-14T10:00:00", "Q2FY26"),
    ("2021-02-10T10:00:00", "Q3FY21"),
])
def test_filing_quarter_bands(date, expected):
    assert C.filing_quarter(date) == expected


@pytest.mark.parametrize("title,expected", [
    ("Announcement under Regulation 30 (LODR)-Investor Presentation | Investor Presentation", "unclear"),
    ("Announcement under Regulation 30 (LODR)-Investor Presentation | Earnings Presentation Q1FY26", "results_presentation"),
    ("Investor Presentation on Financial Results for the quarter and year ended March 31, 2026", "results_presentation"),
    ("Investor Presentation for Earning Conference Call scheduled on 14.08.2025", "results_presentation"),
    ("Investor Presentation to be made in the Investor Call (Video Conference Group Call)", "results_presentation"),
    ("Roadshow Investor Presentation", "conference_or_roadshow"),
    ("Investor Meet & Presentation", "conference_or_roadshow"),
    ("Investor Presentation for the Investors/Analysts Conference scheduled to be held in USA", "conference_or_roadshow"),
    ("Corporate Presentation", "company_profile"),
    ("Presentation made to Shareholders at the 49th Annual General Meeting", "company_profile"),
    ("Transcript of Investor conference call", "not_presentation"),
    ("Audio recording link of Q1-FY24 earnings call", "not_presentation"),
    ("Copy of publication of Un-audited Financial Result in newspaper", "not_presentation"),
    ("Intimation of schedule of Analysts/Investor Meet", "not_presentation"),
    ("Intimation is enclosed.", "not_presentation"),
    ("Pursuant to Reg 30, further to our intimation about schedule of Analyst / Investor meet "
     "with senior management today, we are enclosing herewith ....", "conference_or_roadshow"),
    ("Investor Presentation - Q42025-26", "results_presentation"),
    ("Press Release for Unaudited Financial Results for quarter ended June 30, 2026", "not_presentation"),
    ("Press Release and Investor Presenation - Unaudited Financial Results for quarter ended 30th June, 2023",
     "results_presentation"),
    ("Pursuant to Regulation 30, please be informed that the following interactions have been scheduled to be held, ....",
     "conference_or_roadshow"),
    ("Investors/Analysts' Presentation", "unclear"),
    ("Investor Presentation | Some Company Limited has informed the Exchange about Investor Presentation", "unclear"),
])
def test_classify_kind(title, expected):
    assert C.classify_kind(title) == expected


def _company(isin, sym, code, name, sector):
    return {"isin": isin, "nse_symbol": sym, "bse_code": code, "company_name": name,
            "sector": sector, "industry": ""}


def _deck(isin="INE1", symbol="AAA", scrip="500001", exchange="BSE", date="2025-11-14T10:00:00",
          title="Investor Presentation", company="Announcement under Regulation 30 (LODR)-Investor Presentation",
          sha="s1", size=1000, filings=None):
    return {"key": exchange + ":" + sha, "exchange": exchange, "source_id": sha, "symbol": symbol,
            "scrip": scrip if exchange == "BSE" else None, "isin": isin, "isin_source": None,
            "company": company, "known_at": date, "title": title, "url": None, "sha256": sha,
            "drive": "x/y.pdf", "size": size, "filings": filings or []}


COMPANIES = [
    _company("INE1", "AAA", "500001", "Alpha Ltd", "Tech"),
    _company("INE2", "BBB", "500002", "Beta Ltd", "Auto"),
]


def test_calendar_year_company_gets_own_quarter_labels_and_filing_band():
    companies = [
        _company("INE_VBL", "VBLTEST", "500101", "Varun Test Limited", "FMCG"),
        _company("INE_STD", "STDTEST", "500102", "Standard Test Limited", "Auto"),
    ]
    decks = [
        _deck(isin="INE_VBL", symbol="VBLTEST", scrip="500101", sha="v1", date="2026-02-03T10:00:00",
              title="Presentation on Audited Financial Results (Standalone and Consolidated) for the Quarter and Financial Year ended December 31, 2025"),
        _deck(isin="INE_VBL", symbol="VBLTEST", scrip="500101", sha="v2", date="2025-10-29T10:00:00",
              title="Investor Presentation on Financial Results"),
        _deck(isin="INE_VBL", symbol="VBLTEST", scrip="500101", sha="v3", date="2026-04-27T10:00:00",
              title="Presentation on Unaudited Financial Results for the Quarter ended March 31, 2026"),
        _deck(isin="INE_STD", symbol="STDTEST", scrip="500102", sha="s1", date="2025-08-01T10:00:00",
              title="Investor Presentation for the quarter ended June 30, 2025"),
    ]
    rows = {r["sha256"]: r for r in C.build_rows(decks, companies)}
    assert (rows["v1"]["quarter"], rows["v1"]["quarter_source"], rows["v1"]["quarter_certain"],
            rows["v1"]["fiscal_calendar"]) == ("Q4CY25", "title", "yes", "Dec")
    assert (rows["v2"]["quarter"], rows["v2"]["quarter_source"], rows["v2"]["quarter_certain"]) == (
        "Q3CY25", "filing_date", "no")
    assert (rows["v3"]["quarter"], rows["v3"]["quarter_certain"]) == ("Q1CY26", "yes")
    assert (rows["s1"]["quarter"], rows["s1"]["fiscal_calendar"]) == ("Q1FY26", "Mar")
    assert C.valid_quarter("Q4CY25") and C.quarter_index("Q1CY26") == C.quarter_index("Q4CY25") + 1


def test_doubtful_calendar_becomes_not_certain_and_ambiguous_transition_is_per_period():
    companies = [
        _company("INE_DBT", "DBTTEST", "500103", "Doubtful Test Limited", "Auto"),
        _company("INE_TR", "TRTEST", "500104", "Transition Test Limited", "Cement"),
    ]
    decks = [
        _deck(isin="INE_DBT", symbol="DBTTEST", scrip="500103", sha="d1", date="2025-05-01T10:00:00",
              title="Investor Presentation for the quarter and year ended March 31, 2025"),
        _deck(isin="INE_DBT", symbol="DBTTEST", scrip="500103", sha="d2", date="2025-08-01T10:00:00",
              title="Investor Presentation for the quarter and year ended 30th June, 2025"),
        _deck(isin="INE_TR", symbol="TRTEST", scrip="500104", sha="t1", date="2021-10-26T10:00:00",
              title="Investor Presentation for the quarter and nine months ended 30th September, 2021"),
        _deck(isin="INE_TR", symbol="TRTEST", scrip="500104", sha="t2", date="2022-02-17T10:00:00",
              title="Investor Presentation for the Quarter and Year ended December 31, 2021"),
        _deck(isin="INE_TR", symbol="TRTEST", scrip="500104", sha="t3", date="2023-11-01T10:00:00",
              title="Investor Presentation for the quarter and half year ended 30th September, 2023"),
    ]
    rows = {r["sha256"]: r for r in C.build_rows(decks, companies)}
    assert rows["d1"]["quarter_certain"] == "no" and rows["d2"]["quarter_certain"] == "no"
    assert rows["t1"]["quarter"] == "Q3CY21" and rows["t1"]["fiscal_calendar"] == "Dec"
    assert rows["t2"]["quarter"] == "Q4CY21" and rows["t2"]["fiscal_calendar"] == "Dec"
    assert rows["t3"]["quarter"] == "Q2FY24" and rows["t3"]["fiscal_calendar"] == "Mar"


def test_general_meeting_and_roadshow_do_not_take_filing_date_quarter():
    decks = [
        _deck(sha="p1", date="2026-09-29T10:00:00",
              title="Please find enclosed herewith presentation made to the shareholders at 21st Annual General Meeting of the Company."),
        _deck(sha="p2", date="2025-08-01T10:00:00",
              title="Investor Presentation for Analyst / Investor Meet scheduled to be held tomorrow"),
        _deck(sha="p3", date="2025-11-01T10:00:00", title="Investor Presentation Q2 FY26"),
    ]
    rows = {r["sha256"]: r for r in C.build_rows(decks, COMPANIES)}
    for key in ("p1", "p2"):
        assert rows[key]["quarter"] == "" and rows[key]["quarter_source"] == "unclear"
        assert rows[key]["quarter_certain"] == "no"
    assert rows["p3"]["quarter"] == "Q2FY26" and rows["p3"]["kind"] == "results_presentation"


def test_replaces_links_revision_to_older_same_company_and_quarter():
    decks = [
        _deck(isin="INE1", symbol="AAA", sha="orig", date="2022-05-09T10:00:00",
              title="Please find attached herewith Q4FY22 Results presentation of the Company for your records."),
        _deck(isin="INE1", symbol="AAA", sha="rev", date="2022-06-07T10:00:00",
              title="Please find attached herewith revised Q4FY22 Results presentation of the Company for your records."),
        _deck(isin="INE1", symbol="AAA", sha="other", date="2022-08-09T10:00:00",
              title="Please find attached herewith revised Q1FY23 Results presentation."),
    ]
    rows = C.build_rows(decks, COMPANIES)
    C.assign_replaces(rows)
    by = {r["sha256"]: r for r in rows}
    assert by["rev"]["replaces"] == "orig"
    assert by["orig"]["replaces"] == "" and by["other"]["replaces"] == ""
    assert len(rows) == 3  # older row is never dropped


def test_duplicate_guard_separates_currency_subsidiary_and_language_but_keeps_revisions():
    decks = [
        _deck(isin="INE1", symbol="AAA", sha="z_usd", date="2023-08-04T10:00:00",
              title="Business update (in US Dollars) of Zuno General Insurance Limited, a wholly owned subsidiary of the Company."),
        _deck(isin="INE1", symbol="AAA", sha="z_inr", date="2023-08-04T10:00:00",
              title="Business update (in INR) of Zuno General Insurance Limited, a wholly owned subsidiary of the Company."),
        _deck(isin="INE1", symbol="AAA", sha="t_usd", date="2023-08-04T10:00:00",
              title="Business update (in US Dollars) for Edelweiss Tokio Life Insurance Company Limited, a subsidiary of the Company."),
        _deck(isin="INE1", symbol="AAA", sha="t_inr", date="2023-08-04T10:00:00",
              title="Business update (in INR) of Edelweiss Tokio Life Insurance Company Limited, a subsidiary of the Company."),
        _deck(isin="INE1", symbol="AAA", sha="hi", date="2023-09-01T10:00:00",
              title="Investor Presentation (Hindi) for Q1FY24"),
        _deck(isin="INE1", symbol="AAA", sha="en", date="2023-09-01T10:00:00",
              title="Investor Presentation (English) for Q1FY24"),
        _deck(isin="INE1", symbol="AAA", sha="base", date="2023-10-01T10:00:00",
              title="Investor Presentation for Q2FY24"),
        _deck(isin="INE1", symbol="AAA", sha="upd", date="2023-10-03T10:00:00",
              title="Revised Investor Presentation for Q2FY24"),
    ]
    rows = C.build_rows(decks, COMPANIES)
    C.assign_groups(rows)
    by = {r["sha256"]: r for r in rows}
    assert len({by[k]["group"] for k in ("z_usd", "z_inr", "t_usd", "t_inr")}) == 4
    assert all(by[k]["duplicate"] == "no" for k in ("z_usd", "z_inr", "t_usd", "t_inr"))
    assert by["hi"]["group"] != by["en"]["group"]
    assert by["base"]["group"] == by["upd"]["group"] and by["base"]["duplicate"] == "yes"


def test_company_comes_from_isin_join_not_symbol_or_filing_text():
    decks = [
        _deck(isin="INE1", symbol="AAA", title="Investor Presentation"),
        # same symbol, different ISIN: must be the other company
        _deck(isin="INE2", symbol="AAA", scrip="500001", title="Investor Presentation", sha="s2"),
        # stale ISIN resolved uniquely by scrip/symbol to master, original kept
        _deck(isin="INEOLD", symbol="AAA", scrip="500001", title="Investor Presentation", sha="s3"),
        # missing ISIN resolved by unique NSE symbol
        _deck(isin=None, symbol="AAA", scrip=None, exchange="NSE", title="Investor Presentation", sha="s4"),
        # missing ISIN not in master: reported NSE name, blank ISIN
        _deck(isin=None, symbol="ZZZ", scrip=None, exchange="NSE", company="Zeta Ltd",
              title="Investor Presentation", sha="s5"),
    ]
    rows = C.build_rows(decks, COMPANIES)
    assert [(r["company_name"], r["sector"], r["isin"]) for r in rows[:2]] == [
        ("Alpha Ltd", "Tech", "INE1"), ("Beta Ltd", "Auto", "INE2")]
    assert rows[2]["isin"] == "INE1" and rows[2]["isin_filed"] == "INEOLD"
    assert rows[2]["_isin_status"] == "old_isin_by_scrip"
    assert rows[3]["isin"] == "INE1" and rows[3]["_isin_status"] == "resolved_by_symbol"
    # symbol not in master: leave company empty (unlinked), never guess
    assert rows[4]["isin"] == "" and rows[4]["company_name"] == "" and rows[4]["sector"] == ""
    assert rows[4]["_isin_status"] != "resolved_by_symbol"


def test_symbol_scrip_lookup_requires_unique_and_name_agreement_else_company_empty_certain_no():
    companies = COMPANIES + [
        _company("INE_DUP1", "DUP", "500010", "Dup One Limited", "Tech"),
        _company("INE_DUP2", "DUP", "500011", "Dup Two Limited", "Tech"),
    ]
    decks = [
        # reused symbol, real company name differs from master: leave company empty
        _deck(isin=None, symbol="AAA", scrip=None, exchange="NSE", company="Wrong Name Limited",
              title="Investor Presentation Q1 FY26", sha="u1"),
        # same reused symbol, name agrees: resolve
        _deck(isin=None, symbol="AAA", scrip=None, exchange="NSE", company="Alpha Ltd",
              title="Investor Presentation Q1 FY26", sha="u2"),
        # ambiguous symbol, name agrees with exactly one master row: resolve
        _deck(isin=None, symbol="DUP", scrip=None, exchange="NSE", company="Dup Two Limited",
              title="Investor Presentation Q1 FY26", sha="u3"),
        # ambiguous symbol without usable company name: leave empty
        _deck(isin=None, symbol="DUP", scrip=None, exchange="NSE", company="DUP",
              title="Investor Presentation Q1 FY26", sha="u4"),
        # unique BSE scrip with category text (no real company name): resolves
        _deck(isin="INEOLD", symbol="AAA", scrip="500011", exchange="BSE",
              company="Announcement under Regulation 30 (LODR)-Investor Presentation",
              title="Investor Presentation Q1 FY26", sha="u5"),
    ]
    bysha = {r["sha256"]: r for r in C.build_rows(decks, companies)}
    assert bysha["u1"]["company_name"] == "" and bysha["u1"]["isin"] == "" and bysha["u1"]["sector"] == ""
    assert bysha["u1"]["_isin_status"] == "name_mismatch_symbol"
    assert bysha["u1"]["quarter"] == "Q1FY26" and bysha["u1"]["quarter_certain"] == "no"
    assert bysha["u2"]["isin"] == "INE1" and bysha["u2"]["company_name"] == "Alpha Ltd"
    assert bysha["u2"]["_isin_status"] == "resolved_by_symbol"
    assert bysha["u3"]["isin"] == "INE_DUP2" and bysha["u3"]["company_name"] == "Dup Two Limited"
    assert bysha["u4"]["_isin_status"] == "ambiguous_symbol" and bysha["u4"]["company_name"] == ""
    assert bysha["u4"]["quarter_certain"] == "no"
    assert bysha["u5"]["isin"] == "INE_DUP2" and bysha["u5"]["_isin_status"] == "old_isin_by_scrip"


def test_quarter_source_filing_date_is_never_certain_and_future_title_typo_falls_back():
    decks = [
        _deck(sha="a", date="2025-11-14T10:00:00", title="Investor Presentation"),
        _deck(sha="b", date="2025-11-14T10:00:00", title="Investor Presentation Q2 FY26"),
        _deck(sha="c", date="2025-11-14T10:00:00", title="Transcript of Investor conference call"),
        # impossible future quarter in title: fall back to filing-date quarter, not certain
        _deck(sha="d", date="2024-02-14T10:00:00", title="Investor Presentation for quarter ended December 31, 2024"),
        # malformed FY range falls back to filing date with quarter number retained
        _deck(sha="e", date="2025-11-14T10:00:00", title="Investor Presentation Q2 FY 2025-25"),
    ]
    rows = C.build_rows(decks, COMPANIES)
    assert (rows[0]["quarter"], rows[0]["quarter_source"], rows[0]["quarter_certain"]) == (
        "Q2FY26", "filing_date", "no")
    assert (rows[1]["quarter"], rows[1]["quarter_source"], rows[1]["quarter_certain"]) == (
        "Q2FY26", "title", "yes")
    assert (rows[2]["quarter"], rows[2]["quarter_source"], rows[2]["quarter_certain"]) == (
        "", "unclear", "no")
    assert (rows[3]["quarter"], rows[3]["quarter_source"], rows[3]["quarter_certain"]) == (
        "Q3FY24", "filing_date", "no")
    assert (rows[4]["quarter"], rows[4]["quarter_source"], rows[4]["quarter_certain"]) == (
        "Q2FY26", "filing_date", "no")


def test_group_marks_likely_duplicates_and_never_drops_rows():
    decks = [
        _deck(sha="a", date="2025-11-14T10:00:00", title="Investor Presentation"),
        _deck(sha="b", date="2025-11-16T10:00:00", title="Revised Investor Presentation"),
        _deck(sha="c", date="2025-11-21T10:00:00", title="Investor Presentation"),  # 7 days later
        _deck(sha="d", date="2025-11-14T10:00:00", title="Earnings Presentation Q1FY26"),
        _deck(sha="e", date="2025-11-14T10:00:00", title="Earnings Presentation Q2FY26"),
        _deck(isin="INE2", symbol="BBB", scrip="500002", sha="f",
              date="2025-11-14T10:00:00", title="Investor Presentation"),
    ]
    rows = C.build_rows(decks, COMPANIES)
    C.assign_groups(rows)
    assert len(rows) == 6  # nothing dropped
    bysha = {r["sha256"]: r for r in rows}
    assert bysha["a"]["group"] == bysha["b"]["group"] and bysha["a"]["duplicate"] == "yes"
    assert bysha["b"]["duplicate"] == "yes"
    assert bysha["c"]["duplicate"] == "no"
    assert bysha["d"]["group"] != bysha["e"]["group"]  # different title quarters
    assert bysha["a"]["group"] != bysha["f"]["group"]  # different company


def test_group_can_join_versions_filed_on_two_exchanges():
    decks = [
        _deck(sha="a", exchange="BSE", isin="INE1", symbol="AAA", scrip="500001",
              date="2025-11-14T10:00:00", title="Investor Presentation Q2 FY26"),
        _deck(sha="b", exchange="NSE", isin="INE1", symbol="AAA", scrip=None,
              date="2025-11-15T10:00:00", title="Investor Presentation Q2 FY26"),
    ]
    rows = C.build_rows(decks, COMPANIES)
    C.assign_groups(rows)
    assert rows[0]["group"] == rows[1]["group"] and rows[0]["duplicate"] == "yes"


def test_order_multi_quarter_companies_first_newest_first_and_not_presentations_last():
    decks = [
        _deck(sha="a1", isin="INE1", symbol="AAA", date="2025-08-01T10:00:00", title="Investor Presentation Q1 FY26"),
        _deck(sha="a2", isin="INE1", symbol="AAA", date="2025-11-01T10:00:00", title="Investor Presentation Q2 FY26"),
        _deck(sha="a3", isin="INE1", symbol="AAA", date="2024-08-01T10:00:00", title="Investor Presentation Q1 FY25"),
        _deck(sha="b1", isin="INE2", symbol="BBB", scrip="500002", date="2026-08-01T10:00:00",
              title="Investor Presentation Q1 FY27"),
        _deck(sha="b2", isin="INE2", symbol="BBB", scrip="500002", date="2026-08-02T10:00:00",
              title="Transcript of Investor conference call"),
    ]
    rows = C.build_rows(decks, COMPANIES)
    C.assign_groups(rows)
    C.assign_order(rows)
    bysha = {r["sha256"]: r for r in rows}
    # multi-quarter Alpha (3 consecutive) comes before single-quarter Beta even though Beta is newer
    assert bysha["a2"]["order"] < bysha["a1"]["order"] < bysha["a3"]["order"] < bysha["b1"]["order"]
    # non-presentation is last
    assert bysha["b2"]["order"] == 5


def test_gap_stats_counts_regular_filers_and_missing_quarters():
    decks = [
        _deck(sha="1", isin="INE1", symbol="AAA", date="2025-08-01T10:00:00", title="Investor Presentation Q1 FY26"),
        _deck(sha="2", isin="INE1", symbol="AAA", date="2025-11-01T10:00:00", title="Investor Presentation Q2 FY26"),
        _deck(sha="3", isin="INE1", symbol="AAA", date="2026-02-01T10:00:00", title="Investor Presentation Q3 FY26"),
        _deck(sha="4", isin="INE1", symbol="AAA", date="2025-05-01T10:00:00", title="Investor Presentation Q4 FY25"),
        # gap: no Q4FY26, then Q1FY27 -> regular (5 observed in span 6, density .83), one gap
        _deck(sha="5", isin="INE1", symbol="AAA", date="2026-08-01T10:00:00", title="Investor Presentation Q1 FY27"),
        _deck(sha="6", isin="INE2", symbol="BBB", scrip="500002", date="2026-08-01T10:00:00",
              title="Investor Presentation Q1 FY27"),
    ]
    rows = C.build_rows(decks, COMPANIES)
    stats = C.gap_stats(rows)
    assert stats["regular"] == 1 and stats["with_gaps"] == 1 and stats["missing_total"] == 1
    assert any(g["fy"] == "FY26" and g["missing"] == 1 for g in stats["gaps_by_fy"])
    assert [y["year"] for y in stats["years"]] == ["2025", "2026"]


def test_cli_writes_catalogue_and_reproducible_sample(tmp_path):
    msi = {"built": "", "done_text": [], "decks": [
        _deck(sha="a", date="2025-11-14T10:00:00", title="Investor Presentation"),
        _deck(sha="b", date="2025-11-16T10:00:00", title="Revised Investor Presentation"),
    ]}
    hp = {"built": "", "done_text": [], "decks": [
        _deck(isin="INE2", symbol="BBB", scrip="500002", sha="c", date="2026-08-01T10:00:00",
              title="Earnings Presentation Q1FY27"),
    ]}
    (tmp_path / "msi.json").write_text(json.dumps(msi), encoding="utf-8")
    (tmp_path / "hp.json").write_text(json.dumps(hp), encoding="utf-8")
    with open(tmp_path / "companies.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["isin", "nse_symbol", "bse_code", "company_name", "sector", "industry"])
        w.writeheader()
        w.writerows(COMPANIES)
    out = tmp_path / "out" / "cat.csv"
    sample = tmp_path / "sample.csv"
    args = [str(tmp_path / "msi.json"), str(tmp_path / "hp.json"), str(tmp_path / "companies.csv"),
            str(out), "--sample-out", str(sample), "--sample-size", "2", "--seed", "7"]
    assert C.main(args) == 0
    rows = list(csv.DictReader(out.open(encoding="utf-8", newline="")))
    assert len(rows) == 3 and list(rows[0].keys()) == C.FIELDS
    assert [r["order"] for r in rows] == ["1", "2", "3"]
    assert rows[0]["sha256"] == "c"  # single-quarter company in 2026 still after? no multi-quarter absent -> newest first
    s1 = sample.read_text(encoding="utf-8")
    assert C.main(args) == 0
    assert sample.read_text(encoding="utf-8") == s1
    assert len(list(csv.DictReader(sample.open(encoding="utf-8", newline="")))) == 2


def test_scheduled_interactions_and_multi_month_range_do_not_take_filing_date_quarter():
    decks = [
        _deck(sha="a", date="2022-03-22T15:46:41",
              title="Announcement under Regulation 30 (LODR)-Investor Presentation | Pursuant to Regulation 30 "
                    "please be informed that the following interactions have been scheduled to be held, ...."),
        _deck(sha="b", date="2024-04-08T16:15:34",
              title="Announcement under Regulation 30 (LODR)-Investor Presentation | Pursuant to Regulation 30, "
                    "we submitted herewith a copy of the Investor Presentation for July 2023 to December ...."),
    ]
    rows = C.build_rows(decks, COMPANIES)
    assert rows[0]["kind"] == "conference_or_roadshow"
    assert (rows[0]["quarter"], rows[0]["quarter_source"], rows[0]["quarter_certain"]) == ("", "unclear", "no")
    assert (rows[1]["quarter"], rows[1]["quarter_source"], rows[1]["quarter_certain"]) == ("", "unclear", "no")


def test_revision_marker_with_underscores_links_older_same_quarter():
    decks = [
        _deck(sha="old", date="2025-01-24T16:47:41",
              title="Announcement under Regulation 30 (LODR)-Investor Presentation | Pursuant to Regulation 30 "
                    "of SEBI (LODR) Regulations 2015, attached herewith is the Investor Presentation."),
        _deck(sha="rev", date="2025-01-24T18:36:25",
              title="Announcement under Regulation 30 (LODR)-Investor Presentation | "
                    "DAM Capital_Revised Investor Presentation_December 2024"),
    ]
    rows = C.build_rows(decks, COMPANIES)
    C.assign_groups(rows)
    C.assign_replaces(rows)
    bysha = {r["sha256"]: r for r in rows}
    assert bysha["rev"]["replaces"] == "old"
    assert bysha["rev"]["group"] == bysha["old"]["group"]


def test_revision_marker_does_not_bypass_title_similarity_in_grouping():
    # every pair is same company/day, one title has a revision word, but the
    # titles are unrelated (similarity < 0.55); must stay separate, not merged.
    pairs = [
        ("Revised Investor Presentation", "Board Meeting Outcome", "2025-11-14T10:00:00"),
        ("Updated Investor Presentation", "Board Meeting Outcome", "2025-11-25T10:00:00"),
        ("Final Investor Presentation", "Board Meeting Outcome", "2025-12-05T10:00:00"),
    ]
    decks = []
    for i, (a, b, date) in enumerate(pairs):
        assert C.title_sim(a, b) < 0.55
        decks.append(_deck(sha="%da" % i, date=date, title=a))
        decks.append(_deck(sha="%db" % i, date=date, title=b))
    rows = C.build_rows(decks, COMPANIES)
    C.assign_groups(rows)
    bysha = {r["sha256"]: r for r in rows}
    for i in range(len(pairs)):
        assert bysha["%da" % i]["group"] != bysha["%db" % i]["group"]
        assert bysha["%da" % i]["duplicate"] == "no" and bysha["%db" % i]["duplicate"] == "no"


def test_revision_without_quarter_links_similar_older_only_when_sure():
    rows = [
        {"sha256": "old", "title": "Investor Day Presentation", "known_at": "2025-02-01T10:00:00",
         "quarter": "", "_company_key": "INE1", "quarter_certain": "no"},
        {"sha256": "rev", "title": "Revised Investor Day Presentation", "known_at": "2025-02-03T10:00:00",
         "quarter": "", "_company_key": "INE1", "quarter_certain": "no"},
        {"sha256": "misc", "title": "Investor Day Presentation", "known_at": "2025-03-01T10:00:00",
         "quarter": "", "_company_key": "INE1", "quarter_certain": "no"},
        {"sha256": "weird", "title": "Updated Board Meeting Outcome", "known_at": "2025-03-02T10:00:00",
         "quarter": "", "_company_key": "INE1", "quarter_certain": "no"},
    ]
    C.assign_replaces(rows)
    by = {r["sha256"]: r for r in rows}
    assert by["rev"]["replaces"] == "old"  # blank quarter revision linked by title similarity
    assert by["weird"]["replaces"] == ""   # unsure unrelated title: do not link


def _years(*spans):
    return [(datetime.date.fromisoformat(a), datetime.date.fromisoformat(b)) for a, b in spans]


def _one(years, title, date):
    rows = C.build_rows([_deck(sha="y", date=date, title=title)], COMPANIES,
                        {COMPANIES[0]["isin"]: years})
    r = rows[0]
    return r["quarter"], r["quarter_certain"], r["fiscal_calendar"]


JAN = _years(("2023-01-01", "2023-12-31"), ("2024-01-01", "2024-12-31"))


def test_filed_year_decides_the_quarter_of_an_undated_title():
    assert _one(JAN, "Investor Presentation", "2024-05-16T10:00:00") == ("Q1CY24", "no", "Dec")
    assert _one(JAN, "Presentation for the quarter ended 31 March 2024",
                "2024-05-16T10:00:00") == ("Q1CY24", "yes", "Dec")


def test_quarter_stated_in_the_title_stays_first():
    assert _one(JAN, "Investor Presentation Q4 CY23", "2024-05-16T10:00:00")[:2] == ("Q4CY23", "yes")


def test_outside_the_filed_years_the_nearest_is_carried_and_not_certain():
    title = "Presentation for the quarter ended 31 March 2026"
    assert _one(JAN, title, "2026-05-16T10:00:00") == ("Q1CY26", "no", "Dec")


def test_change_of_year_end_uses_the_year_valid_on_the_period():
    nine = _years(("2023-07-01", "2024-06-30"), ("2024-07-01", "2025-03-31"),
                  ("2025-04-01", "2026-03-31"))
    ended = "Presentation for the quarter ended 31 December %d"
    assert _one(nine, ended % 2024, "2025-02-10T10:00:00") == ("Q2FY25", "yes", "Jun")
    assert _one(nine, ended % 2025, "2026-02-10T10:00:00") == ("Q3FY26", "yes", "Mar")
    # month 15 of a lengthened year has no quarter number of its own
    long = _years(("2024-10-01", "2026-03-31"))
    assert C.filed_year_end(long, datetime.date(2025, 12, 31)) == (3, False)
    assert C.filed_year_end(long, datetime.date(2024, 12, 31)) == (9, True)


def _hist(*spans, exchange="NSE", symbol="SMECO"):
    return C.merge_history([(exchange, symbol, i, f, l) for i, f, l in spans])


@pytest.mark.parametrize("spans,day,expected", [
    ([("INE1", "2022-01-01", "2026-12-23")], "2025-11-14", ("INE1", "")),
    # year-split rows of one ISIN: a holiday between them is still inside the span
    ([("INE1", "2022-01-01", "2025-12-31"), ("INE1", "2026-01-02", "2026-12-23")], "2026-01-01", ("INE1", "")),
    ([("INE1", "2026-03-11", "2026-12-23")], "2025-02-12", ("", "not_valid_on_date")),
    ([("INE1", "2011-01-01", "2014-01-01")], "2025-02-12", ("", "not_valid_on_date")),
    # a later reuse of the symbol never reaches back, an earlier one never reaches forward
    ([("INE1", "2015-01-01", "2018-01-01"), ("INE2", "2024-01-01", "2026-12-23")], "2017-05-05", ("INE1", "")),
    ([("INE1", "2015-01-01", "2018-01-01"), ("INE2", "2024-01-01", "2026-12-23")], "2025-05-05", ("INE2", "")),
    ([("INE1", "2022-01-01", "2026-12-23"), ("INE2", "2024-01-01", "2026-12-23")], "2025-05-05", ("", "several_isins_on_date")),
    ([("INE_AUTO_SMECO", "2022-01-01", "2026-12-23")], "2025-05-05", ("", "no_symbol_history")),
    ([], "2025-05-05", ("", "no_symbol_history")),
])
def test_isin_on_date(spans, day, expected):
    assert C.isin_on_date(_hist(*spans), "NSE", ["SMECO"], day) == expected


def test_history_is_per_exchange():
    h = _hist(("INE1", "2022-01-01", "2026-12-23"), exchange="BSE")
    assert C.isin_on_date(h, "NSE", ["SMECO"], "2025-05-05") == ("", "no_symbol_history")


def test_build_takes_history_isin_only_when_master_has_no_row():
    h = _hist(("INE9", "2022-01-01", "2026-12-23"))
    deck = _deck(isin="", symbol="SMECO", exchange="NSE")
    row = C.build_rows([deck], [], history=h)[0]
    assert (row["isin"], row["company_name"]) == ("INE9", "")
    # master has the symbol but the filed name disagrees: history must not override the refusal
    other = [_company("INE5", "SMECO", "", "Other Industries Limited", "X")]
    deck["company"] = "Sme Company Limited"
    assert C.build_rows([deck], other, history=h)[0]["isin"] == ""


def test_fill_identity_changes_only_blank_rows():
    h = C.merge_history([("NSE", "SMECO", "INE9", "2022-01-01", "2026-12-23"),
                         ("NSE", "OLDSYM", "INE5", "2022-01-01", "2026-12-23")])
    master = [_company("INE5", "NEWSYM", "", "Renamed Limited", "Metals")]
    base = {"exchange": "NSE", "known_at": "2025-05-05T10:00:00", "company_name": "Sme Co Limited", "sector": ""}
    rows = [dict(base, sha256="a", isin="", symbol="SMECO"),
            dict(base, sha256="b", isin="", symbol="OLDSYM", company_name="OLDSYM"),
            dict(base, sha256="c", isin="INE7", symbol="SMECO"),
            dict(base, sha256="d", isin="", symbol="NOPE")]
    out, blank = C.fill_identity(rows, master, h)
    assert [(r["isin"], r["company_name"], r["sector"]) for r in out] == [
        ("INE9", "Sme Co Limited", ""), ("INE5", "Renamed Limited", "Metals"),
        ("INE7", "Sme Co Limited", ""), ("", "Sme Co Limited", "")]
    assert [(b["sha256"], b["reason"]) for b in blank] == [("d", "no_symbol_history")]
    assert rows[0]["isin"] == ""  # input untouched
