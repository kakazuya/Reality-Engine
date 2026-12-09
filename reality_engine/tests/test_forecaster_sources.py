"""T-280 unit tests: synthetic DuckDB + panels, no real snapshot.

Covers all 8 source groups, the strict 15:30 IST cutoff, PIT XBRL revision
superseding, cc_items deduplication, policy sector/direct matching, BSE
order/fund-raise amount parsing, and shp_index calendar-quarter gap checks.
"""

from __future__ import annotations

import json

import duckdb
import numpy as np
import pandas as pd
import pytest

from reality_engine.research import forecaster_sources as fs

E1, E2 = "E1", "E2"
I1, I2 = "INE001A01001", "INE002B01002"
MCAP = 1e9

DDL = {
    "isin_entity": "isin VARCHAR, entity_id VARCHAR",
    "nse_symbol_isin": "symbol VARCHAR, isin VARCHAR, first_date DATE, last_date DATE",
    "symbol_isin_history": "exchange VARCHAR, symbol VARCHAR, isin VARCHAR,"
                           " first_date DATE, last_date DATE, n_days BIGINT",
    "bse_code_isin": "sc_code VARCHAR, isin VARCHAR, first_date DATE, last_date DATE, src VARCHAR",
    "nse_insider": "symbol VARCHAR, known_at_utc TIMESTAMP, person_category VARCHAR,"
                   " acquirer_name VARCHAR, transaction_type VARCHAR, acquisition_mode VARCHAR,"
                   " securities_qty DOUBLE, securities_value DOUBLE",
    "nse_pit_filings": "app_id BIGINT, symbol VARCHAR, submission_type VARCHAR,"
                       " prev_app_id BIGINT, xml_url VARCHAR, known_at_utc TIMESTAMP",
    "nse_pit_xbrl_facts": "xml_file VARCHAR, context_id VARCHAR, concept VARCHAR,"
                          " seq BIGINT, value VARCHAR, unit VARCHAR",
    "bse_insider": "isin VARCHAR, person VARCHAR, raw_json VARCHAR",
    "shp_index": "isin VARCHAR, quarter_end DATE, promoter_pct DOUBLE, known_at_utc TIMESTAMP",
    "bse_ann": "SCRIP_CD VARCHAR, symbol VARCHAR, SUBCATNAME VARCHAR, HEADLINE VARCHAR,"
               " NEWSSUB VARCHAR, known_at_utc TIMESTAMP",
    "tg_orders": "isin VARCHAR, value_cr DOUBLE, known_at_utc TIMESTAMP",
    "cc_docs": "doc_id BIGINT, isin VARCHAR, filed_at TIMESTAMP, status VARCHAR,"
               " period_q BIGINT, period_fy BIGINT, known_at_utc TIMESTAMP",
    "cc_items": "doc_id BIGINT, list_name VARCHAR, idx BIGINT, metric VARCHAR,"
                " value VARCHAR, quote VARCHAR, direction VARCHAR",
    "cc_item_checks": "doc_id BIGINT, list_name VARCHAR, idx BIGINT, direction_supported BIGINT",
    "nse_deals": "symbol VARCHAR, client_name VARCHAR, buy_sell VARCHAR,"
                 " quantity BIGINT, price DOUBLE, known_at_utc TIMESTAMP",
    "bse_deals": "sc_code VARCHAR, client_name VARCHAR, buy_sell VARCHAR,"
                 " quantity DOUBLE, price DOUBLE, known_at_utc TIMESTAMP",
    "nse_sast": "symbol VARCHAR, sale_or_acq VARCHAR, known_at_utc TIMESTAMP",
    "nse_short": "symbol VARCHAR, quantity BIGINT, known_at_utc TIMESTAMP",
    "fii_dii_cash": "date DATE, fii_net_cr DOUBLE, dii_net_cr DOUBLE, known_at_utc TIMESTAMP",
    "nsdl_fpi_daily": "date DATE, asset_class VARCHAR, net_cr DOUBLE",
    "px_daily": "exch VARCHAR, entity_id VARCHAR, date DATE, close DOUBLE,"
                " adj_close DOUBLE, volume BIGINT, value_inr DOUBLE,"
                " deliverable_qty BIGINT, delivery_pct DOUBLE",
    "index_tri": "index_name VARCHAR, date DATE, tri DOUBLE",
    "policy_events": "sectors VARCHAR, companies VARCHAR, direction_for_industry VARCHAR,"
                     " known_at_utc TIMESTAMP",
    "pib_releases": "prid BIGINT, known_at_utc TIMESTAMP",
    "company_industry": "isin VARCHAR, symbol VARCHAR, sector VARCHAR",
}


