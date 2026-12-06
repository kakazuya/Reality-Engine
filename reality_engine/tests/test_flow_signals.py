"""T-235 flow signals and after-signal study: rules, timing and placebo.

Every test runs on synthetic frames or an in-memory DuckDB; no snapshot is read.
"""

from __future__ import annotations

import os

import duckdb
import numpy as np
import pandas as pd
import pytest

from reality_engine.research import flow_events as ev
from reality_engine.research import flow_signals as fs
from reality_engine.research.factor_weights import pit_sessions


# --------------------------------------------------------------------------- #
# Named-party classification (bulk/block deals)
# --------------------------------------------------------------------------- #
def test_client_classification_uses_insurance_then_fund_then_foreign():
    assert fs.classify_client("ICICI PRUDENTIAL LIFE INSURANCE COMPANY LIMITED") == "insurance"
    assert fs.classify_client("SBI MUTUAL FUND") == "mf"
    assert fs.classify_client("Kotak Mahindra Asset Management Company") == "mf"
    assert fs.classify_client("ISHARES CORE MSCI EMERGING MARKETS ETF") == "fii"
    assert fs.classify_client("NORGES BANK ON ACCOUNT OF THE GOVERNMENT PENSION FUND GLOBAL") == "fii"
    assert fs.classify_client("GRAVITON RESEARCH CAPITAL LLP") == "other"
    assert fs.classify_client("") == "other"


# --------------------------------------------------------------------------- #
# Thresholds
# --------------------------------------------------------------------------- #
def test_delivery_spike_needs_ratio_level_and_a_usable_median():
    assert fs.delivery_spike(2.0, 55.0, 25.0, 0.01) == "delivery_spike_up"
    assert fs.delivery_spike(2.5, 55.0, 25.0, -0.01) == "delivery_spike_down"
    assert fs.delivery_spike(1.99, 55.0, 25.0, 0.01) is None
    assert fs.delivery_spike(2.5, 39.9, 25.0, 0.01) is None  # absolute level floor
    assert fs.delivery_spike(2.5, 55.0, 19.9, 0.01) is None  # thin median
    assert fs.delivery_spike(2.5, 55.0, 25.0, float("nan")) is None


def test_delivery_trend_is_a_ratio_and_needs_a_base():
    assert fs.delivery_trend(1.5, 30.0) == "delivery_trend_up"
    assert fs.delivery_trend(1 / 1.5, 30.0) == "delivery_trend_down"
    assert fs.delivery_trend(1.49, 30.0) is None
    assert fs.delivery_trend(1.9, 29.9) is None


def test_volume_spike_needs_ratio_liquidity_and_a_price_sign():
    floor = fs.VALUE_MEDIAN_FLOOR_INR
    assert fs.volume_spike(3.0, floor, floor, -0.02) == "volume_spike_down"
    assert fs.volume_spike(2.99, floor, floor, 0.02) is None
    assert fs.volume_spike(4.0, floor, floor / 2, 0.02) is None
    assert fs.volume_spike(4.0, floor / 2, floor, 0.02) is None
    assert fs.volume_spike(4.0, floor, floor, float("nan")) is None


# --------------------------------------------------------------------------- #
# Clusters and cooldowns
# --------------------------------------------------------------------------- #
def test_trailing_window_is_inclusive_and_resets_per_company():
    frame = pd.DataFrame({
        "company": ["A", "A", "A", "B"],
        "date": pd.to_datetime(["2024-01-01", "2024-01-15", "2024-01-31", "2024-01-31"]),
        "value": [10.0, 20.0, 30.0, 7.0],
        "n": [1, 1, 1, 1],
    })
    got = fs.trailing_window(frame, "value", days=30, count="n")
    got = got[got["company"].eq("A")].set_index("date")
    assert got.loc["2024-01-15", "window_value"] == 30.0
    assert got.loc["2024-01-31", "window_value"] == 60.0  # Jan 1 == Jan 31 - 30 days
    assert got.loc["2024-01-31", "window_count"] == 3.0
    other = fs.trailing_window(frame, "value", days=30, count="n")
    assert other[other["company"].eq("B")]["window_value"].iloc[0] == 7.0


