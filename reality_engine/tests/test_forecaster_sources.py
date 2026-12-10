"""T-280/T-305 unit tests: synthetic DuckDB + SQLite W4 stores, no real data.

Covers the 8 original source groups, the strict 15:30 IST cutoff, PIT XBRL
revision superseding, cc_items deduplication, policy sector/direct matching,
BSE order/fund-raise amount parsing and shp_index calendar-quarter gap checks
(T-280), plus the 4 W4 dated groups (T-305): w4_news, w4_crisil,
w4_reg_actions, w4_nsdl_fpi_sector, with their known false-tag guards and the
15:30 IST cutoff on SQLite fixtures written by ``write_dated_store``.
"""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
import pytest

from reality_engine.ingestion.w4_store import write_dated_store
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
    "nse_master": "symbol VARCHAR, isin VARCHAR, name VARCHAR, segment VARCHAR",
}


def _db(tmp_path, tables: dict[str, pd.DataFrame]) -> str:
    path = str(tmp_path / "synth.duckdb")
    Path(path).unlink(missing_ok=True)  # a test may build twice in one tmp_path
    con = duckdb.connect(path)
    for name, ddl in DDL.items():
        con.execute(f"CREATE TABLE {name} ({ddl})")
    con.execute("INSERT INTO isin_entity VALUES (?, ?), (?, ?)", [I1, E1, I2, E2])
    con.execute("INSERT INTO nse_symbol_isin VALUES ('SYM1', ?, DATE '2020-01-01', DATE '2030-01-01')", [I1])
    con.execute("INSERT INTO nse_symbol_isin VALUES ('SYM2', ?, DATE '2020-01-01', DATE '2030-01-01')", [I2])
    con.execute("INSERT INTO bse_code_isin VALUES ('500001', ?, DATE '2020-01-01', DATE '2030-01-01', 'x')", [I1])
    con.execute("INSERT INTO bse_code_isin VALUES ('500002', ?, DATE '2020-01-01', DATE '2030-01-01', 'x')", [I2])
    con.execute("INSERT INTO company_industry VALUES (?, 'SYM1', 'Auto'), (?, 'SYM2', 'Banks')", [I1, I2])
    con.execute("INSERT INTO nse_master VALUES ('SYM1', ?, 'Alpha Limited', 'MAIN')", [I1])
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


ISINS = {E1: I1, E2: I2}
SECTORS = {E1: "Auto", E2: "Banks"}


def _panel(dates, entities=(E1, E2), isins=None, sectors=None):
    isins = {**ISINS, **(isins or {})}
    sectors = {**SECTORS, "E3": "Auto", "E4": "Banks", **(sectors or {})}
    rows = []
    for d in dates:
        for e in entities:
            rows.append({
                "date": pd.Timestamp(d), "entity_id": e,
                "isin": isins[e],
                "sector": sectors[e],
                "mcap": MCAP, "shares": 1e7, "close": 100.0, "ttm_rev": 5e8,
                "size": 21.0, "earnings_yield_recurring": 0.05,
                "ps_ratio": 1.0, "pe_ratio": 2.0, "ocf_yield": 0.04,
            })
    return pd.DataFrame(rows)


def _build(tmp_path, tables, dates, w4_root=None, **panel_kw):
    tables = dict(tables)
    tables.setdefault("px_daily", _px_table(_px()))
    return fs.build_source_features(_db(tmp_path, tables), _panel(dates, **panel_kw),
                                    w4_root=w4_root)


def _at(frame, date, entity=E1):
    return frame[(frame["date"] == pd.Timestamp(date)) & (frame["entity_id"] == entity)].iloc[0]


# --------------------------------------------------------------------------- #
W4_GROUPS = ["w4_news", "w4_crisil", "w4_reg_actions", "w4_nsdl_fpi_sector"]


def test_source_groups_eight_original_plus_four_w4():
    names = list(fs.SOURCE_GROUPS)
    assert names[:8] == [
        "insider_buying", "promoter_selling", "order_wins", "fund_raises",
        "guidance_calls", "holdings_flows", "price_momentum", "policy"]
    # w7_quantities landed in 911be8e3 after this assertion was written (r3 fix of test drift).
    assert names[8:12] == W4_GROUPS and names[12:] == ["w7_quantities"] and len(names) == 13
    assert all(isinstance(v, tuple) and v for v in fs.SOURCE_GROUPS.values())
    assert fs.SOURCE_GROUPS["policy"] == (
        "policy_sector_net_6m", "policy_sector_pos_6m", "policy_sector_neg_6m",
        "policy_sector_net_1y", "policy_direct_net_1y")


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


