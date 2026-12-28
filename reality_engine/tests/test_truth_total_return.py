"""Raw corporate-action text to adjusted and total-return prices, through the builder's own steps (T-266)."""

from datetime import date, timedelta

import duckdb
import pytest

from reality_engine.scripts import build_truth_snapshot as bts
from reality_engine.scripts.snapshot_research_tables import SOURCES, sources_for

PX = ("date DATE, symbol VARCHAR, series VARCHAR, sc_group VARCHAR, isin VARCHAR, open DOUBLE, high DOUBLE, "
      "low DOUBLE, close DOUBLE, volume BIGINT, value_inr DOUBLE, deliverable_qty BIGINT, delivery_pct DOUBLE, "
      "entity_id VARCHAR")
D1, EX, NEXT = date(2025, 4, 4), date(2025, 4, 7), date(2025, 4, 8)


def _run(bars, actions, value=1e8):
    """bars: {issuer: [(date, open, close)]}; actions: [(issuer, ex_date, filed text)]."""
    con = duckdb.connect()
    con.execute(f"CREATE TABLE px_nse({PX}); CREATE TABLE px_bse({PX})")
    for e, rows in bars.items():
        for d, o, c in rows:
            con.execute("INSERT INTO px_nse VALUES (?,?,'EQ',NULL,?,?,?,?,?,1000,?,500,50,?)",
                        [d, e, e + "01010", o, max(o, c), min(o, c), c, value, e])
    con.execute("CREATE TABLE corp_action_raw(entity_id VARCHAR, isin VARCHAR, ex_date DATE, kind VARCHAR, "
                "params VARCHAR, text VARCHAR, source VARCHAR)")
    # an action of a share with no price, so that the action tables are never empty
    for e, ex, text in [*actions, ("INE999A", D1, "Dividend - Rs 1 Per Share")]:
        kind, params = bts.parse_action(text, 10)
        con.execute("INSERT INTO corp_action_raw VALUES (?,?,?,?,?,?,'nse')",
                    [e, e + "01010", ex, kind, bts.json.dumps(params), text])
    made = bts.build_factors(con.execute)
    return con, made


def _px(con, e, d, cols="adj_close, tr_close"):
    return con.execute(f"SELECT {cols} FROM px_daily WHERE entity_id=? AND date=?", [e, d]).fetchone()


def _ret(con, e, a, b, col="tr_close"):
    return _px(con, e, b, col)[0] / _px(con, e, a, col)[0] - 1


def test_total_return_is_close_plus_dividend_over_previous_close():
    con, _ = _run({"INE001A": [(D1, 100, 100), (EX, 92, 99), (NEXT, 99, 99)]},
                  [("INE001A", EX, "Dividend - Rs 10 Per Share")])
    assert _ret(con, "INE001A", D1, EX) == pytest.approx(0.09)
    assert _px(con, "INE001A", EX) == pytest.approx((99.0, 99.0))   # the ex-date itself is unchanged
    assert _ret(con, "INE001A", D1, EX, "adj_close") == pytest.approx(-0.01)


@pytest.mark.parametrize("text", ["Bonus 1:1", "Face Value Split From Rs 10/- To Rs 5/-"])
def test_dividend_with_a_split_or_bonus_is_per_old_share(text):
    con, _ = _run({"INE001A": [(D1, 200, 200), (EX, 95, 97)]},
                  [("INE001A", EX, "Dividend - Rs 10 Per Share"), ("INE001A", EX, text)])
    # one old share (200) is two new ones (97 each) and Rs 10
    assert _ret(con, "INE001A", D1, EX) == pytest.approx((2 * 97 + 10) / 200 - 1)


def test_no_trade_on_the_ex_date_keeps_the_dividend_and_the_rights():
    con, made = _run({"INE001A": [(D1, 100, 100), (NEXT, 90, 90)],
                      "INE002A": [(D1, 100, 100), (NEXT, 90, 90)],
                      "INE003A": [(D1, 100, 100), (EX + timedelta(days=31), 90, 90)]},
                     [("INE001A", EX, "Dividend - Rs 10 Per Share"),
                      ("INE002A", EX, "Rights 1:1 @ Premium Rs 30/-"),
                      ("INE003A", EX, "Dividend - Rs 10 Per Share")])
    assert _ret(con, "INE001A", D1, NEXT) == pytest.approx(0.0)
    assert _px(con, "INE002A", D1)[0] == pytest.approx((100 + 40) / 2)
    assert [(r[0], r[3]) for r in made["not_applied"]] == [("INE003A", "no_trade_within_30_days")]


