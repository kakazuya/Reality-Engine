"""W1 Silo C unit tests (T-271): labels, insider resolution/scale/dedup, shp, dates, loaders.

Tiny synthetic inputs only; no live data. Covers F04, F05, F06, F10, F13, F16, F21, F26 helpers.
"""
from __future__ import annotations

import duckdb
import numpy as np
import pandas as pd
import pytest

from reality_engine.research import silo_holdings as silo


def _windows():
    return pd.DataFrame({
        "symbol": ["LTM", "LTM", "CREATIVE", "CREATIVE"],
        "isin": ["INE111A01011", "INE222B01012", "INE333C01013", "INE444D01014"],
        "first_date": ["2020-01-01", "2024-01-01", "2018-01-01", "2022-01-01"],
        "last_date": ["2023-12-31", "2026-12-31", "2021-12-31", "2026-12-31"],
    })


def test_F04_canonical_sector_casing_and_generic():
    assert silo.canonical_sector("AUTOMOBILE") == "Automobile and Auto Components"
    assert silo.canonical_sector("HEALTHCARE SERVICES") == "Healthcare"
    assert silo.canonical_sector("Information Technology") == "Information Technology"
    assert silo.canonical_sector("Textiles") == "Textiles"
    assert silo.canonical_sector("Diversified") is None
    assert silo.canonical_sector("Other Financial Services") is None
    assert silo.canonical_sector("") is None
    assert silo.canonical_sector(None) is None


def test_R1_taxonomy_known_at_uses_financial_filings_only():
    # HDFC shape (C_check_2 R1): INDAS filing 2019 is not evidence for the NBFC label.
    df = pd.DataFrame({
        "ent": ["INE001A"] * 3,
        "taxonomy": ["INDAS", "NBFC", "BANKING"],
        "known_at_utc": pd.to_datetime(["2019-01-24T10:00", "2020-01-28T10:00", "2021-03-01T10:00"])})
    got = silo.taxonomy_known_at(df)
    assert str(got["taxonomy_known_at"].iloc[0])[:10] == "2020-01-28"
    # entity with no financial filing gets no taxonomy known_at (never the overall min)
    other = silo.taxonomy_known_at(df[df["taxonomy"] == "INDAS"])
    assert len(other) == 0


def test_R1_bse_kw_known_at_uses_sector_matching_filings():
    bm = pd.DataFrame({
        "isin": ["INE001A01010"] * 3,
        "industry": ["Fabricated Metals", "Computers - Software", "Computers - Software"],
        "known_at_utc": pd.to_datetime(["2015-01-01", "2020-06-01", "2019-06-01"])})
    got = silo.bse_kw_known_at(bm, {"INE001A01010": "Information Technology"})
    assert str(got["bse_kw_known_at"].iloc[0])[:10] == "2019-06-01"  # earliest IT filing, not 2015 metals
    assert silo.segment_sector_of("Finance - Housing") == "Financial Services"
    assert silo.segment_sector_of("Miscellaneous") is None


def test_R2_segment_uses_earlier_years_and_earliest_same_sector_known():
    seg = pd.DataFrame({
        "isin": ["INE001A01010"] * 4 + ["INE002B01011"] * 3,
        "fiscal_year": ["2020-03-31", "2020-03-31", "2025-03-31", "2025-03-31",
                        "2019-03-31", "2026-03-31", "2026-03-31"],
        "item": ["Software segment revenue", "Other segment revenue",
                 "Software segment revenue", "Other segment revenue",
                 "Steel segment revenue", "Miscellaneous segment revenue", "Other segment revenue"],
        "value": [80.0, 20.0, 90.0, 10.0, 50.0, 30.0, 70.0],
        "known_at_utc": pd.to_datetime(["2020-06-01", "2020-06-01", "2025-06-01", "2025-06-01",
                                        "2019-07-01", "2026-06-01", "2026-09-01"])})
    got = silo._segment_label_frame(seg).set_index("isin")
    # latest mapped FY is 2025, but the same sector was evidenced in 2020 -> known_at 2020
    assert got.loc["INE001A01010", "sector_ours_seg"] == "Information Technology"
    assert str(got.loc["INE001A01010", "segment_known_at"])[:10] == "2020-06-01"
    # latest FY unmapped (Other) -> falls back to earlier mapped FY (2019 steel)
    assert got.loc["INE002B01011", "sector_ours_seg"] == "Metals & Mining"
    assert str(got.loc["INE002B01011", "segment_known_at"])[:10] == "2019-07-01"