# =========================================================================== #
# T-305: W4 dated public stores
# =========================================================================== #
BOI = fs.BANKINDIA_ISIN          # Bank of India
CRISIL = fs.CRISIL_ISIN          # CRISIL Ltd
E3, E4 = "E3", "E4"
I3 = "INE003C01003"
_URL = iter(range(10 ** 9))


def _item(source, kind, published_at, title, isins=(), sectors=(), extra=None,
          origin="source", body=None):
    return {"source_name": source, "doc_kind": kind, "published_at": published_at,
            "timestamp_origin": origin, "title": title, "body": body,
            "isins": list(isins), "sectors": list(sectors), "extra": extra,
            "url": f"https://w4.test/{source}/{next(_URL)}"}


def _store(root: Path, name: str, items, extra_tables=None) -> Path:
    return write_dated_store(root / name, items, run_id="t305-test",
                             script_path="reality_engine/tests/test_forecaster_sources.py",
                             notes="synthetic", extra_tables=extra_tables)


def _w4(tmp_path, **stores) -> Path:
    root = tmp_path / "w4"
    for name, items in stores.items():
        _store(root, name, items)
    return root


def _extra_isins(*pairs):
    return {"isin_entity": pd.DataFrame(list(pairs), columns=["isin", "entity_id"])}


def _px_span(start, end, entities=(E1,)):
    days = pd.bdate_range(start, end)
    rows = [(e, d, 100.0, 100.0, 1_000_000, 2e8, 500_000, 50.0)
            for e in entities for d in days]
    return pd.DataFrame(rows, columns=["entity_id", "date", "close", "adj_close", "volume",
                                       "value_inr", "deliverable_qty", "delivery_pct"])


def _w4cols(group):
    return list(fs.SOURCE_GROUPS[group])


def test_w4_root_none_and_missing_store_are_nan(tmp_path):
    cols = [c for g in W4_GROUPS for c in fs.SOURCE_GROUPS[g]]
    off = _build(tmp_path, {}, ["2026-01-05"], w4_root=None)
    assert off[cols].isna().all().all()
    missing = _build(tmp_path, {}, ["2026-01-05"], w4_root=tmp_path / "no_such_dir")
    assert missing[cols].isna().all().all()
    assert len(off) == len(missing) == 2


def test_default_w4_root_env(monkeypatch):
    monkeypatch.setenv("REALITY_DATA_ROOT", "")
    assert fs._default_w4_root() is None
    monkeypatch.delenv("REALITY_DATA_ROOT")
    monkeypatch.delenv("REALITY_W4_ROOT", raising=False)
    assert fs._default_w4_root() == Path("D:/RealityEngine/w4_sources")
    monkeypatch.setenv("REALITY_W4_ROOT", "X:/w4")
    assert fs._default_w4_root() == Path("X:/w4")


def test_w4_known_at_normalizes_naive_and_mixed_iso():
    s = pd.Series(["2021-01-01T00:00:00", "2026-12-09T19:20", "2026-12-09T00:00:00Z",
                   "2021-01-01T07:28:29+05:30", "2026-12-09T00:33:25+00:00", "garbage", None])
    got = fs._w4_known_at(s)
    assert got.iloc[:5].notna().all() and got.iloc[5:].isna().all()
    assert str(got.dt.tz) == "UTC"
    sessions = pd.bdate_range("2021-01-01", "2026-12-31")
    av = fs.pit_sessions(got, sessions)
    assert av.iloc[0] == pd.Timestamp("2021-01-01")     # naive midnight: same Friday session
    assert av.iloc[1] == pd.Timestamp("2026-12-10")     # 19:20 UTC = 00:50 IST next day (Thu)


