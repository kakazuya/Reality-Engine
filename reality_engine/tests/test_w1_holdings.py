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


def test_F10_nat_trade_from_refiling_collapses():
    # C3_check_4: SAJHOTELS shape — trade_from NaT on both, different intimation_dates.
    df = pd.DataFrame({
        "isin_resolved": ["INE00MT01022"] * 2, "person_raw": ["LA-TIM LIFE"] * 2,
        "person_norm": ["LA-TIM LIFE"] * 2, "transaction_type": ["Buy"] * 2,
        "acquisition_mode": ["Market Purchase"] * 2,
        "securities_value_clean": [1384200.0, 1384200.0],
        "trade_from": pd.to_datetime([pd.NaT, pd.NaT]),
        "intimation_date": pd.to_datetime(["2025-06-13", "2025-06-16"]),
        "known_at_utc": pd.to_datetime(["2025-06-13T15:59Z", "2025-06-16T07:12Z"], utc=True),
        "prev_app_id": [pd.NA, pd.NA], "src_row": ["nse_insider:543886", "nse_insider:543972"]})
    out = silo.dedup_canonical_insider(df)
    live = out[~out["is_superseded"]]["src_row"].tolist()
    sup = out[out["is_superseded"]]["src_row"].tolist()
    assert live == ["nse_insider:543886"] and sup == ["nse_insider:543972"]


def test_F10_blank_person_normalizes_to_unknown():
    # Latent F10 (behind the dups assert): 506 held BSE rows have NULL person_name.
    assert silo.normalize_person(None) == "UNKNOWN"
    assert silo.normalize_person("  ") == "UNKNOWN"
    assert silo.normalize_person("-") == "UNKNOWN"
    assert silo.normalize_person(" a  shah ") == "A SHAH"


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


# --------------------------------------------------------------------------- #
# R6 (T-271 round 3): fetched master default+mapping, NSE reg30 feed, corp-action known_at
# --------------------------------------------------------------------------- #
def test_R6_master_mapping_variants_and_unmapped_printed(tmp_path, capsys):
    assert silo.canonical_sector("IT") == "Information Technology"
    assert silo.canonical_sector("METALS") == "Metals & Mining"
    assert silo.canonical_sector("INDUSTRIAL MANUFACTURING") == "Capital Goods"
    assert silo.canonical_sector("Media, Entertainment & Publication") == "Media Entertainment & Publication"
    assert silo.canonical_sector("Oil, Gas & Consumable Fuels") == "Oil Gas & Consumable Fuels"
    assert silo.canonical_sector("Diversified") is None  # generic by decision 8: stays unmapped
    master = tmp_path / "master.csv"
    master.write_text(
        "ISIN,scrip_code,name,industry,sector,group,status,as_of_date,source\n"
        "INE001A01010,500001,Co One,Computers - Software,IT,A,Active,2026-12-09,BSE\n"
        "INE002B01011,500002,Co Two,Iron & Steel Products,METALS,A,Active,2026-12-09,BSE\n"
        "INE003C01012,500003,Co Three,Diversified,Diversified,B,Delisted,2026-12-09,BSE\n"
        "INE004D01013,500004,Co Four,Heavy Electrical Equipment,INDUSTRIAL MANUFACTURING,A,Active,2026-12-09,NSE\n",
        encoding="utf-8")
    frame, unmapped = silo.parse_bse_industry_master(master, {})
    assert frame.set_index("isin")["sector_bse_master"].to_dict() == {
        "INE001A01010": "Information Technology", "INE002B01011": "Metals & Mining",
        "INE004D01013": "Capital Goods"}
    assert unmapped == ["Diversified"]  # generic sector+industry printed, never mapped
    silo.load_bse_industry_master(master, {})
    assert "unmapped strings: ['Diversified']" in capsys.readouterr().out


def test_R6_default_master_explicit_wins(tmp_path, monkeypatch):
    fetched = tmp_path / "fetched.csv"
    fetched.write_text("ISIN,industry,sector\nINE001A01010,X,Power\n", encoding="utf-8")
    monkeypatch.setattr(silo, "DEFAULT_BSE_INDUSTRY_MASTER_CSV", fetched)
    assert silo.default_bse_industry_master(None) == fetched
    explicit = tmp_path / "explicit.csv"
    assert silo.default_bse_industry_master(explicit) == explicit
    monkeypatch.setattr(silo, "DEFAULT_BSE_INDUSTRY_MASTER_CSV", tmp_path / "missing.csv")
    assert silo.default_bse_industry_master(None) is None


def test_R6_nse_time_parse_ist_to_utc_and_fallbacks():
    ist = {"exchdisstime": "04-Nov-2026 15:23:36", "sort_date": "2026-11-04 15:23:34"}
    assert str(silo.parse_nse_announcement_time(ist)) == "2026-11-04 09:53:36"  # IST -> UTC
    no_exch = {"exchdisstime": "", "sort_date": "2026-11-04 15:23:34"}
    assert str(silo.parse_nse_announcement_time(no_exch)) == "2026-11-04 09:53:34"
    compact = {"dt": "04112026152334"}
    assert str(silo.parse_nse_announcement_time(compact)) == "2026-11-04 09:53:34"
    assert pd.isna(silo.parse_nse_announcement_time({"exchdisstime": "not a date"}))
    assert pd.isna(silo.parse_nse_announcement_time({}))
    assert pd.isna(silo.parse_nse_announcement_time({"exchdisstime": None}))
    assert pd.isna(silo.parse_nse_announcement_time("not a dict"))
    assert pd.isna(silo.parse_nse_announcement_time(None))


def test_R6_nse_classify_reuses_reg30_rules_and_noise_stays_empty():
    df = pd.DataFrame([
        {"symbol": "AAA", "desc": "Taxation",
         "attchmntText": "GST department issued demand order imposing penalty of Rs. 5 crore under section 73",
         "known_at_utc": pd.Timestamp("2024-01-05 10:00")},
        {"symbol": "AAA", "desc": "Closure of Trading Window",
         "attchmntText": "Trading window shall remain closed for insiders",
         "known_at_utc": pd.Timestamp("2024-01-06 10:00")},
    ])
    cls = silo.classify_nse_announcements(df)
    assert cls["regulatory_tax_tag"].iloc[0] == "gst_order"
    assert cls["regulatory_tax_sev"].iloc[0] > 0
    assert cls["regulatory_tax_tag"].iloc[1] in ("", None)  # routine noise never fires
    assert int(cls["default_distress_sev"].iloc[1]) == 0
    empty = silo.classify_nse_announcements(df.iloc[0:0])
    assert len(empty) == 0 and "regulatory_tax_tag" in empty.columns