def _db(tmp_path, tables: dict[str, pd.DataFrame]) -> str:
    path = str(tmp_path / "synth.duckdb")
    con = duckdb.connect(path)
    for name, ddl in DDL.items():
        con.execute(f"CREATE TABLE {name} ({ddl})")
    con.execute("INSERT INTO isin_entity VALUES (?, ?), (?, ?)", [I1, E1, I2, E2])
    con.execute("INSERT INTO nse_symbol_isin VALUES ('SYM1', ?, DATE '2020-01-01', DATE '2030-01-01')", [I1])
    con.execute("INSERT INTO nse_symbol_isin VALUES ('SYM2', ?, DATE '2020-01-01', DATE '2030-01-01')", [I2])
    con.execute("INSERT INTO bse_code_isin VALUES ('500001', ?, DATE '2020-01-01', DATE '2030-01-01', 'x')", [I1])
    con.execute("INSERT INTO bse_code_isin VALUES ('500002', ?, DATE '2020-01-01', DATE '2030-01-01', 'x')", [I2])
    con.execute("INSERT INTO company_industry VALUES (?, 'SYM1', 'Auto'), (?, 'SYM2', 'Banks')", [I1, I2])
    for name, df in tables.items():
        if df is None or df.empty:
            continue
        con.register("_t", df)
        con.execute(f"INSERT INTO {name} SELECT * FROM _t")
        con.unregister("_t")
    con.close()
    return path


def _px(n_before=320, start="2025-01-02"):
    days = pd.bdate_range(start, periods=n_before + 90)
    rows = []
    for i, d in enumerate(days):
        c = 100 * (1.01 ** i)
        rows.append((E1, d, c, c, 1_000_000, 2e8, 500_000, 50.0))
    for d in days[:40]:
        rows.append((E2, d, 50.0, 50.0, 10_000, 5e5, 5_000, 30.0))
    return pd.DataFrame(rows, columns=["entity_id", "date", "close", "adj_close",
                                       "volume", "value_inr", "deliverable_qty", "delivery_pct"])


def _px_table(df):
    out = df.copy()
    out.insert(0, "exch", "NSE")
    return out[["exch", "entity_id", "date", "close", "adj_close", "volume",
                "value_inr", "deliverable_qty", "delivery_pct"]]


def _panel(dates, entities=(E1, E2)):
    rows = []
    for d in dates:
        for e in entities:
            rows.append({
                "date": pd.Timestamp(d), "entity_id": e,
                "isin": I1 if e == E1 else I2,
                "sector": "Auto" if e == E1 else "Banks",
                "mcap": MCAP, "shares": 1e7, "close": 100.0, "ttm_rev": 5e8,
                "size": 21.0, "earnings_yield_recurring": 0.05,
                "ps_ratio": 1.0, "pe_ratio": 2.0, "ocf_yield": 0.04,
            })
    return pd.DataFrame(rows)


def _build(tmp_path, tables, dates):
    tables = dict(tables)
    tables.setdefault("px_daily", _px_table(_px()))
    return fs.build_source_features(_db(tmp_path, tables), _panel(dates))


def _at(frame, date, entity=E1):
    return frame[(frame["date"] == pd.Timestamp(date)) & (frame["entity_id"] == entity)].iloc[0]


# --------------------------------------------------------------------------- #
def test_source_groups_exactly_eight():
    assert list(fs.SOURCE_GROUPS) == [
        "insider_buying", "promoter_selling", "order_wins", "fund_raises",
        "guidance_calls", "holdings_flows", "price_momentum", "policy"]
    assert all(isinstance(v, tuple) and v for v in fs.SOURCE_GROUPS.values())


@pytest.mark.parametrize("text,expected", [
    ("Bagging an order aggregating to Rs. 332.65 crore", 332.65e7),
    ("received INR 50 crore order", 50e7),
    ("order worth Rs 2.5 lakh", 2.5e5),
    ("contract of USD 10 million", None),  # no Rs/INR prefix, bare million matches: 10e6
    ("₹395.50 crore order", 395.50e7),
    ("no amount here", None),
])
def test_parse_inr_amount(text, expected):
    got = fs.parse_inr_amount(text)
    if expected is None and "million" not in text:
        assert np.isnan(got)
    elif expected is not None:
        assert got == pytest.approx(expected)
    else:
        assert got == pytest.approx(10e6)


