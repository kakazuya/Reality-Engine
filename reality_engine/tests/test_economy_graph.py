"""T-296: synthetic-fixture tests for the W7 economy graph builder.

Offline DuckDB + SQLite fixtures in tmp_path; run with REALITY_DATA_ROOT="".
"""
from __future__ import annotations

import json
import sqlite3

import duckdb
import pandas as pd
import pytest

from reality_engine.research.economy_graph import (
    SymbolResolver,
    acronym_blocked,
    build_economy_graph,
    sector_labels,
    summarize_graph,
)

ISIN_A = "INE001A01001"  # segment label must override the NSE static label
ISIN_B = "INE002B01002"  # symbol reused across a rename (ISIN resolution)
ISIN_ITC = "INE154A01017"  # ITC Ltd; "ITC (HS)" must not map here
ISIN_QUAR = "INE999Q01009"  # quarantined fixture ISIN, must never appear


def _snapshot_fixture(path):
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE isin_entity (isin VARCHAR, entity_id VARCHAR)")
    con.executemany("INSERT INTO isin_entity VALUES (?,?)",
                    [(ISIN_A, "INE001A"), (ISIN_B, "INE002B"), (ISIN_ITC, "INE154A"),
                     (ISIN_QUAR, "INE999Q")])
    con.execute("CREATE TABLE entity (entity_id VARCHAR, first_date DATE, last_date DATE, "
                "n_days INTEGER, latest_isin VARCHAR, latest_symbol VARCHAR, on_nse BOOLEAN, bse_only_days INTEGER)")
    con.executemany("INSERT INTO entity VALUES (?,?,?,?,?, ?, true, 0)",
                    [("INE001A", "2020-01-01", "2025-12-31", 1000, ISIN_A, "AAA"),
                     ("INE002B", "2020-01-01", "2025-12-31", 1000, ISIN_B, "BBBNEW"),
                     ("INE154A", "2020-01-01", "2025-12-31", 1000, ISIN_ITC, "ITC"),
                     ("INE999Q", "2020-01-01", "2025-12-31", 10, ISIN_QUAR, "PHASE5_X")])
    con.execute("CREATE TABLE symbol_isin_history (exchange VARCHAR, symbol VARCHAR, isin VARCHAR, "
                "first_date DATE, last_date DATE, n_days INTEGER)")
    # BBB was ISIN_B until 2023-06-30, then a NEW isin for the same entity prefix family.
    con.executemany("INSERT INTO symbol_isin_history VALUES ('NSE',?,?,?, ?,1000)",
                    [("AAA", ISIN_A, "2020-01-01", "2025-12-31"),
                     ("BBB", ISIN_B, "2020-01-01", "2023-06-30"),
                     ("BBBNEW", ISIN_B, "2023-07-01", "2025-12-31"),
                     ("ITC", ISIN_ITC, "2020-01-01", "2025-12-31")])
    con.execute("CREATE TABLE security_master (isin VARCHAR, issuer VARCHAR, name VARCHAR, "
                "nse_symbol VARCHAR, bse_code VARCHAR, bse_symbol VARCHAR, bse_status VARCHAR, "
                "segment VARCHAR, nse_listing_date DATE, first_trade DATE, last_trade DATE, "
                "last_seen_nse DATE, last_seen_bse DATE, in_master_companies BOOLEAN, source VARCHAR)")
    con.executemany("INSERT INTO security_master VALUES (?, ?, ?, ?, NULL,NULL,NULL,NULL,'2020-01-01',NULL,NULL,NULL,NULL,true,'x')",
                    [(ISIN_A, "Alpha Ltd", "Alpha Ltd", "AAA"),
                     (ISIN_B, "Beta Ltd", "Beta Ltd", "BBBNEW"),
                     (ISIN_ITC, "ITC Ltd", "ITC Ltd", "ITC"),
                     (ISIN_QUAR, "Fixture Co", "PHASE5_Fixture", "PHASE5_X")])
    # NSE static says AAA is Power; segment revenue (pharma) must win (Decision 8).
    con.execute("CREATE TABLE company_industry (isin VARCHAR, symbol VARCHAR, series VARCHAR, macro VARCHAR, "
                "sector VARCHAR, industry VARCHAR, basic_industry VARCHAR, index_list VARCHAR, listing_date DATE, fetched_at TIMESTAMP)")
    con.executemany("INSERT INTO company_industry VALUES (?,?,?, ?, ?, ?, ?, NULL,'2020-01-01','2026-01-01')",
                    [(ISIN_A, "AAA", "EQ", "Power", "Power", "Power", "Power"),
                     (ISIN_B, "BBBNEW", "EQ", "Automobile", "Automobile and Auto Components", "Automobile", "Auto"),
                     (ISIN_ITC, "ITC", "EQ", None, "Fast Moving Consumer Goods", "FMCG", "FMCG")])
    con.execute("CREATE TABLE ar_facts (fact_id INTEGER, doc_id VARCHAR, piece VARCHAR, isin VARCHAR, symbol VARCHAR, "
                "fiscal_year VARCHAR, filed_at TIMESTAMP, page INTEGER, category VARCHAR, item VARCHAR, "
                "value_raw VARCHAR, value DOUBLE, unit VARCHAR, period VARCHAR, basis VARCHAR, quote VARCHAR, "
                "model VARCHAR, value_check VARCHAR, prompt_version VARCHAR, known_at_src VARCHAR, known_at_utc TIMESTAMP, known_at_precision VARCHAR)")
    rows = [
        # AAA top segment = Pharma (segment revenue), filed 2024 -> PIT known 2024.
        (1, "d1", "p", ISIN_A, "AAA", "2024", "2024-05-01", 10, "segment",
         "Pharma segment revenue", "100", 100.0, "cr", "FY24", "cons", "pharma sales", "m", "", "v1", "x", "2024-05-01", "day"),
        (2, "d1", "p", ISIN_A, "AAA", "2024", "2024-05-01", 11, "segment",
         "Power segment revenue", "10", 10.0, "cr", "FY24", "cons", "power", "m", "", "v1", "x", "2024-05-01", "day"),
        # AAA crude cost note (input_output itemized), known 2024.
        (3, "d2", "p", ISIN_A, "AAA", "2024", "2024-06-01", 20, "cost_of_materials",
         "Crude oil consumption", "50", 50.0, "cr", "FY24", "cons", "crude and naphtha consumed", "m", "", "v1", "x", "2024-06-01", "day"),
        # ITC export earnings (geo/usdinr), known 2023.
        (4, "d3", "p", ISIN_ITC, "ITC", "2023", "2023-04-01", 5, "foreign_exchange",
         "Foreign exchange earnings from exports to Europe", "80", 80.0, "cr", "FY23", "cons", "export earnings", "m", "", "v1", "x", "2023-04-01", "day"),
    ]
    con.executemany("INSERT INTO ar_facts VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.execute("CREATE TABLE board_meetings (symbol VARCHAR, isin VARCHAR, idx INTEGER, meeting_date DATE, "
                "purpose VARCHAR, description VARCHAR, intimated_at TIMESTAMP, industry VARCHAR, attachment VARCHAR, "
                "fetched_at TIMESTAMP, known_at_src VARCHAR, known_at_utc TIMESTAMP, known_at_precision VARCHAR)")
    con.execute("CREATE TABLE corporate_actions (id INTEGER, isin VARCHAR, symbol VARCHAR, company_name VARCHAR, "
                "subject VARCHAR, action_type VARCHAR, ex_date DATE, rec_date DATE, bc_start_date DATE, "
                "bc_end_date DATE, nd_start_date DATE, nd_end_date DATE, broadcast_date DATE, face_value DOUBLE, "
                "series VARCHAR, industry VARCHAR, source VARCHAR, fetched_at TIMESTAMP, known_at_src VARCHAR, "
                "known_at_utc TIMESTAMP, known_at_precision VARCHAR)")
    con.execute("CREATE TABLE results_key (file VARCHAR, trading_isin VARCHAR, symbol VARCHAR, taxonomy VARCHAR, "
                "consolidated BOOLEAN, audited BOOLEAN, period_start DATE, period_end DATE, fy_start DATE, "
                "known_at_src VARCHAR, known_at_utc TIMESTAMP, known_at_precision VARCHAR, "
                "RevenueFromOperations DOUBLE, Income DOUBLE, OtherIncome DOUBLE, Expenses DOUBLE, "
                "CostOfMaterialsConsumed DOUBLE, EmployeeBenefitExpense DOUBLE, FinanceCosts DOUBLE, "
                "DepreciationDepletionAndAmortisationExpense DOUBLE, ProfitBeforeExceptionalItemsAndTax DOUBLE, "
                "ExceptionalItemsBeforeTax DOUBLE, ProfitBeforeTax DOUBLE, TaxExpense DOUBLE, "
                "ProfitLossForPeriod DOUBLE, ProfitOrLossAttributableToOwnersOfParent DOUBLE, "
                "BasicEarningsLossPerShareFromContinuingAndDiscontinuingOperations DOUBLE, "
                "DilutedEarningsLossPerShareFromContinuingAndDiscontinuingOperations DOUBLE, "
                "PaidUpValueOfEquityShareCapital DOUBLE, FaceValueOfEquityShareCapital DOUBLE, "
                "InterestEarned DOUBLE, InterestExpended DOUBLE, "
                "OperatingProfitBeforeProvisionAndContingencies DOUBLE, ProvisionsOtherThanTaxAndContingencies DOUBLE, "
                "GrossNonPerformingAssets DOUBLE, NetNonPerformingAssets DOUBLE, PercentageOfGrossNpa DOUBLE, "
                "PercentageOfNpa DOUBLE, ytd_RevenueFromOperations DOUBLE, ytd_ProfitLossForPeriod DOUBLE)")
    con.execute("INSERT INTO results_key (trading_isin, symbol, taxonomy, known_at_utc, RevenueFromOperations, "
                "CostOfMaterialsConsumed) VALUES (?, 'AAA', 'INDAS', '2024-05-02', 200.0, 80.0)", [ISIN_A])
    con.execute("CREATE TABLE cc_items (doc_id VARCHAR, list_name VARCHAR, idx INTEGER, isin VARCHAR, filed_at TIMESTAMP, "
                "metric VARCHAR, value VARCHAR, unit VARCHAR, period VARCHAR, basis VARCHAR, direction VARCHAR, "
                "firmness VARCHAR, signal VARCHAR, statement VARCHAR, quote VARCHAR, known_at_src VARCHAR, "
                "known_at_utc TIMESTAMP, known_at_precision VARCHAR)")
    con.execute("INSERT INTO cc_items VALUES ('cc1','margin_and_cost_commentary',1,?, '2024-08-01',NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,"
                "'crude prices hurt margins','','x','2024-08-01','day')", [ISIN_A])
    con.execute("CREATE TABLE tg_orders (order_id INTEGER, post_id INTEGER, message_id INTEGER, kind VARCHAR, isin VARCHAR, "
                "symbol VARCHAR, company VARCHAR, customer VARCHAR, description VARCHAR, value_cr DOUBLE, annual_cr DOUBLE, "
                "duration_months DOUBLE, duration_source VARCHAR, revenue_cr DOUBLE, revenue_fy VARCHAR, "
                "pct_of_revenue DOUBLE, mcap_cr DOUBLE, price_at_alert DOUBLE, known_at TIMESTAMP, known_at_source VARCHAR, "
                "post_ts_utc TIMESTAMP, filing_url VARCHAR, known_at_src VARCHAR, known_at_utc TIMESTAMP, known_at_precision VARCHAR)")
    con.execute("INSERT INTO tg_orders VALUES (1,1,1,'order',?, 'AAA','Alpha Ltd','Indian Railways','supply order',120.0,"
                "NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,'x',NULL,NULL,'x','2024-09-01','day')", [ISIN_A])
    con.execute("CREATE TABLE bse_ann (NEWSID VARCHAR, SCRIP_CD VARCHAR, ATTACHMENTNAME VARCHAR, NEWSSUB VARCHAR, "
                "HEADLINE VARCHAR, CATEGORYNAME VARCHAR, SUBCATNAME VARCHAR, NEWS_DT TIMESTAMP, DT_TM TIMESTAMP, "
                "News_submission_dt TIMESTAMP, DissemDT TIMESTAMP, QUARTER_ID VARCHAR, Fld_Attachsize INTEGER, "
                "ANNOUNCEMENT_TYPE VARCHAR, symbol VARCHAR, known_at_src VARCHAR, known_at_utc TIMESTAMP, known_at_precision VARCHAR)")
    con.execute("INSERT INTO bse_ann (NEWSID, SCRIP_CD, HEADLINE, known_at_utc) VALUES "
                "('n1','500001','Alpha secures work order from Defence Ministry','2024-10-01')")
    con.execute("CREATE TABLE bse_code_isin (sc_code VARCHAR, isin VARCHAR, first_date DATE, last_date DATE)")
    con.execute("INSERT INTO bse_code_isin VALUES ('500001', ?, '2020-01-01','2025-12-31')", [ISIN_A])
    con.execute("CREATE TABLE policy_events (id INTEGER, source_kind VARCHAR, source_id INTEGER, section INTEGER, "
                "published_at DATE, title VARCHAR, policy_name VARCHAR, instrument VARCHAR, stage VARCHAR, "
                "direction_for_industry VARCHAR, sectors VARCHAR, companies VARCHAR, products VARCHAR, "
                "amount_inr_crore DOUBLE, old_value VARCHAR, new_value VARCHAR, unit VARCHAR, effective_date VARCHAR, "
                "end_date DATE, geography VARCHAR, quote VARCHAR, quote_ok BOOLEAN, model VARCHAR, extracted_at TIMESTAMP, "
                "known_at_src VARCHAR, known_at_utc TIMESTAMP, known_at_precision VARCHAR)")
    con.executemany("INSERT INTO policy_events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,NULL,NULL,NULL,?,NULL,'India','q',true,'m',NULL,'x',?,'day')",
                    [(1, "doc", 0, 0, "2024-02-01", "Drug price control order", "Drug price control", "notification",
                      "final", "negative", '["pharma"]', '["AAA"]', "[]", "2024-02-01", "2024-02-01"),
                     (2, "doc", 0, 0, "2024-03-01", "Sentinel row", "__NO_POLICY_TEMPLATE__", "tax",
                      "final", "neutral", "[]", "[]", "[]", "2024-03-01", "2024-03-01")])
    con.close()


def _equity_fixture(path):
    con = sqlite3.connect(str(path))
    con.execute("CREATE TABLE substrate_quarantine (rule_id INT, table_name TEXT, row_key TEXT, severity TEXT, reason TEXT, detected_at TEXT)")
    con.execute("INSERT INTO substrate_quarantine VALUES (1,'x',?, 'high','fixture','2026-01-01')", [ISIN_QUAR])
    con.execute("CREATE TABLE company_business_graph (anchor_symbol TEXT, peer_symbol TEXT, rank INT, similarity REAL, shared_terms_json TEXT, source_mix_json TEXT, anchor_chunks INT, peer_chunks INT, features_version TEXT, computed_at TEXT)")
    con.execute("INSERT INTO company_business_graph VALUES ('AAA','ITC',1,0.9,'[]','[]',1,1,'v','2024-11-01')")
    con.execute("CREATE TABLE company_peer_graph (anchor_symbol TEXT, peer_symbol TEXT, rank INT, similarity REAL, coverage REAL, shared_features INT, drivers_json TEXT, features_version TEXT, computed_at TEXT, shared_families TEXT)")
    con.execute("CREATE TABLE company_entity_edges (src_symbol TEXT, dst_kind TEXT, dst_key TEXT, edge_family TEXT, weight REAL, evidence_json TEXT)")
    con.execute("INSERT INTO company_entity_edges VALUES ('AAA','theme_supply','logistics','supply',0.7,'{}'),"
                "('ITC','company','AAA','analog',0.5,'{}')")
    con.execute("CREATE TABLE regulatory_political_risks (risk_id INT, company_id TEXT, ticker TEXT, isin TEXT, symbol TEXT, "
                "policy_name TEXT, risk_type TEXT, factor_type TEXT, severity_score REAL, probability REAL, "
                "net_impact_score REAL, time_horizon TEXT, created_at TEXT, coverage_status TEXT)")
    con.execute("INSERT INTO regulatory_political_risks VALUES "
                "(1,'AAA','AAA',?,'AAA','Export incentive','positive','policy',3,0.5,2.0,'lt','2024-01-15','ok'),"
                "(2,'ITC','ITC',?,'ITC','__NO_POLICY_TEMPLATE__','neutral','policy',1,0.1,0.0,'lt','2024-01-15','ok')",
                [ISIN_A, ISIN_ITC])
    con.execute("CREATE TABLE geographic_exposure (company_id TEXT, country_id TEXT, revenue_share_pct REAL, asset_exposure_pct REAL, created_at TEXT)")
    con.execute("INSERT INTO geographic_exposure VALUES ('ITC','EU',40.0,NULL,'2024-01-01')")
    con.execute("CREATE TABLE countries (country_id TEXT, country_name TEXT, political_stability_score REAL, rule_of_law_index REAL, currency TEXT)")
    con.execute("INSERT INTO countries VALUES ('EU','Europe / EU',1,1,'EUR')")
    con.execute("CREATE TABLE mkt_commodity_daily (date DATE, commodity TEXT, ticker TEXT, open REAL, high REAL, low REAL, close REAL, adj_close REAL, volume REAL, source TEXT)")
    con.execute("INSERT INTO mkt_commodity_daily VALUES ('2024-01-01','Crude Oil','CL',80,81,79,80,80,10,'x')")
    con.execute("CREATE TABLE mkt_commodity_monthly (month DATE, series TEXT, unit TEXT, value REAL, source TEXT)")
    con.commit()
    con.close()


def _w4_fixture(dirpath):
    dirpath.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(dirpath / "policy_dated.db"))
    con.execute("CREATE TABLE dated_items (item_id INT, source_name TEXT, doc_kind TEXT, published_at TEXT, "
                "published_date TEXT, timestamp_origin TEXT, fetched_at TEXT, url TEXT, pdf_url TEXT, title TEXT, "
                "body TEXT, content_hash TEXT, symbols_json TEXT, isins_json TEXT, sectors_json TEXT, extra_json TEXT)")
    # "ITC (HS)" / "ITC HS" is Harmonized System, NOT ITC Ltd: must produce no ITC policy edge even when isins_json carries ITC ISIN.
    con.execute("INSERT INTO dated_items VALUES (1,'DGFT','notif','2024-01-10','2024-01-10','source','2024-01-11',NULL,NULL,"
                "'ITC (HS) classification chapter 88 update',NULL,'h',?, ?, '[]','{}')",
                [json.dumps(["ITC"]), json.dumps([ISIN_ITC])])
    con.execute("INSERT INTO dated_items VALUES (3,'DGFT','notif','2024-02-10','2024-02-10','source','2024-02-11',NULL,NULL,"
                "'Amendment under Chapter 29 of ITC HS, 2022 Schedule I',NULL,'h3',?, ?, '[]','{}')",
                [json.dumps(["ITC"]), json.dumps([ISIN_ITC])])
    con.execute("INSERT INTO dated_items VALUES (2,'RBI','circular','2024-05-01','2024-05-01','source','2024-05-02',NULL,NULL,"
                "'FEMA export realisation circular',NULL,'h2','[]',?, '[]','{}')",
                [json.dumps([ISIN_A])])
    con.commit()
    con.close()


