"""Every feed's real ingest, in a fresh process, may not open a second SQLite connection
while its write transaction is open (23 Dec 2026: a lazy import did, and the run
deadlocked against its own BEGIN IMMEDIATE). Files and stores are invented."""

import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing

from reality_engine.scripts.daily_checks import SOURCES
from reality_engine.scripts.fetch_index_tri import DDL as TRI
from reality_engine.scripts.load_market_raw import DDL
from reality_engine.tests import test_daily_ingest as made

DAY, PRIOR = made.DAY, made.PRIOR

# Only the daily runner is imported here, so a lazy import inside a check really happens.
CHILD = r"""
import sys
from pathlib import Path
from reality_engine.scripts import daily_checks as checks, daily_ingest, daily_store as store
root = Path(sys.argv[1])
inside, second = [], []
def guard(event, args):
    if event == "sqlite3.connect" and inside:
        second.append(str(args[0]))
        raise RuntimeError("second connection inside a write transaction")
sys.addaudithook(guard)
parse = store.parse
def guarded(db, *rest):
    assert db.in_transaction
    inside.append(True)
    return parse(db, *rest)
store.parse = guarded
def done(step):
    if step == "committed":
        inside.clear()
for feed in checks.SOURCES:
    target = root / ("bse_announcements.db" if feed == "bse_announcements" else "main.sqlite")
    added = store.ingest(target, root, feed, checks.Day(2026, 12, 22), checks.Day(2026, 12, 21),
                         lambda key, _d: (root / "in" / key).read_bytes(), done, main_db=root / "main.sqlite")
    assert added > 0 and not second, (feed, added, second)
    inside.clear()
    print(feed)
"""

SCHEMA = """
CREATE TABLE corporate_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, isin TEXT NOT NULL, symbol TEXT NOT NULL,
    company_name TEXT, subject TEXT, action_type TEXT NOT NULL, ex_date DATE, rec_date DATE,
    bc_start_date DATE, bc_end_date DATE, nd_start_date DATE, nd_end_date DATE, broadcast_date DATE,
    face_value REAL, series TEXT, industry TEXT, source TEXT DEFAULT 'nse_official',
    fetched_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(isin, subject, ex_date, action_type));
CREATE TABLE board_meetings(symbol TEXT, isin TEXT, idx TEXT, meeting_date TEXT, purpose TEXT,
    description TEXT, intimated_at TEXT, industry TEXT, attachment TEXT, fetched_at TEXT,
    PRIMARY KEY (symbol, meeting_date, purpose, intimated_at));
CREATE TABLE price_bands(date TEXT, symbol TEXT, series TEXT, band TEXT, remarks TEXT,
    PRIMARY KEY(date, symbol, series));
CREATE TABLE security_master(bse_code TEXT, nse_symbol TEXT);
CREATE TABLE master_companies(bse_code TEXT, nse_symbol TEXT);
"""
ANN = """CREATE TABLE ann(NEWSID TEXT PRIMARY KEY,SCRIP_CD,ATTACHMENTNAME,NEWSSUB,HEADLINE,CATEGORYNAME,
    SUBCATNAME,NEWS_DT,DT_TM,News_submission_dt,DissemDT,QUARTER_ID,Fld_Attachsize,ANNOUNCEMENT_TYPE,symbol TEXT)"""


def protobuf(number: int, body: bytes) -> bytes:
    assert len(body) < 128
    return bytes([number << 3 | 2, len(body)]) + body


def secondary_cash() -> bytes:
    values = (str(DAY), "10", "8", "2", "10", "8", "2", "100", "99", "1")
    record = b"".join(protobuf(i, v.encode()) for i, v in enumerate(values, 1))
    return protobuf(3, protobuf(1, record))