def test_R6_nse_entity_resolution_order_and_degenerate():
    df = pd.DataFrame([
        {"symbol": "COV", "sm_isin": None, "known_at_utc": pd.Timestamp("2024-01-05", tz="UTC")},
        {"symbol": "SMI", "sm_isin": "INE002B01011", "known_at_utc": pd.Timestamp("2024-01-05", tz="UTC")},
        {"symbol": "WIN", "sm_isin": None, "known_at_utc": pd.Timestamp("2024-01-05", tz="UTC")},
        {"symbol": "NOPE", "sm_isin": None, "known_at_utc": pd.Timestamp("2024-01-05", tz="UTC")},
    ])
    windows = pd.DataFrame({"symbol": ["WIN"], "isin": ["INE003C01012"],
                            "first_date": ["2020-01-01"], "last_date": ["2026-12-31"]})
    got = silo.resolve_nse_announcement_entities(df, windows, {"COV": "INE001A01010"})
    assert got["entity_id"].tolist()[:3] == ["INE001A", "INE002B", "INE003C"]
    assert got["resolve_rule"].tolist()[:2] == ["coverage_isin", "file_sm_isin"]
    assert pd.isna(got["entity_id"].iloc[3]) and got["resolve_rule"].iloc[3] == "unresolved"
    empty = silo.resolve_nse_announcement_entities(df.iloc[0:0], windows, {})
    assert len(empty) == 0 and {"entity_id", "isin_resolved"} <= set(empty.columns)
    reg = silo.build_reg30_announcements(got.assign(
        desc=["Taxation"] * 4, attchmntText=["x"] * 4, seq_id=["1"] * 4, src_row=["f#0"] * 4), "run-x")
    assert reg["entity_id"].tolist() == ["INE001A", "INE002B", "INE003C"]  # unresolved dropped
    assert reg["run_id"].tolist() == ["run-x"] * 3 and reg["source_feed"].iloc[0] == "nse_announcements"


def _corp_ann(ent, known_utc, text, feed="bse_announcement", ann_id="a1", src="bse_ann:a1"):
    return {"entity_id": ent, "known_at_utc": pd.Timestamp(known_utc, tz="UTC") if known_utc else pd.NaT,
            "text": text, "source_feed": feed, "ann_id": ann_id, "src_row": src}


def test_R6_corp_matching_kmew_record_date_wins_over_earlier_outcome():
    # KMEW shape (hand-checked 2026-12-09): Aug intimation/outcome mention the split, the
    # 2026-10-12 announcement fixes 2026-11-06 as record date. Tier-1 (record date) wins.
    acts = pd.DataFrame([{"id": 999, "isin": "INE0CJD01037", "entity_id": "INE0CJD", "symbol": "KMEW",
                          "subject": "Face Value Split (Sub-Division) - From Rs 5/- To Rs 1/-",
                          "action_type": "SPLIT", "ex_date": "2026-11-06"}])
    anns = pd.DataFrame([
        _corp_ann("INE0CJD", "2026-08-04 14:07:40",
                  "Board Meeting Intimation for sub-division of shares scheduled on 14/08/2026 to consider", ann_id="intim"),
        _corp_ann("INE0CJD", "2026-08-14 11:53:06",
                  "Corporate Action-Outcome of Sub division / Stock Split | disclosure relating to sub-division from Rs 5 to Rs 1", ann_id="outcome"),
        _corp_ann("INE0CJD", "2026-10-12 12:06:51",
                  "Corporate Action-Outcome of Sub division / Stock Split | has fixed Friday, November 06, 2026 as the Record Date for sub-division/ split", ann_id="recdate"),
        _corp_ann("INE0CJD", "2026-10-01 05:00:00",
                  "Closure of Trading Window pursuant to sub-division of equity shares", ann_id="window"),
        _corp_ann("INE0CJD", "2026-11-07 05:00:00",
                  "Record Date for sub-division fixing a later date", ann_id="after-ex"),
    ])
    got = silo.match_corporate_actions(acts, anns, "run-k")
    # C3_check_3 decision: SERVED known_at is always the ex-date fallback; the matcher is
    # informational candidate_* only (unverified, not for backtests).
    assert len(got) == 1 and got["known_at_source"].iloc[0] == "ex_date_fallback"
    assert str(got["known_at_utc"].iloc[0]) == "2026-11-05 18:30:00"  # ex 00:00 IST as UTC
    assert got["candidate_announcement_id"].iloc[0] == "recdate"
    assert got["candidate_match_tier"].iloc[0] == "tier1"
    cand_ist = pd.Timestamp(got["candidate_known_at_utc"].iloc[0], tz="UTC").tz_convert("Asia/Kolkata")
    assert str(cand_ist)[:19] == "2026-10-12 17:36:51"
    assert got["known_at_parse"].iloc[0] == "ex_date_fallback" and got["src_row"].iloc[0] == "corporate_actions:999"


def test_R6_corp_matching_no_stated_date_fallback_and_window_edges():
    acts = pd.DataFrame([
        {"id": 1, "isin": "INE001A01010", "entity_id": "INE001A", "symbol": "AAA", "subject": "Dividend - Rs 5 Per Share",
         "action_type": "DIVIDEND", "ex_date": "2026-06-01"},
        {"id": 2, "isin": "INE002B01011", "entity_id": "INE002B", "symbol": "BBB", "subject": "Bonus 1:1",
         "action_type": "BONUS", "ex_date": "2026-11-06"},
        {"id": 3, "isin": "INE003C01012", "entity_id": "INE003C", "symbol": "CCC", "subject": "Annual General Meeting",
         "action_type": "AGM", "ex_date": "2026-06-01"},
    ])
    anns = pd.DataFrame([
        _corp_ann("INE001A", "2026-05-22 11:18:57",
                  "Board Meeting Outcome | Interim Dividend of Rs 5 per share recommended", ann_id="div1"),
        # >120 days before BBB ex (2026-06-01 is 158 days before 2026-11-06): must not match.
        _corp_ann("INE002B", "2026-06-01 05:00:00", "Record Date for bonus issue", ann_id="too-old"),
    ])
    got = silo.match_corporate_actions(acts, anns, "run-d").set_index("action_id")
    # C3_check_2: tier 2 removed — an outcome with NO stated record date falls back.
    assert got.loc[1, "known_at_source"] == "ex_date_fallback" and pd.isna(got.loc[1, "matched_announcement_id"])
    assert got.loc[2, "known_at_source"] == "ex_date_fallback" and pd.isna(got.loc[2, "matched_announcement_id"])
    assert str(got.loc[2, "known_at_utc"]) == "2026-11-05 18:30:00"  # ex 00:00 IST as UTC
    # C3_check_3: EVERY action gets a served row (35,654 in full build); AGM candidate empty.
    assert 3 in got.index and got.loc[3, "known_at_source"] == "ex_date_fallback"
    assert pd.isna(got.loc[3, "candidate_announcement_id"])
    # degenerate: no announcements at all -> every row falls back, none after ex
    fb = silo.match_corporate_actions(acts, anns.iloc[0:0], "run-d")
    assert len(fb) == 3 and (fb["known_at_source"] == "ex_date_fallback").all()
    empty = silo.match_corporate_actions(acts.iloc[0:0], anns, "run-d")
    assert len(empty) == 0 and list(empty.columns) == silo.CORP_ACTION_KNOWN_AT_COLS


