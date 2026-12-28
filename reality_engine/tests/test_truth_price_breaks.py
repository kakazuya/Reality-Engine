"""Tests for built-in price breaks, tr_open, dividend text parsing, and the baseline_snapshot switch."""

from datetime import datetime

import duckdb
import pytest

from reality_engine.research.baseline_inputs import IST
from reality_engine.research.baseline_snapshot import (
    Actions,
    has_builtin_breaks,
    load_history,
    schema_counts,
    snapshot,
)
from reality_engine.scripts import build_truth_snapshot as bts


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Interim Dividend - Rs. - 100.0000", {"amount": 100.0}),
        ("Special Dividend - Rs. - 100.0000", {"amount": 100.0}),
        ("Dividend - Rs. - 1.1000", {"amount": 1.1}),
        ("Interim Dividend Rs - 20 Per Share", {"amount": 20.0}),
        ("Dividend Re - 0.75 Per Share", {"amount": 0.75}),
        ("Annual General Meeting/Dividend Rs:- 2/- Per Share", {"amount": 2.0}),
        ("Annual General Meeting/Dividend Rs- 7 Per Share", {"amount": 7.0}),
        ("Annual General Meeting/Dividend - 0.45 Per Share", {"amount": 0.45}),
        ("Interim Dividend 6.50 Per Share", {"amount": 6.5}),
        ("Annual General Meeting /Dividend - 1 Rs Per Share", {"amount": 1.0}),
        ("Interim Dividend - Rs Per 0.50 Share", {"amount": 0.5}),
        ("Annual General Meeting/Dividend - R E 1 Per Share", {"amount": 1.0}),
        ("Interim Dividend - S 5/- Per Share (Purpose Revised)", {"amount": 5.0}),
        ("Annual General Meeting/Dividend - Rs 62..50/- Per Share", {"amount": 62.5}),
        ("Dividend Rs -3.5/Special Dividend Rs 2.5 Per Share", {"amount": 6.0, "parts": [["final", 3.5], ["special", 2.5]]}),
        ("Interim Dividend", {}),
        ("2nd Interim Dividend", {}),
        ("Interim Dividend @ 12% On Equity Shares.", {}),
    ],
)
def test_parse_action_dividend_forms(text, expected):
    kind, params = bts.parse_action(text)
    assert kind == "dividend"
    assert params == expected