def _panel_fixture(path):
    pd.DataFrame({
        "entity_id": ["INE001A", "INE002B", "INE154A", "INE999Q"],
        "isin": [ISIN_A, ISIN_B, ISIN_ITC, ISIN_QUAR],
        "date": pd.to_datetime(["2024-01-31"] * 4),
        "adv_20d": [1e7, 1e7, 1e7, 1e7],
    }).to_parquet(path)


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    root = tmp_path_factory.mktemp("econ")
    snap, eq = root / "snap.duckdb", root / "eq.db"
    _snapshot_fixture(snap)
    _equity_fixture(eq)
    _w4_fixture(root / "w4")
    panel = root / "panel.parquet"
    _panel_fixture(panel)
    out = root / "graph.duckdb"
    result = build_economy_graph(snap, eq, root / "w4", panel, out)
    return {"out": out, "result": result, "root": root}


def _q(path, sql):
    con = duckdb.connect(str(path), read_only=True)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def test_decision8_segment_overrides_nse(built):
    rows = _q(built["out"],
              f"SELECT sector_ours, label_source FROM nodes WHERE isin='{ISIN_A}'")
    assert rows[0][0] == "Healthcare" and rows[0][1] == "segment_revenue"
    edges = _q(built["out"],
               f"SELECT dst_node_id, derivation_method FROM edges WHERE edge_type='sector_membership' "
               f"AND src_node_id='company:{ISIN_A}'")
    assert edges and edges[0][1] == "decision8_pit"