def test_R2_bse_master_and_precedence_tiny_build(tmp_path):
    con = duckdb.connect(":memory:")
    con.execute("""CREATE TABLE company_industry (isin VARCHAR, symbol VARCHAR, series VARCHAR, macro VARCHAR,
        sector VARCHAR, industry VARCHAR, basic_industry VARCHAR, index_list VARCHAR, listing_date VARCHAR, fetched_at VARCHAR)""")
    con.execute("INSERT INTO company_industry VALUES ('INE002B01011','BBB','EQ',NULL,'Capital Goods','Machinery','','','2020-01-01','2026-01-01')")
    con.execute("""CREATE TABLE isin_entity (isin VARCHAR, entity_id VARCHAR)""")
    con.execute("INSERT INTO isin_entity VALUES ('INE001A01010','INE001A'),('INE002B01011','INE002B'),('INE003C01012','INE003C')")
    con.execute("""CREATE TABLE board_meetings (isin VARCHAR, industry VARCHAR, known_at_utc TIMESTAMP)""")
    con.execute("INSERT INTO board_meetings VALUES ('INE002B01011','Computers - Software','2020-01-01')")
    con.execute("""CREATE TABLE corporate_actions (isin VARCHAR, industry VARCHAR)""")
    con.execute("""CREATE TABLE results_key (trading_isin VARCHAR, taxonomy VARCHAR, known_at_utc TIMESTAMP)""")
    con.execute("""CREATE TABLE ar_facts (isin VARCHAR, fiscal_year VARCHAR, item VARCHAR, value DOUBLE, known_at_utc TIMESTAMP)""")
    con.execute("INSERT INTO ar_facts VALUES ('INE001A01010','2020-03-31','Software segment revenue',80,'2020-06-01'),"
                "('INE001A01010','2025-03-31','Software segment revenue',90,'2025-06-01')")
    con.execute("""CREATE TABLE security_master (isin VARCHAR, nse_listing_date VARCHAR, first_trade VARCHAR, last_trade VARCHAR, bse_code VARCHAR, nse_symbol VARCHAR)""")
    con.execute("INSERT INTO security_master VALUES ('INE001A01010','2019-01-01','2019-01-01','2026-01-01',NULL,'AAA'),"
                "('INE002B01011','2019-01-01','2019-01-01','2026-01-01',NULL,'BBB'),"
                "('INE003C01012','2019-01-01','2019-01-01','2026-01-01','500001','CCC')")
    con.execute("""CREATE TABLE bse_code_isin (sc_code VARCHAR, isin VARCHAR, first_date VARCHAR, last_date VARCHAR)""")
    con.execute("INSERT INTO bse_code_isin VALUES ('500001','INE003C01012','2019-01-01','2026-01-01')")
    con.execute("""CREATE TABLE symbol_isin_history (isin VARCHAR, first_date VARCHAR, last_date VARCHAR)""")
    master = tmp_path / "bse_master.csv"
    master.write_text("scrip_code,industry,sector,group,as_of_date\n"
                      "500001,Textile Products,,Textiles,2026-01-15\n"
                      ",,Power,,2026-01-15\n")  # second row: no ISIN/scrip -> dropped
    labelled, unlab = silo._build_company_industry(con, tmp_path, None, None, master)
    con.close()
    by_isin = labelled.set_index("isin")
    assert by_isin.loc["INE001A01010", "sector"] == "Information Technology"
    assert by_isin.loc["INE001A01010", "label_source"] == "segment_revenue"
    assert by_isin.loc["INE001A01010", "label_pit"] == 1
    assert str(by_isin.loc["INE001A01010", "known_at"])[:10] == "2020-06-01"  # earliest same-sector FY
    # dated BSE keyword now beats the undated NSE label (was masked, 374 ISINs)
    assert by_isin.loc["INE002B01011", "label_source"] == "bse_industry_keyword"
    assert by_isin.loc["INE002B01011", "label_pit"] == 1
    # scrip-code master row fills the rest as pit=0 bse_master
    assert by_isin.loc["INE003C01012", "label_source"] == "bse_master"
    assert by_isin.loc["INE003C01012", "label_pit"] == 0
    assert by_isin.loc["INE003C01012", "sector"] == "Textiles"
    assert len(unlab) == 0