def test_cooldown_keeps_the_first_firing_per_company_and_signal():
    events = pd.DataFrame({
        "company": ["A", "A", "A", "B", "B"],
        "signal": ["s"] * 5,
        "i": [10, 20, 45, 10, 45],
        "row": [0, 1, 2, 3, 4],
    })
    kept = fs.apply_cooldown(events, ("company", "signal"))
    assert list(kept["row"]) == [0, 2, 3, 4]


def test_market_signals_apply_the_cooldown_to_state_firings():
    """A delivery-% state that holds for weeks is one event, not one per session."""
    con = duckdb.connect()
    dates = pd.bdate_range("2024-01-01", periods=220)
    close = np.full(len(dates), 100.0)
    dp = np.full(len(dates), 25.0)
    dp[[80, 100, 140]] = 60.0  # two firings 20 sessions apart, one 60 sessions later
    con.execute("CREATE TABLE px_daily(entity_id VARCHAR, date DATE, exch VARCHAR, close DOUBLE,"
                " adj_close DOUBLE, volume BIGINT, value_inr DOUBLE)")
    con.execute("CREATE TABLE px_nse(entity_id VARCHAR, date DATE, delivery_pct DOUBLE)")
    con.executemany("INSERT INTO px_daily VALUES ('INE123A', ?, 'NSE', ?, ?, 1000000, 10000000)",
                    [(d.date(), c, c) for d, c in zip(dates, close)])
    con.executemany("INSERT INTO px_nse VALUES ('INE123A', ?, ?)", [(d.date(), v) for d, v in zip(dates, dp)])
    rows, _ = fs.market_events(con, dates[0].date().isoformat(), dates[-1].date().isoformat())
    con.close()
    spikes = rows[rows["signal"].eq("delivery_spike_up")].sort_values("date_known")
    assert len(spikes) == 2  # sessions 80 and 140; the 100 firing is inside the cooldown
    assert list(spikes["date_known"]) == [pd.Timestamp(dates[81]), pd.Timestamp(dates[141])]


def test_stale_shareholding_filing_does_not_fire():
    """A 2022 backfill of a 2019 quarter must not become a 2022 event."""
    frame = pd.DataFrame({
        "isin": ["INE123A01011"] * 3,
        "quarter_end": pd.to_datetime(["2019-09-30", "2019-12-31", "2020-03-31"]),
        "promoter_pct": [50.0, 50.0, 45.0],
        "known_at_utc": pd.to_datetime(["2019-10-20", "2022-01-06", "2020-04-20"], utc=True),
    })
    out = fs._quarterly_changes(frame, "promoter_pct", "isin", "known_at_utc")
    assert len(out) == 1
    assert out.iloc[0]["quarter_end"] == pd.Timestamp("2020-03-31")
    assert out.iloc[0]["chg"] == -5.0


# --------------------------------------------------------------------------- #
# Point-in-time: a filing is usable only from the session its inputs were public
# --------------------------------------------------------------------------- #
def test_filing_after_close_is_known_only_next_session():
    cal = pd.bdate_range("2024-01-01", "2024-01-10")
    stamps = pd.Series(pd.to_datetime([
        "2024-01-02 10:00:00+05:30",
        "2024-01-02 15:31:00+05:30",
        "2024-01-06 10:00:00+05:30",  # Saturday
    ], utc=True))
    got = pit_sessions(stamps, cal)
    assert got.iloc[0] == pd.Timestamp("2024-01-02")
    assert got.iloc[1] == pd.Timestamp("2024-01-03")
    assert got.iloc[2] == pd.Timestamp("2024-01-08")