def test_isin_resolution_across_symbol_change():
    windows = pd.DataFrame({
        "symbol": ["BBB", "BBBNEW", "AAA"],
        "isin": [ISIN_B, ISIN_B, ISIN_A],
        "first_date": ["2020-01-01", "2023-07-01", "2020-01-01"],
        "last_date": ["2023-06-30", "2025-12-31", "2025-12-31"],
    })
    ie = pd.DataFrame({"isin": [ISIN_A, ISIN_B], "entity_id": ["INE001A", "INE002B"]})
    r = SymbolResolver(windows, ie)
    assert r.resolve_symbol("BBB", "2023-01-01") == ISIN_B
    assert r.resolve_symbol("BBBNEW", "2024-01-01") == ISIN_B
    assert r.resolve_symbol("NOPE", "2024-01-01") is None


def test_pit_invariant_2024_filing_excluded_at_2023(built):
    rows = _q(built["out"],
              f"SELECT known_at FROM edges WHERE src_node_id='company:{ISIN_A}' "
              "AND edge_type='input_output_commodity' AND derivation_method='ar_facts_keyword'")
    assert rows and all(str(r[0]).startswith("2024") for r in rows)
    early = _q(built["out"],
               f"SELECT count(*) FROM edges WHERE src_node_id='company:{ISIN_A}' "
               "AND known_at <= TIMESTAMP '2023-12-31' AND derivation_method='ar_facts_keyword'")
    assert early[0][0] == 0