def test_F05_resolve_renames_and_reused_symbols():
    ins = pd.DataFrame({
        "symbol": ["LTM", "LTM", "CREATIVE", "CREATIVE", "NOPE", "CREATIVE"],
        "known_at_utc": pd.to_datetime(["2021-06-01T10:00Z", "2024-06-01T10:00Z",
                                          "2020-06-01T10:00Z", "2023-06-01T10:00Z", "2024-01-01T10:00Z",
                                          "2017-01-01T10:00Z"], utc=True),
    })
    got = silo.resolve_insider_entities(ins, _windows())
    # LTM prefixes differ (INE111A vs INE222B) so it is REUSED by prefix rule:
    # in-window rows resolve to their window's issuer.
    assert got["isin_resolved"].iloc[0] == "INE111A01011"
    assert got["isin_resolved"].iloc[1] == "INE222B01012"
    assert got["isin_resolved"].iloc[2] == "INE333C01013"
    assert got["isin_resolved"].iloc[3] == "INE444D01014"
    assert pd.isna(got["isin_resolved"].iloc[4])
    # D6: reused symbol outside every window stays unresolved (no nearest guess).
    assert pd.isna(got["isin_resolved"].iloc[5])
    assert got["resolve_rule"].iloc[5] == "reused_unresolved"


def test_F05_resolve_rename_same_issuer_ignores_window():
    # Same issuer prefix (INE001A) with an ISIN change: pre-change rows still resolve.
    w = pd.DataFrame({
        "symbol": ["OLDSYM", "OLDSYM"], "isin": ["INE001A01010", "INE001A01028"],
        "first_date": ["2015-01-01", "2022-03-01"], "last_date": ["2022-02-28", "2026-12-31"]})
    ins = pd.DataFrame({"symbol": ["OLDSYM", "OLDSYM"],
                        "known_at_utc": pd.to_datetime(["2019-01-01T10:00Z", "2019-06-01T10:00Z"], utc=True)})
    got = silo.resolve_insider_entities(ins, w)
    assert got["entity_id"].tolist() == ["INE001A", "INE001A"]
    assert got["isin_resolved"].iloc[0] == "INE001A01010"


def test_R3_split_unresolved_insider_moves_null_isin_with_reason():
    df = pd.DataFrame({
        "isin_resolved": pd.array(["INE001A01010", None, None, "INE002B01011"], dtype="string"),
        "resolve_rule": ["single_entity_window", "unmatched", "reused_unresolved", "reused_window"],
        "symbol": ["AAA", "NOPE", "CREATIVE", "BBB"], "src_row": ["r1", "r2", "r3", "r4"]})
    canon, unres = silo.split_unresolved_insider(df)
    assert canon["src_row"].tolist() == ["r1", "r4"]
    assert canon["isin_resolved"].notna().all()
    assert unres["src_row"].tolist() == ["r2", "r3"]
    assert unres["unresolved_reason"].tolist() == [
        "symbol_not_in_any_window", "reused_symbol_outside_all_windows"]


