"""Adversarial January cases. Only synthetic inputs."""
import datetime as dt
import json

import pytest

from reality_engine.tests.test_january_path import (
    Exchange, TODAY, XML, count, dr, entry, everything, jd, pt, stores,  # noqa: F401
)


@pytest.mark.parametrize("body", [
    XML[:-9],
    XML.replace(b">ABC<", b">XYZ<"),
    XML.replace(b"09-30", b"06-30", 1),
])
def test_bad_document_is_never_complete(stores, body):
    db, eq, home = stores
    exchange = Exchange(home, [entry("A.xml")], {"A.xml": body})
    result = dr.ingest(db, eq, home, exchange, TODAY, upload=everything)
    assert not result["complete"] and "A.xml" in result["missing"]
    assert count(db, "filings") == count(db, "facts") == 0


def test_short_page_cannot_advance_cursor(tmp_path):
    class Short:
        def request(self, *args):
            return json.dumps({"data": [entry("A.xml")], "totalCount": 2}).encode()
    with pytest.raises(ValueError):
        dr.listed(Short(), tmp_path, TODAY, TODAY)


def test_conflicting_list_entries(tmp_path):
    with pytest.raises(ValueError):
        dr.listed(Exchange(tmp_path, [entry("A.xml"), entry("A.xml") | {"symbol": "XYZ"}]),
                  tmp_path, TODAY, TODAY)


def test_old_undo_cannot_remove_reimport(stores):
    db, eq, home = stores
    exchange = Exchange(home, [entry("A.xml")], {"A.xml": XML})
    dr.ingest(db, eq, home, exchange, TODAY, upload=everything)
    receipt = next((home / "receipts").glob("*.json"))
    dr.undo(db, receipt)
    dr.ingest(db, eq, home, exchange, TODAY, upload=everything)
    with pytest.raises(ValueError):
        dr.undo(db, receipt)
    assert count(db, "filings") == 1


def test_undo_requires_reverse_order(stores):
    db, eq, home = stores
    exchange = Exchange(home, [entry("A.xml")], {"A.xml": XML})
    dr.ingest(db, eq, home, exchange, TODAY, upload=everything)
    receipt = next((home / "receipts").glob("*.json"))
    dr.ingest(db, eq, home, exchange, TODAY + dt.timedelta(days=10), upload=everything)
    with pytest.raises(ValueError):
        dr.undo(db, receipt)
    assert count(db, "filings") == 1


def test_day_precision_does_not_prove_midnight():
    from reality_engine.research import first_release as fr
    row = fr.window(dt.date(2025, 12, 31), [
        {"row_id": "date", "broadcast_ts": "2026-01-12"},
        {"row_id": "time", "dissem_ts": "2026-01-12T17:23:00"},
    ], [], [])
    assert row["public_by"].hour == 17 and row["public_by_id"] == "time"


@pytest.mark.parametrize("stale", [True, False])
def test_live_refresh_refuses_unverified_inputs(tmp_path, monkeypatch, stale):
    from reality_engine.scripts import results_calendar as rc
    def fake(**kwargs):
        assert kwargs["as_of"] is None
        return [], {"stale_warning": stale, "release_check_status":
                    "active_first_release" if stale else "pending_first_release_table"}
    monkeypatch.setattr(rc, "build_calendar", fake)
    with pytest.raises(rc.freshness.Stale):
        rc.refresh_calendar(out_dir=tmp_path)
    assert not (tmp_path / "calendar.csv").exists()


def test_process_creation_failure_replaces_green_report(tmp_path):
    def fail(*args):
        raise OSError("cannot launch")
    (tmp_path / "last.json").write_text('{"ok":true}')
    assert jd.run(tmp_path, execute=fail, report=lambda *a: None) == 1
    assert not json.loads((tmp_path / "last.json").read_bytes())["ok"]


def test_second_writer_refused(tmp_path):
    with jd.lock(tmp_path / "run.lock"), pytest.raises(BlockingIOError):
        with jd.lock(tmp_path / "run.lock"):
            pytest.fail("two active writers")


def write_receipts(home):
    for feed in pt.FEEDS:
        folder = home / "receipts" / feed
        folder.mkdir(parents=True)
        for day in ("2026-12-23", "2026-12-24", "2026-12-28", "2026-12-29"):
            (folder / f"{day}.json").write_text(json.dumps({"session": day, "feed": feed, "checks": "passed"}))


def test_scheduled_build_includes_today_and_rejects_open_or_failed_inputs(tmp_path):
    write_receipts(tmp_path)
    now = dt.datetime.combine(TODAY, dt.time(21))
    assert pt.data_through(tmp_path, now, TODAY) == (TODAY, "")
    mark = tmp_path / "open/nse_full/2026-12-24.json"
    mark.parent.mkdir(parents=True)
    mark.write_text('{"reason":"short feed"}')
    assert pt.data_through(tmp_path, now, TODAY)[0] == dt.date(2026, 12, 23)
    mark.unlink()
    (tmp_path / "receipts/nse_full/2026-12-24.json").write_text('{"checks":"failed"}')
    assert pt.data_through(tmp_path, now, TODAY)[0] == dt.date(2026, 12, 23)


