"""T-307 assembly prep: forward panel entity derivation follows the segment-aware map."""
from datetime import date

import duckdb
import pandas as pd

from reality_engine.identity import entity_for_isin, segment_windows
from reality_engine.research import factor_weights as fw
from reality_engine.research import forward_fundamentals_store as ffs


def test_px_close_query_uses_segment_entity_not_issuer_prefix(tmp_path):
    """DHFL-like: two segments share the INE202B issuer prefix but are different entities.

    The share-sanitise close lookup must key on px_daily.entity_id; substr(isin,1,7)
    collapses the relisted segment onto the delisted predecessor.
    """
    db = tmp_path / "mini.duckdb"
    con = duckdb.connect(str(db))
    try:
        con.execute("CREATE TABLE px_daily (entity_id VARCHAR, date DATE, isin VARCHAR, close DOUBLE)")
        con.executemany("INSERT INTO px_daily VALUES (?, ?, ?, ?)", [
            ("INE202B", "2021-06-11", "INE202B01012", 16.6),        # delisted DHFL segment
            ("INE202B01038", "2025-11-07", "INE202B01038", 1323.0),  # Piramal Finance segment
        ])
        rows = con.execute(ffs._px_close_query()).fetchall()
    finally:
        con.close()
    assert {(r[0], str(r[1])[:10]) for r in rows} == {
        ("INE202B", "2021-06-11"), ("INE202B01038", "2025-11-07")}


# -- T-307 r2: time-aware ISIN map in panel merges --------------------------- #
REUSED = "INE117B01020"  # old segment to 2021-12-13, new segment from 2025-03-24


def _timed_con() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE isin_entity (isin VARCHAR, entity_id VARCHAR, valid_from DATE, valid_to DATE)")
    con.executemany("INSERT INTO isin_entity VALUES (?, ?, ?, ?)", [
        (REUSED, "OLDSEG", "2020-01-01", "2021-12-13"),
        (REUSED, "NEWSEG", "2025-03-24", None),                 # open-ended
        ("INE001A01001", "E1", "2020-01-01", "2024-12-31"),     # single segment, windowed
        ("INE002A01001", "E2", None, None),                     # single segment, open
    ])
    return con


def test_identity_entity_for_isin_window_rules():
    windows = segment_windows([
        (REUSED, "NEWSEG", "2025-03-24", None),          # unordered input, string dates
        (REUSED, "OLDSEG", "2020-01-01", "2021-12-13"),
        ("INE001A01001", "E1", None, None),
    ])
    assert entity_for_isin(windows, REUSED, date(2021, 6, 11)) == "OLDSEG"   # in old window
    assert entity_for_isin(windows, REUSED, date(2025, 6, 11)) == "NEWSEG"   # in new window
    assert entity_for_isin(windows, REUSED, date(2025, 3, 24)) == "NEWSEG"   # first day of new
    assert entity_for_isin(windows, REUSED, date(2023, 6, 11)) == "OLDSEG"   # gap -> earlier (ended)
    assert entity_for_isin(windows, REUSED, date(2019, 6, 11)) == "OLDSEG"   # before first -> first
    assert entity_for_isin(windows, REUSED, None) == "OLDSEG"                # dateless -> earliest
    assert entity_for_isin(windows, REUSED, pd.NaT) == "OLDSEG"
    assert entity_for_isin(windows, "INE001A01001", date(1990, 1, 1)) == "E1"  # single: any day
    assert entity_for_isin(windows, "INE_NOPE01001", date(2021, 1, 1)) is None
    assert entity_for_isin(windows, None, date(2021, 1, 1)) is None


def test_attach_entity_reused_isin_filing_lands_on_exactly_one_segment():
    """DHFL-like: a filing dated in each window lands on exactly one entity (no fan-out)."""
    con = _timed_con()
    try:
        filings = pd.DataFrame({
            "file": ["old.xml", "new.xml", "gap.xml", "early.xml", "single.xml", "open.xml", "unknown.xml"],
            "trading_isin": [REUSED, REUSED, REUSED, REUSED, "INE001A01001", "INE002A01001", "INE_NOPE01001"],
            "known_at_utc": pd.to_datetime([
                "2021-06-11 10:00:00",   # OLDSEG window
                "2025-06-11 10:00:00",   # NEWSEG window
                "2023-06-11 10:00:00",   # gap between windows -> OLDSEG (ended)
                "2019-06-11 10:00:00",   # before first window -> OLDSEG (first)
                "2019-01-01 10:00:00",   # single-segment ISIN, before its window -> E1 anyway
                "2019-01-01 10:00:00",   # open single segment -> E2
                "2021-06-11 10:00:00",   # unmapped
            ], utc=True),
        })
        out = fw._attach_entity(filings, con, isin_col="trading_isin",
                                date_col="known_at_utc", how="left")
    finally:
        con.close()
    assert len(out) == len(filings)  # never fanned out into both segments
    got = dict(zip(out["file"], out["entity_id"]))
    assert pd.isna(got.pop("unknown.xml"))  # unmapped stays NULL, as the old left merge left it
    assert got == {"old.xml": "OLDSEG", "new.xml": "NEWSEG", "gap.xml": "OLDSEG",
                   "early.xml": "OLDSEG", "single.xml": "E1", "open.xml": "E2"}
    # The date-blind merge it replaces would have doubled every REUSED filing:
    assert out["file"].is_unique