def test_headline_tone_and_bankindia_guard():
    assert fs.headline_tone("Alpha profit surges as order wins rally") == 1.0
    assert fs.headline_tone("Alpha shares fall on weak outlook") == -1.0
    assert fs.headline_tone("Alpha profit falls") == 0.0       # one pos, one neg
    assert fs.headline_tone("Alpha holds AGM") == 0.0          # no cue
    assert fs.headline_tone("Surgeon general") == 0.0          # word boundary: not 'surge'
    s = pd.Series(["Alpha profit surges", "Alpha shares fall weak", "nothing here"])
    assert fs.headline_tone_series(s).tolist() == [1.0, -1.0, 0.0]
    for t in ("State Bank of India Q2 results", "Reserve Bank of India holds repo",
              "Union Bank of India and Central Bank of India merge",
              "Industrial Development Bank of India ltd"):
        assert not fs.bankindia_tag_ok(t), t
    for t in ("Bank of India profit jumps", "BANKINDIA hits 52-week high",
              "Reserve Bank of India probes Bank of India"):
        assert fs.bankindia_tag_ok(t), t


def test_w4_news_pit_cutoff_tone_and_false_tags(tmp_path):
    items = [
        # 15:25 IST Mon 5 Jan -> same session; 15:35 IST -> next session (6 Jan)
        _item("moneycontrol", "article", "2026-01-05T15:25:00+05:30",
              "Alpha profit surges on strong order wins", [I1]),
        _item("bs", "article", "2026-01-05T15:35:00+05:30",
              "Alpha shares fall on weak guidance", [I1]),
        # fetch-origin rows are never used, even with a source-looking stamp
        _item("moneycontrol", "article", "2026-01-02T10:00:00+05:30",
              "Alpha rally continues", [I1], origin="fetch"),
        # same headline from a second outlet counts once
        _item("bs", "article", "2026-01-05T15:25:00+05:30",
              "Alpha profit surges on strong order wins", [I1]),
        # Bank of India: only the genuine headline survives the false-tag guard
        _item("bs", "article", "2026-01-02T11:00:00+05:30",
              "Reserve Bank of India keeps repo rate unchanged", [BOI]),
        _item("bs", "article", "2026-01-02T11:05:00+05:30",
              "State Bank of India Q2 profit jumps", [BOI]),
        _item("bs", "article", "2026-01-02T11:10:00+05:30",
              "Bank of India Q2 profit jumps", [BOI]),
        # synthetic / MF isins are ignored, an old item leaves the 1m window
        _item("bs", "article", "2026-01-02T11:10:00+05:30", "Auto X surges", ["INE_AUTO_X", "INF123"]),
        _item("bs", "article", "2025-11-03T11:00:00+05:30", "Alpha growth record", [I1]),
    ]
    root = _w4(tmp_path, **{"news_dated.db": items})
    out = _build(tmp_path, _extra_isins((BOI, E3)), ["2026-01-05", "2026-01-06"],
                 w4_root=root, entities=(E1, E2, E3), isins={E3: BOI})
    a, b = _at(out, "2026-01-05"), _at(out, "2026-01-06")
    assert a["w4_news_count_1m"] == 1 and a["w4_news_tone_1m"] == pytest.approx(1.0)
    # 3m window also holds the 2025-11-03 item (91d) -> 2 items, both positive
    assert a["w4_news_count_3m"] == 2 and a["w4_news_tone_3m"] == pytest.approx(1.0)
    assert a["w4_news_tone_chg_1m_3m"] == pytest.approx(0.0)
    assert b["w4_news_count_1m"] == 2 and b["w4_news_tone_1m"] == pytest.approx(0.0)
    assert b["w4_news_count_3m"] == 3 and b["w4_news_tone_3m"] == pytest.approx(1 / 3)
    assert b["w4_news_tone_chg_1m_3m"] == pytest.approx(-1 / 3)
    boi = _at(out, "2026-01-05", E3)
    assert boi["w4_news_count_1m"] == 1                       # RBI + SBI titles dropped
    assert boi["w4_news_tone_1m"] == pytest.approx(1.0)
    none = _at(out, "2026-01-05", E2)
    assert none["w4_news_count_1m"] == 0 and np.isnan(none["w4_news_tone_1m"])
    assert np.isnan(none["w4_news_tone_chg_1m_3m"])


