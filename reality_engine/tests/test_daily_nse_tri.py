"""Tests for the daily official NSE TRI feed (`nse_tri`). No network or live store access."""

import datetime as dt
import json
import sqlite3
from contextlib import closing

import pytest

from reality_engine.scripts import daily_checks as checks
from reality_engine.scripts import daily_ingest as runner
from reality_engine.scripts import daily_originals as raw
from reality_engine.scripts import daily_store as store
from reality_engine.scripts.fetch_index_tri import DDL as TRI
from reality_engine.scripts.load_market_raw import DDL

DAY = dt.date(2026, 12, 22)
PRIOR = dt.date(2026, 12, 21)
NSE_NAMES = ("NIFTY SMALLCAP 250", "NIFTY MIDCAP 150", "NIFTY 50", "NIFTY 500")


def tri_payload(days_values: dict[str, dict[str, object]]) -> bytes:
    """Build {index_name: [{"Date": "22 Dec 2026", "TotalReturnsIndex": "38,444.96"}]}."""
    out = {}
    for name in NSE_NAMES:
        rows = []
        for day_iso, val in days_values.items():
            if isinstance(val, dict):
                v = val.get(name)
                if v is None:
                    continue
            else:
                v = val
            d = dt.date.fromisoformat(day_iso)
            rows.append({"Date": d.strftime("%d %b %Y"), "TotalReturnsIndex": v})
        out[name] = rows
    return json.dumps(out).encode("utf-8")


@pytest.fixture(autouse=True)
def no_latest_filings(monkeypatch):
    monkeypatch.setattr(runner, "LATEST_FILINGS", False)


@pytest.fixture
def tri_db(tmp_path):
    path = tmp_path / "scratch.sqlite"
    with closing(sqlite3.connect(path)) as con, con:
        con.executescript(DDL + TRI)
    return path


def _seed_sessions(path, sessions):
    with closing(sqlite3.connect(path)) as con, con:
        for d in sessions:
            con.execute(
                "INSERT INTO mkt_nse_index_daily(date, index_name, close) VALUES (?, 'Nifty 50', 24000.0)",
                (d,),
            )


def test_nse_tri_registered_and_removed_from_partly():
    assert "nse_tri" in checks.SOURCES
    assert "nse_tri" in checks.TABLES
    assert "index_tri" not in checks.PARTLY.get("bse_benchmarks", {})
    assert "149 of 152" in checks.PARTLY["bse_benchmarks"]["mkt_bse_index_daily"]


def test_preloaded_tri_requires_proof_and_one_window_can_prove_both_days(tri_db, tmp_path, monkeypatch):
    """A feed enabled between the evening run and a holiday check has no daily receipts yet."""
    monkeypatch.setattr(runner, "SOURCES", {"nse_tri": ("nse_tri",)})
    monkeypatch.setattr(raw, "pending_summary", lambda *_: {"pending": 0})
    monkeypatch.setattr(raw, "sync", lambda *_: {})
    first, last = dt.date(2027, 1, 21), dt.date(2027, 1, 22)
    calendar = (dt.date(2027, 1, 20), first, last)
    now = dt.datetime(2027, 1, 23, 8)
    _seed_sessions(tri_db, [str(first), str(last)])
    stamp = "2027-01-22T18:45:00"
    with closing(sqlite3.connect(tri_db)) as con, con:
        con.executemany(
            "INSERT INTO index_tri VALUES (?, ?, ?, NULL, 'niftyindices.com', 'official', ?)",
            [(n, str(d), v, stamp) for n in NSE_NAMES for d, v in [(first, 100), (last, 101)]],
        )
    status = runner.look(now, tri_db, tmp_path, calendar)
    assert not status["success"]
    assert not (tmp_path / "receipts").exists()
    why = " ".join(runner.open_text(status))
    assert "receipt missing" in why and "4 rows held" in why and "not stored" not in why
    assert str(first) in why and str(last) in why

    def latest_only(key, day):
        assert key == "nse_tri" and day == last
        return tri_payload({str(first): 100, str(last): 101})

    assert runner.evening(now, tri_db, tmp_path, latest_only, lambda *_: True, "fake:r", calendar=calendar) == 0
    assert runner.look(now, tri_db, tmp_path, calendar)["success"]
    with closing(sqlite3.connect(tri_db)) as con:
        assert con.execute("SELECT count(*) FROM index_tri WHERE fetched_at=?", (stamp,)).fetchone() == (8,)
        assert all(store.verified(con, tmp_path, "nse_tri", day) for day in (first, last))
    (original,) = (tmp_path / "objects").iterdir()
    original.write_bytes(b"damaged")
    status = runner.look(now, tri_db, tmp_path, calendar)
    assert not status["success"] and status["behind"] == {"nse_tri": [str(first), str(last)]}
    assert "original" in " ".join(runner.open_text(status))


