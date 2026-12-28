"""Replay the daily safety review on tiny, disposable stores. No network or scheduled jobs."""

import csv
import datetime as dt
import io
import json
import os
import sqlite3
import subprocess
import sys
import zipfile
from contextlib import closing
from pathlib import Path

import pytest

from reality_engine.scripts import daily_checks as checks
from reality_engine.scripts import daily_guard as guard
from reality_engine.scripts import daily_ingest as runner
from reality_engine.scripts import daily_originals as raw
from reality_engine.scripts import daily_store as store
from reality_engine.scripts import load_latest_filings as filings
from reality_engine.scripts.fetch_index_tri import DDL as TRI
from reality_engine.scripts.load_market_raw import DDL

DAY = dt.date(2026, 12, 22)
PRIOR = dt.date(2026, 12, 21)
EVENING = dt.datetime(2026, 12, 22, 20)
VOLUME = "participant_volume"
TITLE = "Participant wise Trading Volume (no. of contracts) in Equity Derivatives as on "
FIELDS = "Client Type,Future Index Long,Future Index Short,Future Stock Long,Future Stock Short,Option Index Call Long,Option Index Put Long,Option Index Call Short,Option Index Put Short,Option Stock Call Long,Option Stock Put Long,Option Stock Call Short,Option Stock Put Short,Total Long Contracts,Total Short Contracts"
FULL = "SYMBOL,SERIES,DATE1,PREV_CLOSE,OPEN_PRICE,HIGH_PRICE,LOW_PRICE,LAST_PRICE,CLOSE_PRICE,AVG_PRICE,TTL_TRD_QNTY,TURNOVER_LACS,NO_OF_TRADES,DELIV_QTY,DELIV_PER"
UDIFF = "TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,XpryDt,FininstrmActlXpryDt,StrkPric,OptnTp,FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,LastPric,PrvsClsgPric,UndrlygPric,SttlmPric,OpnIntrst,ChngInOpnIntrst,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,SsnId,NewBrdLotQty,Rmks,Rsvd1,Rsvd2,Rsvd3,Rsvd4"


def volume(key, day):
    assert key == "volume"
    body = [TITLE + day.strftime("%b %d, %Y"), FIELDS]
    for who in ["Client", "DII", "FII", "Pro", "TOTAL"]:
        n = 4 if who == "TOTAL" else 1
        body.append(who + f",{n}" * 12 + f",{6 * n}" * 2)
    return "\n".join(body).encode()


def zipped(body):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as z:
        z.writestr("report", body)
    return stream.getvalue()


def cm(code, series, exchange="NSE"):
    return f"{DAY},{DAY},CM,{exchange},STK,{code},INE117A01022,S{code},{series},,,,,Security,10,11,9,10,10,10,,10,,,20,200,2,F1,1,,,,,"


def nse():
    full = [FULL]
    udiff = [UDIFF]
    mto = [
        "Security Wise Delivery Position - Compulsory Rolling Settlement",
        "10,MTO,22122026,0,0000050",
        "Trade Date <22-DEC-2026>,Settlement Type <N>",
        "Record Type,Sr No,Name of Security,Quantity Traded,Deliverable Quantity(gross across client level),% of Deliverable Quantity to Traded Quantity",
    ]
    for i in range(1, 51):
        series = "EQ" if i > 1 else "SM"
        full.append(f"S{i},{series},22-Dec-2026,10,10,11,9,10,10,10,20,0.00,2,10,50")
        udiff.append(cm(i, series))
        mto.append(f"20,{i},S{i},{series},20,10,50")
    return {"full": "\n".join(full).encode(), "cm": zipped("\n".join(udiff)), "mto": "\n".join(mto).encode()}


def index_file(names=("Nifty 50",), date="22/12/2026") -> bytes:
    head = "Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value,Points Change,Change(%),Volume,Turnover (Rs. Cr.),P/E,P/B,Div Yield"
    return "\n".join([head, *(f"{n},{date},99,101,98,100,1,1,10,50,21,3,1" for n in names), ""]).encode()


REAL_UPLOAD = raw.upload
_TMP_WRITE_ROOT = None


def _guard_tmp_writes(event, args):
    """Fail a test the moment it writes outside its temporary folder."""
    root = _TMP_WRITE_ROOT
    if root is None:
        return
    targets = []
    if event == "open":
        path, mode, flags = args
        writing = (isinstance(mode, str) and any(c in "wax+" for c in mode)) or bool(
            flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
        )
        if writing:
            targets = [path]
    elif event in ("os.rename", "os.replace"):
        targets = list(args[:2])
    elif event in ("os.mkdir", "os.remove", "os.rmdir"):
        targets = [args[0]] if args else []
    for target in targets:
        if not isinstance(target, (str, bytes, os.PathLike)):
            continue
        resolved = Path(os.fsdecode(target)).resolve()
        if resolved != root and root not in resolved.parents:
            raise AssertionError(f"test wrote outside its temporary folder: {resolved}")


sys.addaudithook(_guard_tmp_writes)


def confirm(home, path, remote):
    md5 = raw.hashlib.md5(path.read_bytes()).hexdigest()
    guard.atomic(home / "confirmed" / path.name, {"path": remote + "/" + path.name, "md5": md5})


@pytest.fixture(autouse=True)
def uploaded(tmp_path, monkeypatch):
    """No test reaches Drive or a live status/receipt path; writes stay inside tmp_path."""
    from reality_engine import config
    from reality_engine.scripts import patrol

    global _TMP_WRITE_ROOT
    monkeypatch.setattr(raw, "upload", confirm)
    monkeypatch.setattr(runner, "REMOTE", "fake:r")
    monkeypatch.setattr(runner, "HOME", tmp_path / "receipts-v1")
    monkeypatch.setattr(runner, "DB", tmp_path / "equity_intelligence.db")
    monkeypatch.setattr(runner, "LATEST_FILINGS", False)
    monkeypatch.setattr(config, "RAW_ROOT", tmp_path / "raw")
    monkeypatch.setitem(patrol.ROOT, "PC", tmp_path / "controller")
    real_run = subprocess.run

    def isolated_run(args, *a, **kw):
        command = [str(x) for x in args] if isinstance(args, (list, tuple)) else [str(args)]
        if "patrol.py" in " ".join(command) and "put" in command:
            row = json.loads(kw.get("input", b"{}"))
            checked = patrol.record("PC", row["job"]) | row
            patrol.check(checked)
            patrol.atomic(patrol.ROOT["PC"] / "status" / (checked["job"] + ".json"), patrol.encode(checked))
            return subprocess.CompletedProcess(args, 0)
        return real_run(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", isolated_run)
    _TMP_WRITE_ROOT = tmp_path.resolve()
    try:
        yield
    finally:
        _TMP_WRITE_ROOT = None


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "scratch.sqlite"
    with closing(sqlite3.connect(path)) as con:
        con.executescript(DDL + TRI)
    return path


def test_prices_cut_at_last_comma_missing_segment_duplicate_dates_and_total():
    files = nse()
    assert len(checks.nse(files, DAY)) == 50
    body = files["full"]
    for bad in (
        b"<html>",
        body[:-2],
        body[:155],
        body.rsplit(b"\n", 1)[0],
        body.replace(b"22-Dec", b"21-Dec"),
        body.replace(b"S2,EQ", b"S3,EQ"),
        body.replace(b",10,50", b",12,50"),
    ):
        with pytest.raises((ValueError, KeyError)):
            checks.nse(files | {"full": bad}, DAY)
    with pytest.raises(ValueError):
        checks.nse(files | {"mto": files["mto"].replace(b"0000050", b"0000051")}, DAY)
    with pytest.raises(zipfile.BadZipFile):
        checks.nse(files | {"cm": files["cm"][:-30]}, DAY)


def test_bse_requires_same_keys_and_volumes():
    body = UDIFF + "\n" + cm(1, "A", "BSE")
    delivery = (
        "DATE|SCRIP CODE|DELIVERY QTY|DELIVERY VAL|DAY'S VOLUME|DAY'S TURNOVER|DELV. PER.\n22122026|1|10|100|20|200|50"
    )
    files = {"bhav": body.encode(), "delivery": zipped(delivery)}
    assert [len(r) for r in checks.bse(files, DAY)] == [1, 1]
    for bad in (delivery.replace("|20|", "|21|"), delivery.replace("22122026", "21122026"), delivery[:-2]):
        with pytest.raises(ValueError):
            checks.bse(files | {"delivery": zipped(bad)}, DAY)
    with pytest.raises(ValueError):
        checks.bse(files | {"bhav": (body + "\n" + cm(2, "A", "BSE")).encode()}, DAY)


def test_bse_keeps_and_names_a_few_rows_with_an_average_outside_the_range():
    """24 Dec 2026, SYMBIOTEC: turnover by volume 1,645.88 under the day's low 1,709.90 refused 5,039 rows."""
    head = "DATE|SCRIP CODE|DELIVERY QTY|DELIVERY VAL|DAY'S VOLUME|DAY'S TURNOVER|DELV. PER."

    def day(values):
        bhav = [UDIFF] + [cm(i, "A", "BSE").replace(",20,200,", f",20,{v},") for i, v in enumerate(values, 1)]
        sent = [head] + [f"22122026|{i}|10|100|20|{v}|50" for i, v in enumerate(values, 1)]
        return {"bhav": "\n".join(bhav).encode(), "delivery": zipped("\n".join(sent))}

    odd = []
    prices, _ = checks.bse(day([200, 170, 200]), DAY, odd)
    assert len(prices) == 3 and prices[1][-2] == 170
    assert odd == [["2", "S2", 9.0, 11.0, 8.5]]
    for bad in ([200, 150], [200, 260], [170] * (checks.MAX_ODD_TRADES + 1)):
        with pytest.raises(ValueError, match="invalid BSE trades"):
            checks.bse(day(bad), DAY)
    files = day([200, 170])
    with pytest.raises(ValueError, match="totals"):
        checks.bse(files | {"delivery": day([200, 171])["delivery"]}, DAY)


def test_no_ambiguous_pages_or_truncated_deal_feeds_in_daily_path():
    for name in (
        "announcements",
        "nse_bulk",
        "nse_block",
        "bse_bulk",
        "bse_block",
        "results_fetch",
        "results_parse",
        "board_meetings",
        "nse_insider",
    ):
        with pytest.raises(SystemExit):
            runner.main(["--only", name])
    assert "nse_deals" in checks.SOURCES and "bse_deals" in checks.SOURCES
    assert "BSE insider trades (BSE RTAPITDataDownload CSV is header-only since 2023)" in checks.UNCOVERED
    for payload in (b"{}", b'{"Table":[]}', b'{"Table":[{},{}]}'):
        with pytest.raises((KeyError, ValueError)):
            checks.benchmarks({"SENSEX": payload}, DAY)


def test_cash_both_sides_same_session(tmp_path):
    rows = [
        {"category": name, "date": "22-Dec-2026", "buyValue": "10", "sellValue": "8", "netValue": "2"}
        for name in ("DII", "FII/FPI")
    ]
    nifty = (str(DAY), "Nifty 50", 0, 0, 0, 100, 1, 1)
    assert checks.cash({"cash": json.dumps(rows).encode()}, DAY, nifty)[0][-1] == "nse"
    for bad in (
        [],
        rows[:1],
        rows * 2,
        [rows[0], rows[1] | {"date": "21-Dec-2026"}],
        [rows[0], rows[1] | {"netValue": "0"}],
    ):
        with pytest.raises(ValueError):
            checks.cash({"cash": json.dumps(bad).encode()}, DAY, nifty)
    with pytest.raises(ValueError):
        store.fetch_files(tmp_path, "cash", DAY, lambda *_: b"{}", lambda _: None)


def test_history_never_rebuilt_and_missing_prior_stops_extension(db):
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("INSERT INTO index_tri VALUES('BSE Sensex','2026-12-18',12,10,'x','derived','y')")
        price = (str(DAY), "SENSEX", "SENSEX", 10, 11, 9, 11, 10)
        with pytest.raises(KeyError):
            store.extend(con, [price], DAY, PRIOR, "now")
        assert con.execute("SELECT tri FROM index_tri").fetchall() == [(12,)]
        con.execute("INSERT INTO index_tri VALUES('BSE Sensex','2026-12-21',12,10,'x','derived','y')")
        con.execute("INSERT INTO mkt_bse_index_daily(date,index_code,close) VALUES('2026-12-21','SENSEX',10)")
        with pytest.raises(ValueError):
            store.extend(con, [price], DAY, PRIOR, "now")
        con.execute("UPDATE mkt_bse_index_daily SET div_yield=1")
        assert store.extend(con, [price], DAY, PRIOR, "now")[0][2] == pytest.approx(13.2 * (1 + 0.008 / 365))


@pytest.mark.parametrize(
    "point", ["fetched", "preserved", "checked", "prepared", "inserted", "readback", "committed", "receipt"]
)
def test_kill_then_restart_at_each_boundary(point, db, tmp_path):
    script = """
import os,sys
from pathlib import Path
from reality_engine.tests.test_daily_ingest import store,volume,DAY,PRIOR,VOLUME
def stop(step):
    if step==sys.argv[2]:os._exit(9)
path=Path(sys.argv[1])
store.ingest(path,path.parent,VOLUME,DAY,PRIOR,volume,stop)
"""
    assert subprocess.run([sys.executable, "-B", "-c", script, str(db), point], timeout=15, check=False).returncode == 9
    committed = point in ("committed", "receipt")
    with closing(sqlite3.connect(db)) as con:
        assert len(store.rows(con, checks.TABLES[VOLUME][0], DAY)) == (5 if committed else 0)
        assert store.verified(con, tmp_path, VOLUME, DAY) == (point == "receipt")
    assert store.ingest(db, tmp_path, VOLUME, DAY, PRIOR, volume) == (0 if committed else 5)
    assert store.ingest(db, tmp_path, VOLUME, DAY, PRIOR, lambda *_: pytest.fail("re-fetched")) == 0


def test_conflict_preserves_row_and_blocks_entire_load(db, tmp_path):
    with closing(sqlite3.connect(db)) as con, con:
        con.execute(
            "INSERT INTO mkt_nse_participant(date,kind,client_type,fut_idx_long) VALUES(?, 'vol','FII',99)", (str(DAY),)
        )
    with pytest.raises(ValueError, match="conflicts"):
        store.ingest(db, tmp_path, VOLUME, DAY, PRIOR, volume)
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("SELECT fut_idx_long FROM mkt_nse_participant").fetchall() == [(99,)]
        assert not store.verified(con, tmp_path, VOLUME, DAY)
    assert json.loads((tmp_path / "conflicts" / VOLUME / f"{DAY}.json").read_text())[0]["held"][3] == 99


def test_calendar_special_sessions_holiday_and_old_pending():
    calendar = tuple(map(dt.date.fromisoformat, ["2026-11-06", "2026-11-08", "2026-12-19", "2026-12-22", "2026-12-28"]))
    assert [d for _, d in runner.due(dt.datetime(2026, 12, 26, 8), calendar)] == list(calendar[1:-1])
    assert runner.due(EVENING.replace(hour=18), calendar)[-1][1] == calendar[2]
    assert dt.date(2026, 12, 25) not in runner.SESSIONS


def test_failed_evening_two_more_evenings_and_partial_attempt(db, tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "SOURCES", {VOLUME: ("volume",)})
    calendar = (dt.date(2026, 11, 6), dt.date(2026, 11, 8), PRIOR, DAY)

    def evening(day, get=volume, only=None, patrol=True):
        now = dt.datetime.combine(day, dt.time(20))
        return runner.evening(now, db, tmp_path, get, lambda *_: patrol, "fake:r", only, calendar)

    def morning(day):
        return runner.look(dt.datetime.combine(day + dt.timedelta(days=1), dt.time(8)), db, tmp_path, calendar)

    assert morning(calendar[1])["missed"]
    assert evening(calendar[1], lambda *_: b"{}") == 1
    assert evening(PRIOR, lambda key, d: b"" if d == calendar[1] else volume(key, d)) == 1
    assert morning(PRIOR)["behind"] == {VOLUME: ["2026-11-08"]}
    failed = (tmp_path / "full.json").read_bytes()
    assert evening(PRIOR, only={VOLUME}) == 1
    assert (tmp_path / "full.json").read_bytes() == failed and not morning(PRIOR)["success"]
    assert evening(DAY, patrol=False) == 1 and morning(DAY)["missed"]
    assert evening(DAY) == 0 and not morning(DAY)["missed"] and not morning(DAY)["behind"]
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("DELETE FROM mkt_nse_participant WHERE date=? AND client_type='FII'", (str(DAY),))
    assert morning(DAY)["behind"] == {VOLUME: [str(DAY)]}
    assert evening(DAY) == 0 and not morning(DAY)["behind"]
    path = tmp_path / "objects" / raw.digest(volume("volume", DAY))
    path.rename(tmp_path / "moved")
    assert morning(DAY)["behind"] == {VOLUME: [str(DAY)]}
    assert evening(DAY) == 0 and not morning(DAY)["behind"]


@pytest.mark.parametrize("status", [403, 429])
def test_first_refusal_persists_across_retries(tmp_path, monkeypatch, status):
    exchange = raw.Exchange(tmp_path, DAY)
    calls = []

    def request(*args, **kw):
        calls.append(args)
        return type("Refused", (), {"status_code": status})

    monkeypatch.setattr(raw.requests.Session, "request", request)
    monkeypatch.setattr(raw.time, "sleep", lambda *_: None)
    with pytest.raises(PermissionError):
        exchange.fetch("full", DAY)
    with pytest.raises(PermissionError):
        raw.Exchange(tmp_path, DAY).fetch("indices", PRIOR)
    assert len(calls) == 1
    with pytest.raises(PermissionError):
        exchange.fetch("bhav", DAY)
    assert len(calls) == 2


def test_immutable_queue_bad_digest_and_same_size_edit(tmp_path, monkeypatch):
    remote = "scratch:isolated"
    path = tmp_path / "objects" / raw.preserve(tmp_path, b"old")
    raw.preserve(tmp_path, b"new")
    raw.preserve(tmp_path, b"x")
    assert len(raw.queue(tmp_path, remote)) == 3
    calls = []

    def rclone(*args):
        calls.append(args)
        return json.dumps({"Name": path.name, "Hashes": {"md5": "incorrect"}}).encode()

    monkeypatch.setattr(raw, "rclone", rclone)
    with pytest.raises(ValueError):
        REAL_UPLOAD(tmp_path, path, remote)
    assert "--immutable" in calls[0] and len(raw.queue(tmp_path, remote)) == 3
    raw.atomic(
        tmp_path / "confirmed" / path.name,
        {"path": remote + "/" + path.name, "md5": raw.hashlib.md5(b"old").hexdigest()},
    )
    assert len(raw.queue(tmp_path, remote)) == 2
    stamp = path.stat().st_mtime_ns
    path.write_bytes(b"bad")
    os.utime(path, ns=(stamp, stamp))
    assert path in raw.queue(tmp_path, remote)
    assert raw.sync(tmp_path, "", DAY)["pending"] == 3


def test_two_starts(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "HOME", tmp_path)
    with guard.lock(tmp_path / "run.lock"):
        assert runner.main([]) == 3


def test_guard_measures_grandchild_even_on_timeout_and_at_final_step(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    script = """import subprocess,sys,time
from reality_engine.scripts.daily_guard import step
subprocess.run([sys.executable,'-B','-c',"import sys;open(sys.argv[1],'wb').write(b'x'*500000)",sys.argv[1]],check=True)
if sys.argv[2]=='hang':
    step('internal',.15)
    time.sleep(5)
"""
    (tmp_path / "guard_probe.py").write_text(script)
    command = ["guard_probe", str(tmp_path / "out")]
    rc, written, why = guard.supervise([*command, "hang"])
    assert rc == 2 and written >= 500000 and "internal" in why
    rc, written, why = guard.supervise([*command, "exit"], budget=guard.HEADROOM + 250000)
    assert rc == 2 and written >= 250000 and why == "write limit"
    assert guard.supervise([*command, "hang"], seconds=0.05)[0] == 2


def test_manual_announcement_page_two_empty_duplicate_or_refused(monkeypatch):
    from types import SimpleNamespace

    from reality_engine.scripts import fetch_bse_announcements_daily as ann

    monkeypatch.setattr(ann.time, "sleep", lambda *_: None)

    def item(i):
        return {"NEWSID": str(i), "SCRIP_CD": 1, "DT_TM": str(DAY) + "T12:30:00"}

    first = {"Table": [item(i) for i in range(50)], "Table1": [{"ROWCNT": 51}]}

    def pages(second, status=200):
        replies = iter(
            [
                SimpleNamespace(status_code=200, json=lambda: first),
                SimpleNamespace(status_code=status, json=lambda: second),
            ]
        )
        return ann.day_rows(SimpleNamespace(get=lambda *a, **k: next(replies)), DAY)

    with pytest.raises(KeyError):
        pages({})
    with pytest.raises(RuntimeError):
        pages({}, 403)
    with pytest.raises(ValueError):
        pages(first | {"Table": [item(0)]})
    assert len(pages(first | {"Table": [item(50)]})) == 51


def test_empty_manual_tri_source_preserves_history(db):
    from reality_engine.scripts.fetch_index_tri import derive_bse

    with closing(sqlite3.connect(db)) as con:
        con.execute("INSERT INTO index_tri VALUES('BSE Sensex','2026-12-21',12,10,'x','derived','y')")
        con.commit()
        derive_bse(con)
        assert con.execute("SELECT tri FROM index_tri").fetchall() == [(12,)]


def test_reserved_crash_budget_and_attempts(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "HOME", tmp_path)
    budgets = []

    def fake(command, budget, *_):
        budgets.append(budget)
        guard.atomic(tmp_path / "full.json", {"success": False, "patrol": True})  # it finished, not good
        return 1, 123456, ""

    monkeypatch.setattr(guard, "supervise", fake)
    assert runner.main([]) == 1
    assert runner.main([]) == 1
    assert budgets == [guard.LIMIT, guard.LIMIT - 123456 - 8192]
    guard.atomic(tmp_path / f"{dt.date.today()}-meter.json", {"bytes": guard.LIMIT, "reserved": True})
    assert runner.main([]) == 2 and len(budgets) == 2


def test_closed_cash_message_and_dated_slash_index(monkeypatch):
    from reality_engine.scripts.fetch_fiidii_moneycontrol import decode_cash

    with pytest.raises(ValueError, match="truncated"):
        decode_cash(b"\x1a\x04\x0a\x00")
    body = b"Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value,Points Change,Change(%),Volume,Turnover (Rs. Cr.),P/E,P/B,Div Yield\nNifty 50,22/12/2026,99,101,98,100,1,1,10,50,21,3,1\n"
    monkeypatch.setattr(checks, "CORE_INDICES", frozenset({"Nifty 50"}))
    assert checks.indices(body, DAY)[0][:2] == (str(DAY), "Nifty 50")
    with pytest.raises(ValueError):
        checks.indices(body.replace(b"22/12", b"12/22"), DAY)


def test_no_cash_fetch_after_index_failure(tmp_path, db, monkeypatch):
    monkeypatch.setattr(runner, "SOURCES", {"nse_index": ("indices",), "cash": ("cash",)})
    calls = []

    def refused(source, day):
        calls.append(source)
        raise PermissionError(403)

    assert runner.evening(EVENING, db, tmp_path, refused, lambda *_: True, "fake:r", calendar=(PRIOR, DAY)) == 1
    assert calls == ["indices"]
    status = json.loads((tmp_path / "full.json").read_bytes())
    assert set(status["behind"]) == {"nse_index", "cash"}


def test_real_patrol_wire_format_without_status_write(monkeypatch):
    from reality_engine.scripts import patrol

    def put(args, **kwargs):
        row = json.loads(kwargs["input"])
        patrol.check(patrol.record("PC", row["job"]) | row)
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(subprocess, "run", put)
    assert runner.report("failed", {"behind": {"nse_full": [str(DAY)]}})
    assert runner.report("done", {"pending_bytes": 5_010_000_000, "warning": True})


def test_bse_turnover_below_one_rupee():
    quote = cm(1, "X", "BSE").replace(
        "10,11,9,10,10,10,,10,,,20,200,2", "0.89,0.89,0.89,0.89,0.89,0.89,,0.89,,,1,0.00,1"
    )
    body = (UDIFF + "\n" + quote).encode()
    delivery = (
        "DATE|SCRIP CODE|DELIVERY QTY|DELIVERY VAL|DAY'S VOLUME|DAY'S TURNOVER|DELV. PER.\n22122026|1|1|1|1|0|100"
    )
    assert checks.bse({"bhav": body, "delivery": zipped(delivery)}, DAY)[0][0][-2] == 0


def test_damaged_original_is_kept_apart_replaced_and_reported(db, tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "SOURCES", {VOLUME: ("volume",)})
    monkeypatch.setattr(runner.subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, 0))
    calendar = (PRIOR, DAY)
    assert runner.evening(EVENING, db, tmp_path, volume, lambda *_: True, "fake:r", None, calendar) == 0
    sha = raw.digest(volume("volume", DAY))
    target = tmp_path / "objects" / sha
    target.write_bytes(b"damaged bytes")
    assert raw.digest(target.read_bytes()) != sha
    morning = runner.look(dt.datetime(2026, 12, 23, 8), db, tmp_path, calendar)
    assert morning["behind"] == {VOLUME: [str(DAY)]}
    night = dt.datetime(2026, 12, 23, 20)
    assert runner.evening(night, db, tmp_path, volume, lambda *_: True, "fake:r", None, calendar) == 0
    status = json.loads((tmp_path / "full.json").read_bytes())
    assert status["success"] is True and status["repaired"] == [sha]
    assert raw.digest(target.read_bytes()) == sha
    kept = list((tmp_path / "objects" / "damaged").glob(sha + "-*"))
    assert len(kept) == 1 and kept[0].read_bytes() == b"damaged bytes"
    after = runner.look(dt.datetime(2026, 12, 24, 8), db, tmp_path, calendar)
    assert after["behind"] == {} and not after["missed"] and after["repaired"] == [sha]
    assert runner.report("done", after)


def test_pending_drive_files_shown_after_failed_run(tmp_path, monkeypatch):
    monkeypatch.setattr(runner.subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, 0))
    for n in range(11):
        raw.preserve(tmp_path, b"original %d" % n)
    guard.atomic(tmp_path / "full.json", {"success": False, "pending": 0})
    status = runner.look(dt.datetime(2026, 12, 23, 8), tmp_path / "empty.sqlite", tmp_path)
    assert status["missed"] is True
    assert status["pending"] == 11 and status["pending_bytes"] == sum(len(b"original %d" % n) for n in range(11))
    assert runner.report("failed", status)