def _seed_synthetic_builder_db(con):
    con.execute(
        """
        CREATE TABLE px_nse(
            date DATE, symbol VARCHAR, series VARCHAR, isin VARCHAR,
            open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, prev_close DOUBLE,
            volume BIGINT, value_inr DOUBLE, num_trades BIGINT,
            deliverable_qty BIGINT, delivery_pct DOUBLE, src VARCHAR,
            instrument_kind VARCHAR, entity_id VARCHAR
        );
        CREATE TABLE px_bse(
            date DATE, sc_code VARCHAR, isin VARCHAR, symbol VARCHAR, name VARCHAR, sc_group VARCHAR,
            open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, prev_close DOUBLE,
            volume BIGINT, value_inr DOUBLE, num_trades BIGINT,
            deliverable_qty BIGINT, delivery_pct DOUBLE, src VARCHAR,
            entity_id VARCHAR
        );
        CREATE TABLE corp_action(
            entity_id VARCHAR, ex_date DATE, kind VARCHAR, params VARCHAR,
            text VARCHAR, source VARCHAR, factor DOUBLE, trade_date DATE, div_new_basis DOUBLE,
            prev_close DOUBLE, ex_close DOUBLE, ex_open DOUBLE,
            price_factor DOUBLE, observed_ratio DOUBLE, factor_status VARCHAR,
            tr_factor DOUBLE, combined_factor DOUBLE, residual DOUBLE
        );
        CREATE TABLE adj_factor(entity_id VARCHAR, ex_date DATE, kind VARCHAR, price_factor DOUBLE);
        CREATE TABLE div_factor(entity_id VARCHAR, ex_date DATE, tr_factor DOUBLE);
        """
    )
    # DEMERGE: 2025-04-04 close=100, 2025-04-07 open=50 -> factor=0.5
    # RIGHTS_BIG: 2025-04-04 close=100, 2025-04-07 open=75 -> factor=0.75 (< 0.9, applied)
    # RIGHTS_SMALL: 2025-04-04 close=100, 2025-04-07 open=95 -> >= 0.9 (not applied)
    # RISE: 2025-04-04 close=100, 2025-04-07 open=150 -> > 1.1 (break row, not applied)
    # CLEAN: untouched control company
    rows = [
        ("2025-04-04", "DEM", "EQ", "INE001A01010", 98, 102, 96, 100, 99, 1000, 1e5, 10, 500, 50.0, "nse_full", "company", "INE001A"),
        ("2025-04-07", "DEM", "EQ", "INE001A01010", 50, 55, 48, 52, 100, 2000, 1e5, 10, 1000, 50.0, "nse_full", "company", "INE001A"),
        ("2025-04-04", "RBG", "EQ", "INE002A01010", 100, 105, 95, 100, 100, 1000, 1e5, 10, 500, 50.0, "nse_full", "company", "INE002A"),
        ("2025-04-07", "RBG", "EQ", "INE002A01010", 75, 80, 74, 78, 100, 1000, 1e5, 10, 500, 50.0, "nse_full", "company", "INE002A"),
        ("2025-04-04", "RSM", "EQ", "INE003A01010", 100, 105, 95, 100, 100, 1000, 1e5, 10, 500, 50.0, "nse_full", "company", "INE003A"),
        ("2025-04-07", "RSM", "EQ", "INE003A01010", 95, 98, 94, 96, 100, 1000, 1e5, 10, 500, 50.0, "nse_full", "company", "INE003A"),
        ("2025-04-04", "RIS", "EQ", "INE004A01010", 100, 102, 98, 100, 100, 1000, 1e5, 10, 500, 50.0, "nse_full", "company", "INE004A"),
        ("2025-04-07", "RIS", "EQ", "INE004A01010", 150, 160, 145, 155, 100, 1000, 1e5, 10, 500, 50.0, "nse_full", "company", "INE004A"),
        ("2025-04-04", "CLN", "EQ", "INE005A01010", 200, 210, 195, 205, 200, 500, 1e5, 10, 250, 50.0, "nse_full", "company", "INE005A"),
        ("2025-04-07", "CLN", "EQ", "INE005A01010", 206, 212, 204, 210, 205, 500, 1e5, 10, 250, 50.0, "nse_full", "company", "INE005A"),
    ]
    con.executemany(
        "INSERT INTO px_nse VALUES (CAST(? AS DATE),?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        rows,
    )
    actions = [
        ("INE001A", "2025-04-07", "restructure", "{}", "Demerger", "nse"),
        ("INE002A", "2025-04-07", "rights", "{}", "Right Issue of Equity Shares", "nse"),
        ("INE003A", "2025-04-07", "rights", "{}", "Right Issue of Equity Shares", "nse"),
        ("INE004A", "2025-04-07", "restructure", "{}", "Scheme of Arrangement", "nse"),
    ]
    con.executemany(
        "INSERT INTO corp_action(entity_id, ex_date, kind, params, text, source) VALUES (?, CAST(? AS DATE), ?, ?, ?, ?)",
        actions,
    )
    # Give INE001A a dividend on 2025-04-07 to verify tr_open & tr_close both scale
    con.execute("INSERT INTO div_factor VALUES ('INE001A', CAST('2025-04-07' AS DATE), 0.9)")


def test_builtin_price_breaks_and_tr_open(tmp_path):
    db_path = tmp_path / "mini.duckdb"
    con = duckdb.connect(str(db_path))
    _seed_synthetic_builder_db(con)
    sq = con.execute
    bts.build_adjusted_series(sq)
    n_applied, n_breaks = bts.apply_price_breaks(sq)
    assert (n_applied, n_breaks) == (2, 1)

    def row(eid, d):
        return sq(
            "SELECT adj_open, adj_high, adj_low, adj_close, adj_volume, tr_open, tr_close "
            "FROM px_daily WHERE entity_id=? AND date=CAST(? AS DATE)",
            [eid, d],
        ).fetchone()

    # Demerger: factor=0.5 applied before 2025-04-07, div=0.9 also before 2025-04-07
    assert row("INE001A", "2025-04-04") == pytest.approx((49.0, 51.0, 48.0, 50.0, 2000.0, 44.1, 45.0))
    assert row("INE001A", "2025-04-07") == pytest.approx((50.0, 55.0, 48.0, 52.0, 2000.0, 50.0, 52.0))
    # Rights < 0.9 applied
    assert row("INE002A", "2025-04-04") == pytest.approx((75.0, 78.75, 71.25, 75.0, 1000 / 0.75, 75.0, 75.0))
    # Rights >= 0.9 NOT applied
    assert row("INE003A", "2025-04-04") == pytest.approx((100.0, 105.0, 95.0, 100.0, 1000.0, 100.0, 100.0))
    # Rise > 1.1 NOT applied, stored in price_break table
    assert row("INE004A", "2025-04-04") == pytest.approx((100.0, 102.0, 98.0, 100.0, 1000.0, 100.0, 100.0))
    # Clean share untouched
    assert row("INE005A", "2025-04-04") == pytest.approx((200.0, 210.0, 195.0, 205.0, 500.0, 200.0, 205.0))

    breaks = sq("SELECT entity_id, trade_date, kind, factor FROM price_break").fetchall()
    assert len(breaks) == 1
    assert breaks[0][0] == "INE004A" and str(breaks[0][1]) == "2025-04-07" and breaks[0][2] == "break"
    assert breaks[0][3] == pytest.approx(1.5)
    con.close()


