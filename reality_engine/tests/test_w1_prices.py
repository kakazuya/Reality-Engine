"""W1 silo A unit tests (T-269): F02 factors, F11 delisting/truncation, F14 sessions and
entitlement rows, F15 equity ISIN, F23 delivery cleaning and quality flags. Tiny synthetic
inputs only; no live data. The mini build mirrors tests/test_truth_snapshot_picks.py.
"""
import json
import sqlite3

import duckdb
import pandas as pd
import pytest

from reality_engine.research import forward_fundamentals_store as ffs
from reality_engine.scripts import build_truth_snapshot as bts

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


def _row(day, symbol, isin, close, open_=None, high=None, low=None, volume=100, qty=50, pct=50.0):
    open_ = close if open_ is None else open_
    high = max(open_, close) if high is None else high
    low = min(open_, close) if low is None else low
    return (day, symbol, "EQ", isin, open_, high, low, close, close, volume, volume * close, 1, qty, pct)


def _make_mini(tmp_path, monkeypatch, **build_kw):
    root = tmp_path / "mini"
    raw = root / "raw"
    for folder in ("masters", "nse_corpact_sme", "bse_corpact", "nse_full"):
        (raw / folder).mkdir(parents=True)
    (raw / "masters" / "bse_scrips_a.json").write_text(json.dumps(
        [{"SCRIP_CD": "500006", "ISIN_NUMBER": "INE600A01006", "scrip_id": "DEL",
          "FACE_VALUE": "10", "Status": "Delisted"}]))
    (raw / "masters" / "nse_EQUITY_L.csv").write_text("SYMBOL,NAME OF COMPANY,ISIN NUMBER\nDEM,Dem Ltd,INE100A01001\n")
    (raw / "masters" / "nse_SME_EQUITY_L.csv").write_text("SYMBOL,NAME_OF_COMPANY,ISIN_NUMBER\n")
    (raw / "nse_corpact_sme" / "a.json").write_text("[]")
    (raw / "bse_corpact" / "a.json").write_text("[]")
    db_path = root / "live.db"
    db = sqlite3.connect(db_path)
    for table, columns in SCHEMA.items():
        db.execute(f"CREATE TABLE {table} ({columns})")
    nse = [
        _row(D0, "DEM", "INE100A01001", 500.0), _row(D1, "DEM", "INE100A01001", 260.0, open_=250.0),
        _row(D1, "DEM-RE", "INE100A20001", 26.0, open_=25.0),
        _row(D0, "RGT", "INE200A01002", 200.0), _row(D1, "RGT", "INE200A01002", 155.0, open_=150.0),
        _row(D0, "RGP", "INE300A01003", 1000.0), _row(D1, "RGP", "INE300A01003", 785.0, open_=790.0),
        _row(D0, "SPL", "INE400A01004", 1000.0), _row(D1, "SPL", "INE400A01004", 505.0, open_=501.0),
        _row("2019-09-30", "SPL", "INE400A01004", 510.0), _row("2019-10-01", "SPL", "INE400A01004", 512.0),
        _row(D0, "CRS", "INE500A01005", 100.0), _row(D1, "CRS", "INE500A01005", 21.0, open_=20.0, volume=10000),
        _row(D0, "DEL", "INE600A01006", 50.0, high=40.0, qty=500, pct=150.0),
        _row(D1, "DEL", "INE600A01006", 55.0),
        _row(D0, "MRG", "INE950A01008", 80.0), _row(D1, "MRG", "INE950A01008", 82.0),
        _row(D0, "DBB", "INE700A07001", 100.0),
        _row(D0, "DUM", "INE111111111", 10.0),
        _row(D0, "NCR", "INE900A01009", 100.0), _row(D1, "NCR", "INE900A01009", 80.0, open_=80.0),
        _row("2019-01-02", "GGG", "INE800A01007", 10.0), _row(D1, "GGG", "INE800A01007", 100.0),
    ]
    db.executemany("INSERT INTO mkt_nse_eq_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", nse)
    db.executemany("INSERT INTO corporate_actions VALUES (?,?,?,?,?,?)", [
        ("INE100A01001", "DEM", "Demerger", "x", D1, "10"),
        ("INE200A01002", "RGT", "Right Issue of Equity Shares", "x", D1, "2"),
        ("INE300A01003", "RGP", "Rights 3:7 @ Premium Rs 270/- Per Share", "x", D1, "10"),
        ("INE600A01006", "DEL", "Voluntary Delisting From BSE", "x", D1, "10"),
        ("INE950A01008", "MRG", "Scheme Of Arrangement - Amalgamation Of MRG Into XYZ", "x", D0, "10"),
        ("INE900A01009", "NCR", "Bonus Ncrps 1:10", "x", D1, "10"),
    ])
    db.commit(); db.close()
    monkeypatch.setattr(bts, "RAW", raw)
    monkeypatch.setattr(bts.cfg, "DB_PATH", db_path)
    out = root / "silo.duckdb"
    bts.build(out, native=False, **build_kw)
    return out