def test_pit_cutoff_1530_ist(tmp_path):
    """15:30:00 IST visible same session; 15:30:01 only from the next."""
    ins = pd.DataFrame([
        # 10:00:00 UTC = 15:30:00 IST -> visible 2026-01-05
        ("SYM1", "2026-01-05 10:00:00", "Director", "A ONE", "Buy", "Inter-se Transfer", 1000, 1e5),
        # 10:00:01 UTC = 15:30:01 IST -> visible 2026-01-06
        ("SYM1", "2026-01-05 10:00:01", "Director", "B TWO", "Buy", "Inter-se Transfer", 1000, 1e5),
    ], columns=["symbol", "known_at_utc", "person_category", "acquirer_name",
                "transaction_type", "acquisition_mode", "securities_qty", "securities_value"])
    ins["known_at_utc"] = pd.to_datetime(ins["known_at_utc"])
    out = _build(tmp_path, {"nse_insider": ins}, ["2026-01-05", "2026-01-06"])
    assert _at(out, "2026-01-05")["ins_buy_count_3m"] == 1
    assert _at(out, "2026-01-06")["ins_buy_count_3m"] == 2
    assert _at(out, "2026-01-06")["ins_buy_cluster_91d"] == 1.0  # two distinct buyers


def test_open_market_price_validation_drops_glitch(tmp_path):
    ins = pd.DataFrame([
        # px close near 2026-01-02 is ~1268 (ramp fixture); implied 1200 passes 0.1x..10x
        ("SYM1", "2026-01-02 05:00:00", "Director", "GOOD", "Buy", "Market Purchase", 100, 120_000),
        ("SYM1", "2026-01-02 05:00:00", "Director", "BADPX", "Buy", "Market Purchase", 1, 1e9),
    ], columns=["symbol", "known_at_utc", "person_category", "acquirer_name",
                "transaction_type", "acquisition_mode", "securities_qty", "securities_value"])
    ins["known_at_utc"] = pd.to_datetime(ins["known_at_utc"])
    out = _build(tmp_path, {"nse_insider": ins}, ["2026-01-05"])
    # implied 1e9 vs close ~100 -> dropped; good row kept
    assert _at(out, "2026-01-05")["ins_buy_count_3m"] == 1


def _pit_facts(xml, value, qty):
    rows = [
        (xml, "MainI", "ISINCode", 1, I1, None),
        (xml, "MainI", "Symbol", 1, "SYM1", None),
        (xml, "D1", "NameOfThePerson", 1, "ALPHA", None),
        (xml, "D1", "CategoryOfPerson", 1, "Director", None),
        (xml, "D1", "SecuritiesAcquiredOrDisposedTransactionType", 1, "Buy", None),
        (xml, "D1", "SecuritiesAcquiredOrDisposedValueOfSecurity", 1, str(value), "INR"),
        (xml, "D1", "SecuritiesAcquiredOrDisposedNumberOfSecurity", 1, str(qty), "shares"),
        (xml, "D1", "ModeOfAcquisitionOrDisposal", 1, "Market Purchase", None),
    ]
    return pd.DataFrame(rows, columns=["xml_file", "context_id", "concept", "seq", "value", "unit"])


def test_pit_xbrl_revision_supersedes_original(tmp_path):
    filings = pd.DataFrame([
        (1, "SYM1", "Original", None,
         "https://x/FILE1.xml", "2026-01-02 05:00:00"),
        (2, "SYM1", "Revision", 1,
         "https://x/FILE2.xml", "2026-01-20 05:00:00"),
    ], columns=["app_id", "symbol", "submission_type", "prev_app_id", "xml_url", "known_at_utc"])
    filings["known_at_utc"] = pd.to_datetime(filings["known_at_utc"])
    # implied price 1200 in both (px close ~1268-1413 there, inside 0.1x..10x)
    facts = pd.concat([_pit_facts("FILE1.xml", 1.2e7, 10_000),
                       _pit_facts("FILE2.xml", 2.4e7, 20_000)], ignore_index=True)
    out = _build(tmp_path, {"nse_pit_filings": filings, "nse_pit_xbrl_facts": facts},
                 ["2026-01-05", "2026-01-26"])
    # Revision supersedes the Original entirely: Jan 5 sees nothing (the
    # Original is replaced), Jan 26 sees only the Revision value, not the sum.
    assert _at(out, "2026-01-05")["ins_buy_val_mcap_3m"] == 0.0
    assert _at(out, "2026-01-26")["ins_buy_val_mcap_3m"] == pytest.approx(2.4e7 / MCAP)


