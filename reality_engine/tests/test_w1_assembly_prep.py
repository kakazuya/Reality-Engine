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


# -- T-307 r3: every ISIN->entity consumer time-aware (guard) ---------------- #
import pytest  # noqa: E402


def _r3_windows():
    return segment_windows([
        (REUSED, "OLDSEG", "2020-01-01", "2021-12-13"),
        (REUSED, "NEWSEG", "2025-03-24", None),
        ("INE001A01001", "E1", "2020-01-01", "2024-12-31"),
    ])


def test_identity_dateless_latest_rule():
    """Dateless rows: source date if present else LATEST segment (never merge order)."""
    w = _r3_windows()
    assert entity_for_isin(w, REUSED, None, dateless="latest") == "NEWSEG"
    assert entity_for_isin(w, REUSED, pd.NaT, dateless="latest") == "NEWSEG"
    assert entity_for_isin(w, REUSED, date(2021, 6, 11), dateless="latest") == "OLDSEG"
    assert entity_for_isin(w, REUSED, None) == "OLDSEG"  # dated-consumer default unchanged
    assert entity_for_isin(w, "INE001A01001", None, dateless="latest") == "E1"
    with pytest.raises(ValueError):
        entity_for_isin(w, REUSED, None, dateless="last")


def test_attach_entity_df_timed_and_dateless_latest_no_fanout():
    w = _r3_windows()
    df = pd.DataFrame({"isin": [REUSED, REUSED, "INE001A01001"],
                       "_day": pd.to_datetime(["2021-06-11", "2025-06-11", "2022-01-01"])})
    out = fw._attach_entity_df(df, w, isin_col="isin", day_col="_day", how="inner")
    assert len(out) == len(df)
    assert out["entity_id"].tolist() == ["OLDSEG", "NEWSEG", "E1"]
    bare = fw._attach_entity_df(df[["isin"]], w, isin_col="isin", day_col=None,
                                how="inner", dateless="latest")
    assert bare["entity_id"].tolist() == ["NEWSEG", "NEWSEG", "E1"]
    assert len(bare) == 3


def test_attach_entity_df_single_segment_equals_date_blind_merge():
    """Equality (r3 item 4): single-segment ISINs behave exactly as the old merge."""
    w = _r3_windows()
    df = pd.DataFrame({"isin": ["INE001A01001", "INE001A01001", "INE_NOPE01001"],
                       "_day": pd.to_datetime(["2019-01-01", "2030-01-01", "2021-01-01"])})
    timed = fw._attach_entity_df(df, w, isin_col="isin", day_col="_day", how="left")
    blind = df.merge(pd.DataFrame({"isin": ["INE001A01001"], "entity_id": ["E1"]}),
                     on="isin", how="left")
    norm = lambda s: [None if pd.isna(v) else v for v in s]  # noqa: E731
    assert norm(timed["entity_id"]) == norm(blind["entity_id"])
    assert len(timed) == len(blind)


def test_build_sectors_dateless_latest_and_source_date_rule():
    con = _timed_con()
    try:
        con.execute("CREATE TABLE company_industry (isin VARCHAR, sector VARCHAR)")
        con.executemany("INSERT INTO company_industry VALUES (?, ?)",
                        [(REUSED, "Finance"), ("INE001A01001", "Tech")])
        out = fw.build_sectors(con)
        got = dict(zip(out["entity_id"], out["sector"]))
        assert got == {"NEWSEG": "Finance", "E1": "Tech"}  # reused: latest only, no OLDSEG
        con.execute("ALTER TABLE company_industry ADD COLUMN known_at TIMESTAMP")
        con.execute("UPDATE company_industry SET known_at = '2021-06-11 10:00:00' WHERE isin = ?", [REUSED])
        out2 = fw.build_sectors(con)
        got2 = dict(zip(out2["entity_id"], out2["sector"]))
    finally:
        con.close()
    assert got2 == {"OLDSEG": "Finance", "E1": "Tech"}  # source date in OLDSEG window wins


def _rk_table(con, rows):
    con.execute(
        "CREATE TABLE results_key (file VARCHAR, trading_isin VARCHAR, taxonomy VARCHAR, "
        "consolidated VARCHAR, period_end DATE, fy_start DATE, known_at_utc TIMESTAMP, "
        "RevenueFromOperations DOUBLE, ProfitLossForPeriod DOUBLE, InterestEarned DOUBLE, "
        "Expenses DOUBLE, FinanceCosts DOUBLE, DepreciationDepletionAndAmortisationExpense DOUBLE, "
        "ExceptionalItemsBeforeTax DOUBLE, ytd_RevenueFromOperations DOUBLE, "
        "ytd_ProfitLossForPeriod DOUBLE, PaidUpValueOfEquityShareCapital DOUBLE, "
        "FaceValueOfEquityShareCapital DOUBLE, CostOfMaterialsConsumed DOUBLE, "
        "EmployeeBenefitExpense DOUBLE, period_start DATE)")
    for r in rows:
        con.execute("INSERT INTO results_key VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", r)