@pytest.fixture
def mini(tmp_path, monkeypatch):
    out = _make_mini(tmp_path, monkeypatch)
    con = duckdb.connect(str(out), read_only=True)
    yield con
    con.close()


def _adj(con, entity, day):
    return con.execute("SELECT adj_close FROM px_daily WHERE entity_id=? AND date=CAST(? AS DATE)", [entity, day]).fetchone()[0]


def test_factor_statuses(mini):
    st = dict(mini.execute("SELECT entity_id, factor_status FROM corp_action").fetchall())
    assert st["INE100A"] == "inferred_from_price_demerger"
    assert st["INE200A"] == "inferred_from_price_rights"
    assert st["INE300A"] == "parsed"


def test_adjusted_closes(mini):
    assert _adj(mini, "INE100A", D0) == pytest.approx(250.0)          # demerger 500 -> ex-open 250
    assert _adj(mini, "INE200A", D0) == pytest.approx(150.0)          # unparsed rights 200 -> 150
    assert _adj(mini, "INE300A", D0) == pytest.approx(784.0)          # TERP (7*1000+3*280)/10
    assert _adj(mini, "INE400A", D0) == pytest.approx(500.0)          # inferred split, no action row
    assert _adj(mini, "INE500A", D0) == pytest.approx(100.0)          # crash on 100x volume: not inferred
    assert _adj(mini, "INE800A", "2019-01-02") == pytest.approx(10.0)  # long gap: not inferred


def test_entitlement_and_non_equity_rows(mini):
    assert mini.execute("SELECT count(*) FROM px_nse WHERE substr(isin, 8, 2) = '20'").fetchone()[0] == 0
    assert mini.execute("SELECT count(*) FROM px_daily WHERE symbol = 'DEM-RE'").fetchone()[0] == 0
    assert mini.execute("SELECT count(*) FROM px_daily WHERE isin IN ('INE700A07001', 'INE111111111')").fetchone()[0] == 0
    assert mini.execute("SELECT entity_id FROM px_nse WHERE symbol = 'DBB'").fetchone()[0] is None


def test_delivery_cleaning_and_quality_flag(mini):
    pct, qty, flag = mini.execute(
        "SELECT delivery_pct, deliverable_qty, quality_flag FROM px_daily "
        "WHERE entity_id = 'INE600A' AND date = CAST(? AS DATE)", [D0]).fetchone()
    assert pct is None and qty is None
    assert "close_gt_high" in flag
    # row kept, not deleted
    assert mini.execute("SELECT count(*) FROM px_daily WHERE entity_id = 'INE600A'").fetchone()[0] == 2


def test_delisting_events_and_audit_trail(mini):
    # DEL: voluntary delisting action held at the last trade -> voluntary with terminal price.
    row = mini.execute("SELECT last_trade_date, exit_kind, terminal_price, run_id, src_row "
                       "FROM delisting_events WHERE entity_id = 'INE600A'").fetchone()
    assert row is not None and str(row[0])[:10] == D1 and row[1] == "voluntary" and row[2] == 55.0 and row[3] and row[4]
    # MRG: amalgamation action on/before last trade -> merger (evidence-based, checker defect 5).
    mrg = mini.execute("SELECT exit_kind, terminal_price FROM delisting_events "
                       "WHERE entity_id = 'INE950A'").fetchone()
    assert mrg == ("merger", 82.0)
    # CRS: crash entity, stopped trading, no merger/voluntary evidence and no BSE status ->
    # unknown_exit with NULL terminal price and a reason (never guess; HDFC behaves this way).
    crs = mini.execute("SELECT exit_kind, terminal_price, terminal_reason FROM delisting_events "
                       "WHERE entity_id = 'INE500A'").fetchone()
    assert crs[0] == "unknown_exit" and crs[1] is None and "evidence" in crs[2].lower()
    assert mini.execute("SELECT count(*) FROM build_run").fetchone()[0] >= 1
    assert mini.execute("SELECT count(*) FROM trading_calendar WHERE date = DATE '2019-09-30'").fetchone()[0] >= 1