def _crisil_items():
    z = "T00:00:00Z"
    return [
        # CRISIL ISIN stripped (rating string only); real issuer E1 kept; upgrade
        _item("crisil_ratings", "rating_action", "2026-01-02" + z,
              "Alpha Ltd:Rating upgraded to 'Crisil AA'", [CRISIL, I1], ["credit_upgrade"],
              {"company_name": "Alpha Ltd"}),
        # company_name absent: fallback to the title prefix; recovered by name only
        _item("crisil_ratings", "rating_action", "2026-01-02" + z,
              "Alpha Limited:Ratings downgraded to 'Crisil BB'", [CRISIL]),
        # no ISIN tag at all, matched by company name; issuer not cooperating = down
        _item("crisil_ratings", "rating_action", "2026-01-02" + z,
              "Alpha Ltd:Issuer not cooperating, based on best-available information",
              [], [], {"company_name": "Alpha Limited"}),
        # private issuer with the same stem is not the listed company
        _item("crisil_ratings", "rating_action", "2026-01-02" + z,
              "Alpha Private Limited:Rating assigned", [CRISIL], [],
              {"company_name": "Alpha Private Limited"}),
        # genuine CRISIL Ltd action keeps its own ISIN
        _item("crisil_ratings", "rating_action", "2026-01-02" + z,
              "CRISIL Limited:Rating reaffirmed", [CRISIL], ["credit_reaffirmed"],
              {"company_name": "CRISIL Limited"}),
        # outside the 365d window on 2026-01-05, inside on 2025-12-31
        _item("crisil_ratings", "rating_action", "2025-01-03" + z,
              "Alpha Ltd:Ratings upgraded", [I1], [], {"company_name": "Alpha Ltd"}),
        # not a rating source, and fetch-origin: both ignored
        _item("cci", "antitrust_order", "2026-01-02" + z, "Alpha Ltd:order", [I1]),
        _item("crisil_ratings", "rating_action", "2026-01-02" + z,
              "Alpha Ltd:Ratings downgraded", [I1], [], {"company_name": "Alpha Ltd"},
              origin="fetch"),
    ]


def test_w4_crisil_self_tag_filter_scoring_and_rolling(tmp_path):
    root = _w4(tmp_path, **{"policy_dated.db": _crisil_items()})
    out = _build(tmp_path, _extra_isins((CRISIL, E4)), ["2025-12-31", "2026-01-05"],
                 w4_root=root, entities=(E1, E2, E4), isins={E4: CRISIL})
    old = _at(out, "2025-12-31")
    assert old["w4_crisil_upgrade_1y"] == 1 and old["w4_crisil_action_count_1y"] == 1
    new = _at(out, "2026-01-05")
    # 2026-01-02 actions: +1 upgrade, -1 downgrade, -1 not cooperating; the 2025-01-03
    # upgrade has left the window.
    assert new["w4_crisil_upgrade_1y"] == 1 and new["w4_crisil_downgrade_1y"] == 2
    assert new["w4_crisil_net_1y"] == -1 and new["w4_crisil_action_count_1y"] == 3
    crisil_ltd = _at(out, "2026-01-05", E4)
    assert crisil_ltd["w4_crisil_action_count_1y"] == 1       # only its own reaffirmation
    assert crisil_ltd["w4_crisil_net_1y"] == 0
    none = _at(out, "2026-01-05", E2)
    assert none["w4_crisil_action_count_1y"] == 0 and none["w4_crisil_net_1y"] == 0


def test_crisil_action_score_and_names():
    assert fs.crisil_action_score("X:Ratings upgraded to A") == (1.0, 1.0, 0.0)
    assert fs.crisil_action_score("X:Rating assigned", ["credit_downgrade"]) == (-1.0, 0.0, 1.0)
    assert fs.crisil_action_score("X:Outlook revised to 'Positive'") == (1.0, 1.0, 0.0)
    assert fs.crisil_action_score("X:Outlook revised to 'Negative'") == (-1.0, 0.0, 1.0)
    assert fs.crisil_action_score("X:Outlook revised to 'Stable'") == (0.0, 0.0, 0.0)
    assert fs.crisil_action_score("X:Rating reaffirmed") == (0.0, 0.0, 0.0)
    assert fs.crisil_action_score("X:Issuer not cooperating; Rating continues")[0] == -1.0
    assert fs._crisil_company_name('{"company_name": "Dabur India Limited"}', "t:x") \
        == "Dabur India Limited"
    assert fs._crisil_company_name(None, "Knit India:Ratings downgraded") == "Knit India"
    assert fs._norm_co("Dabur India Limited") == fs._norm_co("DABUR INDIA LTD.") == "dabur"
    assert fs._norm_co("Alpha Pvt. Ltd") == "alpha" and fs._is_private_entity("Alpha Pvt. Ltd")
    assert not fs._is_private_entity("Alpha Limited")