def test_two_ex_dates_before_the_same_trade_add_up():
    con, _ = _run({"INE001A": [(D1, 100, 100), (NEXT, 85, 85)]},
                  [("INE001A", date(2025, 4, 5), "Interim Dividend - Rs 10 Per Share"),
                   ("INE001A", EX, "Special Dividend - Rs 5 Per Share")])
    assert _ret(con, "INE001A", D1, NEXT) == pytest.approx(0.0)


def test_a_dividend_above_the_close_or_not_in_the_price_is_never_applied():
    con, made = _run({"INE001A": [(D1, 10, 10), (EX, 10, 10)], "INE002A": [(D1, 16, 16), (EX, 16, 16)]},
                     [("INE001A", EX, "Dividend - Rs 77.50 Per Share"), ("INE002A", EX, "Dividend - Rs 5 Per Share")])
    assert sorted((r[0], r[3]) for r in made["not_applied"]) == [
        ("INE001A", "dividend_above_prev_close"), ("INE002A", "dividend_not_in_price")]
    assert con.execute("SELECT count(*) FROM div_factor").fetchone()[0] == 0


def test_a_fall_that_a_dividend_explains_is_not_a_split():
    con, made = _run({"INE001A": [(D1, 100, 100), (EX, 50, 50)]}, [("INE001A", EX, "Dividend - Rs 50 Per Share")])
    assert made["inferred"] == 0 and made["jumps_explained_by_dividend"] == 1
    assert _ret(con, "INE001A", D1, EX) == pytest.approx(0.0)


@pytest.mark.parametrize("text", ["Demerger", "Right Issue of Equity Shares"])
def test_dividend_on_a_demerger_or_rights_day_counts_once(text):
    con, _ = _run({"INE001A": [(D1, 235, 235), (EX, 65, 68)]},
                  [("INE001A", EX, text), ("INE001A", EX, "Dividend - Rs 3 Per Share")])
    assert _px(con, "INE001A", D1)[0] == pytest.approx(68.0)          # (open + dividend) / previous close
    assert _ret(con, "INE001A", D1, EX) == pytest.approx((68 + 3) / 68 - 1)


def test_rights_and_demerger_of_one_day_both_count():
    con, _ = _run({"INE001A": [(D1, 100, 100), (EX, 60, 60)]},
                  [("INE001A", EX, "Rights 1:1 @ Premium Rs 50/-"), ("INE001A", EX, "Demerger")])
    assert _px(con, "INE001A", D1)[0] == pytest.approx(60.0)


def test_parsed_rights_ratio_reaches_the_price_once():
    con, _ = _run({"INE001A": [(D1, 100, 100), (EX, 70, 72)]}, [("INE001A", EX, "Rights 1:1 @ Premium Rs 50/-")])
    assert _px(con, "INE001A", D1)[0] == pytest.approx(80.0)
    assert _px(con, "INE001A", EX, "adj_open, adj_close") == pytest.approx((70.0, 72.0))


def test_a_long_gap_with_a_large_move_is_a_break():
    later = D1 + timedelta(days=31)
    bars = {"INE001A": [(D1, 10, 10), (later, 51, 51)],               # 5.1x after 31 days
            "INE002A": [(D1, 100, 100), (later, 19, 19)],             # 0.19x
            "INE003A": [(D1, 10, 10), (D1 + timedelta(days=30), 90, 90)],   # gap not above 30 days
            "INE004A": [(D1, 10, 10), (later, 49, 49)]}               # 4.9x
    con, _ = _run(bars, [])
    hit = con.execute("SELECT entity_id, kind, text FROM price_break ORDER BY 1").fetchall()
    assert [(e, k) for e, k, _ in hit] == [("INE001A", "break"), ("INE002A", "break")]
    assert hit[0][2] == "price x5.1 after 31 days without trade"
    thin, _ = _run({"INE001A": bars["INE001A"]}, [], value=1e6)       # not liquid
    assert thin.execute("SELECT count(*) FROM price_break").fetchone()[0] == 0


def test_source_db_moves_every_store(tmp_path):
    db = tmp_path / "reality_engine" / "data" / "equity_intelligence.db"
    got = sources_for(db)
    assert got["ei"] == db and got["rx"] == db.parent / "results_xbrl.db"
    assert got["an"] == tmp_path / "analysis" / "bse_announcements.db"
    assert sources_for(None) == SOURCES