def test_shp_quarter_gap_validation(tmp_path):
    shp = pd.DataFrame([
        (I1, "2025-06-30", 48.0, "2025-07-10 05:00:00"),
        (I1, "2025-09-30", 50.0, "2025-10-10 05:00:00"),   # gap 92d -> valid 1q
        (I1, "2026-03-31", 55.0, "2026-04-10 05:00:00"),   # gap 182d -> 1q invalid
    ], columns=["isin", "quarter_end", "promoter_pct", "known_at_utc"])
    shp["known_at_utc"] = pd.to_datetime(shp["known_at_utc"])
    shp["quarter_end"] = pd.to_datetime(shp["quarter_end"])
    out = _build(tmp_path, {"shp_index": shp}, ["2025-12-31", "2026-04-15"])
    row = _at(out, "2025-12-31")
    assert row["promoter_pct"] == 50.0
    assert row["promoter_chg_1q"] == pytest.approx(2.0)
    row2 = _at(out, "2026-04-15")
    assert row2["promoter_pct"] == 55.0
    assert pd.isna(row2["promoter_chg_1q"])


def test_cc_dedupe_and_shares(tmp_path):
    docs = pd.DataFrame([
        (1, I1, "2026-01-03 10:00:00", "ok", 3, 26, "2026-01-03 04:30:00"),
    ], columns=["doc_id", "isin", "filed_at", "status", "period_q", "period_fy", "known_at_utc"])
    docs["filed_at"] = pd.to_datetime(docs["filed_at"])
    docs["known_at_utc"] = pd.to_datetime(docs["known_at_utc"])
    items = pd.DataFrame([
        (1, "demand_commentary", 0, "m", "v1", "demand is strong", "raised"),
        (1, "demand_commentary", 0, "m", "v1", "demand is strong", "raised"),  # exact dup
        (1, "demand_commentary", 1, "m", "v2", "demand soft", "lowered"),
        (1, "capex", 2, "m", "v3", "capex plan", None),
        (1, "risks_and_headwinds", 3, "m", "v4", "risk note", None),
    ], columns=["doc_id", "list_name", "idx", "metric", "value", "quote", "direction"])
    checks = pd.DataFrame([(1, "demand_commentary", 0, 1), (1, "demand_commentary", 1, 1),
                           (1, "capex", 2, 1), (1, "risks_and_headwinds", 3, 1)],
                          columns=["doc_id", "list_name", "idx", "direction_supported"])
    out = _build(tmp_path, {"cc_docs": docs, "cc_items": items, "cc_item_checks": checks},
                 ["2026-01-05"])
    r = _at(out, "2026-01-05")
    assert r["has_concall_1y"] == 1.0
    assert r["cc_demand_net_pos"] == pytest.approx(0.0)  # deduped: +1 and -1
    assert r["cc_capex_share"] == pytest.approx(0.25)    # 1 of 4 deduped items
    assert r["cc_risk_share"] == pytest.approx(0.25)


def test_bse_order_win_and_fund_raise(tmp_path):
    ann = pd.DataFrame([
        ("500001", "SYM1", "Award of Order / Receipt of Order",
         "Bagging of an order aggregating to Rs. 332.65 crore", "",
         "2026-01-02 05:00:00"),
        ("500001", "SYM1", "Raising of Funds",
         "Board approved raising of funds by QIP of Rs 50 crore", "",
         "2026-01-02 05:00:00"),
        ("500001", "SYM1", "Funds raising by issuance of Debt Securities by Large Entities",
         "Issuance of NCDs", "", "2026-01-02 05:00:00"),
    ], columns=["SCRIP_CD", "symbol", "SUBCATNAME", "HEADLINE", "NEWSSUB", "known_at_utc"])
    ann["known_at_utc"] = pd.to_datetime(ann["known_at_utc"])
    out = _build(tmp_path, {"bse_ann": ann}, ["2026-01-05"])
    r = _at(out, "2026-01-05")
    assert r["order_win_count_3m"] == 1
    assert r["order_win_val_to_mcap_1y"] == pytest.approx(332.65e7 / MCAP)
    assert r["order_win_any_90d"] == 1.0
    assert r["fr_equity_count_1y"] == 1
    assert r["fr_debt_count_1y"] == 1
    assert r["fr_any_90d"] == 1.0
    assert r["fr_amount_to_mcap_1y"] == pytest.approx(50e7 / MCAP)