def test_R4_prev_app_id_inert_on_held_shape_revision_key_chains():
    # Realistic held shape (R4 proof): app_id is an ingest enumeration ('1106'),
    # prev_app_id is a genuine NSE id ('23520') whose original filing is not held.
    # The prev path cannot join; the Revision-key path supersedes, and chains.
    df = pd.DataFrame({
        "isin_resolved": ["INE001A01010"] * 3, "person_raw": ["A Shah"] * 3,
        "person_norm": ["A SHAH"] * 3, "transaction_type": ["Buy"] * 3,
        "acquisition_mode": ["Market Purchase"] * 3,
        "securities_value_clean": [1000.0, 1200.0, 1100.0],
        "trade_from": pd.to_datetime(["2024-01-05"] * 3), "intimation_date": pd.to_datetime(["2024-01-06"] * 3),
        "known_at_utc": pd.to_datetime(["2024-01-06T10:00Z", "2024-01-08T10:00Z", "2024-01-10T10:00Z"], utc=True),
        "app_id": ["1106", "1107", "1108"], "prev_app_id": [pd.NA, "23520", "23520"],
        "submission_type": ["Original", "Revision", "Revision"],
        "src_row": ["mbel_orig", "mbel_rev1", "mbel_rev2"]})
    out = silo.dedup_canonical_insider(df).set_index("src_row")
    # superseded_by carries the keeper's row index (src_row kept alongside)
    assert bool(out.loc["mbel_orig", "is_superseded"]) and out.loc["mbel_orig", "superseded_by"] == "1"
    assert bool(out.loc["mbel_rev1", "is_superseded"]) and out.loc["mbel_rev1", "superseded_by"] == "2"
    assert not bool(out.loc["mbel_rev2", "is_superseded"])


def test_R4_dedup_key_ignores_mode():
    df = pd.DataFrame({
        "isin_resolved": ["INE001A01010"] * 2, "person_raw": ["A Shah"] * 2,
        "person_norm": ["A SHAH"] * 2, "transaction_type": ["Buy"] * 2,
        "acquisition_mode": ["Market Purchase", "Market purchase "],
        "securities_value_clean": [1000.0, 1000.0],
        "trade_from": pd.to_datetime(["2024-01-05"] * 2), "intimation_date": pd.to_datetime(["2024-01-06"] * 2),
        "known_at_utc": pd.to_datetime(["2024-01-06T10:00Z", "2024-01-07T10:00Z"], utc=True),
        "prev_app_id": [pd.NA, pd.NA], "src_row": ["m1", "m2"]})
    out = silo.dedup_canonical_insider(df)
    assert out[out["is_superseded"]]["src_row"].tolist() == ["m2"]


def test_F06_value_validation_quarantine_and_replace():
    df = pd.DataFrame({
        "securities_qty": [100.0, 100.0, 100.0, 100.0],
        "securities_value": [1000.0, 1_000_000.0, 500.0, 999_999.0],
        "acquisition_mode": ["Market Purchase", "Market Purchase", "Market Sale", "ESOP"],
        "close": [10.0, 10.0, 10.0, 10.0]})
    out = silo.validate_insider_values(df)
    assert out["value_quarantined"].tolist() == [False, True, False, False]
    assert out["securities_value_clean"].iloc[1] == 1000.0  # qty x close replaces 100x slip
    assert out["securities_value"].iloc[1] == 1_000_000.0  # raw kept


def test_F10_dedup_person_side_and_revision():
    df = pd.DataFrame({
        "isin_resolved": ["INE001A01010"] * 4, "person_raw": ["A Shah", "a  shah", "B Patel", "A Shah"],
        "person_norm": [silo.normalize_person(x) for x in ["A Shah", "a  shah", "B Patel", "A Shah"]],
        "transaction_type": ["Buy", "Buy", "Buy", "Sell"],
        "acquisition_mode": ["Market Purchase"] * 4,
        "securities_value_clean": [1000.0, 1000.0, 1000.0, 1000.0],
        "trade_from": pd.to_datetime(["2024-01-05"] * 4), "intimation_date": pd.to_datetime(["2024-01-06"] * 4),
        "known_at_utc": pd.to_datetime(["2024-01-06T10:00Z", "2024-01-07T10:00Z",
                                          "2024-01-06T10:00Z", "2024-01-06T10:00Z"], utc=True),
        "prev_app_id": [pd.NA, pd.NA, pd.NA, pd.NA], "src_row": ["r1", "r2", "r3", "r4"]})
    out = silo.dedup_canonical_insider(df)
    superseded = out[out["is_superseded"]]["src_row"].tolist()
    assert superseded == ["r2"]  # same person+side+date+value refiled; different person/side kept