def test_short_window_needs_its_own_fetch_even_with_four_rows_held(tri_db, tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "SOURCES", {"nse_tri": ("nse_tri",)})
    monkeypatch.setattr(raw, "pending_summary", lambda *_: {"pending": 0})
    monkeypatch.setattr(raw, "sync", lambda *_: {})
    calendar = (dt.date(2026, 12, 18), PRIOR, DAY)
    _seed_sessions(tri_db, [str(d) for d in calendar])
    with closing(sqlite3.connect(tri_db)) as con, con:
        con.executemany(
            "INSERT INTO index_tri VALUES (?, ?, 80, NULL, 'niftyindices.com', 'official', 'old')",
            [(n, str(calendar[0])) for n in NSE_NAMES],
        )
    calls = []

    def fetch(key, day):
        calls.append(day)
        if day == DAY:
            return tri_payload({str(PRIOR): 90, str(DAY): 91})
        return tri_payload({str(calendar[0]): 80, str(PRIOR): 90})

    now = dt.datetime.combine(DAY, dt.time(20))
    assert runner.evening(now, tri_db, tmp_path, fetch, lambda *_: True, "fake:r", calendar=calendar) == 0
    assert calls == [DAY, PRIOR]


def test_tri_refresh_conflict_cannot_certify_disagreeing_rows(tri_db, tmp_path):
    body = tri_payload({str(DAY): 100})
    store.ingest(tri_db, tmp_path, "nse_tri", DAY, PRIOR, lambda *_: body)
    receipt = tmp_path / "receipts" / "nse_tri" / f"{DAY}.json"
    before = receipt.read_bytes()
    with pytest.raises(ValueError, match="conflict"):
        store.ingest(tri_db, tmp_path, "nse_tri", DAY, PRIOR, lambda *_: tri_payload({str(DAY): 101}), refresh=True)
    assert receipt.read_bytes() == before
    assert store.open_items(tmp_path, "nse_tri", DAY) and store.open_conflicts(tmp_path)


