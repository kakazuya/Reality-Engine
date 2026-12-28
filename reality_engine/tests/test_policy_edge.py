"""Synthetic-SQLite tests for the Policy Edge Step 1 prototype.

No production database is opened by these tests.  Every input is a small
synthetic SQLite store in ``tmp_path``; output paths are guarded.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import re
import sqlite3
import statistics
from datetime import date, timedelta
from pathlib import Path

import pytest

from reality_engine.scripts.policy_edge import (
    DEFAULT_SIDE_DIR,
    guard_output_path,
)
from reality_engine.scripts.policy_edge import blind_eval as be
from reality_engine.scripts.policy_edge import profile_builder as pb
from reality_engine.scripts.policy_edge import segment_clean as sc


# ---------------------------------------------------------------------------
# Synthetic store builders
# ---------------------------------------------------------------------------


def _insert(con: sqlite3.Connection, table: str, row: dict) -> None:
    cols = list(row.keys())
    sql = f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})"
    con.execute(sql, [row[c] for c in cols])


def _init_ei_db(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE master_companies (
            isin TEXT PRIMARY KEY, nse_symbol TEXT, bse_code TEXT, company_name TEXT,
            industry TEXT, sector TEXT, market_cap_tier TEXT, is_fno_eligible INTEGER DEFAULT 0,
            is_nifty50 INTEGER DEFAULT 0, is_nifty100 INTEGER DEFAULT 0, is_nifty200 INTEGER DEFAULT 0,
            is_nifty500 INTEGER DEFAULT 0, is_active INTEGER DEFAULT 1, created_at TEXT,
            updated_at TEXT, listing_source TEXT, is_screenable INTEGER DEFAULT 1
        );
        CREATE TABLE substrate_quarantine (
            rule_id TEXT NOT NULL, table_name TEXT NOT NULL, row_key TEXT NOT NULL,
            severity TEXT NOT NULL, reason TEXT, detected_at TEXT,
            PRIMARY KEY (rule_id, table_name, row_key)
        );
        CREATE TABLE company_industry (
            isin TEXT, symbol TEXT PRIMARY KEY, series TEXT, macro TEXT, sector TEXT,
            industry TEXT, basic_industry TEXT, index_list TEXT, listing_date TEXT, fetched_at TEXT
        );
        CREATE TABLE daily_price_delivery (
            date TEXT NOT NULL, symbol TEXT NOT NULL, isin TEXT NOT NULL, close REAL,
            prev_close REAL, turnover_lacs REAL, PRIMARY KEY (date, symbol)
        );
        CREATE INDEX idx_daily_isin_date ON daily_price_delivery(isin, date DESC);
        CREATE INDEX idx_price_date ON daily_price_delivery(date);
        CREATE TABLE mkt_nse_index_daily (
            date TEXT NOT NULL, index_name TEXT NOT NULL, close REAL,
            PRIMARY KEY (date, index_name)
        );
        CREATE TABLE corporate_actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, isin TEXT NOT NULL, symbol TEXT NOT NULL,
            company_name TEXT, subject TEXT, action_type TEXT NOT NULL, ex_date DATE,
            rec_date DATE, face_value REAL, source TEXT DEFAULT 'test'
        );
        CREATE INDEX idx_ca_isin ON corporate_actions(isin);
        CREATE INDEX idx_ca_symbol ON corporate_actions(symbol);
        CREATE TABLE policy_events (
            id INTEGER PRIMARY KEY, source_kind TEXT, source_id TEXT, section INTEGER,
            published_at TEXT, title TEXT, policy_name TEXT, instrument TEXT, stage TEXT,
            direction_for_industry TEXT, sectors TEXT, companies TEXT, products TEXT,
            amount_inr_crore REAL, old_value TEXT, new_value TEXT, unit TEXT, effective_date TEXT,
            end_date TEXT, geography TEXT, quote TEXT, quote_ok INTEGER, model TEXT, extracted_at TEXT
        );
        CREATE TABLE macro_events (
            event_id TEXT PRIMARY KEY, event_name TEXT NOT NULL, category TEXT NOT NULL,
            event_date DATE NOT NULL, raw_document_path TEXT, summary TEXT NOT NULL,
            affected_nodes_json TEXT, created_at TEXT, doc_id INTEGER
        );
        """
    )
    return con


def _init_decks_db(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE deck (
            id INTEGER PRIMARY KEY, sha256 TEXT, isin TEXT, company_name TEXT, symbol TEXT,
            exchange TEXT, sector TEXT, known_at TEXT, quarter TEXT, kind TEXT, title TEXT
        );
        CREATE TABLE fact (
            id INTEGER PRIMARY KEY, deck_id INTEGER, page INTEGER, region TEXT, metric TEXT,
            amount TEXT, unit TEXT, currency TEXT, period TEXT, basis TEXT, entity TEXT,
            qualifiers TEXT, evidence TEXT, not_a_fact TEXT, period_type TEXT, period_start TEXT,
            period_end TEXT, basis_value TEXT, scope_value TEXT, scope_name TEXT, figure_kind TEXT,
            nature TEXT, scale TEXT
        );
        """
    )
    return con


_FACT_DEFAULTS = {
    "page": 1,
    "region": None,
    "metric": None,
    "amount": None,
    "unit": None,
    "currency": None,
    "period": None,
    "basis": None,
    "entity": None,
    "qualifiers": None,
    "evidence": None,
    "not_a_fact": None,
    "period_type": None,
    "period_start": None,
    "period_end": None,
    "basis_value": None,
    "scope_value": "segment",
    "scope_name": None,
    "figure_kind": None,
    "nature": "actual",
    "scale": None,
}


def _add_deck_fact(con: sqlite3.Connection, fact_id: int, deck_id: int, **kw) -> None:
    row = dict(_FACT_DEFAULTS)
    row.update({"id": fact_id, "deck_id": deck_id})
    row.update(kw)
    _insert(con, "fact", row)


def _init_ar_db(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE ar_docs (
            doc_id INTEGER PRIMARY KEY, isin TEXT, symbol TEXT, company TEXT, fiscal_year TEXT,
            fiscal_year_source TEXT, filed_at TEXT, filed_at_source TEXT, sha256 TEXT, path TEXT,
            n_pages INTEGER, n_text_pages INTEGER, n_pieces INTEGER, status TEXT, error TEXT, ts TEXT
        );
        CREATE TABLE ar_facts (
            doc_id INTEGER, piece INTEGER, isin TEXT, symbol TEXT, fiscal_year TEXT, filed_at TEXT,
            page INTEGER, category TEXT, item TEXT, value_raw TEXT, value REAL, unit TEXT,
            period TEXT, basis TEXT, quote TEXT, model TEXT, value_check TEXT, prompt_version TEXT
        );
        CREATE INDEX ar_facts_isin_filed ON ar_facts(isin, filed_at DESC);
        """
    )
    return con