def test_quarantine_sentinel_and_itc_hs_excluded(built):
    assert _q(built["out"], f"SELECT count(*) FROM nodes WHERE isin='{ISIN_QUAR}'")[0][0] == 0
    assert _q(built["out"], "SELECT count(*) FROM nodes WHERE name='__NO_POLICY_TEMPLATE__'")[0][0] == 0
    assert _q(built["out"],
              "SELECT count(*) FROM edges WHERE evidence_text LIKE '%__NO_POLICY_TEMPLATE__%'")[0][0] == 0
    # "ITC (HS)" W4 row must not create a policy edge to ITC Ltd.
    itc_policy = _q(built["out"],
                    f"SELECT count(*) FROM edges WHERE src_node_id='company:{ISIN_ITC}' "
                    "AND edge_type='policy_exposure'")
    # ITC may still get geo edges, but no policy edge from the HS row (and none at all here).
    assert itc_policy[0][0] == 0
    assert acronym_blocked("ITC", "DGFT ITC (HS) 2024 notification") is True
    assert acronym_blocked("ITC", "Chapter 29 of ITC HS, 2022") is True
    assert acronym_blocked("ITC", "ITC (US) 2022") is True
    assert acronym_blocked("ITC", "ITC Ltd results") is False


def test_audit_completeness_and_build_run(built):
    s = summarize_graph(built["out"], built["root"] / "panel.parquet")
    assert s["audit_missing_run_or_source_edges"] == 0
    assert s["audit_missing_run_or_source_nodes"] == 0
    assert s["quarantine_fixture_nodes"] == 0 and s["quarantine_fixture_edges"] == 0
    assert s["pit_null_unflagged_edges"] == 0
    assert len(s["build_run"]) >= 1
    assert _q(built["out"], "SELECT count(*) FROM edges WHERE run_id IS NULL")[0][0] == 0


