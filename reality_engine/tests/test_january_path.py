"""January live path (T-266): results feed, price side file readers, staleness, the evening command. All fakes."""

import csv
import datetime as dt
import json
import sqlite3
from collections import Counter
import subprocess
from contextlib import closing
from pathlib import Path

import duckdb
import pytest

from reality_engine.research import first_release as fr
from reality_engine.research import freshness
from reality_engine.scripts import daily_originals as originals
from reality_engine.scripts import daily_results as dr
from reality_engine.scripts import january_daily as jd
from reality_engine.scripts import parse_nse_results_xbrl as xbrl
from reality_engine.scripts import price_tail as pt

TODAY = dt.date(2026, 12, 29)
EVENING = dt.datetime(2026, 12, 29, 22, 0)
XML = (b'<x:xbrl xmlns:x="http://www.xbrl.org/2003/instance" xmlns:in="urn:t">'
       b'<x:context id="OneD"><x:period><x:startDate>2026-07-01</x:startDate><x:endDate>2026-09-30</x:endDate>'
       b'</x:period></x:context><in:Symbol contextRef="OneD">ABC</in:Symbol>'
       b'<in:DateOfEndOfReportingPeriod contextRef="OneD">2026-09-30</in:DateOfEndOfReportingPeriod>'
       b'<in:RevenueFromOperations contextRef="OneD">100</in:RevenueFromOperations></x:xbrl>')


def entry(name, broadcast="28-Dec-2026 18:00:00"):
    return {"xbrl": f"https://nsearchives.nseindia.com/corporate/xbrl/{name}", "symbol": "ABC",
            "broadcast_Date": broadcast, "type_Sub": "Original"}


class Exchange:
    def __init__(self, home, listed, bodies=None):
        self.home, self.listed, self.bodies, self.urls = home, listed, bodies or {}, []

    def request(self, url, referer):
        self.urls.append(url)
        if "integrated-filing-results" in url:
            rows = self.listed if "index=equities" in url else []
            return json.dumps({"data": rows, "totalCount": len(rows)}).encode()
        body = self.bodies.get(url.rsplit("/", 1)[1], XML + b"<!--" + url.encode() + b"-->")
        if isinstance(body, Exception):
            raise body
        return body


def everything(home, hashes, remote):
    return set(hashes)


@pytest.fixture
def stores(tmp_path):
    db, eq = tmp_path / "results.db", tmp_path / "eq.db"
    with closing(sqlite3.connect(db)) as con, con:
        con.executescript(xbrl.SCHEMA)
        con.execute("CREATE TABLE filings_isin (file TEXT PRIMARY KEY, isin_filed TEXT, isin TEXT, method TEXT, "
                    "same_issuer INTEGER, as_of TEXT, resolved_at TEXT)")
    with closing(sqlite3.connect(eq)) as con, con:
        con.execute("CREATE TABLE symbol_isin_history (exchange, symbol, isin, first_date, last_date)")
        con.execute("INSERT INTO symbol_isin_history VALUES ('NSE','ABC','INE000A01011','2020-01-01','2026-12-24')")
        con.execute("CREATE TABLE security_master (isin)")
    return db, eq, tmp_path / "home"


def count(db, table):
    with closing(sqlite3.connect(db)) as con:
        return con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_new_and_revised_files_are_added_once_and_can_be_undone(stores):
    db, eq, home = stores
    first = dr.ingest(db, eq, home, Exchange(home, [entry("INTEGRATED_1.xml")]), TODAY, upload=everything)
    assert first["complete"] and first["added"] == ["INTEGRATED_1.xml"] and first["from"] == str(dr.FIRST_FROM)
    with closing(sqlite3.connect(db)) as con:
        row = con.execute("SELECT symbol, period_end, dissem_ts, status FROM filings").fetchone()
        assert row == ("ABC", "2026-09-30", "2026-12-28T18:00:00", "ok")
        assert con.execute("SELECT isin, method FROM filings_isin").fetchone() == ("INE000A01011", "nse_symbol")
    exchange = Exchange(home, [entry("INTEGRATED_1.xml"), entry("INTEGRATED_2.xml", None)])
    second = dr.ingest(db, eq, home, exchange, TODAY + dt.timedelta(days=1), upload=everything)
    assert second["added"] == ["INTEGRATED_2.xml"] and second["held_before"] == 1
    assert second["from"] == str(TODAY - dt.timedelta(days=dr.OVERLAP_DAYS))
    assert sum(u.endswith("INTEGRATED_1.xml") for u in exchange.urls) == 0
    receipt = sorted((home / "receipts").glob("*.json"))[-1]
    assert dr.data_through(home) == second["to"]
    assert dr.undo(db, receipt) == 1
    assert count(db, "filings") == 1 and count(db, "filings_isin") == 1 and dr.data_through(home) == first["to"]


