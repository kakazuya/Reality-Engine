"""The price build picks the same line every time, and the right one (WF-01, 8 Dec 2026). Made-up data, offline."""
import json
import sqlite3

import duckdb
import pytest

from reality_engine.scripts import build_truth_snapshot as bts

SHARE, ENTITLEMENT = "INE111A01011", "INE111A20011"
SPLIT_BSE_SHARE, SPLIT_BSE_RE = "INE222B01012", "INE222B20012"
OTHER = "INE333C01013"                       # has a split, so the factor tables are not empty
MAPPED_SHARE, MAPPED_AS = "INE444D01014", "INE444D13014"   # the NSE share row carries a non-share ISIN (HDFC)
ONLY_RE_SHARE, ONLY_RE = "INE555E01015", "INE555E20015"
D0, D1 = "2019-06-03", "2019-06-04"
SCHEMA = {
    "mkt_nse_eq_daily": "date TEXT, symbol TEXT, series TEXT, isin TEXT, open REAL, high REAL, low REAL, close REAL, "
                        "prev_close REAL, volume INTEGER, turnover_inr REAL, num_trades INTEGER, "
                        "deliverable_qty INTEGER, delivery_pct REAL",
    "daily_price_delivery": "date TEXT, symbol TEXT, series TEXT, isin TEXT",
    "mkt_bse_eq_daily": "date TEXT, sc_code TEXT, isin TEXT, symbol TEXT, name TEXT, sc_group TEXT, sc_type TEXT, "
                        "open REAL, high REAL, low REAL, close REAL, prev_close REAL, volume INTEGER, "
                        "turnover_inr REAL, num_trades INTEGER, file_format TEXT",
    "mkt_nse_full_daily": "date TEXT, symbol TEXT, series TEXT, open REAL, high REAL, low REAL, close REAL, "
                          "prev_close REAL, volume INTEGER, turnover_lacs REAL, num_trades INTEGER, "
                          "deliverable_qty INTEGER, delivery_pct REAL",
    "mkt_bse_delivery_daily": "date TEXT, sc_code TEXT, deliverable_qty INTEGER, delivery_pct REAL",
    "corporate_actions": "isin TEXT, symbol TEXT, subject TEXT, action_type TEXT, ex_date TEXT, face_value TEXT",
}


def _nse(day, symbol, series, isin, close, turnover):
    return (day, symbol, series, isin, close, close, close, close, close, 100, turnover, 1, 100, 100.0)


def _bse(day, code, isin, close, turnover):
    return (day, code, isin, "SPLIT", "Split Co", "B", "Q", close, close, close, close, close, 100, turnover, 1, "legacy")


def _action(isin, symbol, subject):
    return (isin, symbol, subject, "x", D1, "10")