def _init_ann_db(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE ann (
            NEWSID TEXT PRIMARY KEY, SCRIP_CD INTEGER, symbol TEXT, NEWSSUB TEXT, HEADLINE TEXT,
            CATEGORYNAME TEXT, SUBCATNAME TEXT, DissemDT TEXT, NEWS_DT TEXT
        );
        CREATE INDEX idx_ann_sym_dissem ON ann(symbol, DissemDT);
        """
    )
    return con


def _seed_policies(con: sqlite3.Connection) -> None:
    policy_rows = [
        (771, "2024-07-23", "Customs duty cut on gold, silver and platinum", "customs_duty", "announced", None, "gold and silver to 6 per cent", "%"),
        (8534, "2024-07-23", "Gold bar BCD reduced", "customs_duty", "approved", "15 %", "6 %", "%"),
        (589, "2024-07-23", "Prawn and Shrimps feed and Fish feed from 15% to 5%", "customs_duty", "announced", "15", "5", "%"),
        (601, "2024-07-23", "Capital goods for solar cells from 7.5% to Nil", "customs_duty", "announced", "7.5", "Nil", "%"),
        (763, "2024-07-23", "Expanded exemption of capital goods for solar cells", "customs_duty", "announced", None, "expanded list", "%"),
        (21223, "2025-02-07", "Repo Rate Cut by 25 bps", "monetary", "effective", "6.50 per cent", "6.25 per cent", "%"),
        (21296, "2025-02-07", "Repo Rate Reduction by 25 bps", "monetary", "effective", "6.50 per cent", "6.25 per cent", "%"),
        (5158, "2025-03-07", "Rs.200 cap on cinema ticket prices", "price_control", "announced", None, "capped at Rs.200", "INR per ticket"),
        (13598, "2026-01-29", "PLI Scheme Revision for MMF and Technical Textiles", "pli_incentive", "approved", "300 crore", "150 crore", "%"),
        (8769, "2026-02-01", "Electronics Components Manufacturing Scheme Outlay Increase", "pli_incentive", "announced", "22919", "40000", "INR crore"),
        (10507, "2026-02-01", "PLI for White Goods", "pli_incentive", "announced", "304", "1004", "INR crore"),
        (10511, "2026-02-01", "PLI Scheme (MeitY)", "pli_incentive", "announced", "7000", "1527", "INR crore"),
        (10518, "2026-02-01", "PLI for Automobiles and Auto Components", "pli_incentive", "announced", "2091", "5940", "INR crore"),
    ]
    for pid, pub, name, instr, stage, old, new, unit in policy_rows:
        con.execute(
            "INSERT INTO policy_events (id, published_at, title, policy_name, instrument, stage, "
            "old_value, new_value, unit, sectors, companies, products, geography, quote, quote_ok) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (pid, pub, f"T{pid}", name, instr, stage, old, new, unit, "[]", "[]", "x", "India", "quote", 1),
        )
    macros = [
        ("NUCLEAR_MISSION", "Nuclear Energy Mission", "Policy", "2025-02-01", "SMR mission Rs 20,000 cr"),
        ("STEEL_SAFEGUARD_DUTY", "Steel Safeguard Duty", "Trade", "2025-04-21", "12% safeguard duty on flat steel"),
        ("US_TARIFF_TEXTILE_RELIEF", "US Tariff Textile Relief", "Trade", "2026-02-03", "US tariff cut 50% to 18%"),
    ]
    for eid, name, cat, dt, summary in macros:
        con.execute(
            "INSERT INTO macro_events (event_id, event_name, category, event_date, summary) "
            "VALUES (?, ?, ?, ?, ?)",
            (eid, name, cat, dt, summary),
        )
    con.commit()


def _add_master(
    con: sqlite3.Connection,
    isin: str,
    symbol: str | None,
    name: str,
    *,
    active: int = 1,
    industry: str = "Software",
    sector: str = "Information Technology",
    basic_industry: str = "Computers - Software & Consulting",
    bse_code: str | None = "500000",
) -> None:
    _insert(
        con,
        "master_companies",
        {
            "isin": isin,
            "nse_symbol": symbol,
            "bse_code": bse_code,
            "company_name": name,
            "industry": industry,
            "sector": sector,
            "market_cap_tier": "SMALL",
            "is_active": active,
            "is_nifty500": 0,
            "listing_source": "DUAL",
            "is_screenable": 1,
        },
    )
    _insert(
        con,
        "company_industry",
        {
            "isin": isin,
            "symbol": symbol or isin,
            "macro": "Information Technology",
            "sector": sector,
            "industry": industry,
            "basic_industry": basic_industry,
            "listing_date": "2020-01-01",
            "fetched_at": "2026-01-01",
        },
    )


def _weekdays(start: date, end: date) -> list[str]:
    out = []
    d = start
    while d <= end:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


# ---------------------------------------------------------------------------
# Segment filters
# ---------------------------------------------------------------------------


_FACT_ID_SEQ = itertools.count(1)


def _fact_row(**kw) -> dict:
    row = {
        "fact_id": kw.pop("fact_id", next(_FACT_ID_SEQ)),
        "deck_id": 1,
        "page": 1,
        "region": None,
        "metric": None,
        "amount": None,
        "unit": None,
        "currency": None,
        "period": "FY24",
        "basis": None,
        "entity": None,
        "qualifiers": None,
        "evidence": None,
        "not_a_fact": None,
        "period_type": "year",
        "period_start": "2023-04-01",
        "period_end": "2024-03-31",
        "basis_value": None,
        "scope_value": "segment",
        "scope_name": None,
        "figure_kind": None,
        "nature": "actual",
        "scale": None,
        "deck_sha256": "a" * 64,
        "isin": "INE000000001",
        "company_name": "Test Company Limited",
        "symbol": "TESTCO",
        "exchange": "NSE",
        "sector": "Test",
        "known_at": "2024-05-01T12:00:00",
        "quarter": None,
        "deck_kind": None,
        "deck_title": None,
    }
    row.update(kw)
    return row


def test_segment_filters_all_four_buckets_and_kept_clean_rows():
    clean = [
        _fact_row(
            company_name="Happiest Minds Technologies Limited", symbol="HAPPSTMNDS",
            scope_value="segment", scope_name="BFSI", metric="% of Revenues",
            amount="12.2%", unit="%", figure_kind="percent",
        ),
        _fact_row(
            company_name="Info Edge (India) Limited", symbol="NAUKRI",
            scope_value="segment", scope_name="Real estate business", metric="Segment Revenue",
            amount="663", unit="Rs mn",
        ),
        _fact_row(
            company_name="Cosmo Ferrites Limited", symbol="COSMOFER",
            scope_value="geography", scope_name="Europe", metric="Geography wise share",
            amount="28", unit="%", figure_kind="percent",
        ),
        _fact_row(
            company_name="Sportking India Limited", symbol="SPORTKING",
            scope_value="plant", scope_name="Unit III - Spinning Unit",
            metric="Installed capacity", amount="3,12,672", unit="Spindles",
        ),
        _fact_row(
            company_name="Arisinfra Solutions Limited", symbol="ARISINFRA",
            scope_value="product", scope_name="Services", metric="Category mix (%of Revenue)",
            amount="4%", unit="%", figure_kind="percent",
        ),
        _fact_row(
            company_name="India Revenue Co Limited", symbol="INDREV",
            scope_value="geography", scope_name="India", metric="Revenue share",
            amount="55%", unit="%", figure_kind="percent",
        ),
        _fact_row(
            company_name="Capacity Util Co Limited", symbol="CAPUTIL",
            scope_value="plant", scope_name="Plant A", metric="Capacity utilisation",
            amount="85%", unit="%", figure_kind="percent",
        ),
    ]
    whole = [
        _fact_row(company_name="Siyaram Silk Mills Limited", symbol="SIYSIL", scope_value="segment",
                  scope_name="Siyaram's", metric="Revenue growth CAGR", amount="2%", unit="%"),
        _fact_row(company_name="EID Parry India Limited", symbol="EIDPARRY", scope_value="segment",
                  scope_name="Group", metric="Revenue from operations", amount="8,720.35", unit="Crores"),
        _fact_row(company_name="Bharat Parenterals Limited", symbol="BPLPHARMA", scope_value="channel",
                  scope_name="bpl", metric="BPL standalone revenue", amount="55.5", unit="Cr"),
    ]
    macro = [
        _fact_row(company_name="Steel Authority of India Limited", symbol="SAIL", scope_value="product",
                  scope_name="India", metric="Finished Steel Consumption", amount="88.7", unit="mtpa"),
        _fact_row(company_name="EMS Limited", symbol="EMSLIMITED", scope_value="geography",
                  scope_name="India", metric="Water stress in India", amount="66%", unit="%",
                  figure_kind="percent"),
    ]
    buckets = [
        _fact_row(company_name="Justo Realfintech Ltd", symbol="JUSTO", scope_value="segment",
                  scope_name="< 90 Days", metric="Account Receivable Ageing", amount="53%", unit="%",
                  figure_kind="percent"),
        _fact_row(company_name="Justo Realfintech Ltd", symbol="JUSTO", scope_value="segment",
                  scope_name="> 180 Days", metric="Mar 25 closing balance", amount="26.41", unit="₹ in Crores"),
        _fact_row(company_name="Asian Granito India Limited", symbol="ASIANTILES", scope_value="geography",
                  scope_name="AGL", metric="Chart section heading", amount="Q2FY25"),
        _fact_row(company_name="Blank Scope Co Limited", symbol="BLANKCO", scope_value="plant",
                  scope_name=None, metric="Installed Capacity", amount="100", unit="MT"),
        _fact_row(company_name="Prose Co Limited", symbol="PROSECO", scope_value="segment",
                  scope_name="Real segment", metric="Segment Revenue",
                  amount="Finished steel consumption is projected to grow ~11% by FY26."),
        _fact_row(company_name="NoFigure Co Limited", symbol="NOFIG", scope_value="segment",
                  scope_name="Some segment", metric="Segment name", amount="x", not_a_fact="no figure"),
    ]
    mismatch = [
        _fact_row(company_name="Hyundai Motor India Limited", symbol="HYUNDAI", scope_value="geography",
                  scope_name="Sedan", metric="Sedan sales volume", amount="16,262"),
        _fact_row(company_name="Hyundai Motor India Limited", symbol="HYUNDAI", scope_value="geography",
                  scope_name="SUV", metric="SUV volume share", amount="69%", unit="percentage",
                  figure_kind="percent"),
        _fact_row(company_name="Hyundai Motor India Limited", symbol="HYUNDAI", scope_value="geography",
                  scope_name="Petrol", metric="Petrol mix", amount="40%", unit="%", figure_kind="percent"),
        _fact_row(company_name="Megastar Foods Limited", symbol="MEGASTAR", scope_value="plant",
                  scope_name=None, metric="Installed Capacity (MTPA)", amount="85%", unit="%",
                  figure_kind="percent"),
    ]

    result = sc.clean_facts(clean + whole + macro + buckets + mismatch)
    assert len(result["kept"]) == len(clean)
    kept_names = {r["scope_name"] for r in result["kept"]}
    assert {"BFSI", "Real estate business", "Europe", "Unit III - Spinning Unit", "Services", "India", "Plant A"} <= kept_names

    dropped_by_fact = {r["fact_id"]: r for r in result["dropped"]}
    assert len(result["dropped"]) == len(whole) + len(macro) + len(buckets) + len(mismatch)
    assert result["stats"]["dropped_by_reason"][sc.DROP_WHOLE_COMPANY] == len(whole)
    assert result["stats"]["dropped_by_reason"][sc.DROP_INDUSTRY_MACRO] == len(macro)
    assert result["stats"]["dropped_by_reason"][sc.DROP_NON_SEGMENT_BUCKET] == len(buckets)
    assert result["stats"]["dropped_by_reason"][sc.DROP_SCOPE_KIND_MISMATCH] == len(mismatch)

    for row in whole:
        assert dropped_by_fact[row["fact_id"]]["drop_reason"] == sc.DROP_WHOLE_COMPANY
    for row in macro:
        assert dropped_by_fact[row["fact_id"]]["drop_reason"] == sc.DROP_INDUSTRY_MACRO
    for row in buckets:
        assert dropped_by_fact[row["fact_id"]]["drop_reason"] == sc.DROP_NON_SEGMENT_BUCKET
    details = {r["drop_detail"] for r in result["dropped"]}
    assert "ar_ageing_bucket" in details
    assert "chart_or_section_label" in details
    assert "blank_scope_name" in details
    assert "prose_blob_amount" in details
    for row in mismatch:
        rec = dropped_by_fact[row["fact_id"]]
        assert rec["drop_reason"] == sc.DROP_SCOPE_KIND_MISMATCH
        if row["metric"].startswith("Installed Capacity"):
            assert rec["drop_detail"] == "capacity_percent_mismatch"
        else:
            assert rec["drop_detail"] == "geography_not_geography"


def test_segment_load_store_pit_filter_and_not_a_fact_filter(tmp_path):
    decks = tmp_path / "decks.db"
    con = _init_decks_db(decks)
    _insert(con, "deck", {"id": 1, "sha256": "a" * 64, "isin": "INE1", "company_name": "Alpha Limited",
                          "symbol": "ALPHA", "exchange": "NSE", "sector": "X",
                          "known_at": "2024-05-01T10:00:00", "quarter": None, "kind": None, "title": None})
    _insert(con, "deck", {"id": 2, "sha256": "b" * 64, "isin": "INE1", "company_name": "Alpha Limited",
                          "symbol": "ALPHA", "exchange": "NSE", "sector": "X",
                          "known_at": "2024-08-01T10:00:00", "quarter": None, "kind": None, "title": None})
    _add_deck_fact(con, 1, 1, metric="Revenue share", amount="50%", unit="%", scope_value="segment",
                   scope_name="BFSI", figure_kind="percent")
    _add_deck_fact(con, 2, 1, metric="Revenue share", amount="50%", unit="%", scope_value="segment",
                   scope_name="BFSI", figure_kind="percent", not_a_fact="no figure")
    _add_deck_fact(con, 3, 2, metric="Revenue share", amount="99%", unit="%", scope_value="segment",
                   scope_name="FutureSeg", figure_kind="percent")
    con.commit()
    con.close()

    rows_all = sc.load_presentation_facts(decks)
    assert {r["fact_id"] for r in rows_all} == {1, 3}  # not_a_fact excluded
    rows_pit = sc.load_presentation_facts(decks, as_of="2024-07-23")
    assert {r["fact_id"] for r in rows_pit} == {1}  # future deck excluded
    cleaned = sc.clean_facts(rows_pit)
    assert cleaned["kept"][0]["scope_name"] == "BFSI"

    rows_with_nf = sc.load_presentation_facts(decks, include_not_a_fact=True)
    cleaned_all = sc.clean_facts(rows_with_nf)
    dropped = {r["fact_id"]: r for r in cleaned_all["dropped"]}
    assert dropped[2]["drop_reason"] == sc.DROP_NON_SEGMENT_BUCKET
    assert dropped[2]["drop_detail"] == "not_a_fact:no figure"


# ---------------------------------------------------------------------------
# Production-path guard
# ---------------------------------------------------------------------------


def test_guard_output_path_blocks_production_and_sealed_paths(tmp_path):
    forbidden = [
        tmp_path / "reality_engine" / "data" / "anything.json",
        tmp_path / "reality_engine" / "data" / "profiles.db",
        tmp_path / "somewhere" / "equity_intelligence.db",
        tmp_path / "somewhere" / "equity_intelligence.db-wal",
        tmp_path / "somewhere" / "decks.db",
        tmp_path / "somewhere" / "ar_facts.db",
        tmp_path / "deck_dev60_20261223" / "answers.json",
        Path(r"C:/Users/user1/Downloads/Info_Diffusion_Model/reality_engine/data/x.db"),
        tmp_path / "somewhere" / "chunks_v2.db",
        DEFAULT_SIDE_DIR / "blind_policies.json",  # side dir is allowed; checked below
    ]
    for p in forbidden[:-1]:
        with pytest.raises(ValueError):
            guard_output_path(p)
    allowed = guard_output_path(tmp_path / "side" / "profiles.db")
    assert allowed == (tmp_path / "side" / "profiles.db").resolve()
    assert guard_output_path(DEFAULT_SIDE_DIR / "blind_policies.json") == (DEFAULT_SIDE_DIR / "blind_policies.json").resolve()


def test_guard_rejects_build_profile_and_freeze_output_paths(tmp_path):
    # Build minimal synthetic DBs; guard must raise before writing anything.
    ei = tmp_path / "ei.db"
    con = _init_ei_db(ei)
    _add_master(con, "INE1", "ALPHA", "Alpha Limited")
    _seed_policies(con)
    con.commit()
    con.close()
    bad_out = tmp_path / "reality_engine" / "data" / "profiles.db"
    with pytest.raises(ValueError):
        pb.build_profiles(
            ei, None, as_of="2024-07-23", out_db=bad_out, ar_facts_db=None, use_ar=False
        )
    assert not bad_out.exists()

    with pytest.raises(ValueError):
        be.freeze_policies(ei, tmp_path / "reality_engine" / "data")
    assert not (tmp_path / "reality_engine" / "data" / "blind_policies.json").exists()


# ---------------------------------------------------------------------------
# Profile builder
# ---------------------------------------------------------------------------


def test_profile_builder_zero_survivorship_pit_fusion_and_confidence(tmp_path):
    as_of = "2024-07-23"
    ei = tmp_path / "ei.db"
    con = _init_ei_db(ei)
    _add_master(con, "INE000000001", "ACT", "Active Company Limited", active=1)
    _add_master(con, "INE000000002", "DEAD", "Dead Delisted Limited", active=0)
    _add_master(con, "INE000000003", "QUAR", "Quarantined Company Limited", active=1)
    _add_master(con, "INE_AUTO_SYNTH", "SYN", "Synthetic Company Limited", active=1)
    _add_master(con, "INE000000004", "SUSP", "Suspended Only Before Limited", active=0)
    _add_master(con, "INE000000005", "NOTRADE", "No Recent Trade Limited", active=1)
    _add_master(con, "INE000000006", "LATE", "Late First Trade Limited", active=1)
    con.execute(
        "INSERT INTO substrate_quarantine (rule_id, table_name, row_key, severity, reason) "
        "VALUES ('q', 'master_companies', 'INE000000003', 'quarantine', 'test quarantine')"
    )

    # Prices: 25 weekdays ending on as_of for ACT/DEAD, one older day for SUSP, old-only for NOTRADE.
    dates = _weekdays(date(2024, 6, 17), date(2024, 7, 23))
    assert dates[-1] == as_of
    for isin, symbol, last_n in (
        ("INE000000001", "ACT", len(dates)),
        ("INE000000002", "DEAD", len(dates)),
    ):
        prev = 100.0
        for i, d in enumerate(dates[-last_n:]):
            close = prev * 1.001
            turnover = 100.0 + i
            _insert(con, "daily_price_delivery", {
                "date": d, "symbol": symbol, "isin": isin, "close": close,
                "prev_close": prev, "turnover_lacs": turnover,
            })
            prev = close
    # Post-as_of row with huge turnover must not affect 20d median <= as_of.
    _insert(con, "daily_price_delivery", {
        "date": "2024-07-24", "symbol": "ACT", "isin": "INE000000001",
        "close": 200.0, "prev_close": 100.0, "turnover_lacs": 999999.0,
    })
    _insert(con, "daily_price_delivery", {
        "date": "2024-07-17", "symbol": "SUSP", "isin": "INE000000004",
        "close": 50.0, "prev_close": 49.0, "turnover_lacs": 12.0,
    })
    _insert(con, "daily_price_delivery", {
        "date": "2024-04-01", "symbol": "NOTRADE", "isin": "INE000000005",
        "close": 10.0, "prev_close": 10.0, "turnover_lacs": 1.0,
    })
    # First trades on as_of + 1 day: must NOT enter the as_of universe (no look-ahead).
    _insert(con, "daily_price_delivery", {
        "date": "2024-07-24", "symbol": "LATE", "isin": "INE000000006",
        "close": 25.0, "prev_close": 25.0, "turnover_lacs": 50.0,
    })
    con.commit()
    con.close()

    decks = tmp_path / "decks.db"
    dcon = _init_decks_db(decks)
    _insert(dcon, "deck", {"id": 1, "sha256": "a" * 64, "isin": "INE000000001",
                           "company_name": "Active Company Limited", "symbol": "ACT",
                           "exchange": "NSE", "sector": "IT", "known_at": "2024-05-14T18:30:00",
                           "quarter": None, "kind": None, "title": None})
    _add_deck_fact(dcon, 1, 1, metric="% of Revenues", amount="12.2%", unit="%",
                   scope_value="segment", scope_name="BFSI", figure_kind="percent",
                   basis="consolidated", period="FY24")
    _add_deck_fact(dcon, 2, 1, metric="Revenue share", amount="21.2%", unit="%",
                   scope_value="segment", scope_name="IMSS", figure_kind="percent",
                   basis="consolidated", period="FY24")
    _add_deck_fact(dcon, 3, 1, metric="Geography share", amount="60%", unit="%",
                   scope_value="geography", scope_name="India", figure_kind="percent")
    _add_deck_fact(dcon, 4, 1, metric="Geography share", amount="40%", unit="%",
                   scope_value="geography", scope_name="United States", figure_kind="percent")
    _add_deck_fact(dcon, 5, 1, metric="Installed capacity", amount="3,12,672", unit="Spindles",
                   scope_value="plant", scope_name="Unit III - Spinning Unit")
    # Future deck (known_at > as_of) must be excluded by PIT.
    _insert(dcon, "deck", {"id": 2, "sha256": "b" * 64, "isin": "INE000000001",
                           "company_name": "Active Company Limited", "symbol": "ACT",
                           "exchange": "NSE", "sector": "IT", "known_at": "2025-01-01T10:00:00",
                           "quarter": None, "kind": None, "title": None})
    _add_deck_fact(dcon, 6, 2, metric="Revenue share", amount="99%", unit="%",
                   scope_value="segment", scope_name="FUTURE_SEG", figure_kind="percent")
    # Dead company: segment with absolute revenue only -> share None (never imputed 0); no geography.
    _insert(dcon, "deck", {"id": 3, "sha256": "c" * 64, "isin": "INE000000002",
                           "company_name": "Dead Delisted Limited", "symbol": "DEAD",
                           "exchange": "NSE", "sector": "Auto", "known_at": "2024-06-01T10:00:00",
                           "quarter": None, "kind": None, "title": None})
    _add_deck_fact(dcon, 7, 3, metric="Segment Revenue", amount="663", unit="Rs mn",
                   scope_value="segment", scope_name="Widgets", period="FY24")
    # Suspended company has a deck too.
    _insert(dcon, "deck", {"id": 4, "sha256": "d" * 64, "isin": "INE000000004",
                           "company_name": "Suspended Only Before Limited", "symbol": "SUSP",
                           "exchange": "NSE", "sector": "Auto", "known_at": "2024-05-01T10:00:00",
                           "quarter": None, "kind": None, "title": None})
    _add_deck_fact(dcon, 8, 4, metric="Revenue share", amount="50%", unit="%",
                   scope_value="segment", scope_name="Parts", figure_kind="percent")
    dcon.commit()
    dcon.close()

    ar = tmp_path / "ar_facts.db"
    arcon = _init_ar_db(ar)
    _insert(arcon, "ar_docs", {"doc_id": 11, "isin": "INE000000001", "symbol": "ACT",
                               "company": "Active Company Limited", "fiscal_year": "2024-03-31",
                               "filed_at": "2024-05-20T12:00:00", "sha256": "e" * 64, "status": "done"})
    _insert(arcon, "ar_facts", {
        "doc_id": 11, "piece": 1, "isin": "INE000000001", "symbol": "ACT",
        "fiscal_year": "2024-03-31", "filed_at": "2024-05-20T12:00:00", "page": 10,
        "category": "operations", "item": "contribution of exports as percentage of total turnover",
        "value_raw": "35", "value": 35.0, "unit": "%", "period": "FY24", "basis": "standalone",
        "quote": "exports 35%",
    })
    # Future AR fact (filed after as_of) must be blocked.
    _insert(arcon, "ar_facts", {
        "doc_id": 11, "piece": 1, "isin": "INE000000001", "symbol": "ACT",
        "fiscal_year": "2024-03-31", "filed_at": "2024-08-01T12:00:00", "page": 11,
        "category": "geographical revenue", "item": "Revenue Australia", "value_raw": "90",
        "value": 90.0, "unit": "%", "period": "FY24", "basis": "standalone", "quote": "Australia 90%",
    })
    arcon.commit()
    arcon.close()

    out = tmp_path / "side" / "profiles.db"
    summary = pb.build_profiles(
        ei, decks, as_of=as_of, out_db=out, ar_facts_db=ar, use_ar=True
    )
    assert out.exists()
    assert summary["eligible_traded_around_as_of"] == 3  # ACT, DEAD, SUSP
    assert summary["selected"] == 3
    assert summary["inactive_or_delisted_included"] == 2  # DEAD + SUSP
    assert summary["was_trading_on_as_of_count"] == 2  # ACT + DEAD
    assert summary["reference_trading_date"] == as_of
    assert summary["profiles_written"] == 3

    pcon = sqlite3.connect(out)
    pcon.row_factory = sqlite3.Row
    rows = pcon.execute("SELECT * FROM profiles ORDER BY isin").fetchall()
    assert len(rows) == 3
    by_isin = {r["isin"]: r for r in rows}
    assert set(by_isin) == {"INE000000001", "INE000000002", "INE000000004"}
    assert "INE000000003" not in by_isin  # quarantined
    assert "INE_AUTO_SYNTH" not in by_isin  # synthetic
    assert "INE000000005" not in by_isin  # not traded around as_of
    assert "INE000000006" not in by_isin  # first traded as_of + 1 day (no look-ahead)

    active = json.loads(by_isin["INE000000001"]["profile_json"])
    for key in (
        "isin", "known_at", "as_of", "identity", "segments", "market_position",
        "geography_exposure", "adjacencies", "liquidity", "was_trading_on_as_of",
        "data_quality",
    ):
        assert key in active
    assert active["isin"] == "INE000000001"
    assert active["known_at"].startswith(as_of)
    assert active["was_trading_on_as_of"] is True
    assert active["identity"]["archetype"] == "software_services"
    seg_names = {s["name"] for s in active["segments"]}
    assert {"BFSI", "IMSS"} <= seg_names
    assert "FUTURE_SEG" not in seg_names  # PIT blocked
    seg_shares = {s["name"]: s["revenue_share_pct"] for s in active["segments"]}
    assert seg_shares["BFSI"] == 12.2 and seg_shares["IMSS"] == 21.2
    geo_regions = {g["region"] for g in active["geography_exposure"]}
    assert {"India", "United States", "Exports"} <= geo_regions  # deck + AR export note
    assert "Australia" not in geo_regions  # post-as_of AR note blocked
    assert any(a["metric"] == "3,12,672 Spindles" for a in active["adjacencies"]["capacity_assets"])
    assert active["data_quality"]["confidence_cap"] in {"high", "medium"}
    # 20-day median turnover <= as_of: median of the last 20 values; post-as_of ignored.
    expected_median = statistics.median([100.0 + i for i in range(len(dates))][-20:])
    assert active["liquidity"]["median_20d_turnover_lacs"] == pytest.approx(expected_median)
    assert active["liquidity"]["trading_days_used"] == 20
    assert "decks" in active["data_quality"]["sources_used"]
    assert "ar_notes" in active["data_quality"]["sources_used"]
    assert "company_industry" in active["data_quality"]["sources_used"]

    dead = json.loads(by_isin["INE000000002"]["profile_json"])
    assert by_isin["INE000000002"]["was_trading_on_as_of"] == 1
    assert dead["segments"][0]["name"] == "Widgets"
    assert dead["segments"][0]["revenue_share_pct"] is None  # never imputed to 0
    assert dead["geography_exposure"] == []
    assert dead["data_quality"]["confidence_cap"] == "low"
    assert "geography_exposure" in dead["data_quality"]["missing_fields"]

    susp = json.loads(by_isin["INE000000004"]["profile_json"])
    assert susp["was_trading_on_as_of"] is False
    assert by_isin["INE000000004"]["was_trading_on_as_of"] == 0
    pcon.close()

    # Graceful fallback when ar_facts DB is absent: still writes deck-only profiles.
    out2 = tmp_path / "side" / "profiles_noar.db"
    summary2 = pb.build_profiles(
        ei, decks, as_of=as_of, out_db=out2, ar_facts_db=tmp_path / "missing_ar.db", use_ar=True
    )
    assert summary2["ar_available"] is False
    assert summary2["profiles_written"] == 3
    p2 = sqlite3.connect(out2)
    active2 = json.loads(
        p2.execute("SELECT profile_json FROM profiles WHERE isin='INE000000001'").fetchone()[0]
    )
    p2.close()
    assert "Exports" not in {g["region"] for g in active2["geography_exposure"]}
    assert "ar_notes" not in active2["data_quality"]["sources_used"]


# ---------------------------------------------------------------------------
# Freeze policies
# ---------------------------------------------------------------------------


def test_freeze_policies_deterministic_pit_and_sha(tmp_path):
    ei = tmp_path / "ei.db"
    con = _init_ei_db(ei)
    _seed_policies(con)
    # Extra unrelated post-t0 row must never be included.
    con.execute(
        "INSERT INTO policy_events (id, published_at, policy_name) VALUES (9999, '2026-12-01', 'Late row')"
    )
    con.commit()
    con.close()

    out_dir = tmp_path / "side"
    first = be.freeze_policies(ei, out_dir)
    assert first["policy_count"] == 10
    assert first["policy_ids"] == ["P01", "P02", "P03", "P04", "P05", "P06", "P07", "P08", "P09", "P10"]
    digest1 = first["sha256"]
    payload = json.loads((out_dir / "blind_policies.json").read_text(encoding="utf-8"))
    for policy in payload["policies"]:
        for doc in policy["documents"]:
            dt = doc.get("published_at") or doc.get("event_date")
            assert str(dt)[:10] <= policy["t0"]
    assert "9999" not in (out_dir / "blind_policies.json").read_text(encoding="utf-8")

    second = be.freeze_policies(ei, out_dir)
    assert second["sha256"] == digest1
    loaded, verified = be.load_frozen_policies(out_dir / "blind_policies.json")
    assert verified == digest1
    assert len(loaded["policies"]) == 10
    # Tamper detection.
    (out_dir / "blind_policies.json").write_text(
        (out_dir / "blind_policies.json").read_text(encoding="utf-8") + " ", encoding="utf-8"
    )
    with pytest.raises(be.BlindEvalError):
        be.load_frozen_policies(out_dir / "blind_policies.json", expected_sha256=digest1)

    # A post-t0 source row must be rejected explicitly.
    bad = tmp_path / "bad_ei.db"
    bcon = _init_ei_db(bad)
    _seed_policies(bcon)
    bcon.execute("UPDATE policy_events SET published_at = '2025-03-08' WHERE id = 5158")
    bcon.commit()
    bcon.close()
    with pytest.raises(be.BlindEvalError):
        be.extract_frozen_policies(bad)


def test_prediction_validation_and_horizon_mapping():
    assert be.normalize_horizon("short_1_20d") == 5
    assert be.normalize_horizon("medium_1_4q") == 20
    assert be.normalize_horizon("long_1y_plus") == 60
    assert be.normalize_horizon("t+20") == 20
    assert be.normalize_horizon(10) == 10
    with pytest.raises(be.BlindEvalError):
        be.normalize_horizon("forever")

    base_pred = {
        "policy_id": "P01",
        "isin": "ine000000001",
        "order": "1st",
        "direction": "gain",
        "horizon": "short_1_20d",
        "confidence": "low",
        "probability": 0.5,
        "reason": "test",
    }
    tmp = None
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        p = tmp / "predictions.json"
        p.write_text(json.dumps({"predictions": [base_pred]}), encoding="utf-8")
        sha = hashlib.sha256(p.read_bytes()).hexdigest()
        preds, meta, verified = be.load_predictions(p, expected_sha256=sha)
        assert verified == sha and preds[0]["isin"] == "INE000000001"
        assert preds[0]["horizon_days"] == 5

        # Low confidence probability > 0.55 must be rejected.
        bad_low = dict(base_pred, probability=0.9)
        p.write_text(json.dumps({"predictions": [bad_low]}), encoding="utf-8")
        sha = hashlib.sha256(p.read_bytes()).hexdigest()
        with pytest.raises(be.BlindEvalError):
            be.load_predictions(p, expected_sha256=sha)

        # Duplicate key rejected.
        dup = [base_pred, dict(base_pred)]
        p.write_text(json.dumps({"predictions": dup}), encoding="utf-8")
        sha = hashlib.sha256(p.read_bytes()).hexdigest()
        with pytest.raises(be.BlindEvalError):
            be.load_predictions(p, expected_sha256=sha)

        # insufficient_proof with null probability accepted.
        ins = dict(base_pred, direction="insufficient_proof", probability=None)
        p.write_text(json.dumps({"predictions": [ins]}), encoding="utf-8")
        sha = hashlib.sha256(p.read_bytes()).hexdigest()
        preds, _, _ = be.load_predictions(p, expected_sha256=sha)
        assert preds[0]["probability"] is None

        # Missing sidecar / mismatch raises.
        p.write_text(json.dumps({"predictions": [base_pred]}), encoding="utf-8")
        with pytest.raises(be.BlindEvalError):
            be.load_predictions(p, expected_sha256="0" * 64)


# ---------------------------------------------------------------------------
# Blind evaluation
# ---------------------------------------------------------------------------


def _build_blind_world(tmp_path: Path) -> dict:
    """Synthetic 10-policy world with deterministic price paths."""

    ei = tmp_path / "ei.db"
    con = _init_ei_db(ei)
    _seed_policies(con)

    cal = _weekdays(date(2024, 1, 1), date(2025, 12, 31))
    idx_by_date = {d: i for i, d in enumerate(cal)}
    # Deterministic benchmark with small positive drift and mild oscillation.
    bench_close: dict[str, float] = {}
    price = 1000.0
    for i, d in enumerate(cal):
        ret = 0.0001 + (0.0004 if i % 2 == 0 else -0.0004)
        price = price * (1.0 + ret)
        bench_close[d] = price
        con.execute(
            "INSERT INTO mkt_nse_index_daily (date, index_name, close) VALUES (?, 'Nifty 500', ?)",
            (d, price),
        )

    p01_t0 = "2024-07-23"
    p07_t0 = "2025-04-21"
    p01_idx = idx_by_date[p01_t0]
    p07_idx = idx_by_date[p07_t0]

    # Pre-t0 noise is identical for all stocks; post-t0 drift is outcome-specific.
    noise = [0.003 if i % 2 == 0 else -0.002 for i in range(len(cal))]

    stocks = {
        "WIN": ("INE000000101", 0.008, None, None),          # +8%/day after P01
        "HIT_LOSE": ("INE000000102", -0.008, None, None),    # -8%/day after P01
        "CW_HIGH": ("INE000000103", -0.008, None, None),     # wrong for gain high
        "CW_MED": ("INE000000104", 0.008, None, None),       # wrong for lose medium
        "FLAT": ("INE000000105", None, None, None),          # matches benchmark -> flat
        "DEAD": ("INE000000106", 0.008, 10, None),           # stops trading 10 days after P01
        "CONF": ("INE000000107", -0.008, None, None),        # confounded by results
        "WIN_MED": ("INE000000108", 0.008, None, None),
        "LOW_HIT": ("INE000000109", 0.008, None, None),
        "CONTROL_HIGH": ("INE000000110", 0.008, None, None),
        "CONTROL_ABS": ("INE000000111", None, None, None),
        "LEAK": ("INE000000112", 0.008, None, None),
        "STL2": ("INE000000113", None, None, 0.008),         # +8%/day after P07 (wrong for lose)
        "SPLITCO": ("INE000000114", None, None, None),       # 5:1 split on P01+2
        "BONUSCO": ("INE000000115", None, None, None),       # 1:1 bonus on P01+3
        "UNADJCO": ("INE000000116", 0.008, None, None),      # demerger without factor -> excluded
        "BSEONLY": ("INE000000117", 0.008, None, None),      # BSE-only confounder fallback
    }
    split_idx = p01_idx + 2
    bonus_idx = p01_idx + 3
    for symbol, (isin, p01_drift, dead_days, p07_drift) in stocks.items():
        if symbol == "BSEONLY":
            _add_master(con, isin, None, "BSE Only Limited", active=1, bse_code="533333")
        else:
            _add_master(con, isin, symbol, f"{symbol} Limited", active=1)
        prev = 100.0
        for i, d in enumerate(cal):
            # Determine daily return.
            if symbol in ("SPLITCO", "BONUSCO"):
                if i <= p01_idx:
                    ret = noise[i]
                else:
                    ret = 0.0001 + (0.0004 if i % 2 == 0 else -0.0004)
                if symbol == "SPLITCO" and i == split_idx:
                    ret = -0.8  # 5:1 split: raw close = prev / 5
                if symbol == "BONUSCO" and i == bonus_idx:
                    ret = -0.5  # 1:1 bonus: raw close = prev / 2
            elif p07_drift is not None:
                if i > p07_idx:
                    ret = p07_drift
                else:
                    ret = noise[i]
            elif p01_drift is None:
                ret = 0.0001 + (0.0004 if i % 2 == 0 else -0.0004)  # equal benchmark
            else:
                if i > p01_idx:
                    if dead_days is not None and i > p01_idx + dead_days:
                        break  # delisted / stopped trading; no more rows
                    ret = p01_drift
                else:
                    ret = noise[i]
            close = prev * (1.0 + ret)
            _insert(
                con,
                "daily_price_delivery",
                {
                    "date": d,
                    "symbol": symbol,
                    "isin": isin,
                    "close": close,
                    "prev_close": prev,
                    "turnover_lacs": 10.0 + (i % 5),
                },
            )
            prev = close
    # Corporate actions: SPLITCO uses an old ISIN to exercise symbol matching.
    _insert(con, "corporate_actions", {
        "isin": "INEOLD000114", "symbol": "SPLITCO",
        "subject": "Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share",
        "action_type": "SPLIT", "ex_date": cal[split_idx],
    })
    _insert(con, "corporate_actions", {
        "isin": "INE000000115", "symbol": "BONUSCO", "subject": "Bonus 1:1",
        "action_type": "BONUS", "ex_date": cal[bonus_idx],
    })
    _insert(con, "corporate_actions", {
        "isin": "INE000000116", "symbol": "UNADJCO", "subject": "Scheme Of Demerger",
        "action_type": "DEMERGER", "ex_date": cal[split_idx],
    })
    con.commit()
    con.close()

    decks_dir = tmp_path / "side"
    be.freeze_policies(ei, decks_dir)
    policies_path = decks_dir / "blind_policies.json"
    policies_sha = (decks_dir / "BLIND_POLICIES.sha256").read_text(encoding="utf-8").split()[0]

    ann = tmp_path / "ann.db"
    acon = _init_ann_db(ann)
    _insert(acon, "ann", {
        "NEWSID": "n1", "symbol": "CONF", "NEWSSUB": "Financial Results for Q1",
        "HEADLINE": "Board approved financial results", "CATEGORYNAME": "Result",
        "SUBCATNAME": "Financial Results", "DissemDT": "2024-07-25T10:00:00",
    })
    _insert(acon, "ann", {
        "NEWSID": "n2", "symbol": "WIN", "NEWSSUB": "Closure of Trading Window",
        "HEADLINE": "Trading window closed", "CATEGORYNAME": "Insider Trading / SAST",
        "SUBCATNAME": "Closure of Trading Window", "DissemDT": "2024-07-24T10:00:00",
    })
    # BSE-only row: symbol NULL, identified by SCRIP_CD.
    _insert(acon, "ann", {
        "NEWSID": "n3", "SCRIP_CD": 533333, "symbol": None,
        "NEWSSUB": "Financial Results for Q1", "HEADLINE": "BSE-only results release",
        "CATEGORYNAME": "Result", "SUBCATNAME": "Financial Results",
        "DissemDT": "2024-07-24T09:30:00",
    })
    acon.commit()
    acon.close()

    return {
        "ei": ei,
        "ann": ann,
        "side": decks_dir,
        "policies": policies_path,
        "policies_sha": policies_sha,
        "isin": {sym: info[0] for sym, info in stocks.items()},
        "calendar": cal,
        "split_ex_date": cal[split_idx],
        "bonus_ex_date": cal[bonus_idx],
    }


def _write_predictions(path: Path, predictions: list[dict], meta: dict | None = None) -> str:
    payload = dict(meta or {})
    payload["predictions"] = predictions
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    path.with_suffix(".sha256").write_text(f"{digest}  {path.name}\n", encoding="utf-8")
    return digest


def _p(pid, isin, order, direction, horizon, confidence, prob, reason, **extra) -> dict:
    row = {
        "policy_id": pid,
        "isin": isin,
        "order": order,
        "direction": direction,
        "horizon": horizon,
        "confidence": confidence,
        "probability": prob,
        "reason": reason,
    }
    row.update(extra)
    return row


def test_blind_eval_confident_wrong_first_negative_controls_brier_dead_retention(tmp_path):
    world = _build_blind_world(tmp_path)
    isin = world["isin"]
    predictions = [
        _p("P01", isin["WIN"], "1st", "gain", "short_1_20d", "high", 0.80, "Exposed textile exporter gains"),
        _p("P01", isin["HIT_LOSE"], "1st", "lose", "short_1_20d", "high", 0.70, "Exposed loser declines"),
        _p("P01", isin["CW_HIGH"], "1st", "gain", "short_1_20d", "high", 0.85, "Wrong high call"),
        _p("P01", isin["CW_MED"], "2nd", "lose", "short_1_20d", "medium", 0.70, "Wrong medium 2nd-order call"),
        _p("P01", isin["FLAT"], "1st", "gain", "short_1_20d", "medium", 0.60, "Flat call"),
        _p("P01", isin["DEAD"], "1st", "gain", "medium_1_4q", "high", 0.75, "Delisted after t0 still retained"),
        _p("P01", isin["CONF"], "1st", "gain", "short_1_20d", "high", 0.80, "Confounded by results"),
        _p("P01", isin["WIN_MED"], "1st", "gain", "medium_1_4q", "medium", 0.75, "Medium gain hit"),
        _p("P01", isin["LOW_HIT"], "1st", "gain", "short_1_20d", "low", 0.40, "Low confidence hit"),
        _p("P01", isin["CONTROL_HIGH"], "1st", "gain", "short_1_20d", "high", 0.80, "Unexposed control high call"),
        _p("P01", isin["CONTROL_ABS"], "1st", "insufficient_proof", "short_1_20d", "low", None, "Abstained control"),
    ]
    pred_path = tmp_path / "predictions.json"
    meta = {
        "maker": "synthetic",
        "negative_controls": [
            {"policy_id": "P01", "isin": isin["CONTROL_HIGH"], "reason": "unexposed control"},
            {"policy_id": "P01", "isin": isin["CONTROL_ABS"], "reason": "unexposed control"},
        ],
    }
    pred_sha = _write_predictions(pred_path, predictions, meta)

    out_dir = tmp_path / "eval"
    score = be.evaluate(
        world["ei"],
        world["ann"],
        policies_path=world["policies"],
        predictions_path=pred_path,
        out_dir=out_dir,
        policies_sha256=world["policies_sha"],
        predictions_sha256=pred_sha,
    )
    assert (out_dir / "scorecard.json").exists()
    assert (out_dir / "scorecard.md").exists()
    disk = json.loads((out_dir / "scorecard.json").read_text(encoding="utf-8"))
    # Mandatory reporting order: confident wrong FIRST, then controls/PIT, then hit/spread, then coverage/Brier.
    assert list(disk.keys()) == [
        "confident_wrong",
        "negative_control_false_positives",
        "pit_leaks",
        "directional_hit_rate_and_spread",
        "coverage_and_brier_calibration",
        "gate",
        "meta",
        "details",
    ]
    md = (out_dir / "scorecard.md").read_text(encoding="utf-8")
    assert md.index("## 1. Confident wrong answers FIRST") < md.index("## 2. Negative-control false positives")
    assert md.index("## 2. Negative-control false positives") < md.index("## 3. PIT leaks")
    assert md.index("## 3. PIT leaks") < md.index("## 4. Directional hit rate & spread")
    assert md.index("## 4. Directional hit rate & spread") < md.index("## 5. Coverage & Brier calibration")

    # 1. Confident wrong list ordering: high confidence first, non-confounded high before confounded high,
    #    and medium after high.
    cw = score["confident_wrong"]
    cw_list = cw["confident_wrong_predictions"]
    assert cw_list, "expected confident wrong predictions"
    assert cw_list[0]["confidence"] == "high"
    confidences = [x["confidence"] for x in cw_list]
    assert confidences == sorted(confidences, key=lambda c: {"high": 0, "medium": 1}[c])
    high_items = [x for x in cw_list if x["confidence"] == "high"]
    assert high_items[0]["isin"] == isin["CW_HIGH"] and not high_items[0]["confounded"]
    assert any(x["isin"] == isin["CONF"] and x["confounded"] for x in high_items)
    assert any(x["isin"] == isin["CW_MED"] and x["confidence"] == "medium" for x in cw_list)

    rates = cw["rates"]
    # High ex-confounders: WIN hit, HIT_LOSE hit, CW_HIGH wrong, DEAD hit, CONTROL_HIGH hit -> 1/5 wrong.
    assert rates["high_ex_confounders"]["directional_scored"] == 5
    assert rates["high_ex_confounders"]["confident_wrong"] == 1
    assert rates["high_ex_confounders"]["rate_all_scored"] == pytest.approx(0.2)
    # All includes confounded CONF wrong -> 2/6.
    assert rates["high_all"]["directional_scored"] == 6
    assert rates["high_all"]["confident_wrong"] == 2
    assert rates["high_all"]["rate_all_scored"] == pytest.approx(2 / 6, abs=1e-4)
    assert rates["medium_ex_confounders"]["confident_wrong"] == 1  # CW_MED
    assert cw["gate_hard_fail"] is True
    assert "high_confident_wrong_rate_gt_10pct" in score["gate"]["hard_fail_reasons"]

    # 2. Negative controls: CONTROL_HIGH high gain is an FP; CONTROL_ABS insufficient_proof is not.
    nc = score["negative_control_false_positives"]
    assert nc["control_pairs"] == 2
    assert nc["count"] == 1
    assert nc["false_positive_predictions"][0]["isin"] == isin["CONTROL_HIGH"]
    assert nc["meets_zero_false_positives"] is False
    assert "negative_control_false_positive" in score["gate"]["hard_fail_reasons"]

    # 3. No PIT leaks in this run.
    assert score["pit_leaks"]["count"] == 0

    # 4. Confounding: CONF flagged; WIN routine announcement not flagged.
    details = {d["isin"]: d for d in score["details"]["predictions"] if d["policy_id"] == "P01"}
    assert details[isin["CONF"]]["confounded"] is True
    assert details[isin["CONF"]]["confounder_events"]
    assert details[isin["WIN"]]["confounded"] is False

    # Dead/delisted retention: DEAD has a scored primary t+20 result using last traded price.
    dead_row = details[isin["DEAD"]]
    assert dead_row["primary_result"]["scored"] is True
    assert dead_row["primary_result"]["horizon_days"] == 20
    assert dead_row["primary_result"]["stopped_trading_before_horizon"] is True
    assert dead_row["primary_result"]["last_price_date"] > dead_row["base_date"]
    assert dead_row["primary_result"]["last_price_date"] < dead_row["primary_result"]["target_date"]
    assert dead_row["primary_result"]["benchmark_end_date"] == dead_row["primary_result"]["last_price_date"]
    assert dead_row["primary_result"]["benchmark_end_date"] != dead_row["primary_result"]["target_date"]
    assert dead_row["horizons"]["t+60"]["scored"] is True
    assert dead_row["horizons"]["t+60"]["stopped_trading_before_horizon"] is True
    # pre_or_intraday P01 uses t-1 close (2024-07-22) as event base.
    assert details[isin["WIN"]]["base_date"] == "2024-07-22"

    # Noise floor = sigma_60d * sqrt(h), benchmark-adjusted AR.
    win_row = details[isin["WIN"]]
    t5 = win_row["horizons"]["t+5"]
    assert t5["sigma_60d"] is not None and t5["sigma_60d"] > 0
    assert t5["noise_floor"] == pytest.approx(t5["sigma_60d"] * math.sqrt(5), rel=1e-4)
    assert t5["abnormal_return"] == pytest.approx(t5["stock_return"] - t5["benchmark_return"], abs=2e-6)
    assert t5["realized_direction"] == "up" and t5["hit"] is True
    flat_row = details[isin["FLAT"]]
    assert flat_row["primary_result"]["realized_direction"] == "flat"
    assert flat_row["primary_result"]["hit"] is None

    # 4. Directional hit/spread section presence and 1st/2nd separation.
    dh = score["directional_hit_rate_and_spread"]
    assert set(dh["by_order"]) == {"1st", "2nd"}
    assert dh["by_order"]["1st"]["hit_rate"]["t+5"]["high"]["ex_confounders"]["hits"] >= 1
    assert dh["by_order"]["2nd"]["spread"]["t+20"]["ex_confounders"]

    # 5. Brier recomputed from details: non-flat ex-confounder gain/lose primary calls.
    scored_primary = []
    for d in score["details"]["predictions"]:
        if d["direction"] not in {"gain", "lose"} or d["confidence"] == "low" and d["probability"] is None:
            continue
        if d["confounded"] or d["probability"] is None:
            continue
        res = d["primary_result"]
        if not res.get("scored") or res.get("realized_direction") == "flat" or res.get("hit") is None:
            continue
        scored_primary.append((d["probability"], 1.0 if res["hit"] else 0.0))
    expected_brier = sum((p - y) ** 2 for p, y in scored_primary) / len(scored_primary)
    brier_ex = score["coverage_and_brier_calibration"]["brier"]["ex_confounders"]["overall"]
    assert brier_ex["n"] == len(scored_primary)
    assert brier_ex["brier_score"] == pytest.approx(expected_brier, abs=1e-4)
    # Confounded high call excluded from ex-confounder Brier n.
    all_brier = score["coverage_and_brier_calibration"]["brier"]["all"]["overall"]
    assert all_brier["n"] >= brier_ex["n"]
    assert score["coverage_and_brier_calibration"]["coverage"]["per_policy"][0]["policy_id"] == "P01"


def test_blind_eval_pit_leaks_second_order_inversion_and_sha_tamper(tmp_path):
    world = _build_blind_world(tmp_path)
    isin = world["isin"]
    predictions = [
        _p(
            "P01", isin["LEAK"], "1st", "gain", "short_1_20d", "high", 0.80,
            "Cites filing dated 2024-08-01 after t0",
            profile_as_of="2024-08-01",
            evidence={"filed_date": "2024-07-24"},
        ),
        _p("P07", isin["STL2"], "2nd", "lose", "short_1_20d", "high", 0.70,
           "Wrong second-order lose call on steel end-user"),
        _p("P07", isin["WIN"], "1st", "gain", "short_1_20d", "high", 0.75,
           "Direct steel call"),
    ]
    pred_path = tmp_path / "predictions.json"
    pred_sha = _write_predictions(pred_path, predictions)
    score = be.evaluate(
        world["ei"],
        world["ann"],
        policies_path=world["policies"],
        predictions_path=pred_path,
        out_dir=tmp_path / "eval",
        policies_sha256=world["policies_sha"],
        predictions_sha256=pred_sha,
    )
    leaks = score["pit_leaks"]
    assert leaks["count"] >= 3
    fields = {l["field"] for l in leaks["leaks"]}
    assert "prediction.profile_as_of" in fields
    assert "prediction.evidence.filed_date" in fields
    assert "prediction.reason_date" in fields
    assert leaks["hard_blocker"] is True
    assert "pit_leaks" in score["gate"]["hard_fail_reasons"]

    cw = score["confident_wrong"]
    assert cw["second_order_inversions"]["all"]
    assert cw["second_order_inversions"]["ex_confounders"]
    assert any(x["policy_id"] == "P07" and x["order"] == "2nd" and x["isin"] == isin["STL2"]
               for x in cw["second_order_inversions"]["ex_confounders"])
    assert "second_order_inversion" in score["gate"]["hard_fail_reasons"]

    # Tampered predictions must fail SHA verification.
    pred_path.write_text(pred_path.read_text(encoding="utf-8") + " ", encoding="utf-8")
    with pytest.raises(be.BlindEvalError):
        be.evaluate(
            world["ei"],
            world["ann"],
            policies_path=world["policies"],
            predictions_path=pred_path,
            out_dir=tmp_path / "eval2",
            policies_sha256=world["policies_sha"],
            predictions_sha256=pred_sha,
        )

    # Tampered frozen policies must fail SHA verification too.
    with pytest.raises(be.BlindEvalError):
        be.load_frozen_policies(world["policies"], expected_sha256="f" * 64)


def test_evaluate_guard_rejects_production_path_and_missing_ann_is_graceful(tmp_path):
    world = _build_blind_world(tmp_path)
    isin = world["isin"]
    pred_path = tmp_path / "predictions.json"
    pred_sha = _write_predictions(
        pred_path,
        [_p("P01", isin["WIN"], "1st", "gain", "short_1_20d", "medium", 0.60, "Gain call")],
    )
    bad_dir = tmp_path / "reality_engine" / "data"
    with pytest.raises(ValueError):
        be.evaluate(
            world["ei"],
            world["ann"],
            policies_path=world["policies"],
            predictions_path=pred_path,
            out_dir=bad_dir,
            policies_sha256=world["policies_sha"],
            predictions_sha256=pred_sha,
        )
    assert not bad_dir.exists()

    # Missing announcements DB must degrade to zero confounders, not crash.
    good_dir = tmp_path / "eval_ok"
    score = be.evaluate(
        world["ei"],
        tmp_path / "missing_ann.db",
        policies_path=world["policies"],
        predictions_path=pred_path,
        out_dir=good_dir,
        policies_sha256=world["policies_sha"],
        predictions_sha256=pred_sha,
    )
    assert score["meta"]["announcements_db_available"] is False
    assert (good_dir / "scorecard.json").exists()
    assert (good_dir / "scorecard.md").exists()


# ---------------------------------------------------------------------------
# Independent-review regression tests (4 blockers + 6 cleanups)
# ---------------------------------------------------------------------------


def test_freeze_policies_cleans_macro_text_p02_quote_and_rejects_post_t0_dates(tmp_path):
    ei = tmp_path / "ei.db"
    con = _init_ei_db(ei)
    _seed_policies(con)
    con.execute(
        "UPDATE macro_events SET summary = ? WHERE event_id = 'US_TARIFF_TEXTILE_RELIEF'",
        (
            "India-US interim trade framework, publicly reported by 3 Feb 2026: US tariff on "
            "Indian goods cut from 50% (25% reciprocal + 25% Russia-oil penalty, in force since "
            "Aug 2025) to an 18% reciprocal rate; the Russia-linked 25% removed effective "
            "7 Feb 2026; applies across textile products, some silk lines at 0%. "
            "Sources: macro_event_sources. Downstream ripple_effects rows are unverified fixture values.",
        ),
    )
    con.execute(
        "UPDATE macro_events SET summary = ? WHERE event_id = 'NUCLEAR_MISSION'",
        (
            "Union Budget 2025-26 speech, 1 Feb 2025: Nuclear Energy Mission for SMRs with a "
            "Rs 20,000 crore outlay; at least 5 indigenous SMRs operational by 2033; at least "
            "100 GW nuclear by 2047; Atomic Energy Act to be amended. "
            "Downstream ripple_effects rows are unverified fixture values.",
        ),
    )
    con.execute(
        "UPDATE macro_events SET summary = ? WHERE event_id = 'STEEL_SAFEGUARD_DUTY'",
        (
            "Steel Safeguard Duty (12% safeguard duty on steel imports) — 1 primary effect(s) "
            "| relief 12% | effective 2025-04-21 | exceptions: stainless_steel_specialty_grades",
        ),
    )
    con.execute(
        "UPDATE policy_events SET quote = 'Prawn and Shrimps feed 15 5 Fish feed 15 5', quote_ok = 0 "
        "WHERE id = 589"
    )
    con.execute(
        "INSERT INTO macro_events (event_id, event_name, category, event_date, summary) "
        "VALUES ('EXTRA_POST', 'Extra', 'Trade', '2026-02-04', 'post-t0')"
    )
    con.commit()
    con.close()

    out_dir = tmp_path / "side"
    info = be.freeze_policies(ei, out_dir)
    payload = json.loads((out_dir / "blind_policies.json").read_text(encoding="utf-8"))
    by_id = {p["policy_id"]: p for p in payload["policies"]}
    assert all(p["announcement_timing"] in {"pre_or_intraday", "post_close"} for p in payload["policies"])
    assert "first_td" not in by_id["P04"]

    p10_serialized = json.dumps(by_id["P10"], ensure_ascii=False).lower()
    assert "7 feb 2026" not in p10_serialized
    assert "2026-02-07" not in p10_serialized
    assert "removed effective" not in p10_serialized
    assert "sources:" not in p10_serialized and "unverified" not in p10_serialized
    assert "ripple_effects" not in p10_serialized and "fixture" not in p10_serialized
    assert "18% reciprocal rate" in by_id["P10"]["documents"][0]["summary"]
    assert "textile products" in by_id["P10"]["documents"][0]["summary"]

    p04_serialized = json.dumps(by_id["P04"], ensure_ascii=False).lower()
    assert "unverified" not in p04_serialized and "fixture" not in p04_serialized
    assert "ripple_effects" not in p04_serialized
    assert "nuclear energy mission" in p04_serialized

    p07_serialized = json.dumps(by_id["P07"], ensure_ascii=False).lower()
    assert "primary effect" not in p07_serialized
    assert "relief 12%" not in p07_serialized
    assert "exceptions: stainless_steel_specialty_grades" in p07_serialized

    p02_doc = by_id["P02"]["documents"][0]
    assert p02_doc["quote"] is None and p02_doc["quote_ok"] == 0
    assert "Prawn and Shrimps feed and Fish feed from 15% to 5%" in p02_doc["policy_name"]

    # No full date > t0 anywhere in the frozen payload.
    for policy in payload["policies"]:
        t0 = policy["t0"]
        for iso in be._extract_full_dates(json.dumps(policy["documents"], ensure_ascii=False)):
            assert iso <= t0

    # Guard catches ISO and natural-language post-t0 dates and fails closed.
    for bad in ("7 Feb 2026", "February 7, 2026", "2026-02-07"):
        with pytest.raises(be.BlindEvalError):
            be._assert_no_post_t0_dates({"text": f"update {bad}"}, "2026-02-03", "P10")
    with pytest.raises(be.BlindEvalError):
        be._assert_no_post_t0_dates({"event_date": "2026-02-07"}, "2026-02-03", "P10")

    # A post-t0 date in a source field that cleaning cannot remove makes extraction fail.
    con = sqlite3.connect(ei)
    con.execute(
        "UPDATE macro_events SET event_name = 'US trade update 2026-02-07' "
        "WHERE event_id = 'US_TARIFF_TEXTILE_RELIEF'"
    )
    con.commit()
    con.close()
    with pytest.raises(be.BlindEvalError):
        be.extract_frozen_policies(ei)
    assert info["sha256"] != ""


def test_profile_builder_strict_ar_shapes_and_unit_grouping(tmp_path):
    as_of = "2024-07-23"
    ei = tmp_path / "ei.db"
    con = _init_ei_db(ei)
    _add_master(con, "INE000000201", "ARFIX", "AR Fix Limited", active=1)
    dates = _weekdays(date(2024, 6, 17), date(2024, 7, 23))
    for i, d in enumerate(dates):
        _insert(con, "daily_price_delivery", {
            "date": d, "symbol": "ARFIX", "isin": "INE000000201",
            "close": 100.0 + i, "prev_close": 99.0 + i, "turnover_lacs": 100.0,
        })
    con.commit()
    con.close()

    ar = tmp_path / "ar_facts.db"
    acon = _init_ar_db(ar)
    _insert(acon, "ar_docs", {
        "doc_id": 21, "isin": "INE000000201", "symbol": "ARFIX",
        "company": "AR Fix Limited", "fiscal_year": "2024-03-31",
        "filed_at": "2024-05-20T12:00:00", "sha256": "f" * 64, "status": "done",
    })
    base = {
        "doc_id": 21, "piece": 1, "isin": "INE000000201", "symbol": "ARFIX",
        "fiscal_year": "2024-03-31", "filed_at": "2024-05-20T12:00:00",
        "period": "FY24", "basis": "consolidated",
    }
    rows = [
        # Corrupted shapes from the independent review (must all be rejected).
        dict(base, page=1, category="geography", item="Presence in Countries", value=46.3, unit="%"),
        dict(base, page=1, category="geography", item="Geographic Presence - Total Offices", value=70.303, unit="%"),
        dict(base, page=1, category="segment_information", item="Segment Revenue - External Turnover total", value=50.0, unit="%"),
        dict(base, page=1, category="segment_performance", item="Pressure cooker category volume growth / revenue share", value=26.0, unit="%"),
        dict(base, page=1, category="geography", item="Total Revenue FY 2018-19", value=50.0, unit="%"),
        # Geography-labelled rows must not enter segments.
        dict(base, page=2, category="segment_revenue", item="Domestic share of total revenue", value=12.0, unit="%"),
        dict(base, page=2, category="segment_revenue", item="Within India share of total revenue", value=40.0, unit="%"),
        # Valid segment shares with two units in the same document/period.
        dict(base, page=3, category="segment_revenue", item="BFSI share of total revenue", value=100.0, unit="Rs lakh"),
        dict(base, page=3, category="segment_revenue", item="IMSS share of total revenue", value=100.0, unit="Rs lakh"),
        dict(base, page=3, category="segment_revenue", item="Widgets share of total revenue", value=100.0, unit="USD mn"),
        dict(base, page=3, category="segment_revenue", item="Segment revenue - Retail", value=50.0, unit="%"),
        dict(base, page=4, category="geographical revenue", item="Revenue India", value=60.0, unit="%"),
        dict(base, page=4, category="geographical revenue", item="Revenue USA", value=40.0, unit="%"),
    ]
    for r in rows:
        _insert(acon, "ar_facts", r)
    acon.commit()
    acon.close()

    out = tmp_path / "side" / "profiles.db"
    pb.build_profiles(ei, None, as_of=as_of, out_db=out, ar_facts_db=ar, use_ar=True)
    pcon = sqlite3.connect(out)
    profile = json.loads(
        pcon.execute("SELECT profile_json FROM profiles WHERE isin='INE000000201'").fetchone()[0]
    )
    pcon.close()
    seg_names = {s["name"] for s in profile["segments"]}
    assert not ({"Presence in Countries", "Total Offices", "External Turnover total",
                 "Pressure cooker category volume growth / revenue share", "Total Revenue FY 2018-19",
                 "Domestic", "Within India"} & seg_names)
    seg_by_name = {s["name"]: s for s in profile["segments"]}
    assert seg_by_name["BFSI"]["revenue_share_pct"] == pytest.approx(50.0)
    assert seg_by_name["IMSS"]["revenue_share_pct"] == pytest.approx(50.0)
    # Widgets is a different unit: its group has one name, so no fabricated share / no mixed-unit sum.
    assert seg_by_name["Widgets"]["revenue_share_pct"] is None
    assert seg_by_name["Retail"]["revenue_share_pct"] == pytest.approx(50.0)

    geo_by_region = {g["region"]: g for g in profile["geography_exposure"]}
    assert geo_by_region["India"]["revenue_share_pct"] == pytest.approx(60.0)
    assert geo_by_region["USA"]["revenue_share_pct"] == pytest.approx(40.0)
    banned = re.compile(
        r"\b(growth|asset|cagr|total|office|country|countries|volume|margin|ebitda|"
        r"customer|liabilit|capex|store|branch|presence|count)\b",
        re.I,
    )
    for section in ("segments", "geography_exposure"):
        for item in profile[section]:
            label = str(item.get("name") or item.get("region") or "")
            prov_item = str((item.get("provenance") or {}).get("item") or "")
            prov_check = re.sub(
                r"share\s+(?:of|in)\s+(?:the\s+)?(?:company\s+)?total\s+revenues?",
                "share", prov_item, flags=re.I,
            )
            assert not banned.search(label), f"corrupted {section} label {label!r}"
            assert not banned.search(prov_check), f"corrupted {section} provenance {prov_item!r}"


def test_blind_eval_split_bonus_adjusted_and_unadjusted_corp_action_excluded(tmp_path):
    world = _build_blind_world(tmp_path)
    isin = world["isin"]
    preds = [
        _p("P01", isin["SPLITCO"], "1st", "gain", "short_1_20d", "high", 0.80, "5:1 split stock"),
        _p("P01", isin["BONUSCO"], "1st", "gain", "short_1_20d", "high", 0.80, "1:1 bonus stock"),
        _p("P01", isin["UNADJCO"], "1st", "gain", "short_1_20d", "high", 0.80, "Demerger without factor"),
    ]
    pred_path = tmp_path / "predictions.json"
    sha = _write_predictions(pred_path, preds)
    score = be.evaluate(
        world["ei"], world["ann"],
        policies_path=world["policies"], predictions_path=pred_path,
        out_dir=tmp_path / "eval_ca", policies_sha256=world["policies_sha"],
        predictions_sha256=sha, write=False,
    )
    details = {d["isin"]: d for d in score["details"]["predictions"]}
    split = details[isin["SPLITCO"]]
    assert split["unadjusted_corp_action"] is False
    assert split["corporate_actions_applied"]
    assert split["corporate_actions_applied"][0]["action_type"] == "SPLIT"
    assert split["corporate_actions_applied"][0]["factor"] == pytest.approx(0.2, rel=1e-6)
    assert split["primary_result"]["scored"] is True
    assert split["primary_result"]["realized_direction"] != "down"
    assert split["primary_result"]["confident_wrong"] is False
    assert split["primary_result"]["abnormal_return"] > -0.20
    assert split["sigma_60d"] is not None and split["sigma_60d"] < 0.2

    bonus = details[isin["BONUSCO"]]
    assert bonus["unadjusted_corp_action"] is False
    assert bonus["corporate_actions_applied"][0]["action_type"] == "BONUS"
    assert bonus["corporate_actions_applied"][0]["factor"] == pytest.approx(0.5, rel=1e-6)
    assert bonus["primary_result"]["realized_direction"] != "down"
    assert bonus["primary_result"]["confident_wrong"] is False

    unadj = details[isin["UNADJCO"]]
    assert unadj["unadjusted_corp_action"] is True
    assert unadj["unadjusted_events"]
    assert unadj["sigma_60d"] is None
    assert unadj["primary_result"]["scored"] is False
    assert unadj["primary_result"]["reason"] == "unadjusted_corp_action"
    assert all(x["isin"] != isin["UNADJCO"] for x in score["confident_wrong"]["confident_wrong_predictions"])
    assert score["meta"]["unadjusted_corp_action_excluded_predictions"] >= 1
    cov_p01 = score["coverage_and_brier_calibration"]["coverage"]["per_policy"][0]
    assert cov_p01["excluded_unadjusted_corp_action"] >= 1


def test_blind_eval_cleanups_sigma_timing_bse_pit_natural_and_ex_confounder_gate(tmp_path):
    world = _build_blind_world(tmp_path)
    isin = world["isin"]
    preds = [
        _p("P01", isin["WIN"], "1st", "gain", "short_1_20d", "high", 0.80, "Normal win"),
        _p("P01", isin["CONF"], "2nd", "gain", "short_1_20d", "high", 0.80, "Confounded 2nd-order wrong"),
        _p("P01", isin["BSEONLY"], "1st", "gain", "short_1_20d", "high", 0.80, "BSE-only symbol missing"),
        _p("P01", isin["LEAK"], "1st", "gain", "short_1_20d", "high", 0.80,
           "Filed 7 Feb 2026 after event", evidence={"event_date": "February 7, 2026"}),
        _p("P07", isin["WIN"], "1st", "gain", "short_1_20d", "medium", 0.65, "Post-close policy"),
    ]
    pred_path = tmp_path / "predictions.json"
    sha = _write_predictions(pred_path, preds)
    score = be.evaluate(
        world["ei"], world["ann"],
        policies_path=world["policies"], predictions_path=pred_path,
        out_dir=tmp_path / "eval_cleanups", policies_sha256=world["policies_sha"],
        predictions_sha256=sha, write=False,
    )
    details = {(d["policy_id"], d["isin"]): d for d in score["details"]["predictions"]}
    # 1. Announcement timing and sigma strict t0 exclusion.
    assert details[("P01", isin["WIN"])]["announcement_timing"] == "pre_or_intraday"
    assert details[("P01", isin["WIN"])]["base_date"] == "2024-07-22"
    assert details[("P07", isin["WIN"])]["announcement_timing"] == "post_close"
    assert details[("P07", isin["WIN"])]["base_date"] == "2025-04-21"

    pre_dates = _weekdays(date(2024, 7, 10), date(2024, 7, 22))
    closes = [100.0, 101.0, 100.0, 102.0, 101.0, 103.0, 102.0, 104.0, 103.0]
    history = [
        {"date": d, "close": c, "prev_close": None} for d, c in zip(pre_dates[-len(closes):], closes)
    ]
    t0 = "2024-07-23"
    # Add an extreme t0 crash: must NOT affect sigma_60d (strictly date < t0).
    history.append({"date": t0, "close": 10.0, "prev_close": 103.0})
    pre_closes = closes[-len(pre_dates):]
    expected_returns = [
        closes[i] / closes[i - 1] - 1.0 for i in range(1, len(closes))
    ]
    assert be._sigma_60d(history, t0) == pytest.approx(statistics.stdev(expected_returns[-60:]))
    history_without_t0 = [h for h in history if h["date"] < t0]
    assert be._sigma_60d(history, t0) == be._sigma_60d(history_without_t0, t0)

    # 2. Second-order inversion gate uses ex-confounder rows, reports both.
    cw = score["confident_wrong"]
    assert any(x["isin"] == isin["CONF"] for x in cw["second_order_inversions"]["all"])
    assert all(x["isin"] != isin["CONF"] for x in cw["second_order_inversions"]["ex_confounders"])
    assert "second_order_inversion" not in score["gate"]["hard_fail_reasons"]

    # 3. PIT leak detection catches natural-language dates and event_date.
    fields = {l["field"] for l in score["pit_leaks"]["leaks"]}
    assert "prediction.evidence.event_date" in fields
    assert "prediction.reason_date" in fields
    assert any(l["value"] == "2026-02-07" for l in score["pit_leaks"]["leaks"])

    # 4. BSE-only confounder fallback via SCRIP_CD; delisted benchmark end date checked in main test.
    bse = details[("P01", isin["BSEONLY"])]
    assert bse["symbol"] is None
    assert bse["confounded"] is True
    assert bse["confounder_events"]
    assert "BSE-only results release" in json.dumps(bse["confounder_events"])


def test_segment_clean_review_cleanups():
    rows = [
        # Subsidiary / plant rows must NOT be dropped as whole-company labels.
        _fact_row(company_name="Sudeep Pharma Limited", symbol="SUDEEPPH",
                  scope_value="subsidiary", scope_name="Sudeep Pharma USA Inc.",
                  metric="Subsidiary revenue", amount="100", unit="Cr"),
        _fact_row(company_name="Oil India Limited", symbol="OIL",
                  scope_value="subsidiary", scope_name="Oil India Intl. Pte. Ltd., Singapore",
                  metric="Group stake", amount="100", unit="%"),
        _fact_row(company_name="Aro Granite Industries Limited", symbol="AROGRANITE",
                  scope_value="plant", scope_name="Aro Granite Industries; Hosur facility",
                  metric="Quartz manufacturing start year", amount="2020"),
        # Geography labels allowed.
        _fact_row(company_name="NCC Limited", symbol="NCC", scope_value="geography",
                  scope_name="Other states", metric="Order book share", amount="2%", unit="%"),
        _fact_row(company_name="VIP Industries Limited", symbol="VIPIND", scope_value="geography",
                  scope_name="Metro (50L+)", metric="Towns", amount="5"),
        _fact_row(company_name="VIP Industries Limited", symbol="VIPIND", scope_value="geography",
                  scope_name="Urban (T2)", metric="Towns", amount="5"),
    ]
    dropped = [
        # OCR flag column is not geography.
        _fact_row(company_name="Some Co Limited", symbol="SOMECO", scope_value="geography",
                  scope_name="India flag column", metric="Country wise revenue contribution",
                  amount="8.94", unit="%"),
        # Macro industry production / CAGR / Rx volume.
        _fact_row(company_name="Shri Keshav Cements Ltd", symbol="SKCEMENT", scope_value="product",
                  scope_name="India", metric="Cement production in India", amount="274", unit="million tonnes"),
        _fact_row(company_name="Shri Keshav Cements Ltd", symbol="SKCEMENT", scope_value="product",
                  scope_name="North", metric="Cement production in India", amount="71", unit="million tonnes"),
        _fact_row(company_name="Sudeep Pharma Limited", symbol="SUDEEPPH", scope_value="product",
                  scope_name="Global", metric="Global Excipients CAGR", amount="6.5", unit="%"),
        _fact_row(company_name="Wockhardt Limited", symbol="WOCKPHARMA", scope_value="product",
                  scope_name="India", metric="RTI Rx volume in India", amount="~367", unit="Mn Rx"),
        # UI / prose artifacts.
        _fact_row(company_name="Gokul Agro Resources Limited", symbol="GOKULAGRO",
                  scope_value="geography", scope_name="Rajasthan", metric="Map marker number", amount="1"),
        _fact_row(company_name="Prose Co Limited", symbol="PROSECO", scope_value="segment",
                  scope_name="Real", metric="Segment Revenue",
                  amount="Largest manufacturer of pipes"),
    ]
    result = sc.clean_facts(rows + dropped)
    assert len(result["kept"]) == len(rows)
    dropped_by_id = {r["fact_id"]: r for r in result["dropped"]}
    assert len(result["dropped"]) == len(dropped)
    assert dropped_by_id[dropped[0]["fact_id"]]["drop_reason"] == sc.DROP_SCOPE_KIND_MISMATCH
    for row in dropped[1:5]:
        assert dropped_by_id[row["fact_id"]]["drop_reason"] == sc.DROP_INDUSTRY_MACRO
    for row in dropped[5:]:
        assert dropped_by_id[row["fact_id"]]["drop_reason"] == sc.DROP_NON_SEGMENT_BUCKET


def test_ar_segment_geo_routes_indas108_geos_out_of_segments_and_blocks_per_share_market_share():
    ar_rows = [
        {"doc_id": 1, "category": "segment", "item": "Segment revenue - India (country of domicile)", "value": 600.0, "unit": "INR Cr", "period": "FY24", "fiscal_year": "FY24", "filed_at": "2024-06-01"},
        {"doc_id": 1, "category": "segment", "item": "Segment revenue - UK & Europe", "value": 250.0, "unit": "INR Cr", "period": "FY24", "fiscal_year": "FY24", "filed_at": "2024-06-01"},
        {"doc_id": 1, "category": "segment", "item": "Segment revenue - Americas", "value": 150.0, "unit": "INR Cr", "period": "FY24", "fiscal_year": "FY24", "filed_at": "2024-06-01"},
        {"doc_id": 1, "category": "segment", "item": "Segment revenue - Rest of the World", "value": 100.0, "unit": "INR Cr", "period": "FY24", "fiscal_year": "FY24", "filed_at": "2024-06-01"},
        {"doc_id": 1, "category": "geography", "item": "Revenue from Rest of the World", "value": 80.0, "unit": "INR Cr", "period": "FY24", "fiscal_year": "FY24", "filed_at": "2024-06-01"},
        {"doc_id": 1, "category": "segment", "item": "Segment Revenue - From India", "value": 400.0, "unit": "INR Cr", "period": "FY24", "fiscal_year": "FY24", "filed_at": "2024-06-01"},
        {"doc_id": 1, "category": "segment", "item": "Segment Revenue - External (Other Asian)", "value": 200.0, "unit": "INR Cr", "period": "FY24", "fiscal_year": "FY24", "filed_at": "2024-06-01"},
        {"doc_id": 1, "category": "segment", "item": "Segment revenue - Specialty Chemicals", "value": 700.0, "unit": "INR Cr", "period": "FY24", "fiscal_year": "FY24", "filed_at": "2024-06-01"},
        {"doc_id": 1, "category": "segment", "item": "Segment revenue - Fluoropolymers", "value": 300.0, "unit": "INR Cr", "period": "FY24", "fiscal_year": "FY24", "filed_at": "2024-06-01"},
        {"doc_id": 1, "category": "segment", "item": "Basic earnings per share", "value": 12.5, "unit": "INR", "period": "FY24", "fiscal_year": "FY24", "filed_at": "2024-06-01"},
        {"doc_id": 1, "category": "segment", "item": "Nominal value per share", "value": 10.0, "unit": "INR", "period": "FY24", "fiscal_year": "FY24", "filed_at": "2024-06-01"},
        {"doc_id": 1, "category": "segment", "item": "Tata Motors India market share", "value": 14.1, "unit": "%", "period": "FY24", "fiscal_year": "FY24", "filed_at": "2024-06-01"},
        {"doc_id": 1, "category": "segment", "item": "Insecticides market share", "value": 18.0, "unit": "%", "period": "FY24", "fiscal_year": "FY24", "filed_at": "2024-06-01"},
    ]
    segs, geos = pb._ar_segment_geo(ar_rows, {1: "sha1"})
    seg_names = {s["name"] for s in segs}
    assert seg_names == {"Specialty Chemicals", "Fluoropolymers"}
    geo_regions = {g["region"] for g in geos}
    assert "" not in geo_regions and "External" not in geo_regions
    assert geo_regions == {"India", "UK & Europe", "Americas", "Rest of the World", "Other Asian"}
    assert all("share" not in s["name"].lower() and "earnings" not in s["name"].lower() for s in segs)


def test_narrow_confounder_filter_excludes_procedural_keeps_material(tmp_path: Path):
    ann_db = tmp_path / "ann.db"
    con = sqlite3.connect(ann_db)
    con.execute(
        "CREATE TABLE ann (symbol TEXT, SCRIP_CD INTEGER, NEWSSUB TEXT, HEADLINE TEXT, "
        "CATEGORYNAME TEXT, SUBCATNAME TEXT, DissemDT TEXT)"
    )
    rows = [
        ("AAA", 500001, "Newspaper publication of Financial Results", "Copy of Newspaper Publication for Financial Results", "Company Update", None, "2025-02-02T10:00:00"),
        ("AAA", 500001, "Transcript of Earnings Call", "Transcript of Q3 FY25 Earnings Call", "Company Update", None, "2025-02-03T11:00:00"),
        ("AAA", 500001, "Reclassification from Promoter Category", "Intimation for receipt of request for Reclassification from Promoter Category to Public", "Company Update", None, "2025-02-04T12:00:00"),
        ("AAA", 500001, "Closure of Trading Window", "Intimation of Closure of Trading Window", "Company Update", None, "2025-02-04T13:00:00"),
        ("BBB", 500002, "Financial Results for Q3 FY25", "Unaudited Financial Results approved by Board", "Result", "Financial Results", "2025-02-02T16:00:00"),
        ("CCC", 500003, "SEBI Order", "Disclosure of SEBI Penalty Order", "Company Update", None, "2025-02-03T15:00:00"),
        # Explicit material events must survive even when headlines include procedural phrases
        ("DDD", 500004, "Newspaper publication of open offer", "Open Offer advertisement under SAST", "Company Update", None, "2025-02-03T15:30:00"),
        ("EEE", 500005, "Trading window closure and acquisition", "Board approves acquisition of subsidiary", "Company Update", None, "2025-02-04T09:00:00"),
    ]
    con.executemany("INSERT INTO ann VALUES (?,?,?,?,?,?,?)", rows)
    con.commit()
    con.close()

    ro = sqlite3.connect(f"file:{ann_db}?mode=ro", uri=True)
    try:
        assert be._confounder_events(ro, ["AAA"], 500001, "2025-02-01") == []
        ev_b = be._confounder_events(ro, ["BBB"], 500002, "2025-02-01")
        ev_c = be._confounder_events(ro, ["CCC"], 500003, "2025-02-01")
        ev_d = be._confounder_events(ro, ["DDD"], 500004, "2025-02-01")
        ev_e = be._confounder_events(ro, ["EEE"], 500005, "2025-02-01")
        assert len(ev_b) == 1 and ev_b[0]["category"] == "Result"
        assert len(ev_c) == 1 and "SEBI" in ev_c[0]["headline"]
        assert len(ev_d) == 1 and "open offer" in ev_d[0]["news_sub"].lower()
        assert len(ev_e) == 1 and "acquisition" in ev_e[0]["news_sub"].lower()
    finally:
        ro.close()


def test_per_policy_baseline_cutoff_audit_and_second_order_low_cap(tmp_path: Path):
    w = _build_blind_world(tmp_path)
    side = w["side"]
    preds_path = side / "preds.json"
    p_sha = _write_predictions(
        preds_path,
        [
            _p("P01", w["isin"]["WIN"], "1st", "gain", "t+5", "medium", 0.65, "Gold duty cut helps jeweller."),
            _p("P01", w["isin"]["HIT_LOSE"], "2nd", "lose", "t+5", "medium", 0.60, "Second-order channel above low cap."),
        ],
        meta={"maker_knowledge_cutoff": "2025-06-01", "masked_entities_and_dates": False},
    )

    # Default run: warns on 2nd-order > low cap, labels dev set promising_not_shown, audits cutoff & baselines.
    sc1 = be.evaluate(
        w["ei"],
        None,
        policies_path=w["policies"],
        policies_sha256=w["policies_sha"],
        predictions_path=preds_path,
        predictions_sha256=p_sha,
        out_dir=side / "eval1",
    )
    assert "second_order_above_low_confidence_cap" in sc1["gate"]["warnings"]
    assert sc1["gate"]["evidence_status"] == "promising_not_shown"
    kc = sc1["gate"]["knowledge_cutoff_audit"]
    assert kc["maker_knowledge_cutoff"] == "2025-06-01"
    assert kc["counts"]["post_cutoff"] == 3  # P08, P09, P10 in 2026
    assert kc["counts"]["pre_cutoff_unmasked"] == 7  # P01..P07 in 2024-2025
    ppb5 = sc1["directional_hit_rate_and_spread"]["per_policy_and_sector_baseline"]["t+5"]["ex_confounders"]
    assert ppb5["policies_with_directional_calls"] == 1
    assert "P01" in ppb5["by_policy"] and ppb5["by_policy"]["P01"]["naive_rule_direction"] == "gain"
    md = (side / "eval1" / "scorecard.md").read_text(encoding="utf-8")
    assert "EVIDENCE STATUS: `promising_not_shown`" in md
    assert "Per-policy wins vs evaluated-sector move & naive sector rule" in md

    # Same-row baseline fairness: 1 gain (+AR) + 1 insufficient_proof (-AR) must TIE naive on identical directional rows!
    preds_tie = side / "preds_tie.json"
    p_tie_sha = _write_predictions(
        preds_tie,
        [
            _p("P01", w["isin"]["WIN"], "1st", "gain", "t+5", "medium", 0.65, "Gold duty cut helps jeweller."),
            _p("P01", w["isin"]["HIT_LOSE"], "1st", "insufficient_proof", "t+5", "low", None, "Abstained peer."),
        ],
        meta={"masked_entities_and_dates": True},
    )
    sc_tie = be.evaluate(
        w["ei"],
        None,
        policies_path=w["policies"],
        policies_sha256=w["policies_sha"],
        predictions_path=preds_tie,
        predictions_sha256=p_tie_sha,
        out_dir=side / "eval_tie",
    )
    p01_tie = sc_tie["directional_hit_rate_and_spread"]["per_policy_and_sector_baseline"]["t+5"]["ex_confounders"]["by_policy"]["P01"]
    assert p01_tie["model_mean_signed_ar"] == pytest.approx(p01_tie["naive_rule_same_rows_mean_signed_ar"])
    assert p01_tie["beats_naive_sector_rule"] is False
    assert p01_tie["naive_rule_full_basket_mean_signed_ar"] < p01_tie["model_mean_signed_ar"]
    # Unknown cutoff + masked=True must STILL keep all_blind_proven=False (cutoff must be stated explicitly)
    kc_tie = sc_tie["gate"]["knowledge_cutoff_audit"]
    assert kc_tie["counts"]["cutoff_unknown"] == 10 and kc_tie["all_blind_proven"] is False

    # Enforced 2nd-order low cap -> hard_fail
    sc2 = be.evaluate(
        w["ei"],
        None,
        policies_path=w["policies"],
        policies_sha256=w["policies_sha"],
        predictions_path=preds_path,
        predictions_sha256=p_sha,
        enforce_second_order_low_cap=True,
        out_dir=side / "eval2",
    )
    assert sc2["gate"]["hard_fail"] is True
    assert "second_order_above_low_confidence_cap" in sc2["gate"]["hard_fail_reasons"]