def test_F10_revision_supersession_numeric_app_id():
    # D4: real prev_app_id values are numeric NSE app ids matched against app_id.
    df = pd.DataFrame({
        "isin_resolved": ["INE001A01010"] * 3, "person_raw": ["A Shah"] * 3,
        "person_norm": ["A SHAH"] * 3, "transaction_type": ["Buy"] * 3,
        "acquisition_mode": ["Market Purchase"] * 3,
        "securities_value_clean": [1000.0, 1200.0, 900.0],
        "trade_from": pd.to_datetime(["2024-01-05"] * 3), "intimation_date": pd.to_datetime(["2024-01-06"] * 3),
        "known_at_utc": pd.to_datetime(["2024-01-06T10:00Z", "2024-01-08T10:00Z", "2024-01-09T10:00Z"], utc=True),
        "app_id": ["23520", "24001", "24002"], "prev_app_id": [pd.NA, "23520", pd.NA],
        "submission_type": ["Original", "Revision", "Original"],
        "src_row": ["x1", "x2", "x3"]})
    out = silo.dedup_canonical_insider(df)
    sup = out[out["is_superseded"]]["src_row"].tolist()
    assert "x1" in sup  # superseded by the revision naming its app_id (and revision key)
    assert out.loc[out["src_row"] == "x1", "superseded_by"].iloc[0] is not None


def test_F13_shp_clean_split_and_quarantine():
    shp = pd.DataFrame({
        "record_id": ["a", "b", "c", "d"], "symbol": ["AAA", "AAA", "BBB", "CCC"],
        "isin": ["INE001A01010", None, "INE002B01011", "INE003C01012"],
        "quarter_end": ["2024-03-31", "2024-02-15", "2024-06-30", "2024-09-30"],
        "promoter_pct": [50.0, 51.0, 7405.0, 40.0], "public_pct": [50.0, 49.0, 2595.0, 60.0],
        "known_at_utc": pd.to_datetime(["2024-04-10T10:00Z"] * 4, utc=True)})
    w = pd.DataFrame({"symbol": ["AAA", "BBB", "CCC"], "isin": ["INE001A01010", "INE002B01011", "INE003C01012"],
                      "first_date": ["2020-01-01"] * 3, "last_date": ["2026-12-31"] * 3})
    ie = pd.DataFrame({"isin": w["isin"], "entity_id": w["isin"].str[:7]})
    clean, events = silo.clean_shp_frame(shp, w, ie)
    assert clean["symbol"].tolist() == ["AAA", "CCC"]
    assert len(clean) == 2 and len(events) == 2
    assert events["event_kind"].tolist()[0] == "mid_quarter_event"
    assert "quarantined_scale" in events["event_kind"].tolist()
    assert clean["promoter_pct"].max() <= 100
    assert clean["isin"].notna().all()


def test_F13_shp_unresolved_isin_quarantined():
    # D2: quarterly row with no resolvable ISIN must not enter clean.
    shp = pd.DataFrame({
        "record_id": ["z"], "symbol": ["NOPE"], "isin": [None],
        "quarter_end": ["2024-03-31"], "promoter_pct": [50.0], "public_pct": [50.0],
        "known_at_utc": pd.to_datetime(["2024-04-10T10:00Z"], utc=True)})
    w = pd.DataFrame({"symbol": ["AAA"], "isin": ["INE001A01010"],
                      "first_date": ["2020-01-01"], "last_date": ["2026-12-31"]})
    ie = pd.DataFrame({"isin": w["isin"], "entity_id": w["isin"].str[:7]})
    clean, events = silo.clean_shp_frame(shp, w, ie)
    assert len(clean) == 0
    assert events["event_kind"].tolist() == ["unresolved_isin"]


def test_F30_policy_date_formats():
    assert str(silo.parse_policy_date("2024-01-05")[0])[:10] == "2024-01-05"
    assert str(silo.parse_policy_date("2024-01-05 10:00:00")[0])[:10] == "2024-01-05"
    assert str(silo.parse_policy_date("2026-27")[0])[:10] == "2026-04-01"
    assert str(silo.parse_policy_date("FY2022-23")[0])[:10] == "2022-04-01"
    assert str(silo.parse_policy_date("June 2021")[0])[:10] == "2021-06-01"
    assert str(silo.parse_policy_date("1. 10. 2024")[0])[:10] == "2024-10-01"
    assert silo.parse_policy_date("date of assent to the Finance Bill")[1] is None
    assert silo.parse_policy_date("next year")[1] is None