def test_nse_tri_decoder_checks_all_four_and_validates():
    body = tri_payload(
        {
            "2026-12-22": {
                "NIFTY SMALLCAP 250": "22,859.95",
                "NIFTY MIDCAP 150": "28,536.82",
                "NIFTY 50": "38,444.96",
                "NIFTY 500": "38,102.76",
            }
        }
    )
    rows = checks.nse_tri(body, DAY, at="2026-12-22T20:00:00")
    assert len(rows) == 4
    by_name = {r[0]: r for r in rows}
    assert by_name["NIFTY 50"] == (
        "NIFTY 50", "2026-12-22", 38444.96, None, "niftyindices.com", "official", "2026-12-22T20:00:00"
    )
    assert by_name["NIFTY SMALLCAP 250"][2] == 22859.95

    # Missing one index on day raises naming it
    short = tri_payload({"2026-12-22": {"NIFTY 50": "1", "NIFTY 500": "2", "NIFTY MIDCAP 150": "3"}})
    with pytest.raises(ValueError, match="NIFTY SMALLCAP 250"):
        checks.nse_tri(short, DAY, at="2026-12-22T20:00:00")

    # Dash value is not silently accepted for day
    dash = tri_payload({
        "2026-12-22": {
            "NIFTY SMALLCAP 250": "-",
            "NIFTY MIDCAP 150": "2",
            "NIFTY 50": "3",
            "NIFTY 500": "4",
        }
    })
    with pytest.raises(ValueError, match="NIFTY SMALLCAP 250"):
        checks.nse_tri(dash, DAY, at="2026-12-22T20:00:00")

    # Non-positive value rejected
    bad = tri_payload({
        "2026-12-22": {
            "NIFTY SMALLCAP 250": "0",
            "NIFTY MIDCAP 150": "2",
            "NIFTY 50": "3",
            "NIFTY 500": "4",
        }
    })
    with pytest.raises(ValueError):
        checks.nse_tri(bad, DAY, at="2026-12-22T20:00:00")

    # Missing key in payload JSON rejected
    incomplete_json = json.dumps({"NIFTY 50": []}).encode()
    with pytest.raises(ValueError):
        checks.nse_tri(incomplete_json, DAY, at="2026-12-22T20:00:00")


def test_ingest_fills_10_session_window_and_preserves_fetched_at(tri_db, tmp_path):
    sessions = [f"2026-12-{d:02d}" for d in (8, 9, 10, 11, 14, 15, 16, 17, 18, 21, 22)]
    _seed_sessions(tri_db, sessions)
    # Pre-seed 2026-12-21 with an older timestamp; leave 2026-12-18 (within last 10) missing
    with closing(sqlite3.connect(tri_db)) as con, con:
        for name in NSE_NAMES:
            con.execute(
                "INSERT INTO index_tri VALUES (?, '2026-12-21', 100.5, NULL, 'niftyindices.com', 'official', '2026-12-21T20:01:00')",
                (name,),
            )
    values = {d: 100.5 for d in sessions}
    body = tri_payload(values)
    added = store.ingest(tri_db, tmp_path, "nse_tri", DAY, PRIOR, lambda *_: body)
    # Last 10 sessions = 9..22 (10 sessions); 21 already held (4 rows), 9 sessions * 4 = 36 rows inserted
    assert added == 36
    with closing(sqlite3.connect(tri_db)) as con:
        # Held 2026-12-21 kept its original timestamp
        ts = con.execute(
            "SELECT fetched_at FROM index_tri WHERE index_name='NIFTY 50' AND date='2026-12-21'"
        ).fetchone()[0]
        assert ts == "2026-12-21T20:01:00"
        # Oldest outside 10-session window (2026-12-08) not backfilled by 10-session window
        outside = con.execute("SELECT count(*) FROM index_tri WHERE date='2026-12-08'").fetchone()[0]
        assert outside == 0
        # Inside 10-session window (2026-12-09..22) complete
        inside = con.execute("SELECT count(*) FROM index_tri WHERE date>='2026-12-09'").fetchone()[0]
        assert inside == 40
        assert store.verified(con, tmp_path, "nse_tri", DAY)

    # Re-run on same day adds 0 and does not conflict on fetched_at
    assert store.ingest(tri_db, tmp_path, "nse_tri", DAY, PRIOR, lambda *_: body, refresh=True) == 0


def test_ingest_conflict_stops_without_overwrite(tri_db, tmp_path):
    _seed_sessions(tri_db, ["2026-12-21", "2026-12-22"])
    with closing(sqlite3.connect(tri_db)) as con, con:
        con.execute(
            "INSERT INTO index_tri VALUES ('NIFTY 50', '2026-12-21', 100.0, NULL, 'niftyindices.com', 'official', '2026-12-21T20:00:00')"
        )
    body = tri_payload({"2026-12-21": 999.0, "2026-12-22": 101.0})
    with pytest.raises(ValueError, match="conflict"):
        store.ingest(tri_db, tmp_path, "nse_tri", DAY, PRIOR, lambda *_: body)
    with closing(sqlite3.connect(tri_db)) as con:
        # Original held value unchanged; 2026-12-22 not written either
        assert con.execute(
            "SELECT tri FROM index_tri WHERE index_name='NIFTY 50' AND date='2026-12-21'"
        ).fetchone() == (100.0,)
        assert con.execute("SELECT count(*) FROM index_tri WHERE date='2026-12-22'").fetchone()[0] == 0
    assert (tmp_path / "conflicts" / "nse_tri" / f"{DAY}.json").exists()