def test_event_returns_uses_the_entry_session_and_never_maps_an_earlier_filing_forward():
    con = duckdb.connect()
    con.execute(
        """CREATE TABLE t235_ret(entity_id VARCHAR, date DATE, i BIGINT, close DOUBLE,
                                 tr_close DOUBLE, exc_60_lag DOUBLE, exc_5 DOUBLE,
                                 exc_20 DOUBLE, exc_60 DOUBLE, exc_120 DOUBLE, exc_250 DOUBLE)"""
    )
    con.execute(
        """INSERT INTO t235_ret VALUES
           ('A','2024-01-02',1,100,100,0,0.10,0.1,0.1,0.1,0.1),
           ('A','2024-01-03',2,101,101,0,0.05,0.1,0.1,0.1,0.1)"""
    )
    signals = pd.DataFrame({
        "company": ["A", "A", "A"],
        "date_known": pd.to_datetime(["2024-01-02", "2024-01-03", "2023-12-01"]),
        "signal": ["s", "s", "s"],
        "direction": ["down", "up", "up"],
        "strength": [1.0, 1.0, 1.0],
    })
    joined, dropped = ev.event_returns(con, signals)
    around = joined.set_index("date_known")
    assert joined["i"].tolist() == [1, 2]
    assert around.loc["2024-01-02", "sign"] == -1.0
    assert around.loc["2024-01-02", "sign_5"] == -0.10
    assert around.loc["2024-01-03", "sign_5"] == 0.05
    assert dropped == 1  # a date before the price panel is dropped, not collapsed onto day 1
    con.close()


# --------------------------------------------------------------------------- #
# Statistics: Newey-West cell, BH, placebo
# --------------------------------------------------------------------------- #
def test_cell_stats_applies_the_direction_sign():
    rows = []
    for k in range(40):
        rows.append({"company": f"C{k}", "date_known": pd.Timestamp("2024-01-02") + pd.Timedelta(days=k),
                     "signal": "s", "direction": "up", "sign": 1.0,
                     "exc_5": 0.05 if k < 30 else -0.01,
                     "exc_20": 0.0, "exc_60": 0.0, "exc_120": 0.0, "exc_250": 0.0})
    cells = ev.cell_stats(pd.DataFrame(rows), ["signal"]).set_index("horizon")
    assert cells.loc[5, "n"] == 40
    assert cells.loc[5, "hit"] == 0.75
    assert cells.loc[5, "mean"] == pytest.approx(0.035)
    rows_down = pd.DataFrame(rows).assign(direction="down", sign=-1.0)
    cells_down = ev.cell_stats(rows_down, ["signal"]).set_index("horizon")
    assert cells_down.loc[5, "mean"] == pytest.approx(-0.035)


def test_bh_adjust_is_monotone_and_not_below_the_raw_p():
    p = np.array([0.001, 0.01, 0.02, 0.5, np.nan])
    q = ev.bh_adjust(p)
    assert np.isnan(q[-1])
    assert np.all(q[:-1] >= p[:-1] - 1e-15)
    assert q[0] == 0.004
    assert q[3] == 0.5
    order = np.argsort(p[:-1])
    assert np.all(np.diff(q[:-1][order]) >= -1e-15)


def test_placebo_draws_same_stock_dates_for_every_seed():
    rng = np.random.default_rng(7)
    con = duckdb.connect()
    con.execute("CREATE TABLE t235_cal(date DATE, i BIGINT)")
    con.execute("CREATE TABLE t235_ret(entity_id VARCHAR, date DATE, i BIGINT, exc_5 DOUBLE)")
    dates = pd.bdate_range("2024-01-01", periods=200)
    con.executemany("INSERT INTO t235_cal VALUES (?, ?)", [(d.date(), i) for i, d in enumerate(dates)])
    con.executemany(
        "INSERT INTO t235_ret VALUES (?, ?, ?, ?)",
        [("A", d.date(), i, float(rng.normal(0, 0.02))) for i, d in enumerate(dates)],
    )
    events = pd.DataFrame({
        "company": ["A"] * 50,
        "signal": ["s"] * 50,
        "direction": ["up"] * 50,
        "date_known": dates[:50],
    })
    out = ev.placebo_frame(con, events, 5, seeds=20)
    con.close()
    assert len(out) == 20
    assert set(out["seed"]) == set(range(20))
    assert out["n"].min() == 50
    assert abs(out["placebo_mean"].mean()) < 0.01  # random dates: no forward drift
    assert out["placebo_mean"].nunique() > 1