@pytest.mark.parametrize("copy_sources", [False, True])
def test_synthetic_tail_against_full(tmp_path, monkeypatch, copy_sources):
    import sqlite3
    from contextlib import closing

    import duckdb

    monkeypatch.setattr(pt.bts, "RAW", tmp_path)
    masters = tmp_path / "masters"
    masters.mkdir()
    (masters / "bse_scrips_test.json").write_text('[{"SCRIP_CD":"1","ISIN_NUMBER":"INE100A01011"}]')
    (masters / "nse_EQUITY_L.csv").write_text("SYMBOL,ISIN NUMBER,NAME OF COMPANY\nABC,INE100A01011,A\n")
    (masters / "nse_SME_EQUITY_L.csv").write_text("SYMBOL,ISIN_NUMBER,NAME_OF_COMPANY\n")
    source, full, side = (tmp_path / name for name in ("fake.db", "full.duckdb", "side.duckdb"))
    bars = ["date TEXT", "symbol TEXT", "series TEXT", "open REAL", "high REAL", "low REAL", "close REAL",
            "prev_close REAL", "volume INTEGER", "num_trades INTEGER", "deliverable_qty INTEGER", "delivery_pct REAL"]
    with closing(sqlite3.connect(source)) as db, db:
        db.executescript(f"""
            CREATE TABLE mkt_nse_eq_daily({','.join(bars)}, isin TEXT, turnover_inr REAL);
            CREATE TABLE mkt_nse_full_daily({','.join(bars)}, turnover_lacs REAL);
            CREATE TABLE mkt_bse_eq_daily({','.join(bars)}, isin TEXT, sc_code TEXT, name TEXT, sc_group TEXT,
                turnover_inr REAL, file_format TEXT, sc_type TEXT);
            CREATE TABLE mkt_bse_delivery_daily(date TEXT, sc_code TEXT, deliverable_qty INTEGER, delivery_pct REAL);
            CREATE TABLE daily_price_delivery(date TEXT, symbol TEXT, series TEXT, isin TEXT);
            CREATE TABLE symbol_isin_history(exchange TEXT, symbol TEXT, isin TEXT, first_date TEXT, last_date TEXT);
            CREATE TABLE corporate_actions(isin TEXT, symbol TEXT, subject TEXT, action_type TEXT, ex_date TEXT, face_value REAL);
            CREATE TABLE index_tri(index_name TEXT, date TEXT, tri REAL);
            INSERT INTO symbol_isin_history VALUES ('NSE','ABC','INE100A01011','2023-01-01','2025-04-04'),
                ('NSE','NEW','INE100A01029','2025-04-07','2025-04-30');
            INSERT INTO corporate_actions VALUES ('INE100A01011','ABC','Face Value Split From Rs 10/- To Rs 5/-','split','2025-04-07',10),
                ('INE100A01029','NEW','Bonus 1:1','bonus','2025-04-08',5);
        """)
        for day, sym, price in [("2023-01-03","ABC",200), ("2025-04-04","ABC",200),
                                ("2025-04-07","NEW",100), ("2025-04-08","NEW",50), ("2025-04-10","NEW",45)]:
            db.execute("INSERT INTO mkt_nse_full_daily VALUES (?,?,'EQ',?,?,?,?,?,1000,10,500,50,1000)",
                       (day, sym, *([price] * 5)))
    pt.build(source, side, "2025-04-04", home=None)
    with duckdb.connect(str(side), read_only=True) as con:
        assert con.execute("SELECT tr_close FROM px_daily ORDER BY date").fetchall() == [(50,), (50,), (50,), (45,)]
    # Late dividend on a day without a trade. All four total-return closes must now be equal.
    with closing(sqlite3.connect(source)) as db, db:
        db.execute("INSERT INTO corporate_actions VALUES ('INE100A01029','NEW','Dividend - Rs 5 Per Share','dividend','2025-04-09',5)")
    pt.bts.build_daily(full, source, copy_sources=copy_sources)
    pt.build(source, side, "2025-04-04", home=None)
    with duckdb.connect(str(side), read_only=True) as con:
        con.execute(f"ATTACH '{full.as_posix()}' AS baseline (READ_ONLY)")
        columns = ", ".join(pt.COLUMNS)
        assert con.execute(f"SELECT {columns} FROM px_daily ORDER BY date").fetchall() == con.execute(
            f"SELECT {columns} FROM baseline.px_daily WHERE date >= '2025-04-04' ORDER BY date").fetchall()
        assert con.execute("SELECT isin, tr_close FROM px_daily ORDER BY date").fetchall() == [
            ("INE100A01011", 45), *[("INE100A01029", 45)] * 3]