def test_policy_sector_and_direct(tmp_path):
    ev = pd.DataFrame([
        (json.dumps(["Auto"]), json.dumps([]), "positive", "2026-01-02 05:00:00"),
        (json.dumps([]), json.dumps([I1]), "negative", "2026-01-02 05:00:00"),
    ], columns=["sectors", "companies", "direction_for_industry", "known_at_utc"])
    ev["known_at_utc"] = pd.to_datetime(ev["known_at_utc"])
    out = _build(tmp_path, {"policy_events": ev}, ["2026-01-05"])
    r = _at(out, "2026-01-05")
    assert r["policy_sector_net_6m"] == 1.0
    assert r["policy_sector_pos_6m"] == 1.0
    assert r["policy_direct_net_1y"] == -1.0
    r2 = _at(out, "2026-01-05", E2)
    assert r2["policy_sector_net_6m"] == 0.0
    assert r2["policy_direct_net_1y"] == 0.0


def test_holdings_deals_sast_short_marketflows(tmp_path):
    deals = pd.DataFrame([
        ("SYM1", "HDFC MUTUAL FUND", "BUY", 1000, 100.0, "2026-01-02 13:00:00"),
    ], columns=["symbol", "client_name", "buy_sell", "quantity", "price", "known_at_utc"])
    deals["known_at_utc"] = pd.to_datetime(deals["known_at_utc"])
    sast = pd.DataFrame([("SYM1", "Acquisition", "2026-01-02 05:00:00")],
                        columns=["symbol", "sale_or_acq", "known_at_utc"])
    sast["known_at_utc"] = pd.to_datetime(sast["known_at_utc"])
    short = pd.DataFrame([("SYM1", 10000, "2026-01-02 13:00:00")],
                         columns=["symbol", "quantity", "known_at_utc"])
    short["known_at_utc"] = pd.to_datetime(short["known_at_utc"])
    fii = pd.DataFrame([(pd.Timestamp("2026-01-02"), 100.0, -40.0, "2026-01-02 18:29:59")],
                       columns=["date", "fii_net_cr", "dii_net_cr", "known_at_utc"])
    fii["date"] = pd.to_datetime(fii["date"])
    fii["known_at_utc"] = pd.to_datetime(fii["known_at_utc"])
    out = _build(tmp_path, {"nse_deals": deals, "nse_sast": sast, "nse_short": short,
                            "fii_dii_cash": fii}, ["2026-01-05"])
    r = _at(out, "2026-01-05")
    assert r["inst_deal_net_mcap_3m"] == pytest.approx(1e5 / MCAP)
    assert r["deal_net_mcap_3m"] == pytest.approx(1e5 / MCAP)
    assert r["sast_acq_count_1y"] == 1
    assert r["short_qty_shares_3m"] == pytest.approx(10000 / 1e7)
    # known 18:29:59 UTC = 23:59 IST Jan 2 -> next session Jan 5
    assert r["mkt_fii_net_3m"] == pytest.approx(100.0)
    assert r["mkt_dii_net_3m"] == pytest.approx(-40.0)


def test_price_momentum_and_delivery(tmp_path):
    out = _build(tmp_path, {}, ["2026-03-31"])
    r = _at(out, "2026-03-31")
    # monotonically rising adj_close
    assert r["tech_52w_high_prox"] == pytest.approx(1.0)
    assert r["reversal_1m"] < 0
    assert not pd.isna(r["mom_12_1"]) and r["mom_12_1"] > 0
    assert r["delivery_3m"] == pytest.approx(50.0)
    assert r["delivery_spike_count_3m"] == 0
    assert r["earnings_yield_recurring"] == pytest.approx(0.05)


def test_all_output_columns_present(tmp_path):
    out = _build(tmp_path, {}, ["2026-01-05"])
    want = ["date", "entity_id", "isin"] + [c for cols in fs.SOURCE_GROUPS.values() for c in cols]
    assert list(out.columns) == want
    assert len(out) == 2