def test_window_short_value_is_named_not_silent(tri_db, tmp_path):
    _seed_sessions(tri_db, ["2026-12-18", "2026-12-21", "2026-12-22"])
    body = tri_payload({
        "2026-12-18": {"NIFTY 50": "10", "NIFTY 500": "20", "NIFTY MIDCAP 150": "30"},  # missing SMALLCAP 250
        "2026-12-21": "50",
        "2026-12-22": "60",
    })
    store.ingest(tri_db, tmp_path, "nse_tri", DAY, PRIOR, lambda *_: body)
    receipt = json.loads((tmp_path / "receipts" / "nse_tri" / f"{DAY}.json").read_bytes())
    assert receipt["complete"] is False
    assert "2026-12-18:NIFTY SMALLCAP 250" in receipt["missing_names"]
    open_info = store.open_items(tmp_path, "nse_tri", DAY)
    assert "2026-12-18:NIFTY SMALLCAP 250" in open_info["missing_names"]
    text = " ".join(runner.open_text({"incomplete": {f"nse_tri/{DAY}": open_info}}))
    assert "2026-12-18:NIFTY SMALLCAP 250" in text


def test_exchange_nifty_tri_posts_and_stops_on_refusal(tmp_path, monkeypatch):
    calls = []

    class FakeResp:
        def __init__(self, status_code, content):
            self.status_code = status_code
            self.content = content
            self.headers = {}

    class FakeSession:
        def get(self, url, **kw):
            calls.append(("GET", url))
            return FakeResp(200, b"ok")

        def request(self, method, url, **kw):
            calls.append((method, url, kw.get("data")))
            return FakeResp(200, json.dumps([{"Date": "22 Dec 2026", "TotalReturnsIndex": "100.0"}]).encode())

    monkeypatch.setattr(raw.time, "sleep", lambda *_: None)
    ex = raw.Exchange(tmp_path, DAY)
    ex.session = FakeSession()
    body = ex.fetch("nse_tri", DAY)
    parsed = json.loads(body)
    assert set(parsed) == set(NSE_NAMES)
    assert calls[0] == ("GET", "https://niftyindices.com/reports/historical-data")
    assert len(calls) == 5  # 1 warmup + 4 indices
    assert "getTotalReturnIndexString" in calls[1][1]
    assert "22-Dec-2026" in calls[1][2]

    # Refusal (403) stops immediately and writes marker
    class RefusingSession(FakeSession):
        def request(self, method, url, **kw):
            return FakeResp(403, b"forbidden")

    ex2 = raw.Exchange(tmp_path, DAY)
    ex2.session = RefusingSession()
    with pytest.raises(PermissionError, match="niftyindices.com"):
        ex2.fetch("nse_tri", DAY)
    assert (tmp_path / "refusals" / f"{DAY}-niftyindices.com").exists()