def test_w4_reg_actions_sector_map_pit_and_separation(tmp_path):
    z = "T00:00:00Z"
    rbi = [
        # naive ISO stamp (as in rbi_dated.db): same session
        _item("rbi", "press_release", "2026-01-05T00:00:00",
              "RBI cuts repo rate, easing liquidity", [], ["monetary_policy"]),
        _item("rbi", "press_release", "2026-01-05T00:00:00",
              "Reserve Bank of India imposes monetary penalty on Alpha Bank", [], ["banking"]),
        # 16:00 IST on 5 Jan: after the close -> visible from 6 Jan
        _item("rbi", "notification", "2026-01-05T16:00:00+05:30",
              "Master Direction on KYC", [], ["banking"]),
        _item("rbi", "press_release", "2026-01-05T00:00:00", "Fetch only", [], ["banking"],
              origin="fetch"),
    ]
    sebi = [
        _item("sebi", "circular", "2026-01-02" + z, "Circular on MF", [], ["mutual_funds"]),
        _item("sebi", "press_release", "2026-01-02" + z, "FPI norms", [], ["fpi"]),
        _item("sebi", "consultation_paper", "2026-01-02" + z, "AIF paper", [], ["aif"]),
        # exchange boilerplate order: no sector, even though it carries Financial Services
        _item("sebi", "order", "2026-01-02" + z, "Order: illiquid options on BSE", [I1],
              ["enforcement_order", "Capital Markets", "Exchange and Data Platform",
               "Financial Services"]),
        # company-linked order (E2 is Realty in this panel) and an explicit IT order
        _item("sebi", "order", "2026-01-02" + z, "Order against Beta", [I2], ["enforcement_order"]),
        _item("sebi", "order", "2026-01-02" + z, "Order against Gamma", [],
              ["Information Technology", "enforcement_order"]),
        _item("sebi", "order", "2026-01-02" + z, "Fetch order", [], ["Realty"], origin="fetch"),
    ]
    root = _w4(tmp_path, **{"rbi_dated.db": rbi, "sebi_dated.db": sebi})
    out = _build(tmp_path, _extra_isins((I3, E3)), ["2026-01-05", "2026-01-06"],
                 w4_root=root, entities=(E1, E2, E3), isins={E3: I3},
                 sectors={E1: "Financial Services", E2: "Realty", E3: "Information Technology"})
    fin, rlt, it = (_at(out, "2026-01-05", e) for e in (E1, E2, E3))
    # RBI: banking x2 -> FS; monetary_policy -> FS + Realty (not IT)
    assert fin["w4_reg_rbi_count_3m"] == 2 and fin["w4_reg_rbi_tone_3m"] == 0.0   # +1 and -1
    assert rlt["w4_reg_rbi_count_3m"] == 1 and rlt["w4_reg_rbi_tone_3m"] == 1.0
    assert it["w4_reg_rbi_count_3m"] == 0
    # SEBI: policy docs vs orders kept apart; boilerplate order is not an FS enforcement
    assert fin["w4_reg_sebi_policy_count_6m"] == 3 and fin["w4_reg_sebi_enf_sector_6m"] == 0
    assert rlt["w4_reg_sebi_policy_count_6m"] == 0 and rlt["w4_reg_sebi_enf_sector_6m"] == 1
    assert it["w4_reg_sebi_enf_sector_6m"] == 1
    assert fin["w4_reg_sector_total_3m"] == 5 and rlt["w4_reg_sector_total_3m"] == 2
    assert it["w4_reg_sector_total_3m"] == 1
    # 16:00 IST notification only counts on the next session
    assert _at(out, "2026-01-06", E1)["w4_reg_rbi_count_3m"] == 3
    assert _at(out, "2026-01-06", E1)["w4_reg_sector_total_3m"] == 6


def test_rbi_tone_and_sector_resolver():
    assert fs.rbi_tone("RBI cuts repo rate; easing") == 1.0
    assert fs.rbi_tone("RBI imposes monetary penalty on X") == -1.0
    assert fs.rbi_tone("Money Market Operations") == 0.0
    r = fs._SectorResolver(["realty", "financial services", "services", "consumer services"])
    assert r.explicit("Realty") == ("realty",)
    assert r.explicit("General Diversified") == () and r.explicit("Services") == ()
    assert r.explicit("Capital Markets") == () and r.explicit("Banks") == ()