def _placebo_fixture():
    rng = np.random.default_rng(11)
    con = duckdb.connect()
    con.execute("CREATE TABLE t235_cal(date DATE, i BIGINT)")
    con.execute("CREATE TABLE t235_ret(entity_id VARCHAR, date DATE, i BIGINT, exc_5 DOUBLE)")
    dates = pd.bdate_range("2024-01-01", periods=200)
    con.executemany("INSERT INTO t235_cal VALUES (?, ?)", [(d.date(), i) for i, d in enumerate(dates)])
    con.executemany(
        "INSERT INTO t235_ret VALUES (?, ?, ?, ?)",
        [(c, d.date(), i, float(rng.normal(0, 0.02))) for c in ("A", "B") for i, d in enumerate(dates)],
    )
    events = pd.DataFrame({"company": ["A"] * 30 + ["B"] * 30, "signal": ["s"] * 60,
                           "direction": ["up"] * 60, "date_known": list(dates[:30]) * 2})
    return con, events


def test_placebo_is_reproducible_across_runs_and_salts_differ():
    """A rerun on the same events must draw the same dates (5 Dec 2026 recut:
    unseeded random() moved placebo p by a 1/21 step between runs)."""
    con, events = _placebo_fixture()
    first = ev.placebo_frame(con, events, 5, seeds=20)
    second = ev.placebo_frame(con, events.sample(frac=1, random_state=3), 5, seeds=20)
    other = ev.placebo_frame(con, events, 5, seeds=20, salt=7)
    con.close()
    key = ["signal", "seed"]
    a = first.sort_values(key).reset_index(drop=True)
    b = second.sort_values(key).reset_index(drop=True)
    pd.testing.assert_frame_equal(a, b)
    assert not np.allclose(a["placebo_mean"], other.sort_values(key)["placebo_mean"].to_numpy())
    assert a["placebo_mean"].nunique() > 1  # seeds still differ from each other


def test_cell_stats_does_not_depend_on_row_order_within_a_date():
    rng = np.random.default_rng(5)
    days = pd.bdate_range("2024-01-01", periods=40)
    rows = pd.DataFrame({
        "company": [f"C{k}" for k in range(5)] * 40,
        "signal": ["s"] * 200,
        "date_known": np.repeat(days, 5),
        "sign": 1.0,
        **{f"exc_{h}": rng.normal(0.01, 0.05, 200) for h in ev.HORIZONS},
    })
    one = ev.cell_stats(rows, ["signal"])
    two = ev.cell_stats(rows.sample(frac=1, random_state=9), ["signal"])
    pd.testing.assert_frame_equal(one.reset_index(drop=True), two.reset_index(drop=True))


def test_month_matched_placebo_stays_in_the_event_month():
    """Same-year draws can land in another month; the month-matched null cannot."""
    con = duckdb.connect()
    con.execute("CREATE TABLE t235_cal(date DATE, i BIGINT)")
    con.execute("CREATE TABLE t235_ret(entity_id VARCHAR, date DATE, i BIGINT, exc_5 DOUBLE)")
    dates = pd.bdate_range("2024-01-01", periods=120)
    con.executemany("INSERT INTO t235_cal VALUES (?, ?)", [(d.date(), i) for i, d in enumerate(dates)])
    con.executemany(
        "INSERT INTO t235_ret VALUES (?, ?, ?, ?)",
        [("A", d.date(), i, 0.10 if d.month == 2 else 0.0) for i, d in enumerate(dates)],
    )
    events = pd.DataFrame({"company": ["A"] * 20, "signal": ["s"] * 20,
                           "direction": ["up"] * 20, "date_known": dates[:20]})
    year_mean = ev.placebo_frame(con, events, 5, seeds=20).placebo_mean.mean()
    month_mean = ev.placebo_frame(con, events, 5, seeds=20, match_month=True).placebo_mean.mean()
    con.close()
    assert year_mean > 0.005  # some draws land in February
    assert abs(month_mean) < 1e-12  # January draws only