def test_evening_refreshes_nse_tri_when_prior_window_day_missing(tri_db, tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "SOURCES", {"nse_tri": ("nse_tri",)})
    monkeypatch.setattr(raw, "upload", lambda *_: None)
    _seed_sessions(tri_db, ["2026-12-18", "2026-12-21", "2026-12-22"])
    cal = (dt.date(2026, 12, 22), dt.date(2026, 12, 23))
    # Initial run on 22nd succeeds
    _seed_sessions(tri_db, ["2026-12-23"])
    body_23 = tri_payload({"2026-12-18": "10", "2026-12-21": "20", "2026-12-22": "30", "2026-12-23": "40"})
    store.ingest(tri_db, tmp_path, "nse_tri", dt.date(2026, 12, 23), DAY, lambda *_: body_23)
    # Simulate a missing row on 2026-12-18
    with closing(sqlite3.connect(tri_db)) as con, con:
        con.execute("DELETE FROM index_tri WHERE date='2026-12-18' AND index_name='NIFTY 50'")
    monkeypatch.setattr(raw, "sync", lambda *_: {"pending": 0, "pending_bytes": 0, "confirmed": 0})
    runner.evening(
        dt.datetime(2026, 12, 23, 20),
        tri_db,
        tmp_path,
        lambda *_: body_23,
        lambda *_: True,
        "fake:r",
        calendar=cal,
    )
    with closing(sqlite3.connect(tri_db)) as con:
        row = con.execute(
            "SELECT tri FROM index_tri WHERE date='2026-12-18' AND index_name='NIFTY 50'"
        ).fetchone()
        assert row == (10.0,)


@pytest.mark.parametrize("hangs", [False, True])
def test_slow_tri_site_never_passes_a_step_deadline_and_later_work_runs(tri_db, tmp_path, monkeypatch, hangs):
    """The watchdog kills the worker at the last published deadline: one is published per request (T-266)."""
    clock, deadline, over, windows = [0.0], [float("inf")], [], []

    def step(name, seconds=90):
        deadline[0] = clock[0] + seconds

    def pass_time(seconds):
        clock[0] += seconds
        if clock[0] > deadline[0]:
            over.append((clock[0], deadline[0]))

    class SlowSession:
        def answer(self, timeout, content):
            windows.append((timeout, deadline[0] - clock[0]))
            pass_time(timeout if hangs and content != b"ok" else timeout - 1)
            if hangs and content != b"ok":
                raise TimeoutError("slow site")
            reply = type("Reply", (), {})()
            reply.status_code, reply.content, reply.headers = 200, content, {}
            return reply

        def get(self, url, **kw):
            return self.answer(kw["timeout"], b"ok")

        def request(self, method, url, **kw):
            return self.answer(kw["timeout"], json.dumps([{"Date": "22 Dec 2026", "TotalReturnsIndex": "1"}]).encode())

    monkeypatch.setattr(raw, "step", step)
    monkeypatch.setattr(store, "step", step)
    monkeypatch.setattr(raw.time, "sleep", pass_time)
    monkeypatch.setattr(runner, "SOURCES", {"nse_tri": ("nse_tri",), "volume": ("volume",)})
    later, synced, real = [], [], runner.ingest

    def ingest(db, home, feed, *args, **kw):
        if feed == "volume":
            later.append(feed)
            return 0
        return real(db, home, feed, *args, **kw)

    monkeypatch.setattr(runner, "ingest", ingest)
    monkeypatch.setattr(raw, "sync", lambda *_: synced.append(1) or {"pending": 0, "pending_bytes": 0, "confirmed": 0})
    _seed_sessions(tri_db, ["2026-12-21", "2026-12-22"])
    exchange = raw.Exchange(tmp_path, DAY)
    exchange.session = SlowSession()
    runner.evening(
        dt.datetime(2026, 12, 22, 20), tri_db, tmp_path, exchange.fetch, lambda *_: True, "fake:r",
        calendar=(PRIOR, DAY),
    )
    assert windows and all(timeout < left for timeout, left in windows)
    assert not over, "the watchdog would have killed the worker"
    assert later and synced


def test_nifty_tri_refusal_marker_stops_before_any_request(tmp_path):
    class NoCall:
        def __getattr__(self, name):
            raise AssertionError("asked a site that had refused")

    (tmp_path / "refusals").mkdir()
    (tmp_path / "refusals" / f"{DAY}-niftyindices.com").write_text("403")
    exchange = raw.Exchange(tmp_path, DAY)
    exchange.session = NoCall()
    with pytest.raises(PermissionError, match="stopped"):
        exchange.nifty_tri(DAY)