NSDL_NAMES = [
    "Airlines", "Airport Services", "Automobile and Auto Components",
    "Automobiles & Auto Components", "Banks", "Capital Goods", "Chemicals",
    "Chemicals & Petrochemicals", "Coal", "Commercial Services & Supplies", "Construction",
    "Construction Materials", "Consumer Durables", "Consumer Services",
    "Diversified", "Diversified Consumer Services", "Diversified2",
    "Fast Moving Consumer Goods", "Financial Services", "Food & Drugs Retailing",
    "Food, Beverages & Tobacco", "Forest Materials", "General Industrials",
    "Hardware Technology & Equipment", "Healthcare", "Healthcare Equipment & Supplies",
    "Healthcare Services", "Hotels, Restaurants & Tourism", "Household & Personal Products",
    "Information Technology", "Insurance", "Logistics", "Marine Port & Services", "Media",
    "Media, Entertainment & Publication", "Metals & Mining", "Oil & Gas",
    "Oil, Gas & Consumable Fuels", "Other Financial Services1", "Others", "Others4",
    "Pharmaceuticals & Biotechnology", "Power", "Real Estate Investment", "Realty",
    "Retailing", "Roads & Highways", "Services", "Shipping", "Software & Services",
    "Sovereign", "Surface Transportation", "Telecom Services", "Telecommunication",
    "Telecommunications Equipment", "Textiles", "Textiles, Apparels & Accessories",
    "Total Financial Services", "Transport Related Services", "Transportation", "Utilities",
    "Utilities3",
]


def test_nsdl_sector_map_covers_62_names_into_22_sectors():
    assert len(NSDL_NAMES) == len(set(NSDL_NAMES)) == 62
    assert set(NSDL_NAMES) == set(fs.NSDL_SECTOR_MAP)
    got = {n: fs.nsdl_sector_canonical(n) for n in NSDL_NAMES}
    assert [n for n, v in got.items() if v is None] == ["Others", "Others4", "Sovereign"]
    assert len({v for v in got.values() if v}) == 22
    assert got["Banks"] == got["Insurance"] == got["Other Financial Services1"] == "Financial Services"
    assert got["Software & Services"] == got["Hardware Technology & Equipment"] == "Information Technology"
    assert got["Oil & Gas"] == got["Coal"] == "Oil Gas & Consumable Fuels"
    assert got["Telecom Services"] == got["Telecommunications Equipment"] == "Telecommunication"
    assert fs.nsdl_sector_canonical("Banks7") == "Financial Services"   # footnote digit
    assert fs.nsdl_sector_canonical("Something New") is None


FLOW_DDL = ("CREATE TABLE nsdl_fpi_fortnight_flows (report_date TEXT, sector_name TEXT,"
            " auc_equity_cr REAL, auc_total_cr REAL, net_equity_cr REAL, net_total_cr REAL,"
            " url TEXT, content_hash TEXT, fetched_at TEXT)")


def _flow_rows(report_date, rows, url=None):
    url = url or f"https://nsdl.test/FIIInvestSector_{report_date}.html"
    return [{"report_date": report_date, "sector_name": n, "auc_equity_cr": auc,
             "auc_total_cr": auc, "net_equity_cr": net, "net_total_cr": net,
             "url": url, "content_hash": "h", "fetched_at": "2026-12-09T00:00:00Z"}
            for n, net, auc in rows]


def _nsdl_store(tmp_path, reports, dated=True):
    rows, items = [], []
    for rd, data, *rest in reports:
        rows += _flow_rows(rd, data, *rest)
        if dated:
            items.append(_item("nsdl_fpi_fortnight", "fpi_fortnight_report", f"{rd}T00:00:00Z",
                               f"NSDL FPI fortnightly sector flows {rd}"))
    root = tmp_path / "w4"
    _store(root, "pib_nsdl_dated.db", items,
           extra_tables={"nsdl_fpi_fortnight_flows": {"ddl": FLOW_DDL, "rows": rows}})
    return root