def test_R6_veto_path_nse_first_class(tmp_path):
    from reality_engine.research import bse_reg30_vetoes as veto
    con = duckdb.connect(":memory:")
    con.execute("""CREATE TABLE bse_ann (SCRIP_CD VARCHAR, symbol VARCHAR, CATEGORYNAME VARCHAR,
        SUBCATNAME VARCHAR, NEWSSUB VARCHAR, HEADLINE VARCHAR, known_at_utc TIMESTAMP)""")
    con.execute("""CREATE TABLE security_master (isin VARCHAR, nse_symbol VARCHAR, bse_code VARCHAR, bse_symbol VARCHAR)""")
    con.execute("INSERT INTO security_master VALUES ('INE001A01010','AAA',NULL,'AAA'),('INE002B01011','BBB',NULL,'BBB')")
    con.execute("CREATE TABLE bse_code_isin (sc_code VARCHAR, isin VARCHAR)")
    import json as _json
    (tmp_path / "AAA.json").write_text(_json.dumps([{
        "symbol": "AAA", "sm_isin": "INE001A01010", "desc": "Taxation",
        "attchmntText": "GST department issued demand order imposing penalty of Rs. 5 crore",
        "exchdisstime": "05-Jan-2024 15:30:00", "seq_id": "42"}]), encoding="utf-8")
    events = veto.classified_events(con, tmp_path)
    assert len(events) == 1 and events["regulatory_tax_tag"].iloc[0] == "gst_order"
    assert str(pd.Timestamp(events["known_at_utc"].iloc[0]))[:16] == "2024-01-05 10:00"  # 15:30 IST -> UTC
    exploded = veto.explode_events_to_entities(events, {})
    assert exploded["entity_id"].tolist() == ["INE001A"]
    mp = veto.build_entity_announcement_map(con, {"INE001A", "INE002B"}, tmp_path).set_index("entity_id")
    assert mp.loc["INE001A", "announcement_source"] == "nse_announcements"
    assert mp.loc["INE002B", "announcement_source"] == "nse_missing"
    con.close()


def test_R6_F04_no_bse_master_rows_fails():
    mod = _load_data_test("test_F04_sector_labels.py")
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE company_industry (isin VARCHAR, entity_id VARCHAR, sector VARCHAR, label_pit INTEGER, known_at TIMESTAMP, effective_from DATE, label_source VARCHAR, sector_static VARCHAR)")
    con.execute("CREATE TABLE unlabelled_entities (entity_id VARCHAR, reason VARCHAR)")
    con.execute("CREATE TABLE isin_entity (isin VARCHAR, entity_id VARCHAR)")
    con.execute("CREATE TABLE panel (entity_id VARCHAR)")
    con.execute("INSERT INTO panel SELECT 'INE' || printf('%03d', i) || 'A' FROM range(900) AS t(i)")
    con.execute("""INSERT INTO company_industry SELECT 'INE' || printf('%03d', i % 900) || 'A01' || printf('%03d', i % 1000),
        'INE' || printf('%03d', i % 900) || 'A', 'Power', CASE WHEN i < 600 THEN 1 ELSE 0 END,
        CASE WHEN i < 600 THEN TIMESTAMP '2024-01-01' ELSE NULL END,
        CASE WHEN i < 600 THEN DATE '2024-01-01' ELSE DATE '2020-01-01' END, 'nse_label', 'Power' FROM range(2000) AS t(i)""")
    with pytest.raises(AssertionError, match="bse_master-labelled"):
        mod.test_F04_canonical_sector_labels(con, con)
    con.close()


def test_R6_F16_blanked_reg30_announcements_fails():
    mod = _load_data_test("test_F16_reg30_mapping.py")
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE reg30_entity_map (entity_id VARCHAR, bse_scrip_cd VARCHAR, nse_symbol VARCHAR, announcement_source VARCHAR)")
    con.execute("CREATE TABLE isin_entity (isin VARCHAR, entity_id VARCHAR)")
    con.execute("CREATE TABLE bse_code_isin (sc_code VARCHAR, isin VARCHAR)")
    con.execute("INSERT INTO bse_code_isin VALUES ('533022','INE001A01010')")
    con.execute("CREATE TABLE security_master (isin VARCHAR, bse_code VARCHAR)")
    con.execute("INSERT INTO security_master VALUES ('INE001A01010','533022')")
    con.execute("CREATE TABLE symbol_isin_history (symbol VARCHAR, exchange VARCHAR)")
    con.execute("""CREATE TABLE reg30_announcements (entity_id VARCHAR, known_at_utc TIMESTAMP,
        source_feed VARCHAR, src_row VARCHAR, run_id VARCHAR)""")
    con.execute("CREATE TABLE panel (entity_id VARCHAR)")
    con.execute("INSERT INTO panel SELECT 'ENT' || CAST(i AS VARCHAR) FROM range(1, 1201) AS t(i)")
    con.execute("""INSERT INTO reg30_entity_map SELECT 'ENT' || CAST(i AS VARCHAR),
        CASE WHEN i <= 150 THEN NULL ELSE '533022' END, 'AAA',
        CASE WHEN i <= 150 THEN 'nse_announcements' ELSE 'bse_ann' END FROM range(1, 1201) AS t(i)""")
    with pytest.raises(AssertionError, match="reg30_announcements has only 0 rows"):
        mod.test_F16_reg30_entity_coverage(con, con)
    con.close()