def test_attach_entity_inner_drops_unmapped_and_keeps_one_row_each():
    con = _timed_con()
    try:
        filings = pd.DataFrame({
            "trading_isin": [REUSED, REUSED, "INE_NOPE01001"],
            "known_at_utc": pd.to_datetime(
                ["2021-06-11 10:00:00", "2026-06-11 10:00:00", "2021-06-11 10:00:00"], utc=True),
        })
        out = fw._attach_entity(filings, con, isin_col="trading_isin",
                                date_col="known_at_utc", how="inner")
    finally:
        con.close()
    assert out["entity_id"].tolist() == ["OLDSEG", "NEWSEG"]


def test_attach_entity_matches_date_blind_merge_on_single_segment_isins():
    """Equality: ISINs mapped to one entity behave exactly as the old merge did."""
    con = duckdb.connect(":memory:")
    try:
        con.execute("CREATE TABLE isin_entity (isin VARCHAR, entity_id VARCHAR, valid_from DATE, valid_to DATE)")
        con.executemany("INSERT INTO isin_entity VALUES (?, ?, ?, ?)", [
            ("INE001A01001", "E1", "2020-01-01", "2024-12-31"),
            ("INE002A01001", "E2", None, None),
            ("INE003A01001", "E3", "2018-01-01", None),
        ])
        filings = pd.DataFrame({
            "trading_isin": ["INE001A01001", "INE002A01001", "INE003A01001",
                             "INE001A01001", "INE_NOPE01001", "INE002A01001"],
            "known_at_utc": pd.to_datetime([
                "2019-01-01 10:00:00", "2021-01-01 10:00:00", "2030-01-01 10:00:00",
                "2026-01-01 10:00:00", "2021-01-01 10:00:00", "2000-01-01 10:00:00"], utc=True),
        })
        timed = fw._attach_entity(filings, con, isin_col="trading_isin",
                                  date_col="known_at_utc", how="left")
        isin_map = con.execute("SELECT isin, entity_id FROM isin_entity").df()
    finally:
        con.close()
    blind = filings.merge(isin_map, left_on="trading_isin", right_on="isin", how="left")
    norm = lambda s: [None if pd.isna(v) else v for v in s]  # noqa: E731
    assert norm(timed["entity_id"]) == norm(blind["entity_id"])
    assert len(timed) == len(blind) == len(filings)


def test_attach_entity_falls_back_to_px_windows_without_valid_columns():
    """Pre-r2 snapshots (isin_entity without window columns): windows come from px_daily."""
    con = duckdb.connect(":memory:")
    try:
        con.execute("CREATE TABLE isin_entity (isin VARCHAR, entity_id VARCHAR)")
        con.executemany("INSERT INTO isin_entity VALUES (?, ?)", [(REUSED, "OLDSEG"), (REUSED, "NEWSEG")])
        con.execute("CREATE TABLE px_daily (entity_id VARCHAR, date DATE, isin VARCHAR, close DOUBLE)")
        con.executemany("INSERT INTO px_daily VALUES (?, ?, ?, ?)", [
            ("OLDSEG", "2020-01-02", REUSED, 1.0), ("OLDSEG", "2021-12-13", REUSED, 1.0),
            ("NEWSEG", "2025-03-24", REUSED, 1.0), ("NEWSEG", "2025-04-01", REUSED, 1.0),
        ])
        filings = pd.DataFrame({
            "trading_isin": [REUSED, REUSED],
            "known_at_utc": pd.to_datetime(["2021-01-01 10:00:00", "2025-04-01 10:00:00"], utc=True),
        })
        out = fw._attach_entity(filings, con, isin_col="trading_isin",
                                date_col="known_at_utc", how="left")
    finally:
        con.close()
    assert out["entity_id"].tolist() == ["OLDSEG", "NEWSEG"]


def test_load_promoter_fills_null_entity_from_timed_map_without_fanout():
    """SHP consumer: NULL Silo C entity on a reused ISIN fills the segment of its filing date."""
    con = _timed_con()
    try:
        con.execute(
            "CREATE TABLE shp_index_clean (isin VARCHAR, entity_id VARCHAR, quarter_end DATE, "
            "promoter_pct DOUBLE, known_at_utc TIMESTAMP)")
        con.executemany("INSERT INTO shp_index_clean VALUES (?, ?, ?, ?, ?)", [
            (REUSED, None, "2021-03-31", 10.0, "2021-04-15 04:00:00"),   # OLDSEG window
            (REUSED, None, "2026-03-31", 20.0, "2026-04-15 04:00:00"),   # NEWSEG window
        ])
        sessions = pd.DatetimeIndex(pd.bdate_range("2021-04-01", "2021-04-30")
                                    .append(pd.bdate_range("2026-04-01", "2026-04-30")))
        out = ffs.load_promoter(con, sessions)
    finally:
        con.close()
    got = {e: p for e, p in zip(out["entity_id"], out["promoter_pct"])}
    assert got == {"OLDSEG": 10.0, "NEWSEG": 20.0}  # 2 rows: no duplication into both segments
    assert len(out) == 2

