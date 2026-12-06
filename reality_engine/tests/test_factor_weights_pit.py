"""T-260: factor_weights point-in-time fixes (15:30 IST session cutoff, truncated symbol_isin_history)."""

from __future__ import annotations

import duckdb
import pandas as pd
import pytest

from reality_engine.research import factor_weights as fw

# 2024-01-08 Mon .. 2024-01-12 Fri, then Mon 15th. Sat 13 and Sun 14 are not sessions.
SESSIONS = pd.DatetimeIndex(
    ["2024-01-08", "2024-01-09", "2024-01-10", "2024-01-11", "2024-01-12", "2024-01-15"]
)


@pytest.fixture(autouse=True)
def _empty_data_root(tmp_path, monkeypatch):
    monkeypatch.setenv("REALITY_DATA_ROOT", str(tmp_path))


def _ns(*stamps: str) -> pd.Series:
    """UTC timestamps as float nanoseconds, the form quarter_facts/promoter_history use internally."""
    return fw.utc_ns(pd.Series([pd.Timestamp(s, tz="UTC") for s in stamps]))


# 15:30 IST = 10:00 UTC.
def test_boundary_1529_is_same_day_1531_is_next_day_calendar_rule():
    out = fw.ns_to_avail_date(_ns("2024-01-09 09:59", "2024-01-09 10:00", "2024-01-09 10:01"))
    assert list(out) == [pd.Timestamp("2024-01-09"), pd.Timestamp("2024-01-09"), pd.Timestamp("2024-01-10")]


def test_boundary_with_sessions_and_weekend_and_holiday():
    out = fw.ns_to_avail_date(
        _ns(
            "2024-01-09 09:59",  # 15:29 IST Tue -> Tue
            "2024-01-09 10:01",  # 15:31 IST Tue -> Wed
            "2024-01-12 10:01",  # 15:31 IST Fri -> Mon (weekend skipped)
            "2024-01-13 05:00",  # Saturday 10:30 IST -> Mon
            "2024-01-14 05:00",  # Sunday -> Mon
            "2024-01-15 10:01",  # 15:31 IST Mon, last session -> NaT
        ),
        SESSIONS,
    )
    assert list(out[:5]) == [pd.Timestamp(d) for d in ("2024-01-09", "2024-01-10", "2024-01-15", "2024-01-15", "2024-01-15")]
    assert pd.isna(out.iloc[5])


def test_holiday_filing_rolls_to_next_session():
    sessions = pd.DatetimeIndex(["2024-01-09", "2024-01-11"])  # Wed 10 is a market holiday
    out = fw.ns_to_avail_date(_ns("2024-01-10 05:00"), sessions)  # 10:30 IST on the holiday
    assert out.iloc[0] == pd.Timestamp("2024-01-11")


def test_calendar_rule_matches_session_rule_for_every_rebalance_date():
    # The no-calendar shortcut must give the same as-of visibility as the session date.
    stamps = _ns(
        "2024-01-09 09:59", "2024-01-09 10:00", "2024-01-09 10:01",
        "2024-01-12 10:01", "2024-01-13 05:00", "2024-01-14 05:00",
    )
    cal = fw.ns_to_avail_date(stamps)
    ses = fw.ns_to_avail_date(stamps, SESSIONS)
    for r in SESSIONS:
        assert list(cal <= r) == list(ses <= r)


def _promoter_frame(known: list[str]) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "entity_id": ["e1"] * len(known),
            "quarter_end": pd.date_range("2023-03-31", periods=len(known), freq="QE"),
            "promoter_pct": [50.0 + i for i in range(len(known))],
            "known_at_utc": [pd.Timestamp(k, tz="UTC") for k in known],
        }
    )


def test_promoter_history_after_close_filing_not_usable_same_day():
    after = fw.promoter_history(_promoter_frame(["2024-01-09 10:01"]))  # 15:31 IST
    before = fw.promoter_history(_promoter_frame(["2024-01-09 09:59"]))  # 15:29 IST
    assert after["avail_date"].iloc[0] == pd.Timestamp("2024-01-10")
    assert before["avail_date"].iloc[0] == pd.Timestamp("2024-01-09")
    # as-of join: the 09 Jan rebalance sees only the 15:29 filing
    panel = pd.DataFrame({"date": [pd.Timestamp("2024-01-09")], "entity_id": ["e1"]})
    assert fw.attach_asof(panel, before, ["promoter_pct"])["promoter_pct"].notna().all()
    assert fw.attach_asof(panel, after, ["promoter_pct"])["promoter_pct"].isna().all()


def test_promoter_history_weekend_filing_uses_next_session():
    out = fw.promoter_history(_promoter_frame(["2024-01-13 05:00"]), SESSIONS)  # Saturday
    assert out["avail_date"].iloc[0] == pd.Timestamp("2024-01-15")


def _quarters(known_last: str) -> pd.DataFrame:
    ends = pd.date_range("2022-06-30", periods=8, freq="QE")
    # earlier quarters are known well before the last one, so the last filing sets avail_date
    last = pd.Timestamp(known_last, tz="UTC")
    rows = []
    for i, end in enumerate(ends):
        k = last - pd.Timedelta(days=30 * (7 - i))
        rows.append(
            {"entity_id": "e1", "period_end": end, "fy_start": str(end.year if end.month >= 4 else end.year - 1),
             "known_at_utc": k, "rev": 100.0 + i, "pat": 10.0 + i, "ytd_rev": None, "ytd_pat": None,
             "expense": 80.0, "fin_cost": 1.0, "dep": 1.0, "fv": 10.0, "pu": 100.0}
        )
    return pd.DataFrame(rows)


