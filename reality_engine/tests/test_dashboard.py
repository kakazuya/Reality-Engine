"""Dashboard (T-262) tests: invented fixture data only, never the live store.

Broker-file tests use invented rows; assertions never print amounts.
"""
import csv
import json
import sqlite3
import threading
import urllib.request
from datetime import date, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from reality_engine.dashboard import holdings as holdings_mod
from reality_engine.dashboard import market as market_mod
from reality_engine.dashboard.format_in import fmt_crore, fmt_lakh_crore, indian_grouping
from reality_engine.dashboard.market import IndexRow, WindowStats, group_indexes
from reality_engine.dashboard.server import make_handler


def _weekdays(start: date, end: date):
    day = start
    while day <= end:
        if day.weekday() < 5:
            yield day
        day += timedelta(days=1)


@pytest.fixture()
def fixture_db(tmp_path: Path) -> Path:
    path = tmp_path / "fixture.db"
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE mkt_nse_index_daily(date TEXT, index_name TEXT,
            open REAL, high REAL, low REAL, close REAL, points_change REAL,
            pct_change REAL, volume REAL, turnover_cr REAL, pe REAL, pb REAL,
            div_yield REAL);
        CREATE TABLE mkt_bse_index_daily(date TEXT, index_code TEXT,
            index_name TEXT, open REAL, high REAL, low REAL, close REAL,
            prev_close REAL, pe REAL, pb REAL, div_yield REAL, turnover REAL,
            shares_traded REAL);
        CREATE TABLE mkt_fii_dii_cash(date TEXT, fii_purchase_cr REAL,
            fii_sales_cr REAL, fii_net_cr REAL, dii_purchase_cr REAL,
            dii_sales_cr REAL, dii_net_cr REAL, nifty_close REAL,
            nifty_prev_close REAL, nifty_change_pct REAL, source TEXT);
        CREATE TABLE daily_price_delivery(date TEXT, symbol TEXT, isin TEXT,
            series TEXT, open REAL, high REAL, low REAL, close REAL,
            prev_close REAL, change_pct REAL, total_volume REAL,
            turnover_lacs REAL, num_trades REAL, deliverable_volume REAL,
            delivery_pct REAL, delivery_spike_ratio REAL,
            delivery_conviction_score REAL, sma_20 REAL, sma_50 REAL,
            sma_200 REAL, rsi_14 REAL, high_52w REAL, low_52w REAL,
            distance_from_52w_high_pct REAL);
        CREATE TABLE mkt_bse_delivery_daily(date TEXT, sc_code TEXT,
            deliverable_qty REAL, deliverable_value REAL, volume REAL,
            turnover_inr REAL, delivery_pct REAL);
        CREATE TABLE mkt_nse_full_daily(date TEXT, symbol TEXT, series TEXT,
            prev_close REAL, open REAL, high REAL, low REAL, last REAL,
            close REAL, avg_price REAL, volume REAL, turnover_lacs REAL,
            num_trades REAL, deliverable_qty REAL, delivery_pct REAL);
        """
    )
    closes = {}
    value = 100.0
    for day in _weekdays(date(2025, 1, 1), date(2026, 12, 22)):
        value *= 1.001
        closes[day.isoformat()] = value
        con.execute(
            "INSERT INTO mkt_nse_index_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (day.isoformat(), "Test Index", value, value * 1.01, value * 0.99,
             value, 0, 0, 0, 0, None, None, None),
        )
    # Stopped NSE index: last fed 2020-06-30.
    con.execute(
        "INSERT INTO mkt_nse_index_daily VALUES ('2020-06-30','Old Index',1,1,1,42,0,0,0,0,NULL,NULL,NULL)")
    # Short-history BSE index: only 10 rows, padded name like the real feed.
    bvalue = 500.0
    for day in list(_weekdays(date(2026, 12, 9), date(2026, 12, 22))):
        bvalue *= 1.002
        con.execute(
            "INSERT INTO mkt_bse_index_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (day.isoformat(), "TSX", "TestSense ", bvalue, bvalue * 1.01,
             bvalue * 0.99, bvalue, bvalue, None, None, None, 0, 0),
        )
    # Headline rows so the main-index group renders (last 22 Dec 2026).
    for day in _weekdays(date(2026, 12, 1), date(2026, 12, 22)):
        con.execute(
            "INSERT INTO mkt_nse_index_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (day.isoformat(), "Nifty 50", 25000.0, 25100.0, 24900.0, 25050.0,
             0, 0, 0, 0, None, None, None),
        )
        con.execute(
            "INSERT INTO mkt_bse_index_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (day.isoformat(), "SENSEX", "SENSEX", 82000.0, 82500.0, 81800.0,
             82200.0, 82200.0, None, None, None, 0, 0),
        )
    for i, day in enumerate(_weekdays(date(2026, 12, 16), date(2026, 12, 22))):
        con.execute(
            "INSERT INTO mkt_fii_dii_cash VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (day.isoformat(), 0, 0, -100.5 * (i + 1), 0, 0, 50.25 * (i + 1),
             0, 0, 0, "fixture"),
        )
    # BSE index that restarts after a gap: old row only on 2026-02-09, then
    # rows from 2026-10-19; its "3 months" base would be 225 days old.
    con.execute(
        "INSERT INTO mkt_bse_index_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("2026-02-09", "GAPB", "GapBond", 100.0, None, None, 100.0, 100.0,
         None, None, None, 0, 0))
    for day in _weekdays(date(2026, 10, 19), date(2026, 12, 22)):
        con.execute(
            "INSERT INTO mkt_bse_index_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (day.isoformat(), "GAPB", "GapBond", 105.0, None, None, 105.0, 105.0,
             None, None, None, 0, 0))
    # NSE prices/delivery: mkt_nse_full_daily runs to 2026-12-22 (S0..S2 EQ,
    # S3 BE). daily_price_delivery holds the same rows for the 5 common days
    # 2026-12-14..18 only, and stops there. BSE delivery also stops 2026-12-18.
    days = list(_weekdays(date(2026, 12, 14), date(2026, 12, 22)))
    for j, day in enumerate(days):
        for k in range(4):  # 2 up, 1 down, 1 flat each day
            close = 100.0 + j + k
            prev = close if k == 3 else close - (1 if k < 2 else -1)
            series = "BE" if k == 3 else "EQ"
            con.execute(
                "INSERT INTO mkt_nse_full_daily(date,symbol,series,prev_close,"
                "close,volume,deliverable_qty,delivery_pct) VALUES (?,?,?,?,?,?,?,?)",
                (day.isoformat(), f"S{k}", series, prev, close, 100.0,
                 None if series == "BE" else 30.0,
                 None if series == "BE" else 30.0),
            )
            if j < 5:
                con.execute(
                    "INSERT INTO daily_price_delivery(date,symbol,series,close,prev_close,"
                    "deliverable_volume,total_volume) VALUES (?,?,?,?,?,?,?)",
                    (day.isoformat(), f"S{k}", series, close, prev,
                     0.0 if series == "BE" else 30.0, 100.0),
                )
        if j < 5:
            con.execute(
                "INSERT INTO mkt_bse_delivery_daily VALUES (?,?,?,?,?,?,?)",
                (day.isoformat(), "1", 60.0, 0, 100.0, 0, 60.0),
            )
    con.commit()
    con.close()
    return path


def test_indian_formatting():
    assert indian_grouping(12345678) == "1,23,45,678"
    assert indian_grouping(1234.5, 1) == "1,234.5"
    assert indian_grouping(-2534.31, 1) == "-2,534.3"
    assert fmt_crore(-2534.31) == "-₹2,534.3 cr"
    assert fmt_crore(2534.31) == "₹2,534.3 cr"
    assert fmt_lakh_crore(-2500000) == "-₹25.0 lakh"
    assert fmt_crore(None) == "—"


def test_index_summary_windows(fixture_db):
    rows = market_mod.get_index_summary(fixture_db)
    by_name = {r.name: r for r in rows}
    test = by_name["Test Index"]
    assert not test.stopped and test.as_of == "2026-12-22"
    assert test.window_1y.change_pct is not None
    assert test.window_3m.change_pct is not None
    assert test.window_3m.range_position_pct is not None
    assert 0 <= test.window_3m.range_position_pct <= 100
    assert test.trend_3m == "up"
    old = by_name["Old Index"]
    assert old.stopped and old.as_of == "2020-06-30" and old.close == 42
    assert old.window_3m.change_pct is None
    sensex = by_name["TestSense"]
    assert sensex.exchange == "BSE" and sensex.code == "TSX"
    assert sensex.window_1y.change_pct is None  # short history
    assert sensex.trend_3m == "short history"
    gap = by_name["GapBond"]
    # base 2026-02-09 is 225 days before 2026-09-22: not a 3-month change
    assert gap.window_3m.change_pct is None
    assert gap.window_3m.base_date is None
    assert gap.window_1y.change_pct is None
    assert gap.trend_3m == "short history"


def test_fii_breadth_delivery_and_freshness(fixture_db):
    snap = market_mod.get_market_snapshot(fixture_db, today=date(2026, 12, 23))
    assert snap.fii_dii[0].date == "2026-12-22"
    assert snap.fii_dii[0].fii_net_cr == pytest.approx(-100.5 * 5)
    assert snap.breadth[0].date == "2026-12-22"
    assert (snap.breadth[0].advances, snap.breadth[0].declines,
            snap.breadth[0].unchanged) == (2, 1, 1)
    # 3 EQ rows x 30 delivered / (4 rows x 100 traded) = 22.5%
    assert snap.delivery_nse[0].date == "2026-12-22"
    assert snap.delivery_nse[0].delivery_share_pct == pytest.approx(22.5)
    assert snap.delivery_nse[0].companies == 4
    assert snap.delivery_bse[0].delivery_share_pct == pytest.approx(60.0)
    assert snap.sources["Market breadth"].as_of == "2026-12-22"
    assert snap.sources["Market breadth"].behind_since is None
    assert snap.sources["NSE delivery share"].as_of == "2026-12-22"
    assert snap.sources["NSE delivery share"].behind_since is None
    assert snap.sources["BSE delivery share"].behind_since == "2026-12-18"
    assert snap.sources["NSE indexes"].behind_since is None
    assert snap.sources["NSE indexes"].as_of == "2026-12-22"
    assert "not connected yet" in snap.live_note


def test_nse_full_daily_agrees_with_daily_price_delivery_on_five_common_days(fixture_db):
    con = sqlite3.connect(fixture_db)
    common = [r[0] for r in con.execute(
        "SELECT date FROM (SELECT DISTINCT date FROM daily_price_delivery) d "
        "WHERE d.date IN (SELECT DISTINCT date FROM mkt_nse_full_daily) "
        "ORDER BY date").fetchall()]
    assert len(common) == 5
    for day in common:
        old = con.execute(
            "SELECT SUM(CASE WHEN prev_close IS NOT NULL AND close > prev_close THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN prev_close IS NOT NULL AND close < prev_close THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN prev_close IS NOT NULL AND close = prev_close THEN 1 ELSE 0 END), "
            "SUM(deliverable_volume), SUM(total_volume), COUNT(*) "
            "FROM daily_price_delivery WHERE date = ? AND series IN ('EQ','BE')", (day,)).fetchone()
        new = con.execute(
            "SELECT SUM(CASE WHEN prev_close IS NOT NULL AND close > prev_close THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN prev_close IS NOT NULL AND close < prev_close THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN prev_close IS NOT NULL AND close = prev_close THEN 1 ELSE 0 END), "
            "SUM(deliverable_qty), SUM(volume), COUNT(*) "
            "FROM mkt_nse_full_daily WHERE date = ? AND series IN ('EQ','BE')", (day,)).fetchone()
        assert old[:3] == new[:3], day          # breadth counts agree
        assert old[5] == new[5], day            # company count agrees
        assert old[3] / old[4] == pytest.approx(new[3] / new[4]), day  # delivery share agrees
    con.close()


def _idx(exchange, name, change3=None, code=None, stopped=False):
    w = WindowStats(change3, "2026-09-22" if change3 is not None else None,
                    50.0 if change3 is not None else None, -1.0, 1.0, 60)
    empty = WindowStats(None, None, None, None, None, 0)
    return IndexRow(exchange, name, code, "2026-12-22", 100.0, 0.1,
                    "flat" if change3 is not None else "short history",
                    w, empty, "table", stopped)


def test_index_order_by_use():
    rows = [
        _idx("NSE", "Nifty 50", 9.0), _idx("BSE", "SENSEX", 11.0),
        _idx("NSE", "Nifty 500", 4.0), _idx("NSE", "NIFTY Midcap 100", -1.0),
        _idx("NSE", "NIFTY Smallcap 100", -2.0), _idx("NSE", "India VIX", 20.0),
        _idx("NSE", "Nifty Auto", 3.0), _idx("NSE", "Nifty IT", 14.0),
        _idx("BSE", "BSE HC", 11.0), _idx("NSE", "Nifty Consumer Services", None),
        _idx("NSE", "Nifty Total Market", 3.8),
        _idx("NSE", "Nifty 10 yr Benchmark G-Sec", -0.1, code="NSE_BOND"),
        _idx("BSE", "GOI10", -1.7, code="GOI10"),
        _idx("NSE", "Nifty50 TR 2x Leverage", 17.0),
        _idx("BSE", "SPBSARB", 2.0, code="SPBSARB"),
        _idx("NSE", "Old Thing", None, stopped=True),
    ]
    groups = group_indexes(rows)
    assert [g.key for g in groups] == ["main", "sectors", "rest", "bonds_strategy"]
    assert [r.name for r in groups[0].rows] == [
        "Nifty 50", "SENSEX", "Nifty 500", "NIFTY Midcap 100",
        "NIFTY Smallcap 100", "India VIX"]
    assert [g.folded for g in groups] == [False, False, True, True]
    # sector indexes sorted by 3-month change, highest first, missing last
    assert [r.name for r in groups[1].rows] == [
        "Nifty IT", "BSE HC", "Nifty Auto", "Nifty Consumer Services"]
    assert [r.name for r in groups[2].rows] == ["Nifty Total Market"]
    last_names = [r.name for r in groups[3].rows]
    assert "Nifty 10 yr Benchmark G-Sec" in last_names and "GOI10" in last_names
    assert "Nifty50 TR 2x Leverage" in last_names and "SPBSARB" in last_names
    seen = [id(r) for g in groups for r in g.rows]
    assert len(seen) == len(set(seen)) == 15  # stopped row is excluded


def test_snapshot_to_dict_is_jsonable(fixture_db):
    snap = market_mod.get_market_snapshot(fixture_db)
    payload = json.loads(json.dumps(snap.to_dict()))
    assert payload["indexes"][0]["source_table"]


def _write_csv(path: Path, header: list[str], rows: list[list[str]]) -> Path:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)
    return path


def test_holdings_reader_zerodha_style(tmp_path):
    path = _write_csv(
        tmp_path / "holdings.csv",
        ["Instrument", "Qty.", "Avg. cost", "LTP", "Net worth"],
        [["FAKEONE", "10", "100.5", "120.25", "1202.50"],
         ["FAKETWO", "5", "200", "190", "950"]],
    )
    info = holdings_mod.describe_file(path)
    assert info.recognised and info.kind == "holdings" and info.row_count == 2
    read = holdings_mod.read_broker_file(path)
    assert read.rows[0]["symbol"] == "FAKEONE"
    assert read.rows[0]["quantity"] == "10"


def test_holdings_reader_angel_style_and_preamble(tmp_path):
    path = tmp_path / "angel.csv"
    path.write_text(
        "Angel One export (invented test file)\n"
        "Scrip,Quantity,Average Price,Current Price\n"
        "SCRIPX,7,55.5,61.0\n",
        encoding="utf-8",
    )
    info = holdings_mod.describe_file(path)
    assert info.recognised and info.kind == "holdings" and info.row_count == 1


def test_holdings_reader_pnl_and_orders(tmp_path):
    pnl = _write_csv(tmp_path / "pnl.csv", ["Symbol", "PnL"], [["FAKEONE", "123.4"]])
    assert holdings_mod.describe_file(pnl).kind == "pnl"
    orders = _write_csv(
        tmp_path / "orders.csv",
        ["Order ID", "Date", "Symbol", "Quantity", "Transaction Type"],
        [["1", "2026-12-22", "FAKEONE", "3", "BUY"]],
    )
    # side present but txn-type header normalises to 'transaction type' synonym
    assert holdings_mod.describe_file(orders).kind == "orders"


def test_holdings_reader_unrecognised_reports_columns_only(tmp_path):
    path = _write_csv(tmp_path / "mystery.csv", ["Alpha", "Beta"], [["x", "y"]])
    info = holdings_mod.describe_file(path)
    assert not info.recognised
    assert "columns found" in info.message and "Alpha" in info.message
    with pytest.raises(ValueError, match="columns found"):
        holdings_mod.read_broker_file(path)


def test_holdings_reader_xlsx(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(["Instrument", "Qty", "Avg cost", "LTP"])
    sheet.append(["FAKEONE", 2, 10, 12])
    path = tmp_path / "holdings.xlsx"
    workbook.save(path)
    info = holdings_mod.describe_file(path)
    assert info.recognised and info.kind == "holdings" and info.row_count == 1


def test_scan_drop_folder_counts_only(tmp_path):
    _write_csv(tmp_path / "h.csv", ["Instrument", "Qty.", "LTP"], [["A", "1", "2"]])
    _write_csv(tmp_path / "junk.csv", ["Nope"], [["1"]])
    summary = holdings_mod.scan_drop_folder(tmp_path)
    assert [f.path_name for f in summary] == ["h.csv", "junk.csv"]
    assert summary[0].recognised and not summary[1].recognised
    assert holdings_mod.scan_drop_folder(tmp_path / "missing") == []


def test_server_pages_and_api(fixture_db, tmp_path):
    drop_dir = tmp_path / "drop"
    drop_dir.mkdir()
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(str(fixture_db), str(drop_dir)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urllib.request.urlopen(base + "/api/health", timeout=10) as resp:
            assert json.loads(resp.read())["ok"] is True
        with urllib.request.urlopen(base + "/?tab=market", timeout=10) as resp:
            page = resp.read().decode()
        assert "Test Index" in page and "behind since 2026-12-18" in page
        assert "not connected yet" in page.lower() or "Live place" in page
        assert "NSE delivery share" in page and "Companies" in page
        assert "Main indexes" in page and "details class='fold'" in page
        assert "₹-" not in page and "-₹" in page  # Indian minus sign order
        with urllib.request.urlopen(base + "/?tab=leads", timeout=10) as resp:
            leads = resp.read().decode()
        assert "No tested selection exists yet" in leads
        assert "FAKEONE" not in leads
        with urllib.request.urlopen(base + "/?tab=record", timeout=10) as resp:
            record = resp.read().decode()
        assert "Our record" in record and "No files in the private drop folder yet" in record
        with urllib.request.urlopen(base + "/api/market.json", timeout=10) as resp:
            payload = json.loads(resp.read())
        assert payload["sources"]["Market breadth"]["behind_since"] is None
        assert payload["sources"]["Market breadth"]["as_of"] == "2026-12-22"
        assert payload["sources"]["NSE delivery share"]["as_of"] == "2026-12-22"
        assert payload["sources"]["BSE delivery share"]["behind_since"] == "2026-12-18"
    finally:
        server.shutdown()
        server.server_close()