def test_unreadable_unconfirmed_and_refused_files_are_named_and_not_added(stores):
    db, eq, home = stores
    bad = b"<html>not xbrl</html>"
    exchange = Exchange(home, [entry("A.xml"), entry("B.xml"), entry("C.xml")],
                        {"B.xml": bad, "C.xml": OSError("timeout")})
    receipt = dr.ingest(db, eq, home, exchange, TODAY, upload=everything)
    assert receipt["added"] == ["A.xml"] and not receipt["complete"] and set(receipt["missing"]) == {"B.xml", "C.xml"}
    assert dr.window_start(home) == dr.FIRST_FROM and dr.data_through(home) is None
    nothing = dr.ingest(db, eq, home, Exchange(home, [entry("D.xml")]), TODAY, upload=lambda *a: set())
    assert nothing["added"] == [] and "Drive" in nothing["missing"]["D.xml"] and count(db, "filings") == 1
    with pytest.raises(PermissionError):
        dr.ingest(db, eq, home, Exchange(home, [entry("E.xml")], {"E.xml": PermissionError("403")}), TODAY,
                  upload=everything)
    with pytest.raises(ValueError, match="odd file link"):
        dr.listed(Exchange(home, [{"xbrl": "https://elsewhere.example/x.xml"}]), home, TODAY, TODAY)


def test_a_failed_insert_leaves_nothing(stores):
    db, eq, _ = stores
    row, facts = xbrl.filing_row("A.xml", xbrl.integrated_meta(entry("A.xml")), __import__("io").BytesIO(XML))
    wrong = (("B.xml", *row[1:20], 99, *row[21:]), facts)
    with pytest.raises(ValueError, match="readback"):
        dr.append(db, [(row, facts), wrong], ({}, {}, set()))
    assert count(db, "filings") == 0 and count(db, "facts") == 0


def test_one_copy_and_one_listing_confirm_drive(tmp_path):
    home = tmp_path
    good, other = originals.preserve(home, b"one"), originals.preserve(home, b"two")
    calls = []

    def run(args, **kwargs):
        calls.append(args[1])
        listing = [{"Name": good, "Hashes": {"md5": __import__("hashlib").md5(b"one").hexdigest()}},
                   {"Name": other, "Hashes": {"md5": "0" * 32}}]
        return subprocess.CompletedProcess(args, 0, json.dumps(listing).encode())

    assert dr.confirm(home, [good, other], "remote:x", run=run) == {good}
    assert calls == ["copy", "lsjson"]
    assert dr.confirm(home, [good], "remote:x", run=run) == {good} and len(calls) == 2  # already confirmed


def test_stale_data_is_refused():
    freshness.require_fresh("x", "2026-12-28", EVENING)  # one session behind is allowed
    with pytest.raises(freshness.Stale, match="2 sessions behind"):
        freshness.require_fresh("x", "2026-12-24", EVENING)
    with pytest.raises(freshness.Stale, match="no data-through"):
        freshness.require_fresh("x", None, EVENING)
    with pytest.raises(freshness.Stale, match="calendar ends"):
        freshness.require_fresh("x", "2027-12-31", dt.datetime(2028, 1, 3, 22))


def test_release_table_reader_refuses_a_stale_table(tmp_path):
    path = tmp_path / "first_release.csv.gz"
    fr.write_csv_gz([], path)
    assert fr.load_table(path) == {}  # past quarters: no date asked
    with pytest.raises(freshness.Stale):
        fr.load_table(path, fresh_at=EVENING)
    (tmp_path / "summary.json").write_text(json.dumps({"data_through": "2026-12-28"}))
    assert fr.load_table(path, fresh_at=EVENING) == {}


def test_data_through_stops_at_the_first_missing_receipt(tmp_path):
    now, last = dt.datetime(2026, 12, 29, 22), dt.date(2026, 12, 29)
    for feed in pt.FEEDS:
        for day in ("2026-12-23", "2026-12-24", "2026-12-29"):
            (tmp_path / "receipts" / feed).mkdir(parents=True, exist_ok=True)
            (tmp_path / "receipts" / feed / f"{day}.json").write_text(
                json.dumps({"feed": feed, "session": day, "checks": "passed"}))
    through, why = pt.data_through(tmp_path, now, last)
    assert through == dt.date(2026, 12, 24) and why.startswith("2026-12-28: missing")


def side_file(path, through="2026-12-28"):
    with duckdb.connect(str(path)) as con:
        con.execute("CREATE TABLE meta AS SELECT ?::VARCHAR info",
                    [json.dumps({"anchor": "2026-12-01", "data_through": through})])
        con.execute("CREATE TABLE px_daily (date DATE, isin VARCHAR, entity_id VARCHAR, tr_close DOUBLE)")
        con.execute("INSERT INTO px_daily VALUES ('2026-12-24','INE000A01011','E',50),"
                    "('2026-12-28','INE000A01029','E',55)")  # the face value changed between the two days
        con.execute("CREATE TABLE index_tri (index_name VARCHAR, date DATE, tri DOUBLE)")
        con.execute("INSERT INTO index_tri VALUES ('NIFTY 500','2026-12-24',1000)")