# --------------------------------------------------------------------------- #
# Look-back and pairs
# --------------------------------------------------------------------------- #
def _synthetic_lookback():
    dates = pd.bdate_range("2023-01-02", periods=300)
    sessions = {("A", 2023): np.arange(300)}
    moves = pd.DataFrame({
        "company": ["A", "A"],
        "date": [dates[200], dates[240]],
        "direction": ["up", "up"],
        "i": [200, 240],
        "year": [2023, 2023],
    })
    events = pd.DataFrame({
        "company": ["A", "A"],
        "date_known": [dates[150], dates[230]],
        "signal": ["planted", "planted"],
        "direction": ["up", "up"],
        "i": [150, 230],
        "year": [2023, 2023],
    })
    return events, moves, sessions


def test_lookback_finds_a_planted_lead_and_hit():
    events, moves, sessions = _synthetic_lookback()
    out = ev.lookback_study(events, moves, sessions, seeds=5).iloc[0]
    assert out["recall"] == 1.0  # both moves had a firing in the prior 90 sessions
    assert out["precision"] == 1.0  # both firings were followed by a move within 60
    assert out["n_moves"] == 2 and out["n_firings"] == 2


def test_pair_study_pairs_firings_within_thirty_sessions():
    events = pd.DataFrame({
        "company": ["A", "A", "B"],
        "signal": ["a", "b", "a"],
        "direction": ["up", "up", "up"],
        "i": [10, 20, 100],
        "date_known": pd.to_datetime(["2024-01-01", "2024-01-10", "2024-06-03"]),
        "sign": [1.0, 1.0, 1.0],
        **{f"exc_{h}": [0.0, 0.0, 0.0] for h in ev.HORIZONS},
    })
    pairs = ev.pair_study(events)
    assert len(pairs) == 1
    assert pairs.iloc[0]["pair"] == "a+b"
    assert pairs.iloc[0]["company"] == "A"
    # Entry is the later firing (the session the pair is knowable), never the first.
    assert pairs.iloc[0]["i"] == 20 and pairs.iloc[0]["entry_signal"] == "b"


def test_pair_study_counts_either_order_and_cools_down_repeats():
    events = pd.DataFrame({
        "company": ["A"] * 4 + ["B"] * 2,
        "signal": ["b", "a", "b", "a", "a", "b"],
        "direction": ["up"] * 6,
        "i": [10, 15, 18, 80, 200, 260],  # A: b->a pair at 15, repeat at 18 cooled; 80 alone
        "date_known": pd.bdate_range("2024-01-01", periods=6),
        "sign": [1.0] * 6,
        **{f"exc_{h}": [0.0] * 6 for h in ev.HORIZONS},
    })
    pairs = ev.pair_study(events)
    assert list(pairs["company"]) == ["A"]  # B's firings are 60 sessions apart
    assert pairs.iloc[0]["i"] == 15 and pairs.iloc[0]["entry_signal"] == "a"


# --------------------------------------------------------------------------- #
# H03 flow-veto lookup (T-257): per (date, isin), strictly causal
# --------------------------------------------------------------------------- #
def _session_cal(periods: int = 60, start: str = "2024-01-01") -> pd.DataFrame:
    dates = pd.bdate_range(start, periods=periods)
    return pd.DataFrame({"date": dates, "i": np.arange(periods)})


def test_expand_veto_windows_never_flags_a_session_before_the_event():
    cal = _session_cal(40)
    events = pd.DataFrame({
        "entity_id": ["A", "B"],
        "signal": ["bad_quarter", "volume_spike_up"],
        "date_known": [cal["date"][10], cal["date"][20]],
    })
    out = fs.expand_veto_windows(events, cal)
    a = out[out["entity_id"].eq("A")].sort_values("date")
    b = out[out["entity_id"].eq("B")].sort_values("date")
    assert list(a["date"]) == list(cal["date"][10:16])  # [e, e+5]
    assert len(b) == 20  # [e, e+20] clipped at the calendar's last session
    assert b["date"].max() == cal["date"].iloc[-1]
    assert (out["date"] >= out["signal"].map(
        {"bad_quarter": cal["date"][10], "volume_spike_up": cal["date"][20]})).all()