def test_calendar_file_and_15_day_warning(tmp_path):
    assert runner.SESSIONS[0] == DAY and runner.SESSIONS[-1] == runner.THROUGH == dt.date(2027, 12, 31)
    closed = {dt.date(2027, *md) for md in ((1, 26), (3, 10), (3, 22), (3, 26), (4, 14), (4, 15), (4, 19), (5, 17), (6, 16))}
    year = [d for d in runner.SESSIONS if d.year == 2027]
    assert len(year) == 252 and not closed & set(year) and all(d.weekday() < 5 for d in year)
    assert dt.date(2027, 10, 29) in year  # Diwali: a holiday with a Muhurat session
    assert "nseindia.com" in runner.CALENDAR_SOURCE
    sqlite3.connect(tmp_path / "empty.sqlite").close()
    early = runner.look(dt.datetime(2027, 12, 15, 8), tmp_path / "empty.sqlite", tmp_path)
    assert "calendar_warning" not in early
    near = runner.look(dt.datetime(2027, 12, 16, 8), tmp_path / "empty.sqlite", tmp_path)
    assert near["calendar_warning"] == "exchange calendar ends 2027-12-31 (15 days)"
    assert near["calendar_ends"] == "2027-12-31" and near["calendar_expired"] is False


def test_partly_covered_tables_are_named(tmp_path):
    assert set(checks.PARTLY) == {"bse_benchmarks"}
    assert "149 of 152" in checks.PARTLY["bse_benchmarks"]["mkt_bse_index_daily"]
    assert "index_tri" not in checks.PARTLY["bse_benchmarks"] and "nse_tri" in checks.SOURCES
    assert "participant_volume" not in checks.PARTLY and "participant_oi" in checks.SOURCES
    sqlite3.connect(tmp_path / "empty.sqlite").close()
    status = runner.look(dt.datetime(2026, 12, 23, 8), tmp_path / "empty.sqlite", tmp_path)
    assert status["partly covered"] == checks.PARTLY


def test_traded_close_reads_fed_nse_table_first_and_keeps_units():
    from reality_engine.query.v4 import execute

    con = sqlite3.connect(":memory:")
    con.executescript(
        """
        CREATE TABLE mkt_nse_full_daily(date TEXT, symbol TEXT, series TEXT, close REAL,
                                        deliverable_qty INTEGER, delivery_pct REAL);
        CREATE TABLE symbol_isin_history(exchange TEXT, symbol TEXT, isin TEXT,
                                         first_date TEXT, last_date TEXT);
        CREATE TABLE mkt_bse_eq_daily(date TEXT, sc_code TEXT, isin TEXT, symbol TEXT, close REAL);
        CREATE TABLE mkt_bse_delivery_daily(date TEXT, sc_code TEXT, deliverable_qty INTEGER,
                                            delivery_pct REAL);
        INSERT INTO mkt_nse_full_daily VALUES('2026-12-22','RELIANCE','EQ',1235.0,3227267,57.8);
        INSERT INTO mkt_nse_full_daily VALUES('2026-12-22','RELIANCE','BE',999.0,NULL,NULL);
        INSERT INTO symbol_isin_history VALUES('NSE','RELIANCE','INE002A01018','2011-06-22','2026-12-22');
        INSERT INTO mkt_bse_eq_daily VALUES('2026-12-22','500325','INE002A01018','RELIANCE',1234.4);
        INSERT INTO mkt_bse_delivery_daily VALUES('2026-12-22','500325',168900,45.0);
        """
    )
    traded = execute.traded_close(con, "INE002A01018", "2026-12-22")
    assert traded == {"value": 1235.0, "exchange": "NSE", "store": "equity_intelligence.mkt_nse_full_daily"}
    rows = execute.panel_delivery(con, "INE002A01018", "2026-12-22", "2026-12-22", "price.delivery_qty")
    assert {(r["dims"]["exchange"], r["value"], r["unit"], r["source_ref"]) for r in rows} == {
        ("NSE", 3227267.0, "shares", "equity_intelligence.mkt_nse_full_daily"),
        ("BSE", 168900.0, "shares", "equity_intelligence.mkt_bse_delivery_daily"),
    }


DEAL_HEADER = '"Date ","Symbol ","Security Name ","Client Name ","Buy / Sell ","Quantity Traded ","Trade Price / Wght. Avg. Price ","Remarks "'


def nse_deal_csv(side_rows: list[str]) -> bytes:
    return "\n".join([DEAL_HEADER, *side_rows]).encode("utf-8-sig")


def bse_deal_json(rows: list[dict]) -> bytes:
    return json.dumps({"Table": rows}).encode()