def _rk_row(file, known, period_end):
    return (file, REUSED, "NonBankingFinanceCompany", "Consolidated", period_end, "2020-04-01",
            known, 100.0, 10.0, None, 80.0, 1.0, 1.0, None, 100.0, 10.0, 1000.0, 10.0,
            10.0, 10.0, "2021-01-01")


def test_forecaster_targets_load_filings_no_fanout():
    from reality_engine.research import forecaster_targets as ft

    con = _timed_con()
    try:
        _rk_table(con, [_rk_row("old.xml", "2021-07-15 04:00:00", "2021-06-30"),
                        _rk_row("new.xml", "2025-07-15 04:00:00", "2025-06-30")])
        con.execute("CREATE TABLE results_facts (file VARCHAR, concept VARCHAR, context VARCHAR, value DOUBLE)")
        sessions = pd.DatetimeIndex(pd.bdate_range("2021-01-01", "2021-12-31")
                                    .append(pd.bdate_range("2025-01-01", "2025-12-31")))
        out = ft._load_filings(con, sessions)
    finally:
        con.close()
    assert sorted(out["entity_id"]) == ["NEWSEG", "OLDSEG"]  # 2 in -> 2 out, correct segment
    assert len(out) == 2


def test_economy_quantities_load_results_no_fanout():
    from reality_engine.research import economy_quantities as eq

    con = _timed_con()
    try:
        _rk_table(con, [_rk_row("old.xml", "2021-07-15 04:00:00", "2021-06-30"),
                        _rk_row("new.xml", "2025-07-15 04:00:00", "2025-06-30")])
        con.execute("CREATE TABLE results_facts (file VARCHAR, concept VARCHAR, context VARCHAR, value DOUBLE)")
        out = eq._load_results(con)
    finally:
        con.close()
    assert sorted(out["entity_id"]) == ["NEWSEG", "OLDSEG"]
    assert len(out) == 2


def test_flow_signals_load_shares_no_fanout():
    from reality_engine.research import flow_signals as fs

    con = _timed_con()
    try:
        _rk_table(con, [_rk_row("old.xml", "2021-07-15 04:00:00", "2021-06-30"),
                        _rk_row("new.xml", "2025-07-15 04:00:00", "2025-06-30")])
        cal = pd.DataFrame({"date": pd.bdate_range("2021-01-01", "2026-12-31")})
        out = fs.load_shares(con, cal)
    finally:
        con.close()
    got = {str(e): s for e, s in zip(out["entity_id"], out["shares"])}
    assert got == {"OLDSEG": 100.0, "NEWSEG": 100.0}
    assert len(out) == 2


def test_forecaster_sources_map_via_windows_and_promoter_no_fanout():
    from reality_engine.research import forecaster_sources as fsrc

    con = _timed_con()
    try:
        isin_entity = fsrc._isin_entity(con)
        assert {"valid_from", "valid_to"} <= set(isin_entity.columns)
        events = pd.DataFrame({"symbol": ["SYM1", "SYM1"],
                               "_ist_day": pd.to_datetime(["2021-06-11", "2025-06-11"])})
        windows = pd.DataFrame({"symbol": ["SYM1"], "isin": [REUSED],
                                "first_date": pd.to_datetime(["2020-01-01"]),
                                "last_date": pd.to_datetime(["2026-12-31"])})
        m = fsrc._map_via_windows(events, windows, "symbol", isin_entity)
        assert sorted(m["entity_id"]) == ["NEWSEG", "OLDSEG"] and len(m) == 2
        con.execute("CREATE TABLE shp_index (isin VARCHAR, quarter_end DATE, promoter_pct DOUBLE, known_at_utc TIMESTAMP)")
        con.executemany("INSERT INTO shp_index VALUES (?, ?, ?, ?)", [
            (REUSED, "2021-03-31", 10.0, "2021-04-15 04:00:00"),
            (REUSED, "2026-03-31", 20.0, "2026-04-15 04:00:00")])
        sessions = pd.DatetimeIndex(pd.bdate_range("2021-04-01", "2021-04-30")
                                    .append(pd.bdate_range("2026-04-01", "2026-04-30")))
        facts = fsrc._promoter_facts(con, sessions, isin_entity)
    finally:
        con.close()
    assert sorted(facts["entity_id"]) == ["NEWSEG", "OLDSEG"] and len(facts) == 2