def test_every_silo_table_has_run_id_and_src_row(mini):
    # Checker defect 3: walk every main-schema table the silo writes.
    tables = [r[0] for r in mini.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'").fetchall()]
    assert "corp_action_exceptions" in tables and "build_run" in tables
    for tbl in tables:
        cols = {r[0] for r in mini.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = ?", [tbl]).fetchall()}
        assert {"run_id", "src_row"} <= cols, f"{tbl} lacks audit columns: {sorted(cols)}"
        nulls = mini.execute(
            f'SELECT count(*) FROM "{tbl}" WHERE run_id IS NULL OR src_row IS NULL').fetchone()[0]
        assert nulls == 0, f"{tbl} has {nulls} rows with NULL run_id/src_row"


def test_mini_missing_sessions_only_explicit_targets(mini):
    # Checker defect 10: with RAW monkeypatched to the tmp tree, the loader must not see the
    # real raw folders - only the four F14 not-held targets are listed.
    rows = mini.execute("SELECT CAST(date AS VARCHAR), src_file, status FROM missing_nse_sessions").fetchall()
    assert {r[0] for r in rows} == set(bts.F14_MISSING_SESSIONS)
    assert all(r[2] == "not_held" and r[1] == bts.F14_MISSING_SESSIONS[r[0]] for r in rows)


def test_slice_build_copies_only_filtered_rows(tmp_path, monkeypatch):
    # Checker defect 7: a sliced silo build copies filtered source rows, not whole tables.
    out = _make_mini(tmp_path, monkeypatch, symbols=["DEM"])
    con = duckdb.connect(str(out), read_only=True)
    try:
        entities = {r[0] for r in con.execute("SELECT DISTINCT entity_id FROM px_daily").fetchall()}
        assert entities == {"INE100A"}
    finally:
        con.close()


def test_parse_rights_premium_without_word_premium():
    # Checker defect 9: the "@ Rs" fallback matched 0 of 383 real rights texts and is removed;
    # real texts state "@ PREMIUM RS n/-" (or "@ PRM ...", or "at par").
    kind, p = bts.parse_action("Rights 3:7 @ Rs 270/- Per Share", "10")
    assert kind == "rights" and p["premium"] is None and p["face_value"] == 10.0
    kind, p = bts.parse_action("Scheme Of Arrangement - Demerger")
    assert kind == "restructure" and p["subtype"] == "demerger"
    kind, p = bts.parse_action("Scheme Of Arrangement - De-Merger Of XYZ")
    assert kind == "restructure" and p["subtype"] == "demerger"  # defect 6: hyphenated form


REAL_RIGHTS_TEXTS = [
    ("Dividend - Re 0.70/- Per Share/ Right 26:151", (26, 151), None),
    ("Dividend Re1/- Per Share + Rights Issue 5:6", (5, 6), None),
    ("Dividend Rs.1.80 Per Share And Rights 1:3 @ Premium Rs.30/- Per Share", (1, 3), 30.0),
    ("Interim Dividend- Rs 3 Per Share / Rights 1:16 @ Premium Rs 554 Per Share", (1, 16), 554.0),
    ("Issues Price Per Equity Share Is At Par And Ratio Of The Rights  Is 3:2 (Three Equity Shares For Every Two Shares Held)", (3, 2), 0.0),
    ("RIGHTS 100:58 @ PREMIUM RS 8/-", (100, 58), 8.0),
    ("RIGHTS 11:32 @ PREMIUM RS 229/-", (11, 32), 229.0),
    ("RIGHTS 1:1", (1, 1), None),
    ("RIGHTS 1:1 @ PREMIUM RE 0.50/-", (1, 1), 0.5),
    ("RIGHTS 1:1 @ PREMIUM RE 1/-", (1, 1), 1.0),
    ("RIGHTS 1:1 @ PREMIUM RS 0/-", (1, 1), 0.0),
    ("RIGHTS 1:1 @ PREMIUM RS 198/-", (1, 1), 198.0),
    ("RIGHTS 1:1 @ PREMIUM RS 25/-", (1, 1), 25.0),
    ("RIGHTS 1:1 @ PREMIUM RS 68/-", (1, 1), 68.0),
    ("RIGHTS 1:1 @ PREMIUM RS 90/-", (1, 1), 90.0),
    ("RIGHTS 1:1 @ PRM RS 14/-", (1, 1), 14.0),
    ("RIGHTS 1:10 @ PREMIUM RS 118/-", (1, 10), 118.0),
    ("RIGHTS 1:10 @ PREMIUM RS 170/-", (1, 10), 170.0),
    ("RIGHTS 1:12 @ PREMIUM RS 71/-", (1, 12), 71.0),
    ("RIGHTS 1:15 @ PREMIUM RS 880/-", (1, 15), 880.0),
]


def test_parse_rights_on_real_texts():
    # Checker defect 9: 20 real rights texts from corp_action_raw (truth_2026-12-08).
    for text, (a, b), premium in REAL_RIGHTS_TEXTS:
        kind, p = bts.parse_action(text, "10")
        assert kind == "rights", text
        assert (p["a"], p["b"]) == (a, b), text
        assert p["premium"] == premium, (text, p)


def test_bhavcopy_loader_backfills_only_missing_session(tmp_path):
    # Real sec_bhavdata_full layout (held 2026-11-10 file): *_PRICE headers and a DATE1 column.
    raw = tmp_path / "raw"
    (raw / "nse_full").mkdir(parents=True)
    (raw / "nse_full" / "sec_bhavdata_full_05062019.csv").write_text(
        "SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, "
        "CLOSE_PRICE, AVG_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER\n"
        "AAA, EQ, 05-Jun-2019, 121, 120, 125, 118, 122, 123, 121.5, 1000, 12.3, 10, 400, 40.0\n"
        "AAA-RE, BE, 05-Jun-2019, 3, 3, 3, 3, 3, 3, 3, 100, 0.03, 1, 100, 100.0\n")
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE px_nse (date DATE, symbol VARCHAR, series VARCHAR, isin VARCHAR, open DOUBLE, "
                "high DOUBLE, low DOUBLE, close DOUBLE, prev_close DOUBLE, volume DOUBLE, value_inr DOUBLE, "
                "num_trades DOUBLE, deliverable_qty DOUBLE, delivery_pct DOUBLE, src VARCHAR)")
    con.execute("CREATE TABLE nse_symbol_isin (symbol VARCHAR, isin VARCHAR, first_date DATE, last_date DATE, src VARCHAR)")
    con.execute("INSERT INTO nse_symbol_isin VALUES ('AAA', 'INE900A01001', DATE '2019-01-01', DATE '2019-12-31', 'observed')")
    assert bts.load_missing_nse_bhavcopy(con, raw) == ["2019-06-05"]
    rows = con.execute("SELECT symbol, close FROM px_nse").fetchall()
    assert rows == [("AAA", 123.0)]  # the -RE row is excluded


def test_bhavcopy_loader_reads_cm_zip_filename(tmp_path):
    # Checker defect 2: documented restore files are cmDDMONYYYYbhav.csv.zip (old CM layout).
    import io
    import zipfile
    raw = tmp_path / "raw"
    (raw / "nse_bhavcopy").mkdir(parents=True)
    csv_text = ("SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,PREVCLOSE,TTL_TRD_QNTY,TURNOVER,NO_OF_TRADES,DELIV_QTY,DELIV_PER\n"
                "BBB,EQ,10,11,9,10.5,10,100,1050,2,50,50\n")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("cm08AUG2022bhav.csv", csv_text)
    (raw / "nse_bhavcopy" / "cm08AUG2022bhav.csv.zip").write_bytes(buf.getvalue())
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE px_nse (date DATE, symbol VARCHAR, series VARCHAR, isin VARCHAR, open DOUBLE, "
                "high DOUBLE, low DOUBLE, close DOUBLE, prev_close DOUBLE, volume DOUBLE, value_inr DOUBLE, "
                "num_trades DOUBLE, deliverable_qty DOUBLE, delivery_pct DOUBLE, src VARCHAR)")
    con.execute("CREATE TABLE nse_symbol_isin (symbol VARCHAR, isin VARCHAR, first_date DATE, last_date DATE, src VARCHAR)")
    con.execute("INSERT INTO nse_symbol_isin VALUES ('BBB', 'INE901A01001', DATE '2019-01-01', DATE '2026-12-31', 'observed')")
    assert bts.load_missing_nse_bhavcopy(con, raw) == ["2022-08-08"]
    assert con.execute("SELECT symbol, close, value_inr FROM px_nse").fetchall() == [("BBB", 10.5, 1050.0)]
    # the other three F14 targets stay listed as not_held with their expected files
    missing = {str(r[0])[:10]: r[1] for r in con.execute(
        "SELECT date, src_file FROM missing_nse_sessions WHERE status='not_held'").fetchall()}
    assert missing == {k: v for k, v in bts.F14_MISSING_SESSIONS.items() if k != "2022-08-08"}
    con.close()


def test_parse_bhavcopy_old_layout():
    df = pd.DataFrame([{"SYMBOL": "AAA", "SERIES": "EQ", "OPEN": "10", "HIGH": "11", "LOW": "9",
                        "CLOSE": "10.5", "OPEN_PRIOR_CLOSE": "10", "TOTALTRDEDQUANTITY": "100",
                        "TURNOVER": "1050", "NO_OF_TRADES": "2", "DELIV_QTY": "50", "DELIV_PER": "50"}])
    out = bts.parse_bhavcopy_frame(df)
    assert out.iloc[0]["value_inr"] == 1050.0 and out.iloc[0]["prev_close"] == 10.0


def test_truncated_returns_fill_only_exited_entities():
    sessions = pd.bdate_range("2019-01-01", periods=400)
    import numpy as np
    tri = pd.DataFrame({"date": sessions, "tri": 1000.0 + np.arange(400, dtype=float)})
    px = pd.DataFrame([
        ("OUT", sessions[10], 100.0), ("OUT", sessions[50], 110.0),      # exits at +50
        ("STAY", sessions[10], 100.0), ("STAY", sessions[300], 120.0),   # still trading past horizon
    ], columns=["entity_id", "date", "tr_close"])
    con = duckdb.connect(":memory:")
    con.register("px_daily", px)
    con.register("index_tri", tri.assign(index_name="NIFTY 500"))
    panel = pd.DataFrame([
        ("OUT", sessions[10], 100.0, None, None, pd.NaT, pd.NaT),
        ("STAY", sessions[10], 100.0, None, None, pd.NaT, pd.NaT),
    ], columns=["entity_id", "date", "tr_close", "ret_ex_6m", "ret_ex_12m", "known_6m", "known_12m"])
    out, filled = ffs.apply_truncated_returns(panel, con, sessions)
    expected = 110.0 / 100.0 - 1 - ((1000.0 + 50) / (1000.0 + 10) - 1)
    row = out[out["entity_id"] == "OUT"].iloc[0]
    assert row["ret_ex_6m"] == pytest.approx(expected) and row["ret_ex_12m"] == pytest.approx(expected)
    assert row["known_6m"] == sessions[50]
    assert pd.isna(out[out["entity_id"] == "STAY"].iloc[0]["ret_ex_6m"])
    assert filled == {"6m": 1, "12m": 1}  # no ret_ex_24m column in this panel


def test_bhavcopy_loader_rejects_stale_duplicate_file(tmp_path):
    """A_check_2 defect 1: a file named for 10 Nov whose DATE1 says 09 Nov is a stale duplicate and is not loaded."""
    raw = tmp_path / "raw"
    (raw / "nse_full").mkdir(parents=True)
    hdr = ("SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, "
           "CLOSE_PRICE, AVG_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER\n")
    (raw / "nse_full" / "sec_bhavdata_full_10112026.csv").write_text(
        hdr + "AAA, EQ, 09-Nov-2026, 121, 120, 125, 118, 122, 123, 121.5, 1000, 12.3, 10, 400, 40.0\n")
    (raw / "nse_full" / "sec_bhavdata_full_11112026.csv").write_text(
        hdr + "AAA, EQ, 11-Nov-2026, 123, 124, 126, 120, 125, 125, 124.5, 900, 11.0, 9, 300, 33.3\n")
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE px_nse (date DATE, symbol VARCHAR, series VARCHAR, isin VARCHAR, open DOUBLE, "
                "high DOUBLE, low DOUBLE, close DOUBLE, prev_close DOUBLE, volume DOUBLE, value_inr DOUBLE, "
                "num_trades DOUBLE, deliverable_qty DOUBLE, delivery_pct DOUBLE, src VARCHAR)")
    con.execute("CREATE TABLE nse_symbol_isin (symbol VARCHAR, isin VARCHAR, first_date DATE, last_date DATE, src VARCHAR)")
    con.execute("INSERT INTO nse_symbol_isin VALUES ('AAA', 'INE900A01001', DATE '2019-01-01', DATE '2026-12-31', 'observed')")
    assert bts.load_missing_nse_bhavcopy(con, raw) == ["2026-11-11"]
    held = con.execute("SELECT date, status, reason FROM missing_nse_sessions WHERE status='held_unreadable'").fetchall()
    assert len(held) == 1 and str(held[0][0])[:10] == "2026-11-10" and "stale duplicate" in held[0][2]
    con.close()


def test_corp_action_exceptions_table_lists_non_equity_bonus(mini):
    """Full-data crash found by the trial build (9 Dec): the exceptions table must build when a residual exists."""
    rows = mini.execute("SELECT isin, kind, reason, source_row FROM corp_action_exceptions").fetchall()
    assert len(rows) == 1 and rows[0][0] == "INE900A01009" and "non-equity bonus" in rows[0][2]
    assert rows[0][3].startswith("corp_action:INE900A")


# ---------------- F40 (T-307): relisting joins, DVR lines, surrounding-trade factors ----------------

def _make_f40_mini(tmp_path, monkeypatch):
    root = tmp_path / "mini40"
    raw = root / "raw"
    for folder in ("masters", "nse_corpact_sme", "bse_corpact", "nse_full"):
        (raw / folder).mkdir(parents=True)
    (raw / "masters" / "bse_scrips_a.json").write_text(json.dumps(
        [{"SCRIP_CD": "500001", "ISIN_NUMBER": "INE310B01099", "scrip_id": "DUM",
          "FACE_VALUE": "10", "Status": "Active"}]))
    (raw / "masters" / "nse_EQUITY_L.csv").write_text(
        "SYMBOL,NAME OF COMPANY,ISIN NUMBER\n"
        "CON,Con Ltd,INE310B01001\nSER,Ser Ltd,INE320B01011\nORD,Ord Ltd,INE330B01001\n"
        "ORDDVR,Ord Ltd,INE330B01011\nRGT2,Rgt Ltd,INE340B01001\nSPL2,Spl Ltd,INE350B01001\n")
    (raw / "masters" / "nse_SME_EQUITY_L.csv").write_text("SYMBOL,NAME_OF_COMPANY,ISIN_NUMBER\n")
    (raw / "nse_corpact_sme" / "a.json").write_text("[]")
    (raw / "bse_corpact" / "a.json").write_text("[]")
    db_path = root / "live.db"
    db = sqlite3.connect(db_path)
    for table, columns in SCHEMA.items():
        db.execute(f"CREATE TABLE {table} ({columns})")
    nse = [
        # CON: consolidation (no ratio in text) with no trade on the ex-date; resumes 10:1
        _row(D0, "CON", "INE310B01001", 10.0), _row("2019-06-17", "CON", "INE310B01001", 95.0, open_=95.0),
        # SER: serial ISIN change with a 0.205 open ratio and a volume spike; no corp action
        _row(D0, "SER", "INE320B01001", 1000.0),
        _row(D1, "SER", "INE320B01011", 210.0, open_=205.0, volume=100000),
        _row("2019-06-05", "SER", "INE320B01011", 205.0, volume=100000),
        # ORD/ORDDVR: concurrent ordinary + DVR lines of one issuer
        _row(D0, "ORD", "INE330B01001", 10.0), _row(D1, "ORD", "INE330B01001", 10.0),
        _row(D0, "ORDDVR", "INE330B01011", 100.0, volume=5000), _row(D1, "ORDDVR", "INE330B01011", 100.0, volume=5000),
        # RGT2: rights with no ratio and no trade on the ex-date
        _row(D0, "RGT2", "INE340B01001", 90.0), _row("2019-06-05", "RGT2", "INE340B01001", 40.0, open_=40.0),
        # SPL2: same-ISIN split signature (clean 0.2 open ratio, shares x5, turnover flat)
        _row(D0, "SPL2", "INE350B01001", 1000.0, volume=100),
        _row(D1, "SPL2", "INE350B01001", 210.0, open_=205.0, volume=500),
        _row("2019-06-05", "SPL2", "INE350B01001", 205.0, volume=600),
    ]
    db.executemany("INSERT INTO mkt_nse_eq_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", nse)
    db.executemany("INSERT INTO corporate_actions VALUES (?,?,?,?,?,?)", [
        ("INE310B01001", "CON", "Consolidation of Shares ", "x", "2019-06-05", "10"),
        ("INE340B01001", "RGT2", "Right Issue of Equity Shares", "x", D1, "10"),
    ])
    db.commit(); db.close()
    monkeypatch.setattr(bts, "RAW", raw)
    monkeypatch.setattr(bts.cfg, "DB_PATH", db_path)
    out = root / "silo.duckdb"
    bts.build(out, native=False)
    return out


@pytest.fixture
def mini40(tmp_path, monkeypatch):
    out = _make_f40_mini(tmp_path, monkeypatch)
    con = duckdb.connect(str(out), read_only=True)
    yield con
    con.close()


def test_f40_surrounding_consolidation_and_rights_factors(mini40):
    # CON: surrounding-trade consolidation factor 10 applied to the pre-gap close
    assert _adj(mini40, "INE310B", D0) == pytest.approx(100.0)
    # RGT2: surrounding-trade rights factor (40/90) applied to the pre-ex close
    assert _adj(mini40, "INE340B", D0) == pytest.approx(40.0)


def test_f40_serial_isin_split_inferred_despite_volume_spike(mini40):
    # SER: clean-ratio serial change 1000 -> 205 open infers factor 0.2 on the old series
    assert _adj(mini40, "INE320B", D0) == pytest.approx(200.0)
    assert _adj(mini40, "INE320B", D1) == pytest.approx(210.0)
    # SPL2: same-ISIN split signature (shares x5, turnover flat, level persists) also infers 0.2
    assert _adj(mini40, "INE350B", D0) == pytest.approx(200.0)


def test_f40_dvr_line_is_a_separate_entity(mini40):
    ord_closes = {r[0] for r in mini40.execute(
        "SELECT close FROM px_daily WHERE entity_id = 'INE330B'").fetchall()}
    dvr_closes = {r[0] for r in mini40.execute(
        "SELECT close FROM px_daily WHERE entity_id = 'INE330B01011'").fetchall()}
    assert ord_closes == {10.0} and dvr_closes == {100.0}


def test_f40_segmentation_break_rules():
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE px_nse (date DATE, symbol VARCHAR, isin VARCHAR, entity_id VARCHAR, "
                "series VARCHAR, open DOUBLE, close DOUBLE, volume DOUBLE, value_inr DOUBLE)")
    con.execute("CREATE TABLE px_bse (date DATE, symbol VARCHAR, name VARCHAR, isin VARCHAR, entity_id VARCHAR, "
                "sc_code VARCHAR, open DOUBLE, close DOUBLE, volume DOUBLE, value_inr DOUBLE)")
    con.execute("CREATE TABLE corp_action_raw (entity_id VARCHAR, isin VARCHAR, ex_date DATE, kind VARCHAR, "
                "params VARCHAR, text VARCHAR, source VARCHAR)")
    days = pd.bdate_range("2020-01-01", periods=500)
    def rows(sym, isin, lo, hi, ent, value=10000.0):
        return [(days[i], sym, isin, ent, "EQ", 100.0, 100.0, 100.0, value) for i in range(lo, hi)]
    data = (rows("ZZZ", "INE904B01001", 0, 500, "INE904B")  # market calendar filler
            + rows("AAA", "INE900B01001", 0, 10, "INE900B") + rows("AAA", "INE900B01011", 210, 220, "INE900B")
            + rows("BBB", "INE901B01001", 0, 10, "INE901B") + rows("BBB", "INE901B01011", 210, 220, "INE901B")
            + rows("CCC", "INE902B01001", 0, 10, "INE902B") + rows("CCC", "INE902B01001", 210, 220, "INE902B")
            + rows("DDD", "INE903B01001", 0, 10, "INE903B") + rows("DDVDVR", "INE903B01011", 0, 10, "INE903B")
            # EEE: phantom old-ISIN row on the main run's last day (low value: primary pick
            # stays with the main line) then same-ISIN resumption after a 200-session gap
            + rows("EEE", "INE905B01001", 0, 6, "INE905B") + rows("EEE", "INE905B01011", 3, 201, "INE905B")
            + rows("EEE", "INE905B01001", 200, 201, "INE905B", value=1.0) + rows("EEE", "INE905B01011", 400, 410, "INE905B")
            # GGG: far segment starts same-day under two ISINs; primary pick (value tie ->
            # ISIN ascending) makes INE906B01011 the segment's first primary ISIN
            + rows("GGG", "INE906B01001", 0, 10, "INE906B") + rows("GGG", "INE906B01011", 210, 220, "INE906B")
            + rows("GGG", "INE906B01021", 210, 230, "INE906B")
            # HHH: phantom stub run (1 primary day, wins on value) inside the real run,
            # then a genuine relisting under the stub's ISIN - the stub must not mask the break
            + rows("HHH", "INE907B01001", 0, 10, "INE907B") + rows("HHH", "INE907B01011", 5, 6, "INE907B", value=99999.0)
            + rows("HHH", "INE907B01011", 210, 220, "INE907B")
            # III: phantom stub run inside the real run, then same-ISIN resumption after a
            # long gap - the stub must not fake a break (INE235C pattern)
            + rows("III", "INE908B01001", 0, 200, "INE908B") + rows("III", "INE908B01011", 150, 151, "INE908B", value=99999.0)
            + rows("III", "INE908B01001", 400, 410, "INE908B"))
    con.executemany("INSERT INTO px_nse VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", data)
    con.execute("INSERT INTO corp_action_raw VALUES ('INE901B', 'INE901B01011', ?, 'split', '{}', 'split', 'nse')",
                [days[210]])
    out = bts._apply_f40_segmentation(con)
    ent = {(r[1], str(r[0])[:10]): r[2] for r in con.execute("SELECT date, isin, entity_id FROM px_nse").fetchall()}
    assert ent[("INE900B01001", str(days[0].date()))] == "INE900B"          # old segment keeps prefix
    assert ent[("INE900B01011", str(days[210].date()))] == "INE900B01011"    # relisting = new entity
    assert ent[("INE901B01011", str(days[210].date()))] == "INE901B"         # split-linked ISIN change: continuation
    assert ent[("INE902B01001", str(days[210].date()))] == "INE902B"         # same ISIN after gap: continuation
    assert ent[("INE903B01011", str(days[0].date()))] == "INE903B01011"      # DVR line: own entity
    assert ent[("INE903B01001", str(days[0].date()))] == "INE903B"
    assert ent[("INE905B01011", str(days[400].date()))] == "INE905B"         # phantom row: same-ISIN resumption stays
    assert ent[("INE906B01011", str(days[210].date()))] == "INE906B01011"    # segment entity = first primary ISIN
    assert ent[("INE907B01011", str(days[210].date()))] == "INE907B01011"    # stub run does not mask a real break
    assert ent[("INE908B01001", str(days[400].date()))] == "INE908B"         # stub run does not fake a break
    assert {(b["prefix"], b["new_entity"]) for b in out["breaks"]} == {
        ("INE900B", "INE900B01011"), ("INE906B", "INE906B01011"), ("INE907B", "INE907B01011")}
    assert out["dvr_secondary"] == [{"isin": "INE903B01011", "prefix": "INE903B"}]
    con.close()


def test_f40_truncated_returns_use_zero_terminal():
    sessions = pd.bdate_range("2019-01-01", periods=400)
    import numpy as np
    tri = pd.DataFrame({"date": sessions, "tri": 1000.0 + np.arange(400, dtype=float)})
    px = pd.DataFrame([("OUT", sessions[50], 110.0)], columns=["entity_id", "date", "tr_close"])
    term = pd.DataFrame([("OUT", 0.0)], columns=["entity_id", "terminal_tr_close"])
    con = duckdb.connect(":memory:")
    con.register("px_daily", px)
    con.register("index_tri", tri.assign(index_name="NIFTY 500"))
    con.register("delisting_events", term)
    panel = pd.DataFrame([("OUT", sessions[10], 100.0, None, None, pd.NaT, pd.NaT)],
                         columns=["entity_id", "date", "tr_close", "ret_ex_6m", "ret_ex_12m", "known_6m", "known_12m"])
    out, filled = ffs.apply_truncated_returns(panel, con, sessions)
    expected = 0.0 / 100.0 - 1 - ((1000.0 + 50) / (1000.0 + 10) - 1)   # extinguished at nil, not last trade 110
    row = out.iloc[0]
    assert row["ret_ex_6m"] == pytest.approx(expected) and row["ret_ex_12m"] == pytest.approx(expected)
    assert filled == {"6m": 1, "12m": 1}
    con.close()