def test_F21_date_parses():
    raw = '{"Date of credit/debit of shares in depository account/ transfer of physical shares": "1/31/2019 12:00:00 AM"}'
    got = silo.parse_bse_insider_known_at_utc(raw)
    assert str(got)[:10] == "2019-01-31"
    assert pd.isna(silo.parse_bse_insider_known_at_utc("{}"))
    assert pd.isna(silo.parse_bse_insider_known_at_utc("not json"))
    assert pd.isna(silo.corporate_action_known_at_utc(None))
    assert str(silo.corporate_action_known_at_utc("2024-01-05"))[:10] == "2024-01-05"


def _tiny_con():
    con = duckdb.connect(":memory:")
    con.execute("""CREATE TABLE nse_insider (symbol VARCHAR, acquirer_name VARCHAR, securities_qty DOUBLE,
        acquisition_mode VARCHAR, known_at_utc TIMESTAMP, transaction_type VARCHAR,
        securities_value DOUBLE, intimation_date VARCHAR)""")
    con.execute("""CREATE TABLE nse_symbol_isin (symbol VARCHAR, isin VARCHAR, first_date DATE, last_date DATE, src VARCHAR)""")
    con.execute("""CREATE TABLE symbol_isin_history (exchange VARCHAR, symbol VARCHAR, isin VARCHAR,
        first_date VARCHAR, last_date VARCHAR, n_days BIGINT)""")
    con.execute("""CREATE TABLE isin_entity (isin VARCHAR, entity_id VARCHAR)""")
    con.execute("""CREATE TABLE px_daily (entity_id VARCHAR, date DATE, exch VARCHAR, close DOUBLE)""")
    con.execute("""CREATE TABLE t118_rebal (date DATE)""")
    con.execute("CREATE TABLE shp_index (isin VARCHAR, quarter_end VARCHAR, promoter_pct DOUBLE, known_at_utc TIMESTAMP)")
    return con


def test_F05_F06_F10_load_insider_and_build_ownership_tiny():
    from reality_engine.research import factor_weights as fw
    from reality_engine.research import forward_fundamentals_store as ffs

    con = _tiny_con()
    # Renamed symbol: window starts 2024, trade in 2021 must still resolve (same issuer).
    con.execute("INSERT INTO nse_symbol_isin VALUES ('LTM','INE001A01010','2024-01-01','2026-12-31','observed')")
    con.execute("INSERT INTO isin_entity VALUES ('INE001A01010','INE001A')")
    con.execute("INSERT INTO px_daily VALUES ('INE001A','2019-01-02','NSE',10.0), ('INE001A','2024-01-02','NSE',10.0)")
    con.execute("""INSERT INTO nse_insider VALUES
        ('LTM','A Shah',100,'Market Purchase','2019-01-02 10:00:00','Buy',1000,'2019-01-02'),
        ('LTM','B Patel',100,'Market Purchase','2019-01-02 10:00:00','Buy',1000,'-'),
        ('LTM','A Shah',100,'Market Purchase','2019-01-02 10:00:00','Buy',1000000,'2019-01-03')""")
    con.execute("INSERT INTO t118_rebal VALUES ('2019-01-31')")
    con.execute("""CREATE TABLE shp_index_clean (isin VARCHAR, entity_id VARCHAR, quarter_end VARCHAR,
        promoter_pct DOUBLE, known_at_utc TIMESTAMP)""")
    sessions = pd.DatetimeIndex(pd.to_datetime(["2019-01-02", "2019-01-31"]))
    out = ffs.load_insider(con, sessions)
    # Both persons kept (dedup includes person); '-' intimation falls back to known_at;
    # the 1000x row is replaced by qty x close = 1000. Net = 3000 in the 91d window.
    assert out["insider_net_3m"].tolist() == [3000.0]
    con.execute("INSERT INTO shp_index_clean VALUES ('INE001A01010','INE001A','2019-03-31',50.0,'2019-04-10 10:00:00')")
    cal = pd.DataFrame({"date": sessions})
    promoter, insider = fw.build_ownership(con, cal)
    assert len(promoter) == 1
    # D5: build_ownership px-validates too (never raw): same 3000 net as load_insider.
    assert insider["insider_net_3m"].tolist() == [3000.0]
    con.close()