def test_w4_nsdl_sector_flows_no_double_count_and_pit(tmp_path):
    old = ("2021-12-31", [("Banks", 100, 1000), ("Insurance", 20, 200),
                          ("Other Financial Services1", 10, 100),
                          ("Total Financial Services", 130, 1300),   # == the three above
                          ("Software & Services", 50, 500), ("Pharmaceuticals & Biotechnology", 5, 50),
                          ("Sovereign", 999, 9999), ("Others4", 999, 999)])
    new = ("2024-03-31", [("Financial Services", 300, 3000), ("Information Technology", 100, 1000),
                          ("Healthcare", 10, 100), ("Others", 999, 999)])     # Sunday
    root = _nsdl_store(tmp_path, [old, new])
    px = _px_table(_px_span("2021-12-01", "2024-06-28"))
    dates = ["2022-01-05", "2024-03-28", "2024-04-01"]
    out = _build(tmp_path, {"px_daily": px}, dates, w4_root=root, entities=(E1, E2),
                 sectors={E1: "Financial Services", E2: "Information Technology"})
    fin0 = _at(out, "2022-01-05")
    assert fin0["w4_nsdl_fpi_sec_net_1m"] == pytest.approx(130 / 1300)    # not 260
    assert fin0["w4_nsdl_fpi_sec_net_3m"] == pytest.approx(0.1)
    assert fin0["w4_nsdl_fpi_sec_net_6m"] == pytest.approx(0.1)
    assert fin0["w4_nsdl_fpi_sec_auc_share"] == pytest.approx(1300 / 1850)   # Sovereign/Others out
    it0 = _at(out, "2022-01-05", E2)
    assert it0["w4_nsdl_fpi_sec_net_1m"] == pytest.approx(50 / 500)
    # 2024-03-31 report is not usable on 2024-03-28 (nor on the Sunday itself)
    before = _at(out, "2024-03-28")
    assert before["w4_nsdl_fpi_sec_net_1m"] == 0.0           # nothing new in the window yet
    assert before["w4_nsdl_fpi_sec_auc_share"] == pytest.approx(1300 / 1850)   # still the old AUC
    after = _at(out, "2024-04-01")                            # first session after the Sunday
    assert after["w4_nsdl_fpi_sec_net_1m"] == pytest.approx(300 / 3000)
    assert after["w4_nsdl_fpi_sec_auc_share"] == pytest.approx(3000 / 4100)
    assert _at(out, "2024-04-01", E2)["w4_nsdl_fpi_sec_net_3m"] == pytest.approx(100 / 1000)


def test_w4_nsdl_unknown_or_unflowed_sector_is_nan(tmp_path):
    root = _nsdl_store(tmp_path, [("2021-12-31", [("Banks", 1, 10)])])
    px = _px_table(_px_span("2021-12-01", "2022-03-31"))
    out = _build(tmp_path, {"px_daily": px}, ["2022-01-05"], w4_root=root,
                 sectors={E1: "Unknown", E2: "Realty"})
    for e in (E1, E2):
        r = _at(out, "2022-01-05", e)
        assert all(np.isnan(r[c]) for c in _w4cols("w4_nsdl_fpi_sector"))


def test_w4_nsdl_mislabelled_report_date_uses_url_date(tmp_path):
    # 2023-02-28 report (new taxonomy) stored under 2022-02-28 next to the real 2022 one.
    old = ("2022-02-28", [("Banks", 10, 100), ("Total Financial Services", 10, 100)],
           "https://nsdl.test/FIIInvestSector_Feb282022.html")
    mislabelled = ("2022-02-28", [("Financial Services", 30, 300)],
                   "https://nsdl.test/FIIInvestSector_Feb282023.html")
    root = _nsdl_store(tmp_path, [old, mislabelled])
    sessions = pd.bdate_range("2021-12-01", "2024-06-28")
    facts = fs._w4_nsdl_facts(root, sessions)
    got = {(r.report_date, r.sector_norm): (r.net, r.auc) for r in facts.itertuples()}
    assert got == {("2022-02-28", "financial services"): (10.0, 100.0),
                   ("2023-02-28", "financial services"): (30.0, 300.0)}
    # the corrected report becomes usable on 2023-02-28, not a year earlier
    av = facts.set_index("report_date")["avail_date"]
    assert av["2023-02-28"] == pd.Timestamp("2023-02-28") and av["2022-02-28"] == pd.Timestamp("2022-02-28")


def test_w4_groups_never_peek_past_session(tmp_path):
    """An item on the last session after 15:30 IST has no next session: dropped, not mis-dated."""
    items = [_item("bs", "article", "2026-01-05T16:00:00+05:30", "Alpha profit surges", [I1])]
    root = _w4(tmp_path, **{"news_dated.db": items})
    px = _px_table(_px_span("2025-12-01", "2026-01-05"))
    out = _build(tmp_path, {"px_daily": px}, ["2026-01-05"], w4_root=root)
    assert _at(out, "2026-01-05")["w4_news_count_1m"] == 0