def test_missing_interior_session_cannot_be_fresh(tmp_path, monkeypatch):
    import duckdb
    write_receipts(tmp_path)
    def missing(*args, **kwargs):
        with duckdb.connect() as con:
            con.execute("CREATE TABLE px_daily AS SELECT unnest([DATE '2026-12-23', DATE '2026-12-24', DATE '2026-12-29']) AS date")
            kwargs["export"](con)
    monkeypatch.setattr(pt.bts, "build", missing)
    with pytest.raises(pt.freshness.Stale, match="2026-12-28"):
        pt.build(tmp_path / "fake.db", tmp_path / "tail", home=tmp_path, now=dt.datetime(2026, 12, 29, 22))


def test_receipt_failure_leaves_no_untracked_rows(stores, monkeypatch):
    db, eq, home = stores
    original = dr.atomic
    def interrupt(path, data):
        if path.parent.name == "receipts" and data.get("complete"):
            raise OSError("interrupted publication")
        original(path, data)
    monkeypatch.setattr(dr, "atomic", interrupt)
    with pytest.raises(OSError):
        dr.ingest(db, eq, home, Exchange(home, [entry("A.xml")], {"A.xml": XML}), TODAY, upload=everything)
    assert dr.data_through(home) is None
    if count(db, "filings"):
        receipt = next((home / "receipts").glob("*.json"))
        assert dr.undo(db, receipt) == 1
    assert count(db, "filings") == count(db, "facts") == 0


def test_repeated_page_is_not_coverage(tmp_path, monkeypatch):
    monkeypatch.setattr(dr, "PAGE_SIZE", 1)
    class Repeats:
        def request(self, *args):
            return json.dumps({"data": [entry("A.xml")], "totalCount": 2}).encode()
    with pytest.raises(ValueError):
        dr.listed(Repeats(), tmp_path, TODAY, TODAY)


def test_revised_link_without_broadcast_is_not_a_new_release(stores):
    from reality_engine.research import first_release as fr
    import sqlite3
    from contextlib import closing
    db, eq, home = stores
    items = [entry("A.xml"), entry("B.xml", None) | {"type_Sub": "Revised", "creation_Date": "27-Dec-2026 12:00:00"}]
    dr.ingest(db, eq, home, Exchange(home, items, {"A.xml": XML, "B.xml": XML}), TODAY, upload=everything)
    with closing(sqlite3.connect(db)) as con:
        con.row_factory = sqlite3.Row
        rows = [dict(r) for r in con.execute("SELECT file row_id,broadcast_ts,dissem_ts FROM filings")]
    assert len(rows) == 2
    assert fr.window(dt.date(2026, 9, 30), rows, [], [])["public_by_id"] == "A.xml"


def test_no_midnight_manufactured_at_ingestion(stores):
    from contextlib import closing
    import sqlite3
    db, eq, home = stores
    listing = [entry("A.xml", "28-Dec-2026")]
    dr.ingest(db, eq, home, Exchange(home, listing, {"A.xml": XML}), TODAY, upload=everything)
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("SELECT broadcast_ts, dissem_ts FROM filings").fetchone() == (None, None)


def test_scheduled_actions_revisit_late_ex_date_and_fail_on_pending_copy(tmp_path, monkeypatch):
    folder = tmp_path / "bse_corpact"
    folder.mkdir()
    (folder / "daily_2026-12-23_2027-01-20.json").write_text("[]")
    class Clock(dt.datetime):
        @classmethod
        def now(cls):
            return cls(2027, 1, 21, 21)
    class Bse:
        def __init__(self, home, *args):
            self.home = home
        def request(self, url, referer):
            assert "Fdate=20261223" in url and "TDate=20270121" in url
            return b'[{"scrip_code":1,"Purpose":"Bonus 1:1","exdate":"20270104"}]'
    monkeypatch.setattr(jd.dt, "datetime", Clock)
    monkeypatch.setattr(jd, "HOME", tmp_path)
    monkeypatch.setattr(jd.cfg, "raw_dir", lambda _: tmp_path)
    monkeypatch.setattr(jd.originals, "Exchange", Bse)
    monkeypatch.setattr(jd.originals, "sync", lambda *args: {"pending": 1})
    assert jd.main(["--bse-actions"]) == 1


def test_a_file_on_both_boards_may_differ_in_letter_case_only(tmp_path):
    class Boards:
        def __init__(self, other):
            self.replies = [entry("A.xml") | {"smName": "Alpha And Co"}, other]

        def request(self, *args):
            return json.dumps({"data": [self.replies.pop(0)], "totalCount": 1}).encode()
    found, _ = dr.listed(Boards(entry("A.xml") | {"smName": "Alpha and Co"}), tmp_path, TODAY, TODAY)
    assert found["A.xml"]["smName"] == "Alpha And Co"
    with pytest.raises(ValueError, match="conflicting"):
        dr.listed(Boards(entry("A.xml") | {"smName": "Beta and Co"}), tmp_path, TODAY, TODAY)