def test_D5_build_ownership_requires_shp_clean():
    from reality_engine.research import factor_weights as fw

    con = _tiny_con()  # no shp_index_clean table
    sessions = pd.DatetimeIndex(pd.to_datetime(["2019-01-02"]))
    cal = pd.DataFrame({"date": sessions})
    with pytest.raises(RuntimeError, match="shp_index_clean"):
        fw.build_ownership(con, cal)
    con.close()


def test_F10_hook_none_then_table():
    from reality_engine.research import info_speed as ispd

    con = duckdb.connect(":memory:")
    assert ispd.canonical_insider_events(con) is None
    con.execute("CREATE TABLE insider_trades_v2 (isin VARCHAR, known_at_utc TIMESTAMP, is_superseded BOOLEAN)")
    con.execute("INSERT INTO insider_trades_v2 VALUES ('INE001A01010','2019-01-02 10:00:00',false),"
                "('INE001A01010','2019-01-03 10:00:00',true)")
    got = ispd.canonical_insider_events(con)
    assert len(got) == 1  # D5: superseded excluded by default
    assert len(ispd.canonical_insider_events(con, include_superseded=True)) == 2
    con.close()


def _load_data_test(filename):
    """Load a data_audit test module by path (R5 degenerate proofs call the real asserts)."""
    import importlib.util
    from pathlib import Path

    path = Path(__file__).parent / "data_audit" / filename
    spec = importlib.util.spec_from_file_location(filename[:-3], path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_R5_F06_blanked_clean_value_fails():
    mod = _load_data_test("test_F06_insider_scale.py")
    con = duckdb.connect(":memory:")
    con.execute("""CREATE TABLE insider_trades_v2 (value_quarantined BOOLEAN, close_used DOUBLE,
        securities_qty DOUBLE, securities_value_clean DOUBLE, securities_value DOUBLE,
        is_superseded BOOLEAN, acquisition_mode VARCHAR)""")
    con.execute("INSERT INTO insider_trades_v2 SELECT true, 10.0, 100.0, NULL, 1000000.0, false, 'Market Purchase' FROM range(150)")
    with pytest.raises(AssertionError, match="NULL clean"):
        mod.test_F06_insider_value_scale(con)
    con.close()


def test_R5_F10_blanked_clean_value_fails():
    mod = _load_data_test("test_F10_insider_canonical.py")
    con = duckdb.connect(":memory:")
    con.execute("""CREATE TABLE insider_trades_v2 (isin VARCHAR, person_norm VARCHAR, transaction_type VARCHAR,
        trade_from DATE, securities_value_clean DOUBLE, is_superseded BOOLEAN, securities_value DOUBLE,
        app_id VARCHAR, prev_app_id VARCHAR, known_at_utc TIMESTAMP)""")
    con.execute("""INSERT INTO insider_trades_v2 SELECT 'INE001A01010', 'PERSON ' || CAST(i AS VARCHAR), 'Buy',
        DATE '2024-01-05', NULL, false, 1000.0, CAST(i AS VARCHAR), NULL,
        TIMESTAMP '2024-01-06 10:00:00' FROM range(200000) AS t(i)""")
    with pytest.raises(AssertionError, match="NULL clean"):
        mod.test_F10_canonical_insider_dedup(con)
    con.close()


def test_R5_F13_blanked_pct_and_quarter_fail():
    mod = _load_data_test("test_F13_shp_quarterly.py")
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE shp_index_clean (isin VARCHAR, quarter_end DATE, promoter_pct DOUBLE)")
    con.execute("INSERT INTO shp_index_clean SELECT 'INE001A01010', DATE '2024-03-31', NULL FROM range(30000)")
    with pytest.raises(AssertionError, match="NULL promoter_pct"):
        mod.test_F13_shp_clean_quarterly(con)
    con.execute("UPDATE shp_index_clean SET promoter_pct = 50.0, quarter_end = NULL")
    with pytest.raises(AssertionError, match="NULL quarter_end"):
        mod.test_F13_shp_clean_quarterly(con)
    con.close()


def test_R5_F16_fake_scrip_and_blank_scrip_fail():
    mod = _load_data_test("test_F16_reg30_mapping.py")

    def build(scrip_expr):
        con = duckdb.connect(":memory:")
        con.execute("""CREATE TABLE reg30_entity_map (entity_id VARCHAR, bse_scrip_cd VARCHAR,
            nse_symbol VARCHAR, announcement_source VARCHAR)""")
        con.execute("""CREATE TABLE bse_code_isin (sc_code VARCHAR, isin VARCHAR)""")
        con.execute("INSERT INTO bse_code_isin VALUES ('533022','INE001A01010')")
        con.execute("""CREATE TABLE security_master (isin VARCHAR, bse_code VARCHAR)""")
        con.execute("""CREATE TABLE symbol_isin_history (symbol VARCHAR, exchange VARCHAR)""")
        con.execute("""CREATE VIEW panel AS SELECT 'ENT' || CAST(i AS VARCHAR) AS entity_id FROM range(1, 1201) AS t(i)""")
        con.execute(f"""INSERT INTO reg30_entity_map SELECT 'ENT' || CAST(i AS VARCHAR),
            {scrip_expr}, 'AAA', 'bse_ann' FROM range(1, 1201) AS t(i)""")
        return con

    con = build("'999999'")  # fake scrip: in no held master
    with pytest.raises(AssertionError, match="fake scrip"):
        mod.test_F16_reg30_entity_coverage(con, con)
    con.close()
    con = build("NULL")  # blanked scrip, not flagged nse_missing
    with pytest.raises(AssertionError, match="blank scrip"):
        mod.test_F16_reg30_entity_coverage(con, con)
    con.close()


def test_R5_F25_single_sector_for_everyone_fails():
    mod = _load_data_test("test_F25_panel_sector_v7.py")
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE panel (entity_id VARCHAR, sector VARCHAR)")
    con.execute("""INSERT INTO panel SELECT 'ENT' || CAST(i % 1500 AS VARCHAR), 'Power'
                   FROM range(60000) AS t(i)""")
    with pytest.raises(AssertionError, match="distinct sectors"):
        mod.test_F25_panel_sector_complete(con)
    con.close()


def test_R5_F30_all_policy_reject_fails():
    mod = _load_data_test("test_F30_ei_hygiene.py")
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE bulk_block_deals_clean (isin VARCHAR)")
    con.execute("INSERT INTO bulk_block_deals_clean SELECT 'INE001A01010' FROM range(200000)")
    con.execute("CREATE TABLE security_master_clean (nse_listing_date_raw VARCHAR, nse_listing_date_iso DATE)")
    con.execute("INSERT INTO security_master_clean SELECT NULL, NULL FROM range(8000)")
    con.execute("CREATE TABLE policy_events_clean (effective_date_iso DATE)")
    con.execute("INSERT INTO policy_events_clean SELECT NULL FROM range(25000)")
    con.execute("CREATE TABLE policy_events_reject (id VARCHAR)")
    con.execute("INSERT INTO policy_events_reject SELECT CAST(i AS VARCHAR) FROM range(8516) AS t(i)")
    con.execute("CREATE TABLE tg_order_schedule_clean (isin VARCHAR)")
    con.execute("INSERT INTO tg_order_schedule_clean SELECT 'INE001A01010' FROM range(800)")
    con.execute("CREATE TABLE index_membership_pit (pit_guard VARCHAR)")
    con.execute("INSERT INTO index_membership_pit SELECT 'current_only_not_historical' FROM range(300)")
    with pytest.raises(AssertionError, match="policy dates parsed"):
        mod.test_F30_ei_remaining_tables(con, lambda name: None)
    con.close()