def test_baseline_snapshot_switch_refuses_double_apply(tmp_path):
    path = tmp_path / "builtin.duckdb"
    csv = tmp_path / "ext.csv"
    csv.write_text("entity_id,trade_date,kind,factor\nA,2021-01-05,restructure,0.5\n", encoding="utf8")
    with duckdb.connect(str(path)) as db:
        db.execute("""CREATE TABLE px_daily(entity_id VARCHAR, date DATE, isin VARCHAR,
          volume BIGINT, value_inr DOUBLE, adj_open DOUBLE, adj_high DOUBLE,
          adj_low DOUBLE, adj_close DOUBLE, adj_volume DOUBLE, tr_close DOUBLE)""")
        db.execute("CREATE TABLE index_tri(index_name VARCHAR, date VARCHAR, tri DOUBLE, method VARCHAR)")
        db.execute("""CREATE TABLE price_break(entity_id VARCHAR, symbol VARCHAR, isin VARCHAR,
          ex_date DATE, trade_date DATE, prev_date DATE, prev_adj_close DOUBLE,
          adj_open DOUBLE, factor DOUBLE, kind VARCHAR, text VARCHAR)""")
        db.execute("INSERT INTO px_daily VALUES ('A', DATE '2021-01-04', 'A1', 50, 1e8, 100, 110, 90, 100, 50, 100)")
        db.execute("INSERT INTO px_daily VALUES ('A', DATE '2021-01-05', 'A1', 50, 1e8, 150, 160, 140, 155, 50, 155)")
        db.execute("INSERT INTO index_tri VALUES ('NIFTY 50', '2021-01-04', 100, 'official')")
        db.execute(
            "INSERT INTO price_break VALUES ('A', 'A', 'A1', DATE '2021-01-05', DATE '2021-01-05', "
            "DATE '2021-01-04', 100.0, 150.0, 1.5, 'break', 'rise across scheme')"
        )
    # External CSV refused when snapshot has built-in price_break
    with pytest.raises(ValueError, match="price_break"):
        schema_counts(path, csv)
    # Without external CSV, counts read from main.price_break
    assert schema_counts(path) == {"px_daily": 2, "index_tri": 1, "price_breaks": 1}

    def known(_e, d):
        return datetime.fromisoformat(d.isoformat() + "T15:30").replace(tzinfo=IST)

    with snapshot(path) as db:
        assert has_builtin_breaks(db) is True
        # External factor list refused
        with pytest.raises(ValueError, match="price_break"):
            load_history(db, {"A": Actions({datetime(2021, 1, 5).date(): 0.5}, frozenset())}, "A", known("A", datetime(2021, 1, 5).date()), known)
        # None reads built-in breaks from main.price_break
        h = load_history(db, None, "A", known("A", datetime(2021, 1, 5).date()), known)
        assert h.bars[datetime(2021, 1, 4).date()].breaks == 0
        assert h.bars[datetime(2021, 1, 5).date()].breaks == 1


def test_rights_with_known_ratio_is_not_adjusted_twice(tmp_path):
    con = duckdb.connect(str(tmp_path / "ratio.duckdb"))
    _seed_synthetic_builder_db(con)
    # the ratio (0.8) already went into adj_factor; the rest of the fall is a real move
    con.execute("UPDATE corp_action SET price_factor=0.8 WHERE entity_id='INE002A'")
    con.execute("INSERT INTO adj_factor VALUES ('INE002A', CAST('2025-04-07' AS DATE), 'rights', 0.8)")
    con.execute("UPDATE px_nse SET open=60 WHERE entity_id='INE002A' AND date=CAST('2025-04-07' AS DATE)")
    bts.build_adjusted_series(con.execute)
    assert bts.apply_price_breaks(con.execute)[0] == 1
    close = con.execute("SELECT adj_close FROM px_daily WHERE entity_id='INE002A' AND date=CAST('2025-04-04' AS DATE)").fetchone()
    assert close[0] == pytest.approx(80.0)
    con.close()