def test_R6_F21_blanked_known_at_source_fails():
    mod = _load_data_test("test_F21_pit_timestamps.py")
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE corporate_actions (known_at_utc TIMESTAMP, broadcast_date DATE)")
    con.execute("CREATE TABLE bse_insider (known_at_utc TIMESTAMP)")
    con.execute("CREATE TABLE symbol_isin_history (exchange VARCHAR, first_date VARCHAR)")
    con.execute("CREATE TABLE insider_trades_v2 (x INTEGER)")
    con.execute("""CREATE TABLE corporate_action_known_at (id BIGINT, known_at_utc TIMESTAMP,
        known_at_source VARCHAR, known_at_parse VARCHAR, matched_announcement_id VARCHAR, ex_date DATE)""")
    con.execute("""INSERT INTO corporate_action_known_at SELECT i, TIMESTAMP '2024-05-01', NULL, NULL, NULL,
        DATE '2024-06-01' FROM range(36000) AS t(i)""")
    con.execute("CREATE TABLE bse_insider_known_at (known_at_utc TIMESTAMP)")
    with pytest.raises(AssertionError, match="known_at_source"):
        mod.test_F21_known_at_and_bse_history(con)
    con.close()


# --------------------------------------------------------------------------- #
# B1-B3 fix (G_C3_check_1): stated-date tier 1, pre-decision exclusion, window+hash
# --------------------------------------------------------------------------- #
def test_B1_stated_date_variants_parse():
    assert [str(d) for d in silo.stated_record_dates("Record date is 03-Jul-2026 for split")] == ["2026-07-03"]
    assert [str(d) for d in silo.stated_record_dates("Record Date for Dividend - 01.06.2026")] == ["2026-06-01"]
    assert [str(d) for d in silo.stated_record_dates("record date 12/02/2024 dividend")] == ["2024-02-12"]
    assert [str(d) for d in silo.stated_record_dates("fixed Friday, November 06, 2026 as the Record Date")] == ["2026-11-06"]
    assert [str(d) for d in silo.stated_record_dates("Record date on 8 June 2026 entitlement")] == ["2026-06-08"]
    assert silo.stated_record_dates("Board outcome recommending a dividend of Rs 5") == []  # no stated date
    assert silo.stated_record_dates("") == []
    # C3_check_2 defect 2 variants: dash-numeric, no-space comma, 2-digit years, ordinals.
    assert [str(d) for d in silo.stated_record_dates("record date 12-02-2024")] == ["2024-02-12"]
    assert [str(d) for d in silo.stated_record_dates("record date June 05,2024")] == ["2024-06-05"]
    assert [str(d) for d in silo.stated_record_dates("record date 05/06/24")] == ["2024-06-05"]
    assert [str(d) for d in silo.stated_record_dates("record date 05-Jun-24")] == ["2024-06-05"]
    assert [str(d) for d in silo.stated_record_dates("record date 8th June 2026")] == ["2026-06-08"]
    assert [str(d) for d in silo.stated_record_dates("record date June 8th,2026")] == ["2026-06-08"]
    # meeting-attached dates are not record dates for this event
    assert [str(d) for d in silo.stated_record_dates(
        "Board meeting held on January 24, 2022 fixed record date February 4, 2022 for dividend")] == ["2022-02-04"]


def test_B1_wrong_cycle_stated_date_rejected_correct_cycle_wins():
    # STYRENIX shape from G_C3_check_1: stated record 2023-10-31 matched to ex 2024-02-12.
    acts = pd.DataFrame([{"id": 7, "isin": "INE001A01010", "entity_id": "INE001A", "symbol": "STY",
                          "subject": "Dividend - Rs 6 Per Share", "action_type": "DIVIDEND",
                          "ex_date": "2024-02-12"}])
    wrong = _corp_ann("INE001A", "2023-10-20 05:00:00",
                      "Record Date for dividend is 31-Oct-2023", ann_id="wrong-cycle")
    right = _corp_ann("INE001A", "2024-02-05 05:00:00",
                      "Board Outcome | Board declared dividend, record date is February 12, 2024", ann_id="right-cycle")
    only_wrong = silo.match_corporate_actions(acts, pd.DataFrame([wrong]), "run-b1")
    assert only_wrong["known_at_source"].iloc[0] == "ex_date_fallback"  # never the wrong cycle
    both = silo.match_corporate_actions(acts, pd.DataFrame([wrong, right]), "run-b1")
    assert both["candidate_announcement_id"].iloc[0] == "right-cycle"
    assert both["known_at_source"].iloc[0] == "ex_date_fallback"  # served is always fallback


def test_B2_predecision_intimation_excluded_even_with_matching_date():
    intim = ("Board Meeting Intimation for consideration of dividend and record date | "
             "meeting scheduled to consider final dividend, if any; record date 01-Jun-2026")
    assert silo._corp_pre_decision(intim)
    assert silo._corp_announcement_tier(intim, "dividend") == 0
    assert silo._corp_pre_decision("Prior intimation of board meeting to consider bonus issue")
    assert silo._corp_pre_decision("Schedule of analyst meet on 10-Jun-2026 to discuss dividend policy")
    assert not silo._corp_pre_decision("Board Meeting Outcome | dividend recommended, to consider no longer")
    # Conditional record-date notices issued before the deciding meeting (sample60 M3/M12/M13):
    assert silo._corp_pre_decision(
        "Notice Of Record Date | fixed 7th June for payment of dividend, if declared at the Board Meeting scheduled on 30th May")
    assert silo._corp_pre_decision(
        "Intimation Of Record Date | record date for payment of Interim Dividend, if any, declared by the Board shall be March 06, 2026")
    assert silo._corp_pre_decision(
        "Record Date For Interim Dividend | fixed March 20 as Record Date for the proposed Interim Dividend, if considered and approved by the Board at its meeting")
    assert not silo._corp_pre_decision(
        "Corporate Action-Board approves Dividend | Recommended a final dividend of Rs. 21, subject to approval of shareholders")
    assert silo._corp_pre_decision(
        "Record date is fixed on 23rd November subject to approval of payment of Interim Dividend by the Board at its meeting to be held on 12th November")
    acts = pd.DataFrame([{"id": 8, "isin": "INE001A01010", "entity_id": "INE001A", "symbol": "AAA",
                          "subject": "Dividend - Rs 5 Per Share", "action_type": "DIVIDEND",
                          "ex_date": "2026-06-01"}])
    anns = pd.DataFrame([
        _corp_ann("INE001A", "2026-05-10 05:00:00", intim, ann_id="intimation"),
        _corp_ann("INE001A", "2026-05-20 05:00:00",
                  "Board Meeting Outcome | Interim Dividend of Rs 5 per share recommended and approved; record date is 01-Jun-2026", ann_id="outcome"),
    ])
    got = silo.match_corporate_actions(acts, anns, "run-b2")
    assert got["candidate_announcement_id"].iloc[0] == "outcome"  # earliest valid CANDIDATE
    assert str(pd.Timestamp(got["candidate_known_at_utc"].iloc[0]))[:10] == "2026-05-20"
    assert got["known_at_source"].iloc[0] == "ex_date_fallback"