def test_price_export_for_the_scorer(tmp_path):
    side, out = tmp_path / "tail.duckdb", tmp_path / "prices.csv"
    side_file(side)
    start, end = dt.date(2026, 12, 24), dt.date(2026, 12, 28)
    pt.export_prices(side, start, end, out, ids={"INE000A01011"}, now=EVENING)
    rows = list(csv.reader(out.open()))
    assert rows == [["date", "id", "close"], ["2026-12-24", "INE000A01011", "50.0"],
                    ["2026-12-28", "INE000A01011", "55.0"], ["2026-12-24", "NIFTY 500", "1000.0"]]
    with pytest.raises(freshness.Stale, match="only through"):
        pt.export_prices(side, start, TODAY, out, now=EVENING)
    with pytest.raises(freshness.Stale, match="behind"):
        pt.export_prices(side, start, end, out, now=dt.datetime(2027, 1, 8, 22))


def test_bse_actions_window_and_shape(tmp_path):
    folder, home = tmp_path / "corpact", tmp_path / "home"
    assert jd.actions_window(folder, TODAY) == (jd.ACTIONS_FROM, TODAY)

    class Bse:
        def __init__(self, body):
            self.home, self.body = home, body

        def request(self, url, referer):
            assert "Fdate=20261223" in url and "TDate=20261229" in url
            return self.body

    assert jd.bse_actions(Bse(b'[{"scrip_code": 1, "Purpose": "Dividend - Rs. - 1.0"}]'), folder, TODAY) == 1
    assert [p.name for p in folder.iterdir()] == ["daily_2026-12-23_2026-12-29.json"]
    assert jd.actions_window(folder, TODAY)[0] == jd.ACTIONS_FROM  # never before the last hand fetch
    (folder / "daily_2027-01-10_2027-01-20.json").write_text("[]")
    assert jd.actions_window(folder, dt.date(2027, 1, 22))[0] == dt.date(2027, 1, 13)
    with pytest.raises(ValueError, match="unexpected reply"):
        jd.bse_actions(Bse(b'{"Message": "no"}'), tmp_path / "other", TODAY)


def test_a_failed_step_is_named_and_stops_what_needs_it(tmp_path):
    ran, told = [], []

    def execute(command, log: Path):
        ran.append(log.stem)
        return (1, "boom") if log.stem == "results_filings" else (0, "ok")

    code = jd.run(tmp_path, execute=execute, report=lambda *a: told.append(a), now=EVENING)
    assert code == 1 and ran == ["results_filings", "bse_actions", "price_side_file"]
    last = json.loads((tmp_path / "last.json").read_bytes())
    assert last["failed"] == ["results_filings", "release_table", "results_calendar"]
    assert told == [("failed", last["failed"], "results_filings: boom")]
    assert jd.run(tmp_path, execute=lambda c, log: (0, "ok"), report=lambda *a: None, now=EVENING) == 0


def test_an_issuer_mismatch_is_held_flagged_and_does_not_stop_the_run(stores):
    db, eq, home = stores
    body = XML.replace(b"</x:xbrl>", b'<in:ISIN contextRef="OneD">INE999Z01019</in:ISIN></x:xbrl>')
    receipt = dr.ingest(db, eq, home, Exchange(home, [entry("A.xml")], {"A.xml": body}), TODAY, upload=everything)
    assert receipt["complete"] and receipt["added"] == ["A.xml"] and set(receipt["flagged"]) == {"A.xml"}
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("SELECT isin, same_issuer FROM filings_isin").fetchone() == ("INE000A01011", 0)


def test_a_held_issuer_mismatch_counts_for_the_trading_company(stores):
    from reality_engine.scripts import build_first_release as bfr
    db, eq, home = stores
    body = XML.replace(b"</x:xbrl>", b'<in:ISIN contextRef="OneD">INE888A01015</in:ISIN></x:xbrl>')
    dr.ingest(db, eq, home, Exchange(home, [entry("A.xml")], {"A.xml": body}), TODAY, upload=everything)

    class ByIsin:
        def resolve(self, isin=None, **_):
            return isin, isin, "resolved"

    with closing(sqlite3.connect(db)) as results, closing(sqlite3.connect(":memory:")) as other:
        other.execute("CREATE TABLE board_meetings (isin, symbol, meeting_date, purpose, description)")
        assert results.execute("SELECT isin FROM filings").fetchone() == ("INE888A01015",)
        found, _ = bfr._load_filings_and_expected(other, ByIsin(), Counter(), results=results)
    assert list(found) == ["INE000A01011"]


def test_append_upgrades_legacy_facts_and_keeps_both_split_keys(stores):
    db, eq, home = stores
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("ALTER TABLE facts DROP COLUMN suspect")
    with closing(sqlite3.connect(eq)) as con, con:
        con.execute("INSERT INTO symbol_isin_history VALUES ('NSE','ABC','INE000A01029','2027-01-01','2027-01-10')")
    receipt = dr.ingest(db, eq, home, Exchange(home, [entry("SPLIT.xml")]), TODAY, upload=everything)
    assert receipt["added"] == ["SPLIT.xml"]
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("SELECT isin, isin_at_date FROM filings_isin").fetchone() == (
            "INE000A01029", "INE000A01011")
        assert con.execute("SELECT DISTINCT suspect FROM facts").fetchall() == [(0,)]