def test_coverage_and_edge_families(built):
    s = summarize_graph(built["out"], built["root"] / "panel.parquet")
    # universe fixture has 4 entities incl. quarantined INE999Q (never a node);
    # coverage is over the 3 real ones present in the graph universe check.
    assert s["total_nodes"] >= 3
    for fam in ("sector_membership", "input_output_commodity", "competitor_peer",
                "import_export_geo", "logistics_exposure", "policy_exposure"):
        assert fam in s["edges_by_type"], fam
    usdinr = _q(built["out"],
                f"SELECT direction FROM edges WHERE src_node_id='company:{ISIN_ITC}' "
                "AND dst_node_id='commodity:usdinr'")
    assert usdinr and usdinr[0][0] == 1  # net exporter -> +1


def test_company_entity_edges_are_peer_analog_not_supplier(built):
    # T-315: company_entity_edges company-company rows are transcript
    # text-similarity analogs (business_analog / financial_analog), never
    # supplier/customer links. They must land as undated peer_analog.
    bad = _q(built["out"],
             "SELECT count(*) FROM edges WHERE edge_type='supplier_customer' "
             "AND src_table='company_entity_edges'")
    assert bad[0][0] == 0
    rows = _q(built["out"],
              "SELECT src_node_id, dst_node_id, derivation_method, known_at FROM edges "
              "WHERE edge_type='peer_analog' AND src_table='company_entity_edges'")
    assert rows, "fixture ITC->AAA analog row must become peer_analog"
    assert any(r[0] == f"company:{ISIN_ITC}" and r[1] == f"company:{ISIN_A}" for r in rows)
    assert all("analog" in r[2] and r[2].endswith("_static_undated") for r in rows)
    assert all(r[3] is None for r in rows)
    # Genuine dated supplier links (tg_orders / bse_ann order wins) stay
    # supplier_customer and dated.
    sc = _q(built["out"],
            "SELECT count(*) FROM edges WHERE edge_type='supplier_customer' "
            "AND known_at IS NOT NULL")
    assert sc[0][0] >= 1


def test_small_slice_cli_build(tmp_path):
    snap, eq = tmp_path / "s.duckdb", tmp_path / "e.db"
    _snapshot_fixture(snap)
    _equity_fixture(eq)
    _w4_fixture(tmp_path / "w4")
    panel = tmp_path / "p.parquet"
    _panel_fixture(panel)
    out = tmp_path / "small.duckdb"
    res = build_economy_graph(snap, eq, tmp_path / "w4", panel, out, limit_entities=1)
    assert out.is_file() and res["counts"]["nodes"] >= 1
    assert summarize_graph(out, panel)["total_edges"] >= 1


def test_sector_labels_direct(tmp_path):
    snap = tmp_path / "x.duckdb"
    _snapshot_fixture(snap)
    con = duckdb.connect(str(snap), read_only=True)
    try:
        lab = sector_labels(con, {ISIN_A, ISIN_B, ISIN_ITC})
    finally:
        con.close()
    by = {r.isin: r for r in lab.itertuples(index=False)}
    assert by[ISIN_A].sector_ours == "Healthcare"
    assert by[ISIN_A].label_source == "segment_revenue"
    assert int(by[ISIN_A].label_pit) == 1