def test_B1_tier2_removed_no_stated_date_never_matches():
    # C3_check_2 orchestrator decision: tier 2 removed completely. Single or multiple
    # no-date outcome candidates alike fall back to the ex-date (safety over coverage).
    acts = pd.DataFrame([{"id": 9, "isin": "INE001A01010", "entity_id": "INE001A", "symbol": "AAA",
                          "subject": "Dividend - Rs 5 Per Share", "action_type": "DIVIDEND",
                          "ex_date": "2026-06-01"}])
    a1 = _corp_ann("INE001A", "2026-05-10 05:00:00", "Outcome | dividend of Rs 5 recommended", ann_id="d1")
    a2 = _corp_ann("INE001A", "2026-05-15 05:00:00", "Outcome | dividend of Rs 5 approved by shareholders", ann_id="d2")
    for anns in (pd.DataFrame([a1]), pd.DataFrame([a1, a2])):
        got = silo.match_corporate_actions(acts, anns, "run-b1b")
        assert got["known_at_source"].iloc[0] == "ex_date_fallback"


def test_C3_T12b_T12c_parser_bypasses_rejected():
    # T12b dd-MM-yyyy wrong-cycle and T12c 'Month dd,yyyy' (no space) wrong-cycle must be
    # parsed as stated dates and rejected, never slip through as no-date candidates.
    acts = pd.DataFrame([{"id": 11, "isin": "INE001A01010", "entity_id": "INE001A", "symbol": "AAA",
                          "subject": "Dividend - Rs 6 Per Share", "action_type": "DIVIDEND",
                          "ex_date": "2024-02-12"}])
    for text, known in (("Board Outcome | declared dividend, record date is 31-10-2023", "2023-10-20 05:00:00"),
                        ("Board Outcome | declared dividend, record date is October 31,2023", "2023-10-20 05:00:00")):
        got = silo.match_corporate_actions(acts, pd.DataFrame([_corp_ann("INE001A", known, text, ann_id="wc")]), "run-c3")
        assert got["known_at_source"].iloc[0] == "ex_date_fallback", text
    # correct-cycle in those formats matches tier-1
    for text in ("Board Outcome | declared dividend, record date is 12-02-2024",
                 "Board Outcome | declared dividend, record date is February 12,2024"):
        got = silo.match_corporate_actions(
            acts, pd.DataFrame([_corp_ann("INE001A", "2024-02-05 05:00:00", text, ann_id="ok")]), "run-c3")
        assert got["known_at_source"].iloc[0] == "ex_date_fallback", text
        assert got["candidate_match_tier"].iloc[0] == "tier1", text
    # Closest-date rule (ablation documented in matcher docstring): a matching stated
    # record date matches even if the text also mentions an earlier cycle's date.
    mixed = _corp_ann("INE001A", "2024-02-05 05:00:00",
                      "Board Outcome | declared dividend; record date is 12-02-2024, earlier cycle record date 31-10-2023 was paid", ann_id="mixed")
    got = silo.match_corporate_actions(acts, pd.DataFrame([mixed]), "run-c3")
    assert got["candidate_announcement_id"].iloc[0] == "mixed"
    # unparseable stated date: rejected, never accepted
    bad = _corp_ann("INE001A", "2024-02-05 05:00:00",
                    "Board Outcome | declared dividend, record date is 31-February-2024", ann_id="bad-date")
    assert silo.has_unparseable_stated_date(bad["text"])
    got = silo.match_corporate_actions(acts, pd.DataFrame([bad]), "run-c3")
    assert got["known_at_source"].iloc[0] == "ex_date_fallback"


def test_C3_dividend_amount_guard_polyplex_shape():
    # POLYPLEX hunt flag: interim Rs32 announcement (record 26-Aug-2020) matched to the
    # final Rs6 action (ex 2020-08-25). Amount conflict rejects it despite the +-5d date.
    acts = pd.DataFrame([{"id": 12, "isin": "INE001A01010", "entity_id": "INE001A", "symbol": "POLYPLEX",
                          "subject": "Annual General Meeting/Dividend - Rs 6 Per Share",
                          "action_type": "DIVIDEND", "ex_date": "2020-08-25"}])
    ann = _corp_ann("INE001A", "2020-08-20 05:00:00",
                    "Board Outcome | Board declared payment of Interim Dividend @ Rs. 32/- Per Share; "
                    "Record Date for payment of Interim Dividend has been fixed as August 26, 2020", ann_id="interim32")
    assert silo._dividend_amount_conflict(ann["text"], acts["subject"].iloc[0])
    got = silo.match_corporate_actions(acts, pd.DataFrame([ann]), "run-c3amt")
    assert got["known_at_source"].iloc[0] == "ex_date_fallback"
    # KOTYARK hunt shape: 'Rs. 5.00/-* Per Equity Share' vs subject Re 0.4545 -> conflict
    assert silo._dividend_amount_conflict(
        "Final Dividend Of Rs. 5.00/-* Per Equity Share Of Face Value Of Rs. 10/-", "Dividend - Re 0.4545 Per Share")
    # same amount stated in paise words / % only: no Rs-per-share conflict, still matches
    ok = _corp_ann("INE001A", "2020-08-20 05:00:00",
                   "Outcome | Declared interim dividend of 55 Paise per equity share of Rs.2 each; "
                   "fixed August 26, 2020 as record date", ann_id="paise")
    acts2 = acts.assign(subject="Interim Dividend - Rs 0.55 Per Share", ex_date="2020-08-25")
    got2 = silo.match_corporate_actions(acts2, pd.DataFrame([ok]), "run-c3amt")
    assert got2["candidate_announcement_id"].iloc[0] == "paise"