def test_promoter_net_flow_trails_thirty_days_and_keeps_the_sign():
    cal = _session_cal(80)
    events = pd.DataFrame({
        "entity_id": ["A", "A", "B"],
        "date_known": [cal["date"][5], cal["date"][20], cal["date"][5]],
        "value": [1e7, -2e7, 5e6],
    })
    out = fs.promoter_flow_asof(events, cal, days=30).set_index(["entity_id", "date"])
    a = out.loc["A"]
    # +1cr on the disclosure session, -1cr once the sale joins the window, 0 after 30 days.
    assert a.loc[cal["date"][5], "promoter_net_flow"] == pytest.approx(1.0)
    assert a.loc[cal["date"][20], "promoter_net_flow"] == pytest.approx(-1.0)
    assert a.loc[cal["date"][36], "promoter_net_flow"] == pytest.approx(-2.0)
    assert out.loc[("B", cal["date"][5]), "promoter_net_flow"] == pytest.approx(0.5)


def _flow_fixture_db(periods: int = 90):
    """Synthetic snapshot slice: prices, delivery prints, insider trades, ISIN history."""
    con = duckdb.connect()
    dates = pd.bdate_range("2024-01-01", periods=periods)
    con.execute("CREATE TABLE px_daily(entity_id VARCHAR, date DATE, exch VARCHAR, isin VARCHAR,"
                " close DOUBLE, adj_close DOUBLE, volume BIGINT, value_inr DOUBLE)")
    con.executemany(
        "INSERT INTO px_daily VALUES ('E1', ?, 'NSE', 'INE111A01011', 100, 100, 1000000, 10000000)",
        [(d.date(),) for d in dates],
    )
    con.execute("CREATE TABLE px_nse(entity_id VARCHAR, date DATE, delivery_pct DOUBLE)")
    dp = [25.0] * 70 + [60.0] + [25.0] * (periods - 71)
    con.executemany("INSERT INTO px_nse VALUES ('E1', ?, ?)", [(d.date(), v) for d, v in zip(dates, dp)])
    con.execute("CREATE TABLE nse_insider(symbol VARCHAR, known_at_utc TIMESTAMP, transaction_type VARCHAR,"
                " securities_value DOUBLE, person_category VARCHAR)")
    con.execute("CREATE TABLE symbol_isin_history(symbol VARCHAR, isin VARCHAR, first_date DATE,"
                " last_date DATE, n_days INTEGER, exchange VARCHAR)")
    con.execute("INSERT INTO symbol_isin_history VALUES ('E1SYM', 'INE111A01011', '2024-01-01',"
                " '2024-12-31', 365, 'NSE')")
    return con, dates


def test_build_flow_veto_table_flags_extend_forward_only_and_attach_isin():
    con, dates = _flow_fixture_db()
    cal = fs.trading_calendar(con, "2024-01-01", str(dates[-1].date()))
    events = pd.DataFrame({
        "entity_id": ["E1", "E1"],
        "signal": ["bad_quarter", "volume_spike_up"],
        "date_known": [dates[20], dates[40]],
    })
    con.execute(
        "INSERT INTO nse_insider VALUES ('E1SYM', '2024-02-01 05:00:00', 'Buy', 20000000,"
        " 'Promoter & Promoter Group')"
    )
    table = fs.build_flow_veto_table(con, "2024-01-01", str(dates[-1].date()), cal,
                                     events=events, include_delivery=True)
    con.close()

    def flag(day, column):
        hit = table.loc[table["date"].eq(day), column]
        return bool(hit.iloc[0]) if len(hit) else False

    def value(day, column):
        hit = table.loc[table["date"].eq(day), column]
        return float(hit.iloc[0]) if len(hit) else float("nan")

    assert flag(dates[19], "v1_bad_qtr_veto") is False  # no look-ahead from the filing
    assert flag(dates[20], "v1_bad_qtr_veto") is True
    assert flag(dates[25], "v1_bad_qtr_veto") is True
    assert flag(dates[26], "v1_bad_qtr_veto") is False
    assert flag(dates[40], "v2_vol_spike_veto") is True
    assert flag(dates[60], "v2_vol_spike_veto") is True
    assert flag(dates[61], "v2_vol_spike_veto") is False
    assert flag(dates[20], "v12_any_veto") is True
    assert flag(dates[41], "v12_any_veto") is True
    # Delivery conviction uses the session-70 print only from session 71 onward.
    assert value(dates[70], "delivery_conviction") == pytest.approx(25.0)  # print of session 69
    assert value(dates[71], "delivery_conviction") == pytest.approx(60.0 * (60.0 / 25.0))
    assert table.loc[table["date"].eq(dates[30]), "isin"].eq("INE111A01011").all()
    # The 1 Feb promoter buy is +2cr inside its 30-day window.
    assert value(pd.Timestamp("2024-02-15"), "promoter_net_flow") == pytest.approx(2.0)