def test_insider_features_map_symbol_no_fanout():
    from reality_engine.research import insider_features as ins

    con = _timed_con()
    try:
        entities = con.execute("SELECT isin, entity_id, valid_from, valid_to FROM isin_entity").df()
    finally:
        con.close()
    rows = pd.DataFrame({"idx": [0, 1], "symbol": ["SYM1", "SYM1"],
                         "known_day": pd.to_datetime(["2021-06-11", "2025-06-11"])})
    windows = pd.DataFrame({"symbol": ["SYM1"], "isin": [REUSED],
                            "first_date": pd.to_datetime(["2020-01-01"]),
                            "last_date": pd.to_datetime(["2026-12-31"])})
    out = ins.map_symbol_to_entity(rows, windows, entities)
    assert sorted(out["entity_id"].dropna()) == ["NEWSEG", "OLDSEG"]
    assert len(out) == 2


def test_info_speed_load_announcements_no_fanout():
    from reality_engine.research import info_speed as isp

    con = _timed_con()
    try:
        con.execute("CREATE TABLE events (isin VARCHAR, known_at_utc TIMESTAMP, kind VARCHAR, source_ref VARCHAR)")
        con.execute("CREATE TABLE bse_ann (NEWSID VARCHAR, SUBCATNAME VARCHAR)")
        con.executemany("INSERT INTO events VALUES (?, ?, 'announcement', ?)",
                        [(REUSED, "2021-06-11 04:00:00", "1"), (REUSED, "2025-06-11 04:00:00", "2")])
        con.executemany("INSERT INTO bse_ann VALUES (?, ?)",
                        [("1", "Dividend"), ("2", "Dividend")])
        out = isp.load_announcements(con)
    finally:
        con.close()
    assert sorted(out["company"]) == ["NEWSEG", "OLDSEG"] and len(out) == 2


def test_annual_w4_fy_lines_timed_pick(tmp_path):
    import sqlite3

    from reality_engine.research import annual_forecaster as af

    db = tmp_path / "w4.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE quarterly_results (isin TEXT, quarter_end TEXT, consolidated TEXT,"
              " revenue_cr REAL, pat_cr REAL, published_at TEXT, timestamp_origin TEXT)")
    c.executemany("INSERT INTO quarterly_results VALUES (?, ?, 'Consolidated', 100.0, 10.0, ?, 'source')",
                  [(REUSED, "2021-06-30", "2021-07-15 10:00:00"),
                   (REUSED, "2025-06-30", "2025-07-15 10:00:00")])
    c.commit()
    c.close()
    sessions = pd.DatetimeIndex(pd.bdate_range("2021-01-01", "2021-12-31")
                                .append(pd.bdate_range("2025-01-01", "2025-12-31")))
    _lines, quarters = af.w4_fy_lines(db, sessions, {REUSED: "NEWSEG"}, _r3_windows())
    assert sorted(quarters["entity_id"]) == ["NEWSEG", "OLDSEG"] and len(quarters) == 2


def test_factor_loop_pit_join_windows_pick():
    # strategy_check.pit_join_features is the same shape but NOT migrated: that module
    # imports no repo code by tested design (test_no_engine_imports); its modal dict
    # maps 1:1 so rows never fan out -- verdict in REBUILD_2026-12.md (r3 paragraph).
    from reality_engine.research import factor_loop as fl

    panel = pd.DataFrame({
        "date": ["2021-01-31", "2021-02-28", "2025-01-31", "2025-02-28"],
        "entity_id": ["OLDSEG", "OLDSEG", "NEWSEG", "NEWSEG"],
        "isin": [REUSED] * 4})
    extra = pd.DataFrame({"isin": [REUSED, REUSED],
                          "known_at": ["2021-01-15", "2025-01-15"], "val": [1.0, 2.0]})
    joined = fl.pit_join_features(panel, extra, isin_windows=fw._panel_isin_windows(panel))
    old_max = joined.loc[joined["entity_id"] == "OLDSEG", "val"].max()
    new_max = joined.loc[joined["entity_id"] == "NEWSEG", "val"].max()
    assert old_max == 1.0 and new_max == 2.0  # each segment sees only its own window's row


def test_economy_graph_resolver_dateless_latest():
    from reality_engine.research.economy_graph import SymbolResolver

    ie = pd.DataFrame({"isin": [REUSED, REUSED], "entity_id": ["OLDSEG", "NEWSEG"],
                       "valid_from": pd.to_datetime(["2020-01-01", "2025-03-24"]),
                       "valid_to": pd.to_datetime(["2021-12-13", None])})
    empty_win = pd.DataFrame(columns=["symbol", "isin", "first_date", "last_date"])
    r = SymbolResolver(empty_win, ie)
    assert r.isin_to_entity[REUSED] == "NEWSEG"
    assert r.entity_of_isin(REUSED) == "NEWSEG"