def _build(tmp_path, monkeypatch, reverse):
    rows = {
        "mkt_nse_eq_daily": [
            _nse(D0, "AAA", "BE", SHARE, 400.0, 1000.0),
            # day 1: equal turnover on the share and its rights entitlement
            _nse(D1, "AAA", "BE", SHARE, 444.0, 315000.0), _nse(D1, "AAA-RE", "BE", ENTITLEMENT, 84.0, 315000.0),
            # a company whose NSE line that day is only the entitlement, while BSE traded the share
            _nse(D0, "SPLIT", "EQ", SPLIT_BSE_SHARE, 50.0, 1000.0),
            _nse(D1, "SPLIT-RE", "BE", SPLIT_BSE_RE, 5.0, 9999.0),
            _nse(D0, "CCC", "EQ", OTHER, 100.0, 10.0), _nse(D1, "CCC", "EQ", OTHER, 50.0, 10.0),
            _nse(D1, "HDF", "EQ", MAPPED_AS, 2765.0, 9e9),
            # day 1: only the entitlement of this company traded
            _nse(D0, "EEE", "EQ", ONLY_RE_SHARE, 70.0, 10.0), _nse(D1, "EEE-RE", "BE", ONLY_RE, 3.0, 10.0),
        ],
        "mkt_bse_eq_daily": [_bse(D0, "500001", SPLIT_BSE_SHARE, 50.0, 10.0), _bse(D1, "500001", SPLIT_BSE_SHARE, 52.0, 10.0),
                             _bse(D1, "500002", MAPPED_SHARE, 2766.0, 100.0)],
        "corporate_actions": [
            _action(SHARE, "AAA", "Interim Dividend - Rs 8 Per Share"),
            _action(SHARE, "AAA", "Special Dividend - Rs 2 Per Share"),
            _action(SHARE, "AAA", "Dividend - Rs 2 Per Share"),            # same amount listed twice: counted once
            _action(SPLIT_BSE_SHARE, "SPLIT", "Dividend - Re 1 Per Share"),
            _action(OTHER, "CCC", "Face Value Split From Rs 10 To Rs 5"),
        ],
    }
    root = tmp_path / ("reversed" if reverse else "forward")
    raw = root / "raw"
    for folder in ("masters", "nse_corpact_sme", "bse_corpact"):
        (raw / folder).mkdir(parents=True)
    (raw / "masters" / "bse_scrips_a.json").write_text(json.dumps(
        [{"SCRIP_CD": "500001", "ISIN_NUMBER": SPLIT_BSE_SHARE, "scrip_id": "SPLIT", "FACE_VALUE": "10"}]))
    (raw / "masters" / "nse_EQUITY_L.csv").write_text(f"SYMBOL,NAME OF COMPANY,ISIN NUMBER\nAAA,Aaa Ltd,{SHARE}\n")
    (raw / "masters" / "nse_SME_EQUITY_L.csv").write_text("SYMBOL,NAME_OF_COMPANY,ISIN_NUMBER\n")
    (raw / "nse_corpact_sme" / "a.json").write_text("[]")
    (raw / "bse_corpact" / "a.json").write_text("[]")
    db_path = root / "live.db"
    db = sqlite3.connect(db_path)
    for table, columns in SCHEMA.items():
        db.execute(f"CREATE TABLE {table} ({columns})")
        data = rows.get(table, [])
        if data:
            marks = ",".join("?" * len(data[0]))
            db.executemany(f"INSERT INTO {table} VALUES ({marks})", data[::-1] if reverse else data)
    db.commit()
    db.close()
    monkeypatch.setattr(bts, "RAW", raw)
    monkeypatch.setattr(bts.cfg, "DB_PATH", db_path)
    out = root / "truth.duckdb"
    bts.build(out, native=False)
    if reverse:                 # the price steps re-run alone on a built file give the same answer
        bts.derive_prices(duckdb.connect(str(out)))
    con = duckdb.connect(str(out), read_only=True)
    try:
        px = con.execute("SELECT entity_id, CAST(date AS VARCHAR), exch, isin, close FROM px_daily ORDER BY 1, 2").fetchall()
        actions = con.execute("SELECT entity_id, kind, params, tr_factor, prev_close FROM corp_action ORDER BY 1").fetchall()
    finally:
        con.close()
    return px, actions


@pytest.fixture
def built(tmp_path, monkeypatch):
    return _build(tmp_path, monkeypatch, False), _build(tmp_path, monkeypatch, True)


def test_picks_do_not_depend_on_row_order_and_prefer_the_share(built):
    forward, backward = built
    assert forward == backward
    px = {(r[0], r[1]): r[2:] for r in forward[0]}
    assert len(px) == len(forward[0])                                  # one row per company and day
    assert px[("INE111A", D1)] == ("NSE", SHARE, 444.0)                # equal turnover: the share, not the entitlement
    assert px[("INE222B", D1)] == ("BSE", SPLIT_BSE_SHARE, 52.0)       # NSE only had the entitlement, even with more turnover
    assert px[("INE444D", D1)] == ("NSE", MAPPED_AS, 2765.0)           # another security type is not dropped
    assert ("INE555E", D1) not in px and ("INE555E", D0) in px         # an entitlement is never the price
    assert px[("INE222B", D0)] == ("NSE", SPLIT_BSE_SHARE, 50.0)       # otherwise NSE still comes first


def test_two_dividends_on_one_day_are_both_counted(built):
    actions = {r[0]: r[2:] for r in built[0][1] if r[1] == "dividend"}
    params, tr_factor, prev_close = actions["INE111A"]
    assert json.loads(params)["amount"] == 10.0                        # 8 + 2; the repeated 2 is not added again
    assert prev_close == 400.0 and tr_factor == pytest.approx(390.0 / 400.0)
    assert json.loads(actions["INE222B"][0])["amount"] == 1.0