def test_quarter_facts_after_close_filing_counts_next_day():
    after = fw.quarter_facts(_quarters("2024-01-09 10:01"))  # 15:31 IST
    before = fw.quarter_facts(_quarters("2024-01-09 09:59"))  # 15:29 IST
    assert after.iloc[-1]["avail_date"] == pd.Timestamp("2024-01-10")
    assert before.iloc[-1]["avail_date"] == pd.Timestamp("2024-01-09")


def test_quarter_facts_friday_after_close_with_sessions_goes_to_monday():
    out = fw.quarter_facts(_quarters("2024-01-12 10:01"), SESSIONS)
    assert out.iloc[-1]["avail_date"] == pd.Timestamp("2024-01-15")


def _ownership_con(history_rows, nse_rows, known_at="2020-06-10 05:00:00") -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE px_daily (isin VARCHAR, entity_id VARCHAR)")
    con.execute("INSERT INTO px_daily VALUES ('INE000A01011', 'INE000A')")
    con.execute("CREATE TABLE shp_index (isin VARCHAR, quarter_end DATE, promoter_pct DOUBLE, known_at_utc TIMESTAMPTZ)")
    con.execute(
        """CREATE TABLE nse_insider (symbol VARCHAR, known_at_utc TIMESTAMPTZ, transaction_type VARCHAR,
           securities_value DOUBLE, intimation_date VARCHAR)"""
    )
    con.execute(f"INSERT INTO nse_insider VALUES ('AAA', TIMESTAMPTZ '{known_at}+00', 'Buy', 500.0, '2020-06-10')")
    con.execute(
        "CREATE TABLE symbol_isin_history (exchange VARCHAR, symbol VARCHAR, isin VARCHAR, first_date VARCHAR, "
        "last_date VARCHAR, n_days INTEGER)"
    )
    for r in history_rows:
        con.execute("INSERT INTO symbol_isin_history VALUES (?,?,?,?,?,?)", r)
    if nse_rows is not None:
        con.execute(
            "CREATE TABLE nse_symbol_isin (symbol VARCHAR, isin VARCHAR, first_date DATE, last_date DATE, src VARCHAR)"
        )
        for r in nse_rows:
            con.execute("INSERT INTO nse_symbol_isin VALUES (?,?,?,?,?)", r)
    con.execute("CREATE TEMP TABLE t118_rebal AS SELECT DATE '2020-06-30' AS date, 1 AS i")
    return con


CAL = pd.DataFrame({"date": pd.date_range("2020-06-01", "2020-06-30", freq="B")})
# truncated live history: only the 2026 window, as in truth_2026-12-05
TRUNCATED = [("NSE", "AAA", "INE000A01011", "2026-11-11", "2026-12-04", 17)]


def test_build_ownership_truncated_history_without_fallback_finds_nothing():
    con = _ownership_con(TRUNCATED, None)
    _, insider = fw.build_ownership(con, CAL)
    assert insider.empty


def test_build_ownership_uses_nse_symbol_isin_when_history_truncated():
    con = _ownership_con(
        TRUNCATED, [("AAA", "INE000A01011", pd.Timestamp("2018-08-06").date(), pd.Timestamp("2026-10-23").date(), "observed")]
    )
    _, insider = fw.build_ownership(con, CAL)
    assert len(insider) == 1
    assert insider.iloc[0]["entity_id"] == "INE000A"
    assert insider.iloc[0]["insider_net_3m"] == pytest.approx(500.0)


def test_nse_symbol_windows_merges_and_ranks_observed_over_listing_guess():
    con = _ownership_con(
        TRUNCATED,
        [
            ("AAA", "INE000A01011", pd.Timestamp("2018-08-06").date(), pd.Timestamp("2026-10-23").date(), "observed"),
            ("BBB", "INE000B01012", pd.Timestamp("2019-01-01").date(), pd.Timestamp("2026-12-06").date(), "nse_listing"),
        ],
    )
    w = fw.nse_symbol_windows(con).set_index("symbol")
    assert w.loc["AAA", "first_date"] == pd.Timestamp("2018-08-06")  # widened by the fallback
    assert w.loc["AAA", "last_date"] == pd.Timestamp("2026-12-04")  # history still extends the end
    assert w.loc["AAA", "n_days"] >= 17
    assert w.loc["BBB", "n_days"] == 0  # gap filler, never outranks an observed ISIN


def test_build_ownership_after_close_insider_trade_waits_for_next_session():
    # 15:31 IST on Tue 2020-06-30 (the rebalance date): not usable that day
    con = _ownership_con(
        TRUNCATED,
        [("AAA", "INE000A01011", pd.Timestamp("2018-08-06").date(), pd.Timestamp("2026-10-23").date(), "observed")],
        known_at="2020-06-30 10:01:00",
    )
    _, insider = fw.build_ownership(con, CAL)
    assert insider.empty