def test_delivery_conviction_lags_the_print_by_one_session():
    con, dates = _flow_fixture_db(80)
    conv = fs.delivery_conviction_frame(con, "2024-01-01", str(dates[-1].date()))
    con.close()
    row = conv[conv["observed_date"].eq(dates[70])].iloc[0]
    assert row["date_known"] == dates[71]
    assert row["delivery_pct"] == 60.0
    assert row["delivery_conviction"] == pytest.approx(60.0 * 60.0 / 25.0)
    assert (conv["date_known"] > conv["observed_date"]).all()
    # The row usable on the print's own session comes from the session before it.
    same_day = conv[conv["date_known"].eq(dates[70])].iloc[0]
    assert same_day["observed_date"] == dates[69]
    assert same_day["delivery_pct"] == 25.0


def test_flow_lookup_attach_fills_absent_rows_and_keeps_row_order():
    table = pd.DataFrame({
        "entity_id": ["E1", "E1"],
        "isin": ["INE111A01011", "INE111A01011"],
        "date": pd.to_datetime(["2024-01-10", "2024-01-15"]),
        "v1_bad_qtr_veto": [True, False],
        "v2_vol_spike_veto": [False, True],
        "v12_any_veto": [True, True],
        "promoter_net_flow": [1.5, 0.0],
        "delivery_conviction": [48.0, np.nan],
    })
    lookup = fs.FlowVetoLookup(table)
    panel = pd.DataFrame({
        "isin": ["INE111A01011", "INE222B01022", "INE111A01011"],
        "date": pd.to_datetime(["2024-01-15", "2024-01-15", "2024-01-20"]),
        "score": [0.9, 0.8, 0.7],
    })
    before = panel.copy()
    out = lookup.attach(panel, key="isin")
    assert list(out["score"]) == [0.9, 0.8, 0.7]  # order preserved
    pd.testing.assert_frame_equal(panel, before)  # input untouched
    assert out.loc[0, "v2_vol_spike_veto"] == True
    assert out.loc[1, "v12_any_veto"] == False  # unknown entity: no veto
    assert out.loc[1, "promoter_net_flow"] == 0.0
    assert np.isnan(out.loc[1, "delivery_conviction"])
    assert lookup.reason(entity_id="E1", date="2024-01-10") == "veto_v1"
    assert lookup.reason(isin="INE111A01011", date="2024-01-15") == "veto_v2"
    assert lookup.reason(entity_id="E1", date="2024-01-09") is None


def test_validate_flow_veto_table_reports_zero_leaks_and_coverage():
    cal = _session_cal(60)
    events = pd.DataFrame({"entity_id": ["A"], "signal": ["bad_quarter"],
                           "date_known": [cal["date"][10]]})
    flags = fs.expand_veto_windows(events, cal)
    table = flags.groupby(["entity_id", "date"]).size().reset_index(name="n").assign(
        isin="INE1", v1_bad_qtr_veto=True, v2_vol_spike_veto=False, v12_any_veto=True,
        promoter_net_flow=0.0, delivery_conviction=np.nan)
    report = fs.validate_flow_veto_table(table, events, cal)
    assert report["leak_violations"] == 0
    assert report["v1_bad_qtr_veto_count"] == 6
    assert report["v1_bad_qtr_veto_first"] == str(cal["date"][10].date())
    broken = table.copy()
    broken.loc[broken.index[-1], "date"] = cal["date"][40]  # no event within 5 sessions
    assert fs.validate_flow_veto_table(broken, events, cal)["leak_violations"] >= 1