def invented() -> dict[str, bytes]:
    index_header = (
        "Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value,"
        "Points Change,Change(%),Volume,Turnover (Rs. Cr.),P/E,P/B,Div Yield"
    )
    latest_only = [
        {"category": n, "date": "23-Dec-2026", "buyValue": "10", "sellValue": "8", "netValue": "2"}
        for n in ("DII", "FII/FPI")
    ]
    files = made.nse()
    files |= {
        "bhav": (made.UDIFF + "\n" + made.cm(1, "A", "BSE")).encode(),
        "delivery": made.zipped(
            "DATE|SCRIP CODE|DELIVERY QTY|DELIVERY VAL|DAY'S VOLUME|DAY'S TURNOVER|DELV. PER.\n"
            "22122026|1|10|100|20|200|50"
        ),
        "indices": made.index_file(sorted(made.checks.CORE_INDICES)),
        "nse_tri": json.dumps(
            {
                name: [{"Date": DAY.strftime("%d %b %Y"), "TotalReturnsIndex": "100.0"}]
                for name in made.checks.NSE_TRI
            }
        ).encode(),
        "cash": json.dumps(latest_only).encode(),
        "moneycontrol": secondary_cash(),
        "volume": made.volume("volume", DAY),
        "nse_bulk": made.nse_deal_csv(['"22-DEC-2026","AAA","AAA Ltd","CLIENT A","BUY","10","10.50","- "']),
        "nse_block": made.nse_deal_csv(['"22-DEC-2026","BBB","BBB Ltd","CLIENT B","SELL","20","20.25",']),
        "bse_bulk": made.bse_deal_json(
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
        ),
        "bse_block": made.bse_deal_json([]),
        "nse_pit_eq": made.pit_body([made.pit_row()]),
        "nse_pit_sme": made.pit_body([]),
        "bse_ann": made.ann_day([made.ann_item("n1")]),
        "corp_eq": made.corp_body([made.corp_item()]),
        "corp_sme": made.corp_body([]),
        "bm_eq": made.bm_windows(rows_by_index={0: [made.bm_item()]}),
        "bm_sme": made.bm_windows(),
        "bands": b'Symbol,Series,Security Name,Band,Remarks\nAAA,EQ,AAA LTD,20,"-"\n',
        "oi": made.oi_rows([[1] * 12 for _ in range(4)] + [[4] * 12]),
    }
    for code, (label, _) in made.checks.BSE.items():
        row = {"I_name": label, "tdate": f"{DAY}T00:00:00", "I_open": 10, "I_high": 12, "I_low": 9, "I_close": 11}
        row |= {"I_yl": 1, "I_pe": 1, "I_pb": 1, "Previousclose": 10, "Turnover_1": "1", "TOTAL_SHARES_TRADED": "1"}
        files[code] = json.dumps({"Table": [row]}).encode()
    assert index_header.encode() in files["indices"]
    return files


def test_no_feed_opens_a_second_connection_while_writing(tmp_path):
    (tmp_path / "in").mkdir()
    for name, body in invented().items():
        (tmp_path / "in" / name).write_bytes(body)
    with closing(sqlite3.connect(tmp_path / "main.sqlite")) as con, con:
        con.executescript(";".join([DDL, TRI, SCHEMA]))
        for code, (_, name) in made.checks.BSE.items():
            con.execute("INSERT INTO index_tri VALUES(?, ?, 12, 10, 'x', 'derived', 'y')", (name, str(PRIOR)))
            con.execute(
                "INSERT INTO mkt_bse_index_daily(date,index_code,close,div_yield) VALUES(?,?,10,1)", (str(PRIOR), code)
            )
    with closing(sqlite3.connect(tmp_path / "bse_announcements.db")) as con, con:
        con.execute(ANN)
    # A regression that does import the database layer must hit this invented store, never the live one.
    env = os.environ | {
        "REALITY_ENGINE_DATA_DIR": str(tmp_path),
        "REALITY_ENGINE_DB_PATH": str(tmp_path / "other.sqlite"),
    }
    done = subprocess.run(
        [sys.executable, "-B", "-c", CHILD, str(tmp_path)],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr[-2000:]
    assert done.stdout.split() == list(SOURCES)