def test_nse_and_bse_deals_feeds_checks_and_states(db, tmp_path):
    nse_bulk = nse_deal_csv(['"22-DEC-2026","AAA","AAA Ltd","CLIENT A","BUY","1,000","10.50","- "'])
    nse_block = nse_deal_csv(['"22-DEC-2026","BBB","BBB Ltd","CLIENT B","SELL","2,000","20.25",'])
    bse_bulk = bse_deal_json(
        [
            {
                "DEAL_DATE": "2026-12-22T00:00:00",
                "SCRIP_CODE": 500001,
                "scripname": "CCC",
                "CLIENT_NAME": "CLIENT C",
                "TRANSACTION_TYPE": "P",
                "QUANTITY": 500.0,
                "PRICE": 5.5,
            }
        ]
    )
    bse_block = bse_deal_json([])

    def ingest(feed: str, files: dict[str, bytes]):
        return store.ingest(db, tmp_path, feed, DAY, PRIOR, lambda key, _d: files[key])

    def rejects(feed: str, files: dict[str, bytes]):
        with pytest.raises((ValueError, KeyError, UnicodeDecodeError, csv.Error, json.JSONDecodeError)):
            ingest(feed, files)
        with closing(sqlite3.connect(db)) as con:
            assert not (tmp_path / "receipts" / feed / f"{DAY}.json").exists()
            table = checks.TABLES[feed][0].name
            assert con.execute(f"SELECT COUNT(*) FROM {table} WHERE date=?", (str(DAY),)).fetchone()[0] == 0

    good_nse = {"nse_bulk": nse_bulk, "nse_block": nse_block}
    good_bse = {"bse_bulk": bse_bulk, "bse_block": bse_block}
    for feed, good, key in (("nse_deals", good_nse, "nse_bulk"), ("bse_deals", good_bse, "bse_bulk")):
        rejects(feed, good | {key: b"<html><body>error page</body></html>"})
        cut = good[key][: max(10, len(good[key]) // 2)] if key.startswith("bse") else good[key].rsplit(b"\n", 1)[0][:-4]
        rejects(feed, good | {key: cut})
        yesterday = good[key].replace(b"22-DEC-2026", b"21-DEC-2026").replace(b"2026-12-22", b"2026-12-21")
        rejects(feed, good | {key: yesterday})
        missing = b'{"Rows": []}' if key.startswith("bse") else nse_deal_csv([])[:-40]
        rejects(feed, good | {key: missing})

    assert ingest("nse_deals", good_nse) == 2
    assert ingest("bse_deals", good_bse) == 1
    with closing(sqlite3.connect(db)) as con:
        assert store.verified(con, tmp_path, "nse_deals", DAY)
        assert store.verified(con, tmp_path, "bse_deals", DAY)
        assert con.execute("SELECT * FROM mkt_nse_deals ORDER BY deal_type, symbol").fetchall() == [
            (str(DAY), "BLOCK", "BBB", "BBB Ltd", "CLIENT B", "SELL", 2000, 20.25, "", 1),
            (str(DAY), "BULK", "AAA", "AAA Ltd", "CLIENT A", "BUY", 1000, 10.5, "-", 1),
        ]
        assert con.execute("SELECT * FROM mkt_bse_deals").fetchall() == [
            (str(DAY), "BULK", "500001", "CCC", "CLIENT C", "BUY", 500.0, 5.5, 1)
        ]
    assert ingest("nse_deals", {}) == 0

    # Source-confirmed empty days on a fresh store: valid CSV header only and BSE's own empty Table list.
    db2, home2 = tmp_path / "empty.sqlite", tmp_path / "empty-home"
    with closing(sqlite3.connect(db2)) as con:
        con.executescript(DDL + TRI)
    assert store.ingest(db2, home2, "nse_deals", DAY, PRIOR, lambda key, _d: nse_deal_csv([])) == 0
    assert store.ingest(db2, home2, "bse_deals", DAY, PRIOR, lambda key, _d: bse_deal_json([])) == 0
    with closing(sqlite3.connect(db2)) as con:
        assert store.verified(con, home2, "nse_deals", DAY)
        assert store.verified(con, home2, "bse_deals", DAY)


def pit_body(rows: list[dict]) -> bytes:
    return json.dumps({"data": rows}).encode()


def pit_row(app_id="5512", day="22-Dec-2026", segment="EQ") -> dict:
    return {
        "appId": app_id,
        "broadcastDateTime": f"{day} 22:50:36",
        "companyName": "Fusion CX Limited",
        "exchdisstime": f"{day} 22:50:38",
        "ixbrl": f"https://nsearchives.nseindia.in/corporate/ixbrl/IT_{segment}_{app_id}.html",
        "prevAppId": None,
        "regulation": "Regulation 7 (2)",
        "revisionRemark": None,
        "symbol": "FUSIONCX",
        "typeOfSubmission": "Original",
        "xmlFileName": f"https://nsearchives.nseindia.in/corporate/xbrl/IT_{segment}_{app_id}.xml",
    }


def test_nse_pit_filings_feed_checks_and_states(db, tmp_path):
    good = {"nse_pit_eq": pit_body([pit_row()]), "nse_pit_sme": pit_body([pit_row("5511", segment="SME")])}

    def ingest(files: dict[str, bytes], target=db, home=tmp_path):
        return store.ingest(target, home, "nse_pit", DAY, PRIOR, lambda key, _d: files[key])

    def rejects(files: dict[str, bytes]):
        with pytest.raises((ValueError, KeyError, TypeError, UnicodeDecodeError, json.JSONDecodeError)):
            ingest(files)
        assert not (tmp_path / "receipts" / "nse_pit" / f"{DAY}.json").exists()

    rejects(good | {"nse_pit_eq": b"<html>error page</html>"})
    rejects(good | {"nse_pit_eq": good["nse_pit_eq"][:40]})
    rejects(good | {"nse_pit_eq": pit_body([pit_row(day="21-Dec-2026")])})
    rejects(good | {"nse_pit_eq": json.dumps({"items": [pit_row()]}).encode()})
    rejects(good | {"nse_pit_eq": pit_body([pit_row(), pit_row()])})
    rejects(good | {"nse_pit_eq": pit_body([pit_row() | {"xmlFileName": None}])})

    assert ingest(good) == 2
    with closing(sqlite3.connect(db)) as con:
        assert store.verified(con, tmp_path, "nse_pit", DAY)
        assert con.execute(
            "SELECT app_id, segment, broadcast_at, disseminated_at FROM mkt_nse_pit_filings ORDER BY segment"
        ).fetchall() == [
            ("5512", "equities", "2026-12-22 22:50", "2026-12-22 22:50"),
            ("5511", "sme", "2026-12-22 22:50", "2026-12-22 22:50"),
        ]
    assert ingest({}) == 0

    # Source-confirmed empty day: the API's own empty data list.
    db2, home2 = tmp_path / "pit-empty.sqlite", tmp_path / "pit-empty-home"
    with closing(sqlite3.connect(db2)) as con:
        con.executescript(DDL + TRI)
    assert ingest({"nse_pit_eq": pit_body([]), "nse_pit_sme": pit_body([])}, db2, home2) == 0
    with closing(sqlite3.connect(db2)) as con:
        assert store.verified(con, home2, "nse_pit", DAY)


def ann_page(items: list[dict], total: int, page: int = 1) -> bytes:
    return json.dumps({"Table": items, "Table1": [{"ROWCNT": total}], "pageno": page}).encode()


ROUND = b'{"round":true}'


def ann_day(items: list[dict]) -> bytes:
    """A whole day of up to 50 rows: page 1 and its unchanged reread."""
    return b"\n".join([ROUND, *[ann_page(items, len(items))] * 2])


def ann_item(newsid: str, code: int = 533295, day: str = "2026-12-22") -> dict:
    return {
        "NEWSID": newsid,
        "SCRIP_CD": code,
        "ATTACHMENTNAME": newsid + ".pdf",
        "NEWSSUB": "Disclosure under Regulation 30",
        "HEADLINE": "Headline",
        "CATEGORYNAME": "Company Update",
        "SUBCATNAME": "General",
        "NEWS_DT": f"{day}T10:00:00",
        "DT_TM": f"{day}T10:00:00",
        "News_submission_dt": f"{day}T10:00:00",
        "DissemDT": f"{day}T10:00:00",
        "QUARTER_ID": None,
        "Fld_Attachsize": 1234,
        "ANNOUNCEMENT_TYPE": "A",
    }


def test_bse_announcements_feed_checks_and_states(tmp_path):
    main = tmp_path / "main.sqlite"
    with closing(sqlite3.connect(main)) as con:
        con.executescript(
            """
            CREATE TABLE security_master(bse_code TEXT, nse_symbol TEXT);
            CREATE TABLE master_companies(bse_code TEXT, nse_symbol TEXT);
            INSERT INTO security_master VALUES('533295','PSB');
            """
        )
    ann_db = tmp_path / "bse_announcements.db"
    with closing(sqlite3.connect(ann_db)) as con:
        con.executescript(
            """
            CREATE TABLE ann(NEWSID TEXT PRIMARY KEY,SCRIP_CD,ATTACHMENTNAME,NEWSSUB,HEADLINE,CATEGORYNAME,
                SUBCATNAME,NEWS_DT,DT_TM,News_submission_dt,DissemDT,QUARTER_ID,Fld_Attachsize,ANNOUNCEMENT_TYPE,
                symbol TEXT);
            """
        )
    home = tmp_path / "ann-home"
    good = {"bse_ann": ann_day([ann_item("n1"), ann_item("n2", code=999)])}

    def ingest(files: dict[str, bytes], target=ann_db, store_home=home):
        return store.ingest(
            target, store_home, "bse_announcements", DAY, PRIOR, lambda key, _d: files[key], main_db=main
        )

    def rejects(files: dict[str, bytes], target=ann_db):
        with pytest.raises((ValueError, KeyError, TypeError, UnicodeDecodeError, json.JSONDecodeError)):
            ingest(files, target)
        assert not (home / "receipts" / "bse_announcements" / f"{DAY}.json").exists()

    rejects({"bse_ann": b"<html>error page</html>"})
    rejects({"bse_ann": good["bse_ann"][:30]})
    rejects({"bse_ann": ann_page([ann_item("n1", day="2026-12-21")], 1)})
    rejects({"bse_ann": ann_page([ann_item("n1")], 2)})  # not a full page
    rejects({"bse_ann": ann_page([ann_item("n1") | {"SCRIP_CD": None}], 1)})

    assert ingest(good) == 2
    with closing(sqlite3.connect(ann_db)) as con:
        assert store.verified(con, home, "bse_announcements", DAY)
        assert con.execute("SELECT NEWSID, SCRIP_CD, DT_TM, symbol FROM ann ORDER BY NEWSID").fetchall() == [
            ("n1", 533295, "2026-12-22T10:00:00", "PSB"),
            ("n2", 999, "2026-12-22T10:00:00", None),
        ]
    assert ingest({}) == 0

    # Source-confirmed empty day: ROWCNT 0 with an empty Table, on a fresh store.
    ann_db2, home2 = tmp_path / "bse_announcements_empty.db", tmp_path / "ann-empty-home"
    with closing(sqlite3.connect(ann_db2)) as con:
        con.executescript(
            """
            CREATE TABLE ann(NEWSID TEXT PRIMARY KEY,SCRIP_CD,ATTACHMENTNAME,NEWSSUB,HEADLINE,CATEGORYNAME,
                SUBCATNAME,NEWS_DT,DT_TM,News_submission_dt,DissemDT,QUARTER_ID,Fld_Attachsize,ANNOUNCEMENT_TYPE,
                symbol TEXT);
            """
        )
    assert ingest({"bse_ann": ann_page([], 0)}, ann_db2, home2) == 0
    with closing(sqlite3.connect(ann_db2)) as con:
        assert store.verified(con, home2, "bse_announcements", DAY)


def corp_item(symbol="GAIL", ex="22-Dec-2026", subject="Interim Dividend - Rs 5 Per Share") -> dict:
    return {
        "bcEndDate": "-",
        "bcStartDate": "-",
        "caBroadcastDate": None,
        "comp": "GAIL (India) Limited",
        "exDate": ex,
        "faceVal": "10",
        "ind": "-",
        "isin": "INE129A01019",
        "ndEndDate": "-",
        "ndStartDate": "-",
        "recDate": ex,
        "series": "EQ",
        "subject": subject,
        "symbol": symbol,
    }


def corp_body(rows: list[dict]) -> bytes:
    return json.dumps(rows).encode()


def test_corporate_actions_feed_checks_and_states(tmp_path):
    db, home = tmp_path / "corp.sqlite", tmp_path / "corp-home"
    with closing(sqlite3.connect(db)) as con:
        con.executescript(
            """
            CREATE TABLE corporate_actions (
                id INTEGER PRIMARY KEY AUTOINCREMENT, isin TEXT NOT NULL, symbol TEXT NOT NULL,
                company_name TEXT, subject TEXT, action_type TEXT NOT NULL, ex_date DATE, rec_date DATE,
                bc_start_date DATE, bc_end_date DATE, nd_start_date DATE, nd_end_date DATE, broadcast_date DATE,
                face_value REAL, series TEXT, industry TEXT, source TEXT DEFAULT 'nse_official',
                fetched_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(isin, subject, ex_date, action_type));
            """
        )
    good = {"corp_eq": corp_body([corp_item()]), "corp_sme": corp_body([])}

    def ingest(files: dict[str, bytes], target=db, store_home=home):
        return store.ingest(target, store_home, "corporate_actions", DAY, PRIOR, lambda key, _d: files[key])

    def rejects(files: dict[str, bytes]):
        with pytest.raises((ValueError, KeyError, TypeError, UnicodeDecodeError, json.JSONDecodeError)):
            ingest(files)
        assert not (home / "receipts" / "corporate_actions" / f"{DAY}.json").exists()

    rejects(good | {"corp_eq": b"<html>error page</html>"})
    rejects(good | {"corp_eq": good["corp_eq"][:30]})
    rejects(good | {"corp_eq": corp_body([corp_item(ex="21-Dec-2026")])})
    rejects(good | {"corp_eq": json.dumps({"data": [corp_item()]}).encode()})
    rejects(good | {"corp_sme": corp_body([corp_item()])})  # duplicate across equities and SME
    rejects(good | {"corp_eq": corp_body([corp_item() | {"isin": None}])})

    assert ingest(good) == 1
    with closing(sqlite3.connect(db)) as con:
        assert store.verified(con, home, "corporate_actions", DAY)
        assert con.execute(
            "SELECT symbol, action_type, ex_date, face_value, source FROM corporate_actions"
        ).fetchall() == [("GAIL", "DIVIDEND", str(DAY), 10.0, "nse_official")]
    assert ingest({}) == 0

    # Source-confirmed empty day: NSE's own empty list for both indices on a fresh store.
    db2, home2 = tmp_path / "corp-empty.sqlite", tmp_path / "corp-empty-home"
    with closing(sqlite3.connect(db)) as src:
        sql = src.execute("SELECT sql FROM sqlite_master WHERE name='corporate_actions'").fetchone()[0]
    with closing(sqlite3.connect(db2)) as con:
        con.execute(sql)
    assert ingest({"corp_eq": corp_body([]), "corp_sme": corp_body([])}, db2, home2) == 0
    with closing(sqlite3.connect(db2)) as con:
        assert store.verified(con, home2, "corporate_actions", DAY)


def bm_item(symbol="MMP", bm_date="30-Dec-2026", stamp="22-Dec-2026 18:39:39") -> dict:
    return {
        "bm_symbol": symbol,
        "bm_date": bm_date,
        "bm_purpose": "Board Meeting Intimation",
        "bm_desc": "Board meeting to consider financial results",
        "sm_indusrty": "-",
        "bm_timestamp": stamp,
        "sm_isin": "INE511Y01018",
        "attachment": "https://nsearchives.nseindia.in/corporate/xbm.xml",
    }


def bm_windows(day: dt.date = DAY, rows_by_index: dict[int, list[dict]] | None = None) -> bytes:
    from reality_engine.scripts import daily_checks as dc

    rows_by_index = rows_by_index or {}
    lines = []
    for i, (a, b) in enumerate(dc.month_windows(day)):
        lines.append(json.dumps(rows_by_index.get(i, [])).encode())
    return b"\n".join(lines)


def test_results_calendar_feed_checks_and_states(tmp_path):
    db, home = tmp_path / "bm.sqlite", tmp_path / "bm-home"
    with closing(sqlite3.connect(db)) as con:
        con.executescript(
            """
            CREATE TABLE board_meetings(symbol TEXT, isin TEXT, idx TEXT, meeting_date TEXT, purpose TEXT,
                description TEXT, intimated_at TEXT, industry TEXT, attachment TEXT, fetched_at TEXT,
                PRIMARY KEY (symbol, meeting_date, purpose, intimated_at));
            """
        )
    # Windows for 22 Dec 2026: Dec 12-31, Jan, Feb, Mar 1-22. Put the session intimation in January.
    good = {
        "bm_eq": bm_windows(
            rows_by_index={1: [bm_item(bm_date="15-Jan-2027"), bm_item("OLD", "20-Jan-2027", "21-Dec-2026 10:00:00")]}
        ),
        "bm_sme": bm_windows(rows_by_index={0: [bm_item("SME1", "28-Dec-2026", "22-Dec-2026 11:00:00")]}),
    }

    def ingest(files: dict[str, bytes], target=db, store_home=home):
        return store.ingest(target, store_home, "results_calendar", DAY, PRIOR, lambda key, _d: files[key])

    def rejects(files: dict[str, bytes]):
        with pytest.raises((ValueError, KeyError, TypeError, UnicodeDecodeError, json.JSONDecodeError)):
            ingest(files)
        assert not (home / "receipts" / "results_calendar" / f"{DAY}.json").exists()

    rejects(good | {"bm_eq": b"<html>error page</html>"})
    rejects(good | {"bm_eq": good["bm_eq"][:25]})
    yesterday = bm_windows(rows_by_index={0: [bm_item(bm_date="30-Dec-2026", stamp="21-Dec-2026 10:00:00")]})
    rejects(good | {"bm_eq": yesterday, "bm_sme": yesterday})  # joined list empty for the session
    rejects(good | {"bm_eq": good["bm_eq"].rsplit(b"\n", 1)[0]})  # missing month page
    rejects(good | {"bm_eq": bm_windows(rows_by_index={0: []}), "bm_sme": bm_windows()})  # both segments empty
    rejects(good | {"bm_eq": bm_windows(rows_by_index={0: [bm_item(bm_date="15-Mar-2027")]})})  # date outside window

    assert ingest(good) == 2
    with closing(sqlite3.connect(db)) as con:
        assert store.verified(con, home, "results_calendar", DAY)
        assert con.execute(
            "SELECT symbol, idx, meeting_date, intimated_at FROM board_meetings ORDER BY idx"
        ).fetchall() == [
            ("MMP", "equities", "2027-01-15", "2026-12-22T18:39:39"),
            ("SME1", "sme", "2026-12-28", "2026-12-22T11:00:00"),
        ]
    assert ingest({}) == 0

    # Zero intimations in one segment is a normal session: valid empty windows in
    # equities plus one SME intimation loads fine on a fresh store.
    db3, home3 = tmp_path / "bm-one.sqlite", tmp_path / "bm-one-home"
    with closing(sqlite3.connect(db3)) as con:
        con.executescript(
            """
            CREATE TABLE board_meetings(symbol TEXT, isin TEXT, idx TEXT, meeting_date TEXT, purpose TEXT,
                description TEXT, intimated_at TEXT, industry TEXT, attachment TEXT, fetched_at TEXT,
                PRIMARY KEY (symbol, meeting_date, purpose, intimated_at));
            """
        )
    assert ingest({"bm_eq": bm_windows(), "bm_sme": good["bm_sme"]}, db3, home3) == 1
    assert checks.results_calendar(bm_windows(), DAY, "sme") == []


def test_price_bands_feed_checks_and_states(tmp_path):
    db, home = tmp_path / "bands.sqlite", tmp_path / "bands-home"
    with closing(sqlite3.connect(db)) as con:
        con.executescript(
            "CREATE TABLE price_bands(date TEXT, symbol TEXT, series TEXT, band TEXT, remarks TEXT, "
            "PRIMARY KEY(date, symbol, series));"
        )
    header = "Symbol,Series,Security Name,Band,Remarks\n"
    good_bytes = (header + 'AAA,EQ,AAA LTD,20,"-"\nBBB,BE,BBB LTD,No Band,GSM Stage - I\n').encode()
    good = {"bands": good_bytes}

    def ingest(files: dict[str, bytes], day=DAY, prior=PRIOR, target=db, store_home=home):
        return store.ingest(target, store_home, "price_bands", day, prior, lambda key, _d: files[key])

    def rejects(files: dict[str, bytes], day=DAY, prior=PRIOR):
        with pytest.raises((ValueError, KeyError, TypeError, UnicodeDecodeError, csv.Error)):
            ingest(files, day, prior)
        assert not (home / "receipts" / "price_bands" / f"{day}.json").exists()

    rejects({"bands": b"<html>error page</html>"})
    rejects({"bands": (header + 'AAA,EQ,AAA LTD,20,"-"\nBBB,BE,BBB LTD').encode()})  # cut last row
    rejects({"bands": (header + "AAA,EQ,AAA LTD,7,-\n").encode()})  # invalid band
    rejects({"bands": (header + 'AAA,EQ,AAA LTD,20,"-"\nAAA,EQ,AAA LTD,20,"-"\n').encode()})  # duplicate
    rejects({"bands": (header + "AAA,EQ\n").encode()})  # cut row
    rejects({"bands": header.encode()})  # empty list is never a valid session file

    prior_bands = (header + 'AAA,EQ,AAA LTD,20,"-"\n').encode()
    assert ingest({"bands": prior_bands}, day=PRIOR, prior=dt.date(2026, 12, 18)) == 1
    rejects({"bands": prior_bands})  # yesterday's file under today's name (source has no date column)
    assert ingest(good) == 2
    with closing(sqlite3.connect(db)) as con:
        assert store.verified(con, home, "price_bands", DAY)
        assert con.execute("SELECT * FROM price_bands WHERE date=? ORDER BY symbol", (str(DAY),)).fetchall() == [
            (str(DAY), "AAA", "EQ", "20", "-"),
            (str(DAY), "BBB", "BE", "No Band", "GSM Stage - I"),
        ]
    assert ingest({}) == 0


OI_TITLE = "Participant wise Open Interest (no. of contracts) in Equity Derivatives as on "
OI_CATS = ["Client", "DII", "FII", "Pro", "TOTAL"]


def oi_rows(rows: list[list[int]]) -> bytes:
    lines = [f'""{OI_TITLE}{DAY:%b %d, %Y}"",,,,,,,,,,,,,,']
    lines.append(FIELDS)
    for who, comps in zip(OI_CATS, rows):
        assert len(comps) == 12
        long_total = sum(comps[i] for i in checks.OI_LONG)
        short_total = sum(comps[i] for i in checks.OI_SHORT)
        lines.append(",".join([who, *map(str, comps), str(long_total), str(short_total)]))
    return ("\n".join(lines) + "\n").encode()


def test_participant_oi_feed_checks_and_states(tmp_path):
    db, home = tmp_path / "oi.sqlite", tmp_path / "oi-home"
    with closing(sqlite3.connect(db)) as con:
        con.executescript(
            """
            CREATE TABLE mkt_nse_participant (
                date TEXT NOT NULL, kind TEXT NOT NULL, client_type TEXT NOT NULL,
                fut_idx_long REAL, fut_idx_short REAL, fut_stk_long REAL, fut_stk_short REAL,
                opt_idx_call_long REAL, opt_idx_put_long REAL, opt_idx_call_short REAL, opt_idx_put_short REAL,
                opt_stk_call_long REAL, opt_stk_put_long REAL, opt_stk_call_short REAL, opt_stk_put_short REAL,
                total_long REAL, total_short REAL, PRIMARY KEY (date, kind, client_type));
            """
        )
    base = [[1] * 12 for _ in range(4)] + [[4] * 12]
    good_bytes = oi_rows(base)
    good = {"oi": good_bytes}
    # NSE's own TOTAL can be one contract lower than the client sum (22 December had three such columns).
    tolerant = oi_rows([[2] + [1] * 11, [1] * 12, [1] * 12, [1] * 12, [4] * 12])

    def ingest(files: dict[str, bytes], day=DAY, prior=PRIOR, target=db, store_home=home):
        return store.ingest(target, store_home, "participant_oi", day, prior, lambda key, _d: files[key])

    def rejects(files: dict[str, bytes]):
        with pytest.raises((ValueError, KeyError, TypeError, UnicodeDecodeError)):
            ingest(files)
        assert not (home / "receipts" / "participant_oi" / f"{DAY}.json").exists()

    rejects({"oi": b"<html>error page</html>"})
    rejects({"oi": good_bytes[: len(good_bytes) // 2]})  # cut file
    rejects({"oi": oi_rows(base).replace(b"Dec 22, 2026", b"Dec 21, 2026")})  # yesterday's date
    header = good_bytes.split(b"\n")[1]
    rejects({"oi": good_bytes.replace(header, header.replace(b"Total Long Contracts", b"Total Longs"))})
    rejects({"oi": b"\n".join(good_bytes.split(b"\n")[:3]) + b"\n"})  # empty day, rows missing
    reject_rows = [list(r) for r in base]
    reject_rows[0][0] = 3  # client column sum now two above TOTAL
    rejects({"oi": oi_rows(reject_rows)})
    uneven_total = [[1] * 12 for _ in range(4)] + [[4] * 11 + [3]]
    rejects({"oi": oi_rows(uneven_total)})  # TOTAL long != short
    rejects({"oi": oi_rows([[0] * 12 for _ in range(5)])})  # zero open interest
    one_wrong_row = good_bytes.replace(b"Client,1,1,1,1,1,1,1,1,1,1,1,1,6,6", b"Client,1,1,1,1,1,1,1,1,1,1,1,1,8,6")
    rejects({"oi": one_wrong_row})  # row components two off its total

    assert ingest({"oi": tolerant}) == 5
    with closing(sqlite3.connect(db)) as con:
        assert store.verified(con, home, "participant_oi", DAY)
        rows = con.execute(
            "SELECT client_type, fut_idx_long, total_long, total_short FROM mkt_nse_participant "
            "WHERE date=? AND kind='oi' ORDER BY client_type",
            (str(DAY),),
        ).fetchall()
        assert rows == [
            ("Client", 2.0, 7.0, 6.0),
            ("DII", 1.0, 6.0, 6.0),
            ("FII", 1.0, 6.0, 6.0),
            ("Pro", 1.0, 6.0, 6.0),
            ("TOTAL", 4.0, 24.0, 24.0),
        ]
    assert ingest({}) == 0


def test_nse_api_uses_current_host_without_following_redirects(monkeypatch, tmp_path):
    from types import SimpleNamespace

    calls = []

    class FakeSession:
        def __init__(self, **kw):
            pass

        def get(self, url, **kw):
            calls.append(("GET", url, None))
            return SimpleNamespace(status_code=200, content=b"")

        def request(self, method, url, **kw):
            calls.append((method, url, kw["headers"]["Referer"]))
            return SimpleNamespace(status_code=200, content=b"ok")

    monkeypatch.setattr(raw.requests, "Session", FakeSession)
    monkeypatch.setattr(raw.time, "sleep", lambda _s: None)
    ex = raw.Exchange(tmp_path, DAY)
    assert ex.fetch("nse_bulk", DAY) == b"ok"
    assert calls[0] == ("GET", "https://www.nseindia.in/", None)
    assert calls[1][0] == "GET"
    assert calls[1][1].startswith("https://www.nseindia.in/api/historicalOR/bulk-block-short-deals?")
    assert calls[1][2] == "https://www.nseindia.in/"
    assert ex.fetch("bands", DAY) == b"ok"
    assert calls[-1][1] == "https://nsearchives.nseindia.com/content/equities/sec_list_22122026.csv"


def test_traded_close_and_panel_after_mapping_ends():
    from reality_engine.query.v4 import execute

    con = sqlite3.connect(":memory:")
    con.executescript(
        """
        CREATE TABLE mkt_nse_full_daily(date TEXT, symbol TEXT, series TEXT, close REAL,
                                        deliverable_qty INTEGER, delivery_pct REAL);
        CREATE TABLE symbol_isin_history(exchange TEXT, symbol TEXT, isin TEXT,
                                         first_date TEXT, last_date TEXT);
        CREATE TABLE mkt_bse_eq_daily(date TEXT, sc_code TEXT, isin TEXT, symbol TEXT, close REAL);
        CREATE TABLE mkt_bse_delivery_daily(date TEXT, sc_code TEXT, deliverable_qty INTEGER,
                                            delivery_pct REAL);
        INSERT INTO mkt_nse_full_daily VALUES('2026-12-22','RELIANCE','EQ',1235.0,100,50.0);
        INSERT INTO mkt_nse_full_daily VALUES('2026-12-23','RELIANCE','EQ',1240.0,200,60.0);
        INSERT INTO symbol_isin_history VALUES('NSE','RELIANCE','INE002A01018','2011-06-22','2026-12-22');
        INSERT INTO mkt_bse_eq_daily VALUES('2026-12-23','500325','INE002A01018','RELIANCE',1239.0);
        INSERT INTO mkt_bse_delivery_daily VALUES('2026-12-23','500325',90,45.0);
        """
    )
    traded = execute.traded_close(con, "INE002A01018", "2026-12-23")
    # No NSE mapping on the 23rd. Only BSE supplies an independently keyed row.
    assert traded["value"] == 1239.0 and traded["exchange"] == "BSE"
    rows = execute.panel_delivery(con, "INE002A01018", "2026-12-22", "2026-12-23", "price.delivery_qty")
    assert {(r["period_end"], r["dims"]["exchange"], r["value"]) for r in rows} == {
        ("2026-12-22", "NSE", 100.0),
        ("2026-12-23", "BSE", 90.0),
    }
    # Symbol later given to another ISIN: reuse is unsafe, so the close names BSE.
    con.execute("INSERT INTO symbol_isin_history VALUES('NSE','RELIANCE','INE999X01001','2026-12-24','2026-12-24')")
    traded = execute.traded_close(con, "INE002A01018", "2026-12-23")
    assert traded == {
        "value": 1239.0,
        "exchange": "BSE",
        "store": "equity_intelligence.mkt_bse_eq_daily",
    }


def test_nse_full_extends_symbol_history_add_only(db, tmp_path):
    with closing(sqlite3.connect(db)) as con, con:
        con.execute(
            "CREATE TABLE symbol_isin_history(exchange TEXT, symbol TEXT, isin TEXT, first_date TEXT, "
            "last_date TEXT, n_days INTEGER, PRIMARY KEY(exchange, symbol, isin, first_date))"
        )
        con.execute(
            "INSERT INTO symbol_isin_history VALUES('NSE','S2','INE117A01022','2026-12-01','2026-12-21',15)"
        )
    files = nse()
    assert store.ingest(db, tmp_path, "nse_full", DAY, PRIOR, lambda key, _d: files[key]) == 50
    with closing(sqlite3.connect(db)) as con:
        rows = con.execute(
            "SELECT symbol, first_date, last_date FROM symbol_isin_history ORDER BY symbol, first_date"
        ).fetchall()
        assert ("S2", "2026-12-01", "2026-12-21") in rows  # original run untouched
        assert ("S2", "2026-12-22", "2026-12-22") in rows  # one added run for the session
        assert len([r for r in rows if r[1] == "2026-12-22"]) == 50
        count = len(rows)
    assert store.ingest(db, tmp_path, "nse_full", DAY, PRIOR, lambda *_: pytest.fail("re-fetched")) == 0
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("SELECT COUNT(*) FROM symbol_isin_history").fetchone()[0] == count


def quiet(tmp_path, monkeypatch, request=None):
    exchange = raw.Exchange(tmp_path, DAY)
    monkeypatch.setattr(raw, "step", lambda *_: None)
    monkeypatch.setattr(raw.time, "sleep", lambda *_: None)
    if request:
        exchange.request = request
    return exchange


def parsed(body):
    return checks.bse_announcements(body, DAY, {})[:2]


def pageno(url):
    return int(url.split("pageno=")[1].split("&")[0])


class _MovingList:
    """BSE's newest-first list, with filings added before chosen requests."""

    def __init__(self, count, adds=()):
        self.items = [ann_item(f"a{i}") for i in range(count)]
        self.adds, self.calls = dict(adds), 0

    def request(self, url, referer):
        for spot, newsid in self.adds.get(self.calls, ()):
            self.items.insert(spot, ann_item(newsid))
        self.calls += 1
        page = pageno(url)
        return ann_page(self.items[(page - 1) * 50 : page * 50], len(self.items), page)


def test_bse_ann_fetch_retries_and_preserves_each_page(tmp_path, monkeypatch):
    moving, failed, steps = _MovingList(51), [], []

    def request(url, referer):
        if pageno(url) == 2 and not failed:
            failed.append(1)
            raise RuntimeError("BSE timeout")
        return moving.request(url, referer)

    exchange = quiet(tmp_path, monkeypatch, request)
    monkeypatch.setattr(raw, "step", lambda name, seconds=45: steps.append(name))
    body = exchange.fetch("bse_ann", DAY)
    rows, complete = parsed(body)
    assert len(rows) == 51 and complete and len(body.split(b"\n")) == 7  # reads, marker, round
    assert steps.count("fetch bse_ann") == 4  # one deadline per request
    assert len(list((tmp_path / "objects").iterdir())) == 2


@pytest.mark.parametrize(
    "adds",
    [
        {1: [(0, "new1")]},  # filed between page 1 and page 2: pages shift, one row repeats
        {2: [(0, "new1")], 4: [(0, "new2")]},  # filed during the re-read too
        {1: [(0, f"n{i}") for i in range(60)]},  # more than a whole page at once
        {2: [(10, "late")]},  # lands inside a page already read
        {1: [(0, "new1")], 2: [(120, "tail")]},
    ],
)
def test_moving_announcement_list_is_read_whole(tmp_path, monkeypatch, adds):
    moving = _MovingList(120, adds)
    rows, complete = parsed(quiet(tmp_path, monkeypatch, moving.request).fetch("bse_ann", DAY))
    assert complete and sorted(r[0] for r in rows) == sorted(i["NEWSID"] for i in moving.items)


def test_late_pit_filings_added_by_refresh_only(db, tmp_path):
    early = {"nse_pit_eq": pit_body([pit_row()]), "nse_pit_sme": pit_body([])}
    late = {
        "nse_pit_eq": pit_body([pit_row(), pit_row("5513") | {"broadcastDateTime": "22-Dec-2026 23:32:51"}]),
        "nse_pit_sme": pit_body([]),
    }

    def ingest(files, **kw):
        return store.ingest(db, tmp_path, "nse_pit", DAY, PRIOR, lambda key, _d: files[key], **kw)

    assert ingest(early) == 1
    assert ingest(late) == 0  # verified receipt: no re-fetch, late row not yet added
    assert ingest(late, refresh=True) == 1  # next evening's re-fetch adds only the new row
    with closing(sqlite3.connect(db)) as con:
        assert store.verified(con, tmp_path, "nse_pit", DAY)
        assert con.execute("SELECT app_id FROM mkt_nse_pit_filings ORDER BY app_id").fetchall() == [
            ("5512",),
            ("5513",),
        ]
    assert ingest(late, refresh=True) == 0


def test_evening_refreshes_previous_session_disclosures(db, tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "SOURCES", {"nse_pit": ("nse_pit_eq", "nse_pit_sme")})
    nxt = dt.date(2026, 12, 23)
    calendar = (PRIOR, DAY, nxt)
    late = set()

    def fetch(key, day):
        segment = "SME" if key.endswith("sme") else "EQ"
        base = f"55{day.day:02d}0"
        rows = [pit_row(base, day=day.strftime("%d-%b-%Y"), segment=segment)]
        if day in late:
            rows.append(
                pit_row(f"55{day.day:02d}9", day=day.strftime("%d-%b-%Y"), segment=segment)
                | {"broadcastDateTime": f"{day:%d-%b-%Y} 23:32:51"}
            )
        return pit_body(rows)

    def evening(day):
        return runner.evening(dt.datetime.combine(day, dt.time(20)), db, tmp_path, fetch, lambda *_: True, "fake:r", None, calendar)

    assert evening(DAY) == 0
    late.update(calendar)  # published after the 20:00 fetch on each of those days
    assert evening(nxt) == 0
    with closing(sqlite3.connect(db)) as con:
        assert store.verified(con, tmp_path, "nse_pit", DAY)
        got = {(r[0], r[1]) for r in con.execute("SELECT app_id, segment FROM mkt_nse_pit_filings")}
    assert ("55219", "equities") in got and ("55229", "equities") in got  # late rows for PRIOR and DAY
    assert len(got) == 12  # per day: equities+sme base rows plus their two late rows, over 3 days


class _FakeResponse:
    def __init__(self, status_code, content=b"", location=None):
        self.status_code = status_code
        self.content = content
        self.headers = {"location": location} if location else {}


class _FakeSession:
    """Answers from a scripted list of responses; records every call."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw.get("allow_redirects")))
        return self.responses.pop(0)


def _delivery_exchange(tmp_path, monkeypatch, responses):
    monkeypatch.setattr(raw.time, "sleep", lambda *_: None)
    exchange = raw.Exchange(tmp_path, DAY)
    exchange.session = _FakeSession(responses)
    return exchange


def test_bse_delivery_post_follows_redirect_to_zip(tmp_path, monkeypatch):
    page = b'<input type="hidden" name="__VIEWSTATE" id="x" value="v">'
    zip_url = "https://www.bseindia.com/BSEDATA/gross/2026/SCBSEALL2212.zip"
    exchange = _delivery_exchange(
        tmp_path,
        monkeypatch,
        [_FakeResponse(200, page), _FakeResponse(302, location=zip_url), _FakeResponse(200, b"PK zip bytes")],
    )
    assert exchange.fetch("delivery", DAY) == b"PK zip bytes"
    assert [c[0] for c in exchange.session.calls] == ["GET", "POST", "GET"]
    assert exchange.session.calls[1][1] == raw.DELIVERY and exchange.session.calls[2][1] == zip_url
    assert all(c[2] is False for c in exchange.session.calls)  # never auto-followed


def test_bse_delivery_redirect_restrictions(tmp_path, monkeypatch):
    page = b'<input type="hidden" name="__VIEWSTATE" id="x" value="v">'
    # Outside BSE hosts, and http (not https): refused, target never requested.
    for bad in ("https://evil.example/x.zip", "http://www.bseindia.com/x.zip"):
        exchange = _delivery_exchange(tmp_path, monkeypatch, [_FakeResponse(200, page), _FakeResponse(302, location=bad)])
        with pytest.raises(ValueError, match="outside BSE hosts"):
            exchange.fetch("delivery", DAY)
        assert len(exchange.session.calls) == 2
    # More than 2 redirects: refused before the third target is fetched.
    hop = "https://www.bseindia.com/BSEDATA/gross/2026/"
    exchange = _delivery_exchange(
        tmp_path,
        monkeypatch,
        [
            _FakeResponse(200, page),
            _FakeResponse(302, location=hop + "a.zip"),
            _FakeResponse(302, location=hop + "b.zip"),
            _FakeResponse(302, location=hop + "c.zip"),
        ],
    )
    with pytest.raises(ValueError, match="too many redirects"):
        exchange.fetch("delivery", DAY)
    assert len(exchange.session.calls) == 4
    # A 403 from the redirect target is recorded for the target host.
    exchange = _delivery_exchange(
        tmp_path,
        monkeypatch,
        [
            _FakeResponse(200, page),
            _FakeResponse(302, location=hop + "a.zip"),
            _FakeResponse(403),
        ],
    )
    with pytest.raises(PermissionError):
        exchange.fetch("delivery", DAY)
    assert (tmp_path / "refusals" / f"{DAY}-www.bseindia.com").exists()


def test_refresh_derived_differs_counted_filed_conflict_reported_new_rows_added(tmp_path):
    main = tmp_path / "main.sqlite"
    with closing(sqlite3.connect(main)) as con:
        con.executescript(
            """
            CREATE TABLE security_master(bse_code TEXT, nse_symbol TEXT);
            CREATE TABLE master_companies(bse_code TEXT, nse_symbol TEXT);
            INSERT INTO security_master VALUES('533295','PSB');
            """
        )
    ann_db = tmp_path / "bse_announcements.db"
    with closing(sqlite3.connect(ann_db)) as con:
        con.executescript(
            """
            CREATE TABLE ann(NEWSID TEXT PRIMARY KEY,SCRIP_CD,ATTACHMENTNAME,NEWSSUB,HEADLINE,CATEGORYNAME,
                SUBCATNAME,NEWS_DT,DT_TM,News_submission_dt,DissemDT,QUARTER_ID,Fld_Attachsize,ANNOUNCEMENT_TYPE,
                symbol TEXT);
            """
        )
    home = tmp_path / "ann-refresh-home"
    # Stored earlier by the old loader: n1 has symbol empty (ours now derives PSB), n2 headline differs in a filed column.
    seeded_n1 = ann_item("n1") | {"symbol": None}
    seeded_n2 = ann_item("n2") | {"HEADLINE": "OLD HEADLINE", "symbol": "PSB"}
    cols = checks.BSE_ANN_COLS + ("symbol",)
    with closing(sqlite3.connect(ann_db)) as con, con:
        for row in (seeded_n1, seeded_n2):
            con.execute(f"INSERT INTO ann VALUES ({','.join('?' * len(cols))})", tuple(row[c] for c in cols))
    incoming = ann_item("n1"), ann_item("n2") | {"HEADLINE": "NEW HEADLINE"}, ann_item("n3")
    files = {"bse_ann": ann_day(list(incoming))}

    def ingest(**kw):
        return store.ingest(
            ann_db, home, "bse_announcements", DAY, PRIOR, lambda key, _d: files[key], main_db=main, **kw
        )

    with pytest.raises(ValueError, match="conflicts"):
        ingest()  # normal ingest still aborts on any difference
    assert ingest(refresh=True) == 1  # only the new id n3 is added
    receipt = json.loads((home / "receipts" / "bse_announcements" / f"{DAY}.json").read_text())
    assert receipt["derived_differs"] == 1 and receipt["conflicts"] == 1 and receipt["loaded"] == [3]
    conflicts = json.loads((home / "conflicts" / "bse_announcements" / f"{DAY}.json").read_text())
    assert [c["held"][0] for c in conflicts] == ["n1", "n2"]  # appended: the normal ingest's evidence stays
    with closing(sqlite3.connect(ann_db)) as con:
        assert store.verified(con, home, "bse_announcements", DAY)
        by_id = dict(con.execute("SELECT NEWSID, symbol FROM ann").fetchall())
        headlines = dict(con.execute("SELECT NEWSID, HEADLINE FROM ann").fetchall())
    assert by_id == {"n1": None, "n2": "PSB", "n3": "PSB"}  # derived column never rewritten
    assert headlines["n2"] == "OLD HEADLINE"  # filed column never rewritten either
    assert ingest(refresh=True) == 0


def test_extend_history_one_symbol_names_one_isin_a_day(db):
    with closing(sqlite3.connect(db)) as con:
        con.execute(
            "CREATE TABLE symbol_isin_history(exchange TEXT, symbol TEXT, isin TEXT, first_date TEXT, "
            "last_date TEXT, n_days INTEGER, PRIMARY KEY(exchange, symbol, isin, first_date))"
        )
        pairs = [("NSE", "DUAL", "INE000D01001"), ("NSE", "DUAL", "INE000D01002")]
        skipped = []
        assert store.extend_history(con, pairs, DAY, skipped) == 1
        assert skipped == [["NSE", "DUAL", "INE000D01002", "INE000D01001"]]
        assert store.extend_history(con, pairs, DAY) == 0
        rows = con.execute("SELECT symbol, isin FROM symbol_isin_history ORDER BY isin").fetchall()
        con.rollback()
    assert rows == [("DUAL", "INE000D01001")]


def test_nse_pairs_put_the_share_before_the_bond(monkeypatch):
    def line(series, isin):
        row = [""] * 10
        row[6:9] = [isin, "DUAL", series]
        return row

    monkeypatch.setattr(checks, "unzip", lambda b: b)
    monkeypatch.setattr(checks, "udiff", lambda *a: [line("E1", "IN9"), line("N1", "INE000D07001"), line("EQ", "INE000D01001")])
    got = checks.nse_cm_pairs(b"", DAY, {("DUAL", "E1"), ("DUAL", "EQ")})
    assert got == [("DUAL", "INE000D01001"), ("DUAL", "IN9")]


def test_price_bands_short_file_marked_and_not_stored(tmp_path):
    db, home = tmp_path / "bands.sqlite", tmp_path / "bands-home"
    with closing(sqlite3.connect(db)) as con:
        con.executescript(
            "CREATE TABLE price_bands(date TEXT, symbol TEXT, series TEXT, band TEXT, remarks TEXT, "
            "PRIMARY KEY(date, symbol, series));"
        )
    header = "Symbol,Series,Security Name,Band,Remarks\n"

    def bands(n, prefix):
        return (header + "".join(f"{prefix}{i},EQ,{prefix}{i} LTD,20,-\n" for i in range(n))).encode()

    def ingest(body, day, prior):
        return store.ingest(db, home, "price_bands", day, prior, lambda key, _d: {"bands": body}[key])

    assert ingest(bands(20, "A"), PRIOR, dt.date(2026, 12, 18)) == 20
    with pytest.raises(ValueError, match="short"):
        ingest(bands(18, "B"), DAY, PRIOR)  # 10% fewer, cut cleanly at a line end
    assert json.loads((home / "short" / "price_bands" / f"{DAY}.json").read_text())["rows"] == 18
    assert (home / "objects" / raw.digest(bands(18, "B"))).exists()  # original kept
    assert not (home / "receipts" / "price_bands" / f"{DAY}.json").exists()
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("SELECT COUNT(*) FROM price_bands WHERE date=?", (str(DAY),)).fetchone()[0] == 0
    assert ingest(bands(19, "C"), DAY, PRIOR) == 19  # exactly 5% fewer is not short


def test_look_survives_pending_summary_valueerror(tmp_path, monkeypatch):
    monkeypatch.setenv("REALITY_DAILY_REMOTE", "")
    monkeypatch.setattr(runner.originals, "pending_summary", lambda *_: (_ for _ in ()).throw(ValueError("damaged")))
    sqlite3.connect(tmp_path / "empty.sqlite").close()
    status = runner.look(dt.datetime(2026, 12, 23, 8), tmp_path / "empty.sqlite", tmp_path)
    assert not status["success"] and any("upload queue" in why for why in status["unreadable"])


def test_staged_index_file_is_stored_reported_and_completed_next_evening(db, tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "SOURCES", {"nse_index": ("indices",)})
    monkeypatch.setattr(checks, "CORE_INDICES", frozenset({"Nifty 50", "Nifty Bank"}))
    nxt, later = dt.date(2026, 12, 23), dt.date(2026, 12, 24)
    whole = ("Nifty 50", "Nifty Bank", "Nifty Next 100", "Nifty50 USD")
    files = {DAY: whole, nxt: whole[:2], later: whole}

    def fetch(key, day):
        return index_file(files[day], f"{day:%d-%m-%Y}")

    def evening(day):
        args = (db, tmp_path, fetch, lambda *_: True, "fake:r", None, (PRIOR, DAY, nxt, later))
        runner.evening(dt.datetime.combine(day, dt.time(20)), *args)
        return json.loads((tmp_path / "full.json").read_bytes())

    def receipt(day):
        return json.loads((tmp_path / "receipts" / "nse_index" / f"{day}.json").read_bytes())

    assert "missing_names" not in evening(DAY)
    status = evening(nxt)  # the early file of the 23rd: two names of the 22nd are not there yet
    assert status["missing_names"] == {str(nxt): ["Nifty Next 100", "Nifty50 USD"]} and not status["behind"]
    assert receipt(nxt)["missing_names"] == ["Nifty Next 100", "Nifty50 USD"]
    files[nxt] = whole
    evening(later)
    assert "missing_names" not in receipt(nxt)
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("SELECT COUNT(*) FROM mkt_nse_index_daily WHERE date=?", (str(nxt),)).fetchone()[0] == 4
        assert store.verified(con, tmp_path, "nse_index", nxt)


def test_index_refetch_never_deletes_or_overwrites_and_core_names_are_required(db, tmp_path, monkeypatch):
    monkeypatch.setattr(checks, "CORE_INDICES", frozenset({"Nifty 50"}))

    def ingest(body, **kw):
        return store.ingest(db, tmp_path, "nse_index", DAY, PRIOR, lambda *_: body, **kw)

    with pytest.raises(ValueError, match="core index missing: Nifty 50"):
        ingest(index_file(("Nifty Bank",)))
    assert ingest(index_file(("Nifty 50", "Nifty Bank"))) == 2
    changed = index_file(("Nifty 50", "Nifty IT")).replace(
        b"Nifty 50,22/12/2026,99,101,98,100", b"Nifty 50,22/12/2026,99,101,98,101"
    )
    assert ingest(changed, refresh=True) == 1
    receipt = json.loads((tmp_path / "receipts" / "nse_index" / f"{DAY}.json").read_bytes())
    assert receipt["conflicts"] == 1  # the changed close; the absent Nifty Bank row is no conflict
    with closing(sqlite3.connect(db)) as con:
        got = con.execute("SELECT index_name, close FROM mkt_nse_index_daily ORDER BY index_name").fetchall()
    assert got == [("Nifty 50", 100), ("Nifty Bank", 100), ("Nifty IT", 100)]


def test_hung_feed_is_skipped_and_named_and_later_feeds_and_upload_still_run(db, tmp_path, monkeypatch):
    """The guard kills the whole worker; the next one skips that feed."""
    monkeypatch.setattr(runner, "HOME", tmp_path)
    monkeypatch.setattr(runner, "SOURCES", {"nse_index": ("indices",), VOLUME: ("volume",)})
    sent, fetched = [], []
    monkeypatch.setattr(runner.originals, "sync", lambda *_: sent.append(True) or {"pending": 0})
    calls = []

    class Killed(BaseException):
        pass

    def fetch(key, day):
        fetched.append(key)
        if key == "indices":
            raise Killed
        return volume(key, day)

    def supervise(command, budget, *_):
        calls.append(budget)
        try:
            args = (EVENING, db, tmp_path, fetch, lambda *_: True, "fake:r", None, (PRIOR, DAY))
            return runner.evening(*args), 100, ""
        except Killed:
            return 2, 100, "timeout fetch indices"

    monkeypatch.setattr(guard, "supervise", supervise)
    rc, written, reason = runner.supervise_feeds(["w"], 1_000_000_000)
    assert (rc, written, reason, calls) == (1, 200, "", [1_000_000_000, 999_999_900])
    assert fetched == ["indices", "volume"] and sent == [True]
    status = json.loads((tmp_path / "full.json").read_bytes())
    assert status["errors"] == {f"nse_index/{DAY}": "ValueError: timed out; the guard stopped this feed at fetch indices"}
    assert status["behind"] == {"nse_index": [str(DAY)]} and status["added"] == 5
    assert not (tmp_path / runner.RUNNING).exists() and runner.TIMED_OUT not in os.environ


def test_real_guard_timeout_inside_a_feed_is_followed_by_a_run_that_skips_it(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "HOME", tmp_path)
    script = tmp_path / "hang_worker.py"
    script.write_text(
        "import json, os, sys, time\n"
        "from pathlib import Path\n"
        "from reality_engine.scripts import daily_guard as guard\n"
        "home = Path(sys.argv[1])\n"
        "if not json.loads(os.environ['DAILY_TIMED_OUT']):\n"
        "    guard.atomic(home / 'running.json', 'nse_index/2026-12-22')\n"
        "    guard.step('fetch indices', 1)\n"
        "    time.sleep(30)\n"
        "(home / 'skipped.json').write_text(os.environ['DAILY_TIMED_OUT'])\n"
    )
    monkeypatch.setenv("PYTHONPATH", str(tmp_path) + os.pathsep + str(runner.ROOT))
    rc, _, reason = runner.supervise_feeds(["hang_worker", str(tmp_path)], 1_000_000_000)
    assert (rc, reason) == (0, "")
    assert json.loads((tmp_path / "skipped.json").read_text()) == ["nse_index/2026-12-22"]


@pytest.mark.parametrize(
    "stale_calls,rows_expected,complete_expected",
    [({1}, 120, True), ({2, 3}, 100, False), ({3}, 120, True), ({0}, 120, True), ({4, 5, 6}, 120, True)],
)
def test_stale_announcement_server_pages_are_asked_again(
    tmp_path, monkeypatch, stale_calls, rows_expected, complete_expected
):
    """Seen 23 December: totals 923, 923, 650, 923, 920 across one read.

    A page that answers stale twice is not asked a third time in the same fetch, so {2, 3}
    (page 3 stale on both allowed attempts) stays incomplete at the 100 rows of pages 1-2.
    """
    live, old, calls = _MovingList(120), _MovingList(60), []

    def request(url, referer):
        calls.append(url)
        return (old if len(calls) - 1 in stale_calls else live).request(url, referer)

    rows, complete = parsed(quiet(tmp_path, monkeypatch, request).fetch("bse_ann", DAY))
    assert len(rows) == rows_expected and complete is complete_expected


def test_padded_announcement_id_is_one_row(tmp_path):
    main, target, home = tmp_path / "m.sqlite", tmp_path / "bse_announcements.db", tmp_path / "h"
    with closing(sqlite3.connect(main)) as con:
        con.execute("CREATE TABLE security_master(bse_code TEXT, nse_symbol TEXT)")
    with closing(sqlite3.connect(target)) as con:
        con.execute(
            "CREATE TABLE ann(NEWSID TEXT PRIMARY KEY,SCRIP_CD,ATTACHMENTNAME,NEWSSUB,HEADLINE,CATEGORYNAME,"
            "SUBCATNAME,NEWS_DT,DT_TM,News_submission_dt,DissemDT,QUARTER_ID,Fld_Attachsize,ANNOUNCEMENT_TYPE,symbol)"
        )

    def ingest(item, **kw):
        body = ann_day([item])
        return store.ingest(target, home, "bse_announcements", DAY, PRIOR, lambda *_: body, main_db=main, **kw)

    assert ingest(ann_item("a")) == 1
    assert ingest(ann_item("a") | {"NEWSID": " a ", "ATTACHMENTNAME": "a.pdf"}, refresh=True) == 0
    with closing(sqlite3.connect(target)) as con:
        assert con.execute("SELECT NEWSID FROM ann").fetchall() == [("a",)]
    assert not store.open_conflicts(home)
    with pytest.raises(ValueError, match="invalid announcement row"):
        parsed(ann_day([ann_item("a") | {"NEWSID": "  "}]))


@pytest.mark.parametrize("answer", [b"", b"<html>busy</html>", ann_page([ann_item("a")], 2)])
def test_empty_html_or_short_page_is_a_failure(tmp_path, monkeypatch, answer):
    calls = []

    def request(url, referer):
        calls.append(url)
        return ann_page([ann_item("a")], 1) if len(calls) == 1 else answer

    with pytest.raises(ValueError, match="page 1 failed"):
        quiet(tmp_path, monkeypatch, request).fetch("bse_ann", DAY)


def test_announcements_without_a_stable_reread_are_stored_but_not_complete(tmp_path, monkeypatch):
    calls = []

    def one_new_each_time(url, referer):
        calls.append(url)
        return ann_page([ann_item(f"n{len(calls)}")], 1)

    rows, complete = parsed(quiet(tmp_path, monkeypatch, one_new_each_time).fetch("bse_ann", DAY))
    assert len(rows) > 1 and not complete and len(calls) == 1 + raw.ANN_ROUNDS
    assert parsed(ann_page([ann_item("a")], 1))[1] is False  # one read proves nothing


@pytest.mark.parametrize("totals,complete", [([2, 1, 1, 1], False), ([2, 2], True)])
def test_fallen_total_is_complete_only_if_every_id_seen_is_still_held(tmp_path, monkeypatch, totals, complete):
    calls = []

    def request(url, referer):
        total = totals[0] if not calls else totals[-1]
        calls.append(url)
        return ann_page([ann_item("a"), ann_item("b")][:total], total)

    rows, done = parsed(quiet(tmp_path, monkeypatch, request).fetch("bse_ann", DAY))
    assert sorted(r[0] for r in rows) == ["a", "b"] and done is complete
    assert len(calls) <= 2 + raw.ANN_ROUNDS * raw.ANN_TRIES


def test_announcement_feed_has_one_shared_time_and_request_limit(tmp_path, monkeypatch):
    """Spent budget is on disk: a restarted worker (a new Exchange) does not get it back.

    One day takes at most half the calendar day's budget, so the other half stays for another day.
    """
    moving = _MovingList(500)
    monkeypatch.setattr(raw, "ANN_REQUESTS", 4)
    assert parsed(quiet(tmp_path, monkeypatch, moving.request).fetch("bse_ann", DAY))[1] is False
    assert moving.calls == 2
    with pytest.raises(ValueError, match="limit reached"):
        quiet(tmp_path, monkeypatch, moving.request).fetch("bse_ann", DAY)
    assert moving.calls == 2
    clock = iter(range(0, 100_000, 500))
    monkeypatch.setattr(raw.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(raw, "ANN_REQUESTS", 600)
    slow = quiet(tmp_path / "slow", monkeypatch, moving.request)
    assert parsed(slow.fetch("bse_ann", DAY))[1] is False and moving.calls == 4
    with pytest.raises(ValueError, match="limit reached"):
        quiet(tmp_path / "slow", monkeypatch, moving.request).fetch("bse_ann", DAY)


def index_run(tmp_path, db, monkeypatch, files):
    monkeypatch.setattr(runner, "SOURCES", {"nse_index": ("indices",)})
    monkeypatch.setattr(checks, "CORE_INDICES", frozenset({"Nifty 50"}))
    calendar = (PRIOR, DAY, dt.date(2026, 12, 23))
    asked = []

    def fetch(key, day):
        asked.append(day)
        return index_file(files[day], f"{day:%d-%m-%Y}")

    def evening(at):
        rc = runner.evening(at, db, tmp_path, fetch, lambda *_: True, "fake:r", None, calendar)
        return rc, json.loads((tmp_path / "full.json").read_bytes())

    return evening, asked, calendar


def test_partial_index_day_is_open_everywhere_and_asked_again_the_same_evening(db, tmp_path, monkeypatch):
    nxt = dt.date(2026, 12, 23)
    whole = ("Nifty 50", "Nifty A", "Nifty B")
    files = {DAY: whole, nxt: whole[:1]}
    evening, asked, calendar = index_run(tmp_path, db, monkeypatch, files)
    assert evening(dt.datetime.combine(DAY, dt.time(20)))[0] == 0
    rc, status = evening(dt.datetime.combine(nxt, dt.time(20)))
    assert rc == 1 and not status["success"] and not status["behind"]
    assert status["feeds"] == {"nse_index": "incomplete"}
    assert status["incomplete"] == {f"nse_index/{nxt}": {"missing_names": ["Nifty A", "Nifty B"]}}
    seen = runner.look(dt.datetime.combine(dt.date(2027, 1, 5), dt.time(8)), db, tmp_path, calendar)
    assert seen["incomplete"] == status["incomplete"]  # still listed long after the seventh day
    sent = []
    done = subprocess.CompletedProcess([], 0)
    monkeypatch.setattr(runner.subprocess, "run", lambda *a, **k: sent.append(json.loads(k["input"])) or done)
    assert runner.report("failed", seen)
    assert "Nifty A, Nifty B" in sent[0]["next"] and sent[0]["numbers"]["incomplete"] == 1
    files[nxt] = whole
    asked.clear()
    rc, status = evening(dt.datetime.combine(nxt, dt.time(23, 45)))
    assert asked == [nxt] and rc == 0 and not status["incomplete"]


def test_changed_close_is_held_filed_and_never_success(db, tmp_path, monkeypatch):
    nxt = dt.date(2026, 12, 23)
    files = {DAY: ("Nifty 50", "Nifty A"), nxt: ("Nifty 50",)}
    evening, _, calendar = index_run(tmp_path, db, monkeypatch, files)
    evening(dt.datetime.combine(DAY, dt.time(20)))
    evening(dt.datetime.combine(nxt, dt.time(20)))
    original_file = globals()["index_file"]
    monkeypatch.setitem(
        globals(),
        "index_file",
        lambda names, date: original_file(names, date).replace(b"99,101,98,100", b"99,101,98,101"),
    )
    files[nxt] = ("Nifty 50", "Nifty A")
    rc, status = evening(dt.datetime.combine(nxt, dt.time(23, 45)))
    assert rc == 1 and status["conflicts"] == {f"nse_index/{nxt}": 1} and not status["incomplete"]
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("SELECT close FROM mkt_nse_index_daily WHERE date=? AND index_name='Nifty 50'", (str(nxt),)).fetchone() == (100,)
    look = runner.look(dt.datetime.combine(nxt, dt.time(23, 50)), db, tmp_path, calendar)
    assert look["conflicts"] == status["conflicts"]
    path = tmp_path / "conflicts" / "nse_index" / f"{nxt}.json"
    path.rename(path.with_name(f"{nxt}.reviewed.json"))
    assert not store.open_conflicts(tmp_path)


def test_unconfirmed_upload_is_not_success(db, tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "SOURCES", {VOLUME: ("volume",)})

    def refuse(*_):
        raise OSError("rclone exit 1")

    monkeypatch.setattr(raw, "upload", refuse)
    args = (EVENING, db, tmp_path, volume, lambda *_: True, "fake:r", None, (PRIOR, DAY))
    assert runner.evening(*args) == 1
    status = json.loads((tmp_path / "full.json").read_bytes())
    assert status["uploads"] == {"pending": 1, "drive_error": "OSError", "confirmed": 0} and not status["behind"]
    seen = runner.look(EVENING, db, tmp_path, (PRIOR, DAY))
    assert seen["pending"] == 1 and not seen["success"]
    monkeypatch.setattr(raw, "upload", confirm)
    assert runner.evening(*args) == 0


def test_a_list_that_never_settles_does_not_outgrow_the_file_limit(tmp_path, monkeypatch):
    """Live, 23 December: five passes of repeated pages passed 8 MB and nothing was stored."""
    items = [ann_item(f"a{i}") for i in range(500)]
    calls = []

    def request(url, referer):
        page = pageno(url)
        calls.append(page)
        if page == 1:
            items.insert(0, ann_item(f"new{len(calls)}"))
        return ann_page(items[(page - 1) * 50 : page * 50], len(items), page)

    body = quiet(tmp_path, monkeypatch, request).fetch("bse_ann", DAY)
    rows, complete = parsed(body)
    assert not complete and len(rows) >= 500 and len(calls) > 50
    assert len(body.split(b"\n")) <= 11 + 1 + raw.ANN_ROUNDS + 1  # one pass of pages and each page 1


# Repair 3: one success function, read fresh; each test below failed on 0dafe169d.


def ann_stores(tmp_path):
    main, target = tmp_path / "m.sqlite", tmp_path / "bse_announcements.db"
    with closing(sqlite3.connect(main)) as con:
        con.execute("CREATE TABLE security_master(bse_code TEXT, nse_symbol TEXT)")
    with closing(sqlite3.connect(target)) as con:
        con.execute(
            "CREATE TABLE ann(NEWSID TEXT PRIMARY KEY,SCRIP_CD,ATTACHMENTNAME,NEWSSUB,HEADLINE,CATEGORYNAME,"
            "SUBCATNAME,NEWS_DT,DT_TM,News_submission_dt,DissemDT,QUARTER_ID,Fld_Attachsize,ANNOUNCEMENT_TYPE,symbol)"
        )
    return main, target


def test_incomplete_refresh_of_the_first_day_is_not_success(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "SOURCES", {"bse_announcements": ("bse_ann",)})
    main, target = ann_stores(tmp_path)
    home, late = tmp_path / "h", []

    def fetch(key, day):
        item = ann_item(f"d{day.day}", day=str(day))
        if day == PRIOR and late:
            return ann_page([item], 1)  # one read proves nothing
        return ann_day([item])

    args = (EVENING, main, home, fetch, lambda *_: True, "fake:r", None, (PRIOR, DAY))
    late.append(True)
    assert runner.evening(*args) == 1
    status = json.loads((home / "full.json").read_bytes())
    key = f"bse_announcements/{PRIOR}"
    assert status["incomplete"][key]["seen"] == status["incomplete"][key]["published"] == 1
    assert key in runner.look(dt.datetime(2026, 12, 23, 8), main, home, (PRIOR, DAY))["incomplete"]
    late.clear()
    assert runner.evening(*args) == 0  # a later complete read closes it


@pytest.mark.parametrize("fails", ["fetch", "earlier feed"])
def test_failed_or_cut_off_refresh_stays_open(tmp_path, monkeypatch, fails):
    monkeypatch.setattr(runner, "SOURCES", {"bse_announcements": ("bse_ann",)})
    main, target = ann_stores(tmp_path)
    home = tmp_path / "h"

    class Killed(BaseException):
        pass

    def fetch(key, day):
        if day == PRIOR and fails == "fetch":
            raise ValueError("BSE down")
        if day == DAY and fails != "fetch":
            raise Killed
        return ann_day([ann_item(f"d{day.day}", day=str(day))])

    args = (EVENING, main, home, fetch, lambda *_: True, "fake:r", None, (PRIOR, DAY))
    if fails == "fetch":
        assert runner.evening(*args) == 1
    else:
        with pytest.raises(Killed):  # the deadline ends the worker before the refresh is reached
            runner.evening(*args)
    seen = runner.look(dt.datetime(2026, 12, 23, 8), main, home, (PRIOR, DAY))
    assert f"bse_announcements/{PRIOR}" in seen["incomplete"] and not seen["success"]


def test_complete_needs_identical_page_ones_around_one_whole_round(tmp_path, monkeypatch):
    """The review's sequence: totals 50,49x6 ... then 48 and 50; the last two page 1 reads differ."""
    pattern = ([50] + [49] * 6) * 2 + [48] * 6 + [50]
    items = [ann_item(f"a{i}") for i in range(50)]
    calls = []

    def request(url, referer):
        total = pattern[min(len(calls), len(pattern) - 1)] if len(calls) < len(pattern) else 40 + len(calls) % 7
        calls.append(total)
        return ann_page(items[:total], total)

    assert parsed(quiet(tmp_path, monkeypatch, request).fetch("bse_ann", DAY))[1] is False
    steady = quiet(tmp_path / "steady", monkeypatch, _MovingList(120).request)
    assert parsed(steady.fetch("bse_ann", DAY))[1] is True


def test_changed_filed_field_is_a_conflict_and_the_others_are_stored(tmp_path, monkeypatch):
    main, target = ann_stores(tmp_path)
    home = tmp_path / "h"
    pages = [[ann_item("a"), ann_item("b")], [ann_item("a") | {"HEADLINE": "changed"}, ann_item("b")]]
    calls = []

    def request(url, referer):
        calls.append(url)
        return ann_page(pages[min(len(calls) - 1, 1)], 2)

    body = quiet(tmp_path, monkeypatch, request).fetch("bse_ann", DAY)
    assert store.ingest(target, home, "bse_announcements", DAY, PRIOR, lambda *_: body, main_db=main) == 1
    with closing(sqlite3.connect(target)) as con:
        assert con.execute("SELECT NEWSID FROM ann").fetchall() == [("b",)]
    assert store.open_conflicts(home) == {f"bse_announcements/{DAY}": 1}


def test_upload_queue_is_counted_again_at_every_check(db, tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "SOURCES", {VOLUME: ("volume",)})
    args = (EVENING, db, tmp_path, volume, lambda *_: True, "fake:r", None, (PRIOR, DAY))
    assert runner.evening(*args) == 0
    morning = dt.datetime(2026, 12, 23, 8)
    assert runner.look(morning, db, tmp_path, (PRIOR, DAY))["success"]
    raw.preserve(tmp_path, b"added after the run")
    seen = runner.look(morning, db, tmp_path, (PRIOR, DAY))
    assert seen["pending"] == 1 and not seen["success"]


def test_announcement_budget_and_incomplete_reads_are_on_disk(tmp_path, monkeypatch):
    calls = []

    def one_new_each_time(url, referer):
        calls.append(url)
        return ann_page([ann_item(f"n{len(calls)}")], 1)

    quiet(tmp_path, monkeypatch, one_new_each_time).fetch("bse_ann", DAY)
    used = json.loads((tmp_path / "budget" / f"bse_ann-{DAY}.json").read_bytes())
    assert used["requests"] == len(calls)
    (note,) = (tmp_path / "reads" / "bse_ann").iterdir()
    reads = json.loads(note.read_bytes())["reads"]
    assert [r["ids"] for r in reads][:2] == [["n1"], ["n2"]] and {"at", "page", "total"} <= reads[0].keys()


def test_filed_conflicts_are_appended_never_replaced(tmp_path):
    first, second = {"table": "t", "held": [1], "incoming": [2]}, {"table": "t", "held": [1], "incoming": [3]}
    store.file_conflicts(tmp_path, "f", DAY, [first])
    store.file_conflicts(tmp_path, "f", DAY, [second])
    path = tmp_path / "conflicts" / "f" / f"{DAY}.json"
    assert json.loads(path.read_bytes()) == [first, second]
    path.rename(path.with_name(f"{DAY}.reviewed.json"))
    store.file_conflicts(tmp_path, "f", DAY, [first, second])
    assert not store.open_conflicts(tmp_path)


@pytest.mark.parametrize("queue_state", ["empty", "full", "unreadable"])
@pytest.mark.parametrize("conflict", [False, True])
@pytest.mark.parametrize("day", [DAY, PRIOR])
@pytest.mark.parametrize("feed_state", ["ok", "partial", "failed"])
def test_one_success_function(db, tmp_path, monkeypatch, feed_state, day, conflict, queue_state):
    monkeypatch.setattr(runner, "SOURCES", {VOLUME: ("volume",)})
    calendar = (dt.date(2026, 11, 8), PRIOR, DAY)
    args = (EVENING, db, tmp_path, volume, lambda *_: True, "fake:r", None, calendar)
    assert runner.evening(*args) == 0
    receipt = tmp_path / "receipts" / VOLUME / f"{day}.json"
    if feed_state == "partial":
        guard.atomic(receipt, json.loads(receipt.read_bytes()) | {"complete": False})
    if feed_state == "failed":
        store.mark_open(tmp_path, VOLUME, day, "late read not finished")
    if conflict:
        store.file_conflicts(tmp_path, VOLUME, day, [{"table": "t"}])
    if queue_state == "full":
        raw.preserve(tmp_path, b"waiting")
    if queue_state == "unreadable":

        def broken(*_):
            raise PermissionError("objects folder")

        monkeypatch.setattr(raw, "pending_summary", broken)
    morning = dt.datetime(2026, 12, 23, 8)
    state = runner.verdict(morning, db, tmp_path, calendar, "fake:r")
    good = feed_state == "ok" and not conflict and queue_state == "empty"
    assert state["success"] is good
    assert runner.look(morning, db, tmp_path, calendar)["success"] is good
    assert bool(runner.open_text(state)) is not good


def test_demerger_correction_is_dry_by_default_exact_and_reversible(tmp_path, capsys):
    from reality_engine.scripts import fix_demerger_types as fix

    path, saved = tmp_path / "c.sqlite", tmp_path / "undo.json"
    with closing(sqlite3.connect(path)) as con, con:
        con.execute("CREATE TABLE corporate_actions(id INTEGER PRIMARY KEY,isin,subject,ex_date,action_type)")
        con.executemany(
            "INSERT INTO corporate_actions VALUES(?,?,?,?,'MERGER')",
            [(1, "I1", "Demerger", "d"), (2, "I2", "Scheme of Merger", "d"), (3, "I3", "Merger/Demerger", "d")],
        )

    def types():
        with closing(sqlite3.connect(path)) as con:
            return [r[0] for r in con.execute("SELECT action_type FROM corporate_actions ORDER BY id")]

    assert fix.main(["--db", str(path)]) == 0 and types() == ["MERGER"] * 3 and not saved.exists()
    assert fix.main(["--db", str(path), "--apply", "--saved", str(saved)]) == 0
    assert types() == ["DEMERGER", "MERGER", "MERGER"]
    assert [r["id"] for r in json.loads(saved.read_bytes())] == [1]
    assert fix.main(["--db", str(path), "--undo", "--saved", str(saved)]) == 0 and types() == ["MERGER"] * 3
    with pytest.raises(ValueError, match="not as saved"):
        fix.main(["--db", str(path), "--undo", "--saved", str(saved)])


def test_identity_build_protects_price_steps_for_demergers():
    source = (Path(__file__).parents[1] / "scripts" / "identity_build.py").read_text(encoding="utf8")
    assert 'if at in ("BONUS", "RIGHTS", "MERGER", "DEMERGER"):' in source


def test_incomplete_read_note_survives_a_killed_worker(tmp_path, monkeypatch):
    class Killed(BaseException):
        pass

    calls = []

    def request(url, referer):
        calls.append(url)
        if len(calls) == 3:
            raise Killed
        return ann_page([ann_item(f"n{len(calls)}")], 1)

    with pytest.raises(Killed):
        quiet(tmp_path, monkeypatch, request).fetch("bse_ann", DAY)
    (note,) = (tmp_path / "reads" / "bse_ann").iterdir()
    assert json.loads(note.read_bytes())["seen"] == 2


# Repair 4 tests: each fails on 7ad728035.


def test_page_totals_must_agree_across_every_page_of_a_round(tmp_path, monkeypatch):
    """51 / 52 / 51 with identical page 1 reads is incomplete; 51 / 51 / 51 is complete."""
    first = ann_page([ann_item(f"a{i}") for i in range(50)], 51, 1)
    wrong_total = ann_page([ann_item("a49"), ann_item("a50")], 52, 2)
    assert parsed(b"\n".join([ROUND, first, wrong_total, first]))[1] is False

    def request(url, referer):
        return wrong_total if pageno(url) == 2 else first

    rows, complete = parsed(quiet(tmp_path, monkeypatch, request).fetch("bse_ann", DAY))
    assert complete is False and len(rows) == 51

    tail = ann_page([ann_item("a50")], 51, 2)
    assert parsed(b"\n".join([ROUND, first, tail, first]))[1] is True


def test_disclosure_order_and_new_ids_are_added(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "SOURCES", {"bse_announcements": ("bse_ann",)})
    main, target = ann_stores(tmp_path)
    home = tmp_path / "h"
    nxt = dt.date(2026, 12, 23)
    days = {
        PRIOR: [ann_item("p1", day=str(PRIOR))],
        DAY: [ann_item("d1", day=str(DAY))],
        nxt: [ann_item("n1", day=str(nxt))],
    }
    calls = []

    def request(url, referer):
        stamp = url.split("strPrevDate=")[1][:8]
        day = dt.datetime.strptime(stamp, "%Y%m%d").date()
        page = pageno(url)
        calls.append((day, page))
        items = days[day]
        return ann_page(items[(page - 1) * 50 : page * 50], len(items), page)

    def evening(now_day):
        exchange = raw.Exchange(home, now_day)
        monkeypatch.setattr(raw, "step", lambda *_: None)
        monkeypatch.setattr(raw.time, "sleep", lambda *_: None)
        exchange.request = request
        calls.clear()
        rc = runner.evening(
            dt.datetime.combine(now_day, dt.time(20)),
            main,
            home,
            exchange.fetch,
            lambda *_: True,
            "fake:r",
            None,
            (PRIOR, DAY, nxt),
        )
        return rc, list(calls)

    assert evening(DAY) == (0, [(DAY, 1), (DAY, 1), (PRIOR, 1), (PRIOR, 1)])
    receipt_path = home / "receipts" / "bse_announcements" / f"{DAY}.json"
    receipt = json.loads(receipt_path.read_bytes())
    guard.atomic(receipt_path, receipt | {"complete": False})
    # today (nxt) first, then the open day (DAY) full re-read, then the closed day (PRIOR), also a full round
    assert evening(nxt) == (0, [(nxt, 1), (nxt, 1), (DAY, 1), (DAY, 1), (PRIOR, 1), (PRIOR, 1)])
    days[DAY].insert(0, ann_item("d2", day=str(DAY)))
    rc, seen = evening(nxt)
    assert rc == 0 and seen.count((DAY, 1)) == 2  # changed page 1 total: full round, new row added
    with closing(sqlite3.connect(target)) as con:
        assert con.execute("SELECT NEWSID FROM ann WHERE NEWSID='d2'").fetchone() == ("d2",)


def test_closed_day_with_a_change_only_on_page_two_is_read_whole(tmp_path, monkeypatch):
    """Same total, same page 1, another last id: a closed day must not be answered from the stored list."""
    monkeypatch.setattr(runner, "SOURCES", {"bse_announcements": ("bse_ann",)})
    main, target = ann_stores(tmp_path)
    home = tmp_path / "h"
    items = {PRIOR: [ann_item(f"p{n}", day=str(PRIOR)) for n in range(53)], DAY: [ann_item("d1", day=str(DAY))]}
    calls = []

    def request(url, referer):
        day = dt.datetime.strptime(url.split("strPrevDate=")[1][:8], "%Y%m%d").date()
        page = pageno(url)
        calls.append((day, page))
        return ann_page(items[day][(page - 1) * 50 : page * 50], len(items[day]), page)

    def evening(hour):
        exchange = raw.Exchange(home, DAY)
        monkeypatch.setattr(raw, "step", lambda *_: None)
        monkeypatch.setattr(raw.time, "sleep", lambda *_: None)
        exchange.request = request
        calls.clear()
        at = dt.datetime.combine(DAY, dt.time(hour))
        return runner.evening(at, main, home, exchange.fetch, lambda *_: True, "fake:r", None, (PRIOR, DAY))

    assert evening(20) == 0
    items[PRIOR][-1] = ann_item("late", day=str(PRIOR))
    evening(21)
    assert [page for day, page in calls if day == PRIOR] == [1, 2, 1]
    with closing(sqlite3.connect(target)) as con:
        assert con.execute("SELECT NEWSID FROM ann WHERE NEWSID='late'").fetchone() == ("late",)


def test_each_day_gets_at_most_half_the_announcement_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(raw, "ANN_REQUESTS", 8)  # half is 4 requests for one day
    moving, stable = _MovingList(500), _MovingList(51)

    def request(url, referer):
        stamp = url.split("strPrevDate=")[1][:8]
        return (moving if stamp == "20261222" else stable).request(url, referer)

    exchange = raw.Exchange(tmp_path, DAY)
    monkeypatch.setattr(raw, "step", lambda *_: None)
    monkeypatch.setattr(raw.time, "sleep", lambda *_: None)
    exchange.request = request
    assert parsed(exchange.fetch("bse_ann", DAY))[1] is False and moving.calls == 4
    assert parsed(exchange.fetch("bse_ann", PRIOR))[1] is True and stable.calls == 3


def test_day_with_late_read_receipt_is_still_refreshed_before_seven_days(db, tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "SOURCES", {"nse_pit": ("nse_pit_eq", "nse_pit_sme")})
    calendar = (PRIOR, DAY, dt.date(2026, 12, 23))
    late = set()

    def fetch(key, day):
        segment = "SME" if key.endswith("sme") else "EQ"
        base = f"55{day.day:02d}0"
        rows = [pit_row(base, day=day.strftime("%d-%b-%Y"), segment=segment)]
        if day in late:
            rows.append(
                pit_row(f"55{day.day:02d}9", day=day.strftime("%d-%b-%Y"), segment=segment)
                | {"broadcastDateTime": f"{day:%d-%b-%Y} 23:32:51"}
            )
        return pit_body(rows)

    def evening(at):
        return runner.evening(at, db, tmp_path, fetch, lambda *_: True, "fake:r", None, calendar)

    assert evening(dt.datetime.combine(DAY, dt.time(20))) == 0
    assert evening(dt.datetime.combine(dt.date(2026, 12, 23), dt.time(20))) == 0
    late.add(PRIOR)  # arrives after PRIOR's late read on 22 Dec; still refreshed six days later
    assert evening(dt.datetime.combine(DAY + dt.timedelta(days=6), dt.time(20))) == 0
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("SELECT 1 FROM mkt_nse_pit_filings WHERE app_id='55219'").fetchone() == (1,)


def test_missing_baseline_disclosure_receipt_is_open_not_success(db, tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "SOURCES", {"nse_pit": ("nse_pit_eq", "nse_pit_sme")})

    def fetch(key, day):
        segment = "SME" if key.endswith("sme") else "EQ"
        return pit_body([pit_row(f"55{day.day:02d}0", day=day.strftime("%d-%b-%Y"), segment=segment)])

    args = (EVENING, db, tmp_path, fetch, lambda *_: True, "fake:r", None, (PRIOR, DAY))
    assert runner.evening(*args) == 0
    baseline = tmp_path / "receipts" / "nse_pit" / f"{PRIOR}.json"
    assert baseline.exists()
    baseline.unlink()
    status = runner.look(dt.datetime(2026, 12, 23, 8), db, tmp_path, (PRIOR, DAY))
    assert not status["success"] and status["behind"] == {"nse_pit": [str(PRIOR)]}


def test_paths_are_pointed_at_tmp(tmp_path):
    from reality_engine.scripts import patrol

    assert tmp_path in runner.HOME.parents and tmp_path in runner.DB.parents
    assert tmp_path in patrol.ROOT["PC"].parents and runner.REMOTE == "fake:r"


def test_fixture_refuses_a_write_outside_tmp(tmp_path):
    with pytest.raises(AssertionError, match="outside"):
        (tmp_path.parent / "leak-outside-tmp.txt").write_text("x")


# T-264: the 24 December run.


@pytest.mark.parametrize("code", [0, 1])
def test_pythonw_supervisor_gets_the_workers_true_exit_code(tmp_path, code):
    """The task runs under pythonw with no std handles: a child that printed ended with 120."""
    (tmp_path / "child_says.py").write_text(
        f"import sys\nprint('status line')\nprint('child error', file=sys.stderr)\nsys.exit({code})\n"
    )
    parent = tmp_path / "parent.py"
    parent.write_text(
        "import sys\nfrom pathlib import Path\nfrom reality_engine.scripts import daily_guard as guard\n"
        "Path(sys.argv[1]).write_text(str(guard.supervise(['child_says'], seconds=60)[0]))\n"
    )
    out, log = tmp_path / "rc", tmp_path / "worker.log"
    env = {**os.environ, "PYTHONPATH": str(tmp_path) + os.pathsep + str(runner.ROOT), "DAILY_LOG": str(log)}
    env.pop("DAILY_WATCH", None)
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    subprocess.run([str(pythonw), str(parent), str(out)], env=env, creationflags=subprocess.DETACHED_PROCESS,
                   timeout=90, check=True)  # fmt: skip
    assert out.read_text() == str(code)
    assert "status line" in log.read_text() and "child error" in log.read_text()


@pytest.mark.parametrize("prior_first,complete", [("a0", True), ("other", False)])
def test_prior_receipt_page1_counts_when_this_run_read_page1_twice(prior_first, complete):
    """22 December: 807 held, 807 published, never closed because this run's two page 1 reads were close."""
    items = [ann_item(f"a{i}") for i in range(60)]

    def page(number_, at):
        return json.dumps(
            json.loads(ann_page(items[(number_ - 1) * 50 : number_ * 50], 60, number_)) | {"at": at, "run": "now"}
        ).encode()

    body = b"\n".join([page(1, "2026-12-24T04:00:00"), page(2, "2026-12-24T04:00:05"), page(1, "2026-12-24T04:00:10")])
    ids = [i["NEWSID"] for i in items[:50]]
    prior = {"total": 60, "ids": [prior_first, *ids[1:]], "at": "2026-12-24T03:00:00", "run": "old", "max_total": 60}
    read = checks.announcement_read(body, DAY, {})
    verdict = checks.announcement_verdict(DAY, read, {i["NEWSID"] for i in items}, prior, dt.date(2026, 12, 24))
    assert verdict[0] is complete


def test_stale_middle_page_is_asked_again_after_the_other_pages(tmp_path, monkeypatch):
    """BSE's stale copy of a page answers again when asked seconds later; all 24 December repeats matched."""
    live, old, asked = _MovingList(200), _MovingList(60), []

    def request(url, referer):
        page = pageno(url)
        cached = page == 2 and (2 not in asked or asked[-1] == 2)
        asked.append(page)
        return (old if cached else live).request(url, referer)

    rows, complete = parsed(quiet(tmp_path, monkeypatch, request).fetch("bse_ann", DAY))
    assert len(rows) == 200 and complete and asked.count(2) == 2


def test_each_calendar_month_request_has_its_own_deadline(tmp_path, monkeypatch):
    """Four slow month requests shared one 55 second deadline, and the guard stopped the feed."""
    events = []
    exchange = quiet(tmp_path, monkeypatch, lambda url, referer: events.append("ask") or b"[]")
    monkeypatch.setattr(raw, "step", lambda *_: events.append("step"))
    exchange.fetch("bm_eq", DAY)
    assert events == ["step", "ask"] * len(checks.month_windows(DAY))


def test_evening_has_its_own_announcement_time_and_the_newest_day_a_full_round(tmp_path, monkeypatch):
    """24 December: the 04:00 runs had used 1,134.5 of 1,200 seconds of the date the 20:00 run shares."""
    newest, older, clock = dt.date(2026, 12, 24), dt.date(2026, 12, 23), [0.0]
    count = {newest: 900, older: 990}
    early = tmp_path / "budget" / f"bse_ann-{newest}.json"
    early.parent.mkdir(parents=True)
    spent = {"requests": 147, "seconds": 1134.5, "days": {str(older): {"requests": 72, "seconds": 556.5}}}
    early.write_text(json.dumps(spent))
    monkeypatch.setattr(raw, "step", lambda *_: None)
    monkeypatch.setattr(raw.time, "sleep", lambda *_: None)
    monkeypatch.setattr(raw.time, "monotonic", lambda: clock[0])

    def request(url, referer):
        clock[0] += 10
        day = newest if "strPrevDate=20261224" in url else older
        items = [ann_item(f"{day.day}-{i}", day=str(day)) for i in range(count[day])]
        return ann_page(items[(pageno(url) - 1) * 50 : pageno(url) * 50], len(items), pageno(url))

    def run(at, day):
        exchange = raw.Exchange(tmp_path, at.date(), at=at, newest=newest)
        exchange.request = request
        return checks.bse_announcements(exchange.fetch("bse_ann", day), day, {})

    evening = dt.datetime(2026, 12, 24, 20)
    for day in (newest, older):
        rows, complete = run(evening, day)[:2]
        assert len(rows) == count[day] and complete
    own = json.loads((tmp_path / "budget" / f"bse_ann-{newest}-evening.json").read_bytes())
    date = json.loads(early.read_bytes())
    assert own["seconds"] == 400 and date["seconds"] == 1134.5 and date["requests"] == 147 + 19 + 21
    # Half the window (100 s) is less than one round (190 s): the newest day still finishes it.
    monkeypatch.setattr(raw, "ANN_SECONDS", 200)
    next_day = dt.datetime(2026, 12, 26, 2)  # after midnight: still the window of the 25th
    assert run(next_day, newest)[1] is True
    assert (tmp_path / "budget" / "bse_ann-2026-12-25-evening.json").exists()
    older_left = run(next_day, older)  # what is left of the 200 s goes to the older day
    assert older_left[1] is False


@pytest.mark.parametrize("later_read", [965, 990])
def test_stale_list_does_not_close_a_day_that_published_more(tmp_path, later_read):
    main, target = ann_stores(tmp_path)
    home = tmp_path / "h"
    items = [ann_item(f"a{i}") for i in range(990)]

    def ingest(rows, total):
        def page(number_):
            return ann_page(rows[(number_ - 1) * 50 : number_ * 50], total, number_)

        lines = [page(n) for n in range(1, -(-len(rows) // 50) + 1)] + [page(1)]
        body = b"\n".join([ROUND, *lines])
        store.ingest(target, home, "bse_announcements", DAY, PRIOR, lambda *_: body, main_db=main, refresh=True)
        return json.loads((home / "receipts" / "bse_announcements" / f"{DAY}.json").read_bytes())

    short = [ann_page(items[:50], 990, 1)] + [ann_page(items[n * 50 - 50 : n * 50], 965, n) for n in range(2, 20)]
    store.ingest(target, home, "bse_announcements", DAY, PRIOR, lambda *_: b"\n".join(short), main_db=main,
                 refresh=True)  # fmt: skip
    ingest(items[50:965] + items[:50], 965)  # holds 965 of 990
    receipt = ingest(items[:later_read], later_read)
    assert receipt["page1"]["max_total"] == 990
    assert receipt["complete"] is (later_read == 990)
    if later_read == 965:
        assert (receipt["held"], receipt["published"], receipt["reason"]) == (965, 965, "higher total seen earlier")
        assert ingest(items[:965], 965)["page1"]["max_total"] == 990  # carried again


def test_a_failed_read_does_not_lose_the_published_count(tmp_path, monkeypatch):
    """Page 1 says 51, page 2 is refused: a later stale list of 50 stays open, the full 51 closes the day."""
    main, target = ann_stores(tmp_path)
    home = tmp_path / "h"
    items = [ann_item(str(i)) for i in range(51)]
    monkeypatch.setattr(raw.time, "sleep", lambda *_: None)

    def ingest(answer):
        exchange = raw.Exchange(home, DAY)
        exchange.request = answer
        store.ingest(target, home, "bse_announcements", DAY, PRIOR, exchange.fetch, main_db=main, refresh=True)
        return json.loads((home / "receipts" / "bse_announcements" / f"{DAY}.json").read_bytes())

    def refused(url, *_, **__):
        if pageno(url) == 2:
            raise PermissionError("blocked")
        return ann_page(items[:50], 51)

    def whole(url, *_, **__):
        n = pageno(url)
        return ann_page(items[(n - 1) * 50 : n * 50], 51, n)

    with pytest.raises(PermissionError):
        ingest(refused)
    receipt = ingest(lambda *_, **__: ann_page(items[1:], 50))
    assert receipt["complete"] is False and receipt["reason"] == "higher total seen earlier"
    assert receipt["page1"]["max_total"] == 51
    receipt = ingest(whole)
    assert (receipt["complete"], receipt["held"] if "held" in receipt else receipt["loaded"][0]) == (True, 51)


@pytest.mark.parametrize("kept", [
    {"session": str(DAY), "max_total": False}, {"session": str(DAY), "max_total": 50.9},
    {"session": "2020-01-01", "max_total": 50}, {"session": str(DAY), "max_total": -1}, [50], {},
])  # fmt: skip
def test_a_damaged_published_count_never_closes_a_day(tmp_path, monkeypatch, kept):
    main, target = ann_stores(tmp_path)
    home = tmp_path / "h"
    monkeypatch.setattr(raw.time, "sleep", lambda *_: None)
    path = home / "published" / "bse_ann" / f"{DAY}.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(kept))
    exchange = raw.Exchange(home, DAY)
    exchange.request = lambda *_, **__: ann_page([ann_item(str(i)) for i in range(50)], 50)
    with pytest.raises(ValueError):
        store.ingest(target, home, "bse_announcements", DAY, PRIOR, exchange.fetch, main_db=main, refresh=True)
    receipt = home / "receipts" / "bse_announcements" / f"{DAY}.json"
    assert not receipt.exists() or not json.loads(receipt.read_bytes())["complete"]
    assert json.loads(path.read_text()) == kept


@pytest.mark.parametrize("line", ["bad api_key=ab12", "{\"token\": \"ab12\"}", "'secret':'ab12'", "Authorization: Bearer ab12"])
def test_short_secrets_never_reach_the_crash_line(tmp_path, line):
    (tmp_path / "w.log").write_text(line)
    assert "ab12" not in runner.last_line(tmp_path / "w.log", 0)


@pytest.mark.parametrize("notice", [True, False])
def test_worker_crash_leaves_its_reason_and_sends_the_notice(tmp_path, monkeypatch, notice):
    monkeypatch.setattr(runner, "HOME", tmp_path)
    monkeypatch.delenv("DAILY_LOG", raising=False)
    sent, launched = [], []

    def feeds(command, budget):
        Path(os.environ["DAILY_LOG"]).write_text(
            "Traceback (most recent call last):\n"
            r"ImportError: no x from D:\Owner\a b\c.py key=abcd1234efgh5678ijkl9012" + "\n"
        )
        return 1, 10, ""

    def child(command, *_, **__):
        launched.append(command[-1])
        return (0 if notice else 1), 5, ""

    monkeypatch.setattr(runner, "supervise_feeds", feeds)
    monkeypatch.setattr(runner.guard, "supervise", child)
    monkeypatch.setattr(runner, "report", lambda *a: sent.append(a) or True)
    assert runner.run(["evening"]) == 1
    error = json.loads((tmp_path / "full.json").read_bytes())["error"]
    assert error.startswith("worker exited 1: ImportError: no x from") and launched == [error]
    assert "Owner" not in error and "c.py" not in error and "abcd1234" not in error
    assert [a[0] for a in sent] == ([] if notice else ["failed"])  # the parent sends it if the child cannot


def test_error_names_the_calendar_step_the_guard_killed(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "HOME", tmp_path)
    calls = []

    def supervise(command, budget, seconds):
        calls.append(command)
        if len(calls) == 1:
            guard.atomic(tmp_path / runner.RUNNING, "results_calendar refetch/2026-12-22")
            return 2, 0, "timeout fetch bm_eq 01-2027"
        with pytest.raises(ValueError, match="fetch bm_eq 01-2027"):
            runner.step_key("results_calendar refetch", DAY, tmp_path)
        return 0, 0, ""

    monkeypatch.setattr(runner.guard, "supervise", supervise)
    runner.supervise_feeds(["x"], 1_000_000_000)
    names = []
    exchange = quiet(tmp_path, monkeypatch, lambda url, referer: b"[]")
    monkeypatch.setattr(raw, "step", lambda name, *_: names.append(name))
    exchange.fetch("bm_eq", DAY)
    assert names[0] == "fetch bm_eq 12-2026"


def filings_world(db, tmp_path, monkeypatch, *, rows):
    """Add the search tables to a scratch db and a tiny announcement store beside it."""
    monkeypatch.setattr(runner, "LATEST_FILINGS", True)
    with closing(sqlite3.connect(db)) as con:
        con.executescript("""
        create table master_companies(isin text, nse_symbol text, bse_code text);
        create table symbol_isin_history(exchange text, symbol text, isin text, first_date text, last_date text);
        insert into master_companies values('INE1', 'ABC', '500001');
        insert into symbol_isin_history values('BSE', '500001', 'INE2', '2026-01-01', '2026-12-24'),
          ('NSE', 'ABC', 'INE2', '2026-01-01', '2026-12-24');
        create table corporate_documents(id integer primary key, isin text, symbol text, doc_type text, title text,
          doc_date text, source_url text unique, is_processed int, source text, discovery_source text,
          event_date text, event_source text, publication_date text);
        create table raw_documents(doc_id integer primary key, title text, source_type text, published_date text,
          isin_x text, source_url text unique, sha256_hash text unique, symbol text, isin text, symbol_source text,
          event_date text, event_source text);
        create table document_chunks(chunk_id integer primary key, doc_id int, chunk_index int, content text,
          published_date text, symbol text, isin text, event_date text, event_source text);
        create virtual table intelligence_fts using fts5(chunk_id unindexed, symbol, isin,
          source_type unindexed, document_date unindexed, document_text);
        """)
    ann = tmp_path / "bse_announcements.db"
    with sqlite3.connect(ann) as con:
        con.execute("create table ann(DT_TM text, SUBCATNAME text, ATTACHMENTNAME text, HEADLINE text,"
                    " NEWSSUB text, SCRIP_CD text, symbol text)")
        con.executemany("insert into ann values(?,?,?,?,?,?,?)", rows)
    monkeypatch.setattr(filings, "pdf_pages", lambda body: body.decode("utf-8").split("\f"))


def filings_rows(day=DAY):
    return [
        (f"{day}T10:00:00", "Investor Presentation", "a.pdf", "Deck", "Disclosure", "500001", "ABC"),
        (f"{day}T11:00:00", "Earnings Call Transcript", "b.pdf", "Earnings call transcript",
         "Disclosure", "500001", "ABC"),
    ]


def test_latest_filings_daily_step_loads_and_rerun_adds_nothing(db, tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "SOURCES", {VOLUME: ("volume",)})
    filings_world(db, tmp_path, monkeypatch, rows=filings_rows())
    calls = []
    bodies = {"a.pdf": ("deck content " * 100).encode(), "b.pdf": ("call content moderator " * 80).encode()}

    def download(name):
        calls.append(name)
        return bodies.get(name)

    args = (EVENING, db, tmp_path, volume, runner.report, "fake:r", None, (PRIOR, DAY))
    assert runner.evening(*args, download=download) == 0
    status = json.loads((tmp_path / "full.json").read_bytes())
    assert status["success"] is True and status["errors"] == {}
    assert status["latest_filings"] == {"ok": True, "day": str(DAY)}
    assert status["filings_step"]["fetch"]["fetched"] == 2
    assert status["filings_step"]["load"]["documents"] == 2
    assert status["filings_step"]["check"]["ok"] is True
    assert sorted(calls) == ["a.pdf", "b.pdf"] and len(calls) == 2
    with closing(sqlite3.connect(db)) as con:
        first = con.execute("select count(*) from raw_documents").fetchone()[0]
        chunks = con.execute("select count(*) from document_chunks").fetchone()[0]
    assert first == 2 and chunks > 0
    assert json.loads((tmp_path / "controller" / "status" / "daily-ingest.json").read_bytes())["state"] == "done"

    assert runner.evening(*args, download=download) == 0
    again = json.loads((tmp_path / "full.json").read_bytes())
    assert again["success"] is True
    assert again["filings_step"]["fetch"]["fetched"] == 0
    assert again["filings_step"]["fetch"]["already_held"] == 2
    assert again["filings_step"]["load"]["documents"] == 0
    assert len(calls) == 2  # nothing downloaded again
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("select count(*) from raw_documents").fetchone()[0] == first
        assert con.execute("select count(*) from document_chunks").fetchone()[0] == chunks


def test_latest_filings_failed_check_is_reported_without_stopping_other_feeds(db, tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "SOURCES", {VOLUME: ("volume",)})
    filings_world(db, tmp_path, monkeypatch, rows=filings_rows())

    def download(name):
        return ("deck content " * 100).encode() if name == "a.pdf" else None  # transcript cannot be fetched

    args = (EVENING, db, tmp_path, volume, runner.report, "fake:r", None, (PRIOR, DAY))
    assert runner.evening(*args, download=download) == 1
    status = json.loads((tmp_path / "full.json").read_bytes())
    assert status["success"] is False and status["latest_filings"]["ok"] is False
    assert "STALE" in status["latest_filings"]["reason"]
    assert status["filings_step"]["fetch"]["not_downloaded"] == 1
    assert status["filings_step"]["check"]["ok"] is False
    assert status["added"] == 5 and status["errors"][f"latest_filings/{DAY}"].startswith("check:")
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("select count(*) from mkt_nse_participant where kind='vol'").fetchone()[0] == 5
        assert store.verified(con, tmp_path, VOLUME, DAY)
    board = json.loads((tmp_path / "controller" / "status" / "daily-ingest.json").read_bytes())
    assert board["state"] == "failed" and "latest filings" in board["blocker"]
    assert "STALE" in board["blocker"]
    assert runner.look(dt.datetime(2026, 12, 23, 8), db, tmp_path, (PRIOR, DAY))["success"] is False


def test_latest_filings_fetch_failure_does_not_stop_other_steps_and_resumes(db, tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "SOURCES", {VOLUME: ("volume",)})
    filings_world(db, tmp_path, monkeypatch, rows=filings_rows())

    def refused(name):
        raise PermissionError("403")

    args = (EVENING, db, tmp_path, volume, runner.report, "fake:r", None, (PRIOR, DAY))
    assert runner.evening(*args, download=refused) == 1
    failed = json.loads((tmp_path / "full.json").read_bytes())
    assert failed["added"] == 5 and failed["latest_filings"]["ok"] is False
    assert "PermissionError" in failed["latest_filings"]["reason"]
    assert failed["errors"][f"latest_filings/{DAY}"].startswith("fetch PermissionError")
    board = json.loads((tmp_path / "controller" / "status" / "daily-ingest.json").read_bytes())
    assert board["state"] == "failed" and "latest filings" in board["blocker"]
    bodies = {"a.pdf": ("deck content " * 100).encode(), "b.pdf": ("call content moderator " * 80).encode()}

    def download(name):
        return bodies.get(name)

    assert runner.evening(*args, download=download) == 0
    recovered = json.loads((tmp_path / "full.json").read_bytes())
    assert recovered["success"] is True and recovered["added"] == 0
    assert recovered["filings_step"]["fetch"]["fetched"] == 2
    assert recovered["filings_step"]["load"]["documents"] == 2
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("select count(*) from raw_documents").fetchone()[0] == 2
        assert con.execute("select count(*) from mkt_nse_participant where kind='vol'").fetchone()[0] == 5


def test_latest_filings_step_shared_deadline_skips_load_and_check_then_resumes(db, tmp_path, monkeypatch):
    filings_world(db, tmp_path, monkeypatch, rows=filings_rows())
    now = [0.0]
    bodies = {"a.pdf": ("deck content " * 100).encode(), "b.pdf": ("call content moderator " * 80).encode()}
    calls = []

    def slow_download(name):
        calls.append(name)
        now[0] += 60
        return bodies.get(name)

    result = runner.latest_filings_step(
        EVENING, db, tmp_path, slow_download, DAY, seconds=100, clock=lambda: now[0]
    )
    assert result["ok"] is False and result["checks"] == "failed"
    assert result["fetch"]["fetched"] == 2 and result["load"] == {}
    assert result["check"] == {"ok": False, "lines": []}
    assert "deadline exceeded before load" in result["error"]
    receipt = json.loads((tmp_path / "receipts" / "latest_filings" / f"{DAY}.json").read_bytes())
    assert receipt["ok"] is False and "deadline exceeded before load" in receipt["error"]

    now[0] = 0.0
    resumed = runner.latest_filings_step(
        EVENING, db, tmp_path, lambda name: pytest.fail("should not fetch staged " + name),
        DAY, seconds=100, clock=lambda: now[0],
    )
    assert resumed["ok"] is True and resumed["fetch"]["fetched"] == 0
    assert resumed["load"]["documents"] == 2 and resumed["check"]["ok"] is True


def test_latest_filings_step_load_deadline_skips_check(db, tmp_path, monkeypatch):
    filings_world(db, tmp_path, monkeypatch, rows=filings_rows())
    clock = [0.0]
    monkeypatch.setattr(filings, "BATCH", 1)
    real_write = filings.write
    checked = []

    def write(con, plan, listed, empty):
        real_write(con, plan, listed, empty)
        clock[0] += 60

    def check(*args, **kwargs):
        checked.append(True)
        raise AssertionError("check ran past the shared deadline")

    monkeypatch.setattr(filings, "write", write)
    monkeypatch.setattr(filings, "check", check)
    bodies = {"a.pdf": ("deck content " * 100).encode(), "b.pdf": ("call content moderator " * 80).encode()}
    result = runner.latest_filings_step(
        EVENING, db, tmp_path, lambda name: bodies.get(name), DAY, seconds=50, clock=lambda: clock[0]
    )
    assert result["ok"] is False and checked == []
    assert result["load"]["deferred_documents"] == 1
    assert "deadline reached during load" in result["error"]
    assert result["check"] == {"ok": False, "lines": []}


def test_latest_filings_step_fetch_leaves_time_to_load_and_check(db, tmp_path, monkeypatch):
    filings_world(db, tmp_path, monkeypatch, rows=filings_rows())
    now = [0.0]

    def slow_download(name):
        now[0] += 60
        return ("deck content " * 100).encode()

    result = runner.latest_filings_step(
        EVENING, db, tmp_path, slow_download, DAY, seconds=90, clock=lambda: now[0]
    )
    assert result["fetch"]["fetched"] == 1 and result["fetch"]["deferred"] == 1
    assert result["load"]["documents"] == 1
    assert result["check"]["lines"] and "deadline" not in result["error"]


def test_bse_attachment_refusal_persists_and_live_falls_back_to_history(tmp_path, monkeypatch):
    monkeypatch.setattr(raw.time, "sleep", lambda *_: None)
    exchange = raw.Exchange(tmp_path, DAY)
    exchange.session = _FakeSession([_FakeResponse(404), _FakeResponse(200, b"%PDF body")])
    assert exchange.attachment("a.pdf") == b"%PDF body"
    assert [call[1] for call in exchange.session.calls] == [
        "https://www.bseindia.com/xml-data/corpfiling/AttachLive/a.pdf",
        "https://www.bseindia.com/xml-data/corpfiling/AttachHis/a.pdf",
    ]
    refused = raw.Exchange(tmp_path, DAY)
    refused.session = _FakeSession([_FakeResponse(403)])
    with pytest.raises(PermissionError):
        refused.attachment("b.pdf")
    assert (tmp_path / "refusals" / f"{DAY}-www.bseindia.com").exists()
    later = raw.Exchange(tmp_path, DAY)
    later.session = _FakeSession([])
    with pytest.raises(PermissionError):
        later.attachment("c.pdf")
    assert len(refused.session.calls) == 1 and later.session.calls == []