def test_C3_iepf_family_and_draft_loo_real_texts_excluded():
    # Real announcement texts (snapshot bse_ann) behind the 8 false tier-2 matches +
    # SRPL/VINNY draft LoO (C3_check_2 defect 1/3). Synthetic actions, real text shapes.
    cases = [
        ("IMPAL", "2026-07-14", "dividend",
         "Intimation of publication of newspaper advertisement for transfer of Unpaid / Unclaimed Dividends and Equity Shares to Investor Education and Protection Fund(IEPF) | India Motor Parts has informed BSE regarding Intimation of publication of newspaper advertisement"),
        ("SYNGENE", "2025-06-27", "dividend",
         "Reminder Letter To The Shareholders For Claiming Unclaimed Dividends And Updation Of KYC Information."),
        ("BLISSGVS", "2023-07-12", "dividend",
         "Notice To Shareholders W.R.T. Transfer Of Unclaimed Final Dividend 2018-2019 And Its Corresponding Shares To Investor Education And Protection Fund (IEPF) Authority"),
        ("JAYBARMARU", "2026-08-19", "dividend",
         "Reminder Letter Sent To Shareholders For Claiming Dividend/ Informing Transfer Of Shares To Investor Education And Protection Fund (IEPF) Authority"),
        ("DEVIT", "2024-09-23", "dividend",
         "Reminder Letter Sent To Shareholders Regarding Transfer Of Unclaimed Dividend To The Investor Education And Protection Fund (IEPF) Authority | Compulsory transfer of unclaimed dividend"),
        ("SOMANYCERA", "2026-08-05", "dividend",
         "Reminder Letter To Shareholders To Claim The Unclaimed Dividends | Reminder to claim your unclaimed dividend on the Equity Shares"),
        ("DDEVPLSTIK", "2025-09-15", "dividend",
         "Launch Of Saksham Niveshak Campaign | company urges shareholders whose dividend(s) remain unpaid/unclaimed to update their records under IEPF direction"),
        ("PTC", "2025-08-01", "dividend",
         "Board Outcome | Board declared interim dividend of Rs 5 per share; record date is 08-May-2025"),
        ("SRPL", "2023-07-06", "rights",
         "Updates | Shree Ram Proteins Limited has informed the Exchange regarding Intimation of Draft Letter of Offer for Proposed Rights issue of Equity shares"),
        ("VINNY", "2024-08-14", "rights",
         "Intimation of Draft Letter of Offer for Rights Issue | Board outcome regarding proposed rights issue, draft letter of offer filed"),
    ]
    for sym, ex, kind, text in cases:
        if sym == "PTC":
            # legit interim announcement — rejected for the Aug final action by its stated
            # record date (08-May-2025, 85d from ex), not by eligibility
            assert silo._corp_tier1_eligible(text, kind), sym
        else:
            assert not silo._corp_tier1_eligible(text, kind), sym
        acts = pd.DataFrame([{"id": 1, "isin": "INE001A01010", "entity_id": "INE001A", "symbol": sym,
                              "subject": "Dividend - Rs 5 Per Share" if kind == "dividend" else "Rights 1:1",
                              "action_type": "DIVIDEND" if kind == "dividend" else "RIGHTS", "ex_date": ex}])
        known = {"IMPAL": "2026-04-04 05:00:00", "PTC": "2025-04-26 05:00:00",
                 "SRPL": "2023-06-21 05:00:00", "VINNY": "2024-05-02 05:00:00",
                 "SYNGENE": "2025-03-28 05:00:00", "DDEVPLSTIK": "2025-08-29 05:00:00"}.get(
                     sym, "2024-06-03 05:00:00" if ex.startswith("2024") else (
                         "2026-05-19 05:00:00" if sym == "JAYBARMARU" else
                         "2023-05-11 05:00:00" if sym == "BLISSGVS" else
                         "2026-07-01 05:00:00" if sym == "SOMANYCERA" else "2025-01-15 05:00:00"))
        got = silo.match_corporate_actions(
            acts, pd.DataFrame([_corp_ann("INE001A", known, text, ann_id="false1")]), "run-c3f")
        assert got["known_at_source"].iloc[0] == "ex_date_fallback", sym


def test_B3_matched_window_and_full_text_hash():
    import hashlib
    long_text = ("x " * 500) + "Record Date for sub-division is 06-Nov-2026 and split from Rs 5 to Rs 1 " + ("y " * 500)
    acts = pd.DataFrame([{"id": 10, "isin": "INE0CJD01037", "entity_id": "INE0CJD", "symbol": "KMEW",
                          "subject": "Face Value Split", "action_type": "SPLIT", "ex_date": "2026-11-06"}])
    anns = pd.DataFrame([_corp_ann("INE0CJD", "2026-10-12 12:06:51", long_text, ann_id="long1")])
    got = silo.match_corporate_actions(acts, anns, "run-b3")
    assert got["matched_text_hash"].iloc[0] == hashlib.sha256(long_text.encode()).hexdigest()
    assert got["candidate_matched_text_hash"].iloc[0] == hashlib.sha256(long_text.encode()).hexdigest()
    window = got["candidate_matched_text"].iloc[0]
    assert len(window) <= 600 and "Record Date" in window and "06-Nov-2026" in window
    assert got["known_at_source"].iloc[0] == "ex_date_fallback"  # served never from candidate


def test_C3_served_fallback_unaffected_by_candidate_failure_classes():
    # C3_check_3 residual classes (46 board-conditional, 20 pre-revision, 8 duplicate-dividend):
    # whatever the candidate matcher does, the SERVED known_at stays the ex-date fallback.
    acts = pd.DataFrame([
        # 46-family: board-conditional record intimation stating a matching date
        {"id": 21, "isin": "INE001A01010", "entity_id": "INE001A", "symbol": "COND",
         "subject": "Interim Dividend - Rs 2 Per Share", "action_type": "DIVIDEND", "ex_date": "2026-06-01"},
        # 20-family: first record announcement later revised (corrigendum) before ex
        {"id": 22, "isin": "INE002B01011", "entity_id": "INE002B", "symbol": "REV",
         "subject": "Dividend - Rs 3 Per Share", "action_type": "DIVIDEND", "ex_date": "2026-06-05"},
        # 8-family: same-ex interim (Rs2) and final (Rs4.50) duplicate dividend actions
        {"id": 23, "isin": "INE003C01012", "entity_id": "INE003C", "symbol": "DUP",
         "subject": "Interim Dividend - Rs 2 Per Share", "action_type": "DIVIDEND", "ex_date": "2026-06-01"},
        {"id": 24, "isin": "INE003C01012", "entity_id": "INE003C", "symbol": "DUP",
         "subject": "Dividend - Rs 4.50 Per Share", "action_type": "DIVIDEND", "ex_date": "2026-06-01"},
        # out-of-scope kind still gets a served row, candidate always empty
        {"id": 25, "isin": "INE004D01013", "entity_id": "INE004D", "symbol": "AGM",
         "subject": "Annual General Meeting", "action_type": "AGM", "ex_date": "2026-06-01"},
    ])
    anns = pd.DataFrame([
        _corp_ann("INE001A", "2026-05-10 05:00:00",
                  "Board Outcome | record date is 01-Jun-2026 subject to declaration of interim dividend", ann_id="cond46"),
        _corp_ann("INE002B", "2026-05-20 05:00:00",
                  "Board Outcome | declared dividend Rs 3 per share; record date is 03-Jun-2026", ann_id="rev1"),
        _corp_ann("INE002B", "2026-05-27 05:00:00",
                  "Board Outcome corrigendum | revised record date is 06-Jun-2026 for dividend Rs 3 per share declared", ann_id="rev2"),
        _corp_ann("INE003C", "2026-05-15 05:00:00",
                  "Board Outcome | declared final dividend of Rs 4.50/- per share; record date is 01-Jun-2026", ann_id="final45"),
    ])
    got = silo.match_corporate_actions(acts, anns, "run-c3served").set_index("action_id")
    assert len(got) == 5  # every action gets a served row, incl. out-of-scope AGM
    assert (got["known_at_source"] == "ex_date_fallback").all()
    assert (pd.to_datetime(got["known_at_utc"]) == got["ex_date"].map(silo.ex_date_fallback_utc)).all()
    # candidates may fire or not per class — served column is unaffected either way
    assert pd.isna(got.loc[25, "candidate_announcement_id"])
    assert got.loc[24, "candidate_announcement_id"] == "final45"
    assert pd.isna(got.loc[23, "candidate_announcement_id"])  # amount guard: Rs2 vs Rs4.50
    empty = silo.match_corporate_actions(acts, anns.iloc[0:0], "run-c3served")
    assert len(empty) == 5 and (empty["known_at_source"] == "ex_date_fallback").all()
    assert empty["candidate_announcement_id"].isna().all()