def test_forward_backtest_flag_split_timed_filing():
    from reality_engine.research import forward_backtest as fb

    con = _timed_con()
    try:
        con.execute("CREATE TABLE adj_factor (entity_id VARCHAR, kind VARCHAR, ex_date DATE)")
        con.executemany("INSERT INTO adj_factor VALUES (?, 'split', ?)",
                        [("OLDSEG", "2022-01-01"), ("NEWSEG", "2024-01-01")])
        con.execute("CREATE TABLE results_key (trading_isin VARCHAR, period_end DATE, known_at_utc TIMESTAMP)")
        con.executemany("INSERT INTO results_key VALUES (?, ?, ?)", [
            (REUSED, "2021-03-31", "2021-04-15 04:00:00"),
            (REUSED, "2025-03-31", "2025-04-15 04:00:00")])
        con.execute("CREATE TABLE px_daily (date DATE, exch VARCHAR)")
        con.executemany("INSERT INTO px_daily VALUES (?, 'NSE')",
                        [(str(d.date()),) for d in pd.bdate_range("2020-01-01", "2026-12-31")])
        panel = pd.DataFrame({"entity_id": ["OLDSEG", "NEWSEG"],
                              "date": pd.to_datetime(["2022-06-01", "2026-06-01"])})
        out = fb.flag_split_between_filing_and_rebal(con, panel)
    finally:
        con.close()
    assert out.tolist() == [True, False]  # OLD: split after its filing; NEW: split before its period_end


def test_silo_fundamentals_results_transform_timed_no_fanout():
    import numpy as np

    from reality_engine.research import silo_fundamentals as silo

    con = duckdb.connect(":memory:")
    try:
        con.execute("CREATE TABLE isin_entity (isin VARCHAR, entity_id VARCHAR, valid_from DATE, valid_to DATE)")
        con.executemany("INSERT INTO isin_entity VALUES (?, ?, ?, ?)", [
            (REUSED, "OLDSEG", "2020-01-01", "2021-12-13"),
            (REUSED, "NEWSEG", "2025-03-24", None)])
        df = pd.DataFrame({
            "file": ["old.xml", "new.xml"], "trading_isin": REUSED,
            "consolidated": ["Consolidated", "Consolidated"], "audited": "Unaudited",
            "period_end": ["2021-06-30", "2025-06-30"], "fy_start": ["2021-04-01", "2025-04-01"],
            "known_at_utc": ["2021-07-15 04:00:00", "2025-07-15 04:00:00"],
            "known_at_precision": ["second", "second"],
            "RevenueFromOperations": [10.0, 20.0], "ProfitLossForPeriod": [1.0, 2.0],
            "ytd_RevenueFromOperations": np.nan, "ytd_ProfitLossForPeriod": np.nan,
            "Expenses": 8.0, "FinanceCosts": 0.5,
            "DepreciationDepletionAndAmortisationExpense": 0.5,
            "PaidUpValueOfEquityShareCapital": 100.0, "FaceValueOfEquityShareCapital": 10.0,
            "BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations": 1.0})
        con.register("rk_src", df)
        con.execute("CREATE TABLE results_key AS SELECT * FROM rk_src")
        ent_map = con.execute("SELECT isin, entity_id, valid_from, valid_to FROM isin_entity").df()
        rk, _log, _state = silo._results_key_transform(con, ent_map, None)
    finally:
        con.close()
    assert len(rk) == 2  # 2 filings in -> 2 rows out (date-blind merge would emit 4)
    assert sorted(rk["entity_id"].astype(str)) == ["NEWSEG", "OLDSEG"]



def test_entity_for_isin_missing_isin_values_return_none():
    """pandas NA / NaN / None / '' ISINs map to no entity instead of raising (truth_2026-12-12 Silo B crash, 10 Dec)."""
    import numpy as np
    import pandas as pd
    from reality_engine.identity import entity_for_isin, segment_windows
    w = segment_windows([("INE117B01020", "OLD", None, "2021-12-13"), ("INE117B01020", "NEW", "2025-03-24", None),
                         (pd.NA, "X", None, None), ("INE999A01011", pd.NA, None, None)])
    assert set(w) == {"INE117B01020"}
    for missing in (pd.NA, np.nan, None, ""):
        assert entity_for_isin(w, missing, "2022-01-01") is None
    assert entity_for_isin(w, "INE117B01020", pd.NA) == "OLD"