def test_validate_flow_veto_table_empty_frame_reports_zero_counts():
    cal = _session_cal(10)
    empty = pd.DataFrame(columns=list(fs.FLOW_VETO_COLUMNS))
    events = pd.DataFrame(columns=["entity_id", "signal", "date_known"])
    report = fs.validate_flow_veto_table(empty, events, cal)
    assert report["rows"] == 0 and report["entities"] == 0
    assert report["v1_bad_qtr_veto_count"] == 0
    assert report["promoter_net_flow_count"] == 0
    assert report["leak_violations"] == 0


def test_load_flow_veto_lookup_caches_the_build(monkeypatch, tmp_path):
    fs._LOOKUP_CACHE.clear()
    calls = {"n": 0}

    def fake_build(con, start, end, **kwargs):
        calls["n"] += 1
        return fs.FlowVetoLookup(pd.DataFrame({
            "entity_id": ["A"], "isin": ["INE1"], "date": pd.to_datetime(["2024-01-02"]),
            "v1_bad_qtr_veto": [False], "v2_vol_spike_veto": [False],
            "v12_any_veto": [False], "promoter_net_flow": [0.0],
            "delivery_conviction": [np.nan],
        }))

    db = tmp_path / "snap.duckdb"
    db.write_bytes(b"")  # only the cache key needs an existing path
    monkeypatch.setattr(fs, "connect", lambda *_a, **_k: duckdb.connect())
    monkeypatch.setattr(fs, "build_flow_veto_lookup", fake_build)
    first = fs.load_flow_veto_lookup(db, "2024-01-01", "2024-12-31")
    second = fs.load_flow_veto_lookup(db, "2024-01-01", "2024-12-31")
    assert first is second and calls["n"] == 1
    fs.load_flow_veto_lookup(db, "2024-01-01", "2024-12-31", refresh=True)
    assert calls["n"] == 2
    fs._LOOKUP_CACHE.clear()


def _truth_snapshot():
    from reality_engine.research.factor_weights import default_snapshot

    preferred = "C:/Users/warri/Downloads/Info_Diffusion_Model/reality_engine/data/snapshots/truth_2026-12-05.duckdb"
    for candidate in (os.environ.get("REALITY_FLOW_SNAPSHOT"), preferred):
        if candidate and os.path.exists(candidate):
            return candidate
    try:
        return str(default_snapshot())
    except FileNotFoundError:
        return None


@pytest.mark.skipif(_truth_snapshot() is None, reason="truth snapshot not on this machine")
def test_truth_snapshot_flow_vetoes_are_causal_and_covered():
    snapshot = _truth_snapshot()
    lookup = fs.load_flow_veto_lookup(snapshot, "2019-01-01", None, include_delivery=True)
    report = lookup.manifest
    assert len(lookup) > 1000
    assert report["leak_violations"] == 0
    assert report["v2_vol_spike_veto_count"] > 0
    assert report["delivery_conviction_count"] > 0
    assert report["v1_bad_qtr_veto_count"] >= 0  # sparse by design (positive surprises)
    # Every row carries the entity's ISIN for its own date; a BSE-only entity or a
    # blank entity_id must never leave a null key behind.
    assert lookup.table["isin"].notna().all()
    assert lookup.table["entity_id"].notna().all()
    # Promoter flow must be real rupees, not the empty column a stale ISIN window yields.
    assert lookup.table["promoter_net_flow"].abs().sum() > 1000.0
    assert report["promoter_net_flow_count"] > 10_000
    fs._LOOKUP_CACHE.clear()