def test_C3check5_bse_sqlite_text_dates_never_1970(tmp_path):
    # C3_check_5 blocking defect: the BSE insider_trades_v2 query is SQLite, but used
    # DuckDB-style CAST(trade_from AS DATE) / CAST(known_at AS TIMESTAMP). In SQLite
    # CAST('2019-01-31' AS DATE) = integer 2019, and pd.to_datetime(int) lands at 1970 —
    # corrupting all 150,006 BSE rows and collapsing their dedup key to one 1970 date.
    # The builder must select the raw text columns (parsed by pd.to_datetime downstream).
    from pathlib import Path
    src = Path(silo.__file__).read_text(encoding="utf-8")
    block = src.split("v2b = _sqlite_frame", 1)[1].split("WHERE source='bse'", 1)[0]
    assert "CAST(" not in block.upper(), f"BSE SQLite query must not CAST date text: {block}"

    import sqlite3
    con = sqlite3.connect(tmp_path / "equity_intelligence.db")
    con.execute("""CREATE TABLE insider_trades_v2 (symbol TEXT, person_name TEXT, person_category TEXT,
        transaction_type TEXT, mode TEXT, qty REAL, value_inr REAL, trade_from TEXT,
        known_at TEXT, source_key TEXT, isin TEXT, source TEXT)""")
    rows = [
        # EMAMILTD shape from C3_check_5 spot-check 7: EI text 2020-03-26.
        ("EMAMILTD", "A Shah", "Promoter", "Buy", "Market Purchase", 100.0, 1000.0,
         "2020-03-26", None, "bse:1", "INE001A01010", "bse"),
        # Same person/side/value on a DISTINCT trade date: must stay live (the 1970
        # collapse superseded such rows wholesale — 121,954 of 150,006 BSE rows).
        ("EMAMILTD", "A Shah", "Promoter", "Buy", "Market Purchase", 100.0, 1000.0,
         "2020-03-27", None, "bse:2", "INE001A01010", "bse"),
        # Same date+value re-filed: still superseded by dedup on the real date.
        ("EMAMILTD", "A Shah", "Promoter", "Buy", "Market Purchase", 100.0, 1000.0,
         "2020-03-26", None, "bse:3", "INE001A01010", "bse"),
    ]
    con.executemany("INSERT INTO insider_trades_v2 VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.commit()
    con.close()
    # The builder's BSE query shape (text columns, no CASTs).
    got = silo._sqlite_frame(tmp_path, "insider_trades_v2", """
        SELECT symbol, person_name AS person_raw, person_category, transaction_type, mode AS acquisition_mode,
               qty AS securities_qty, value_inr AS securities_value,
               trade_from, known_at AS known_at_utc,
               source_key AS src_row, isin AS isin_v2
        FROM insider_trades_v2 WHERE source='bse'""")
    parsed = pd.to_datetime(got["trade_from"], errors="coerce")
    assert parsed.iloc[0] == pd.Timestamp("2020-03-26")
    assert (parsed.dt.year != 1970).all()
    assert set(parsed.dt.strftime("%Y-%m-%d")) == {"2020-03-26", "2020-03-27"}
    # Dedup keys on the real dates: distinct-date row stays live, same-date refile superseded.
    canon = got.copy()
    canon["trade_from"] = parsed
    canon["isin_resolved"] = canon["isin_v2"]
    canon["securities_value_clean"] = canon["securities_value"]
    canon["known_at_utc"] = pd.to_datetime(canon["known_at_utc"], utc=True, errors="coerce")
    canon["known_at_utc"] = canon["known_at_utc"].fillna(
        pd.Series(pd.to_datetime(["2020-03-28", "2020-03-29", "2020-03-30"], utc=True), index=canon.index))
    canon["intimation_date"] = pd.NaT
    canon["prev_app_id"] = pd.NA
    out = silo.dedup_canonical_insider(canon).set_index("src_row")
    assert not bool(out.loc["bse:1", "is_superseded"])  # keeper
    assert not bool(out.loc["bse:2", "is_superseded"])  # distinct date: live
    assert bool(out.loc["bse:3", "is_superseded"])      # same-date refile: superseded


def test_audit02_bse_known_at_fill_and_side_normalization_before_dedup():
    # audit_02 HIGH on truth_2026-12-10: all 150,006 BSE v2 rows had NULL
    # known_at_utc (bse_insider_known_at never carried in) and upper-case
    # BUY/SELL sides, so load_insider dropped BSE entirely and every live
    # BSE BUY carried a negative value_signed_clean.
    from pathlib import Path

    key = silo.BSE_DEPOSITORY_KEY
    bi = pd.DataFrame({
        "file": ["2022-04-01_2022-04-30.csv"] * 3,
        "line_no": [246, 247, 248],
        "isin": ["INE001A01010"] * 3,
        "raw_json": [
            '{"' + key + '": "04/20/2022 12:00:00 AM"}',
            '{"' + key + '": "04/21/2022 12:00:00 AM"}',
            "{}",
        ],
    })
    bi["entity_id"] = bi["isin"].str[:7]
    bi["known_at_utc"] = [silo.parse_bse_insider_known_at_utc(r) for r in bi["raw_json"]]
    bi["src_row"] = bi["file"] + ":" + bi["line_no"].astype(str)
    known_map = silo.bse_insider_known_at_map(bi)
    # depository 2022-04-20 (Wed) + 5 business days = 2022-04-27, IST EOD (PIT lag)
    assert known_map["bse:2022-04-01_2022-04-30.csv:246"] == pd.Timestamp("2022-04-27 18:29:59")
    assert bi.loc[bi["line_no"] == 246, "known_at_utc"].iloc[0] == pd.Timestamp("2022-04-20 18:29:59")  # table keeps raw date
    assert "bse:2022-04-01_2022-04-30.csv:248" not in known_map  # unparseable: no inventing

    v2b = pd.DataFrame({
        "symbol": ["AAA"] * 5,
        "person_raw": ["A Shah", "B Patel", "C Rao", "D Mehta", "E Lal"],
        "person_category": ["Promoter"] * 5,
        "transaction_type": ["BUY", "SELL", "BUY", "sell", "PLEDGE"],
        "acquisition_mode": ["Market Purchase"] * 4 + ["Pledge"],
        "securities_qty": [100.0] * 5,
        "securities_value": [1000.0, 400.0, 500.0, 300.0, 700.0],
        "trade_from": pd.to_datetime(["2022-04-19", "2022-04-19", "2022-04-19",
                                      "2022-04-18", "2022-04-17"]),
        # row 2 already carries a held known_at: it must be preserved verbatim
        "known_at_utc": [None, "2022-05-01 10:00:00", None, None, None],
        "src_row": ["bse:2022-04-01_2022-04-30.csv:246", "bse:2022-04-01_2022-04-30.csv:247",
                    "bse:2022-04-01_2022-04-30.csv:248", "2022-04-01_2022-04-30.csv:246",
                    "bse:2022-04-01_2022-04-30.csv:247"],
        "isin_v2": ["INE001A01010"] * 5,
        "source_feed": ["insider_trades_v2_bse"] * 5,
        "prev_app_id": [pd.NA] * 5,
        "intimation_date": [pd.NaT] * 5,
    })
    filled = silo.fill_bse_insider_known_at(v2b, known_map).set_index("person_raw")
    assert filled.loc["A Shah", "known_at_utc"] == pd.Timestamp("2022-04-27 18:29:59")  # +5 bdays IST EOD, naive UTC
    assert filled.loc["B Patel", "known_at_utc"] == pd.Timestamp("2022-05-01 10:00:00")  # preserved
    assert pd.isna(filled.loc["C Rao", "known_at_utc"])  # no depository date held: stays NULL
    assert filled.loc["D Mehta", "known_at_utc"] == pd.Timestamp("2022-04-27 18:29:59")  # 'bse:' + bare src_row

    # Builder pipeline shape (real silo functions): normalise sides, resolve,
    # validate, dedup, sign. The NSE 'Buy' row is the same trade as BSE 'BUY'
    # row 1: only after normalisation does dedup collapse them.
    nse = pd.DataFrame({
        "symbol": ["AAA"], "person_raw": ["A Shah"], "person_category": ["Promoter"],
        "transaction_type": ["Buy"], "acquisition_mode": ["Market Purchase"],
        "securities_qty": [100.0], "securities_value": [1000.0],
        "trade_from": pd.to_datetime(["2022-04-19"]),
        "known_at_utc": [pd.Timestamp("2022-04-20 09:00:00")],
        "src_row": ["nse_insider:1"], "isin_v2": [None],
        "source_feed": ["nse_insider"], "prev_app_id": [pd.NA],
        "intimation_date": pd.to_datetime(["2022-04-20"])})
    canon = pd.concat([silo.fill_bse_insider_known_at(v2b, known_map), nse],
                      ignore_index=True, sort=False)
    canon["known_at_utc"] = pd.to_datetime(canon["known_at_utc"], utc=True, errors="coerce").dt.tz_localize(None)
    canon["trade_from"] = pd.to_datetime(canon["trade_from"], errors="coerce")
    canon["intimation_date"] = pd.to_datetime(canon["intimation_date"], errors="coerce")
    canon = silo.normalize_insider_transaction_types(canon)
    windows = pd.DataFrame({"symbol": ["AAA"], "isin": ["INE001A01010"],
                            "first_date": ["2020-01-01"], "last_date": ["2026-12-31"]})
    canon = silo.resolve_insider_entities(canon, windows)
    canon = silo.validate_insider_values(canon)
    canon = silo.dedup_canonical_insider(canon)
    canon["value_signed_clean"] = np.where(canon["transaction_type"].eq("Buy"),
                                           canon["securities_value_clean"],
                                           -canon["securities_value_clean"])
    by_person = canon.set_index("person_raw")
    assert by_person.loc["A Shah", "transaction_type"].tolist() == ["Buy", "Buy"]
    bse_buy = canon[canon["src_row"] == "bse:2022-04-01_2022-04-30.csv:246"].iloc[0]
    assert bool(bse_buy["is_superseded"])  # BUY collapsed onto the earlier NSE Buy
    assert bse_buy["value_signed_clean"] > 0  # BUY sign fixed (was negative on truth_2026-12-10)
    assert by_person.loc["B Patel", "transaction_type"] == "Sell"
    assert by_person.loc["B Patel", "value_signed_clean"] == -400.0
    assert by_person.loc["D Mehta", "transaction_type"] == "Sell"  # lower-case sell normalised
    assert by_person.loc["E Lal", "transaction_type"] == "PLEDGE"  # other sides untouched
    buy_known = canon.loc[canon["person_raw"] == "A Shah", "known_at_utc"]
    assert buy_known.notna().all()  # BSE row now carries its filled known_at

    # Builder wiring (source order is the contract): bse_insider scanned once,
    # before insider_trades_v2 is built; fill+normalise precede resolve/dedup/sign.
    src_text = Path(silo.__file__).read_text(encoding="utf-8")
    assert src_text.count('SELECT file, line_no, isin, raw_json FROM bse_insider') == 1
    assert src_text.index('SELECT file, line_no, isin, raw_json FROM bse_insider') < \
        src_text.index("CREATE TABLE insider_trades_v2")
    assert src_text.index("fill_bse_insider_known_at(v2b") < src_text.index("canon = pd.concat")
    i_norm = src_text.index("canon = normalize_insider_transaction_types(canon)")
    assert i_norm < src_text.index("canon = resolve_insider_entities(canon, windows)")
    assert src_text.index("canon = resolve_insider_entities(canon, windows)") < \
        src_text.index("canon = dedup_canonical_insider(canon)")
    assert src_text.index("canon = dedup_canonical_insider(canon)") < \
        src_text.index('canon["value_signed_clean"]')
