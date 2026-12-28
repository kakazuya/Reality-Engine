"""Board-meeting calendar ISIN: validity, symbol-on-date lookup, compare rule, one-time fix undo."""

import csv
import datetime as dt
import json
import sqlite3
from contextlib import closing

import pytest

from reality_engine.scripts import daily_checks as checks
from reality_engine.scripts import daily_store as store

DAY = dt.date(2026, 12, 22)
PRIOR = dt.date(2026, 12, 21)
ISIN_A = "INE002A01018"
ISIN_B = "INE009A01021"


def bm_item(symbol="SME1", bm_date="30-Dec-2026", stamp="22-Dec-2026 18:39:39", isin="81464") -> dict:
    return {
        "bm_symbol": symbol,
        "bm_date": bm_date,
        "bm_purpose": "Board Meeting Intimation",
        "bm_desc": "Board meeting to consider financial results",
        "sm_indusrty": "-",
        "bm_timestamp": stamp,
        "sm_isin": isin,
        "attachment": "https://nsearchives.nseindia.in/corporate/xbm.xml",
    }


def bm_windows(day: dt.date = DAY, rows_by_index: dict[int, list[dict]] | None = None) -> bytes:
    rows_by_index = rows_by_index or {}
    lines = []
    for i, _ in enumerate(checks.month_windows(day)):
        lines.append(json.dumps(rows_by_index.get(i, [])).encode())
    return b"\n".join(lines)


def calendar_files(eq: list[dict] = (), sme: list[dict] = (), day: dt.date = DAY) -> dict[str, bytes]:
    # Put each notice in the calendar-month window holding its meeting date.
    def put(rows):
        by_index: dict[int, list[dict]] = {}
        for rec in rows:
            meeting = dt.datetime.strptime(rec["bm_date"], "%d-%b-%Y").date()
            for i, (a, b) in enumerate(checks.month_windows(day)):
                if a <= meeting <= b:
                    by_index.setdefault(i, []).append(rec)
        return bm_windows(day=day, rows_by_index=by_index)

    return {"bm_eq": put(eq), "bm_sme": put(sme)}


def make_db(path, details: list[str]):
    with closing(sqlite3.connect(path)) as con:
        con.executescript(
            """
            CREATE TABLE board_meetings(symbol TEXT, isin TEXT, idx TEXT, meeting_date TEXT, purpose TEXT,
                description TEXT, intimated_at TEXT, industry TEXT, attachment TEXT, fetched_at TEXT,
                PRIMARY KEY (symbol, meeting_date, purpose, intimated_at));
            """
        )
        for sql in details:
            con.execute(sql)


def company_tables(con, rows):
    con.execute("CREATE TABLE master_companies(isin TEXT, nse_symbol TEXT, company_name TEXT)")
    con.execute("CREATE TABLE symbol_isin_history(exchange TEXT, symbol TEXT, isin TEXT, first_date TEXT, last_date TEXT, n_days INTEGER)")
    for sql, args in rows:
        con.execute(sql, args)


def test_valid_isin_shape_and_check_digit():
    from reality_engine.scripts.board_meeting_isin import valid_isin

    assert valid_isin(ISIN_A) and valid_isin(ISIN_B) and valid_isin("INE144J01027")
    for bad in (
        "", None, 123, True, "81464", "106893694", " ine002a01018", "INE002A01018 ",
        "ine002a01018", "INE002A01019", "IN0000000000", "INE002A0101", "INE002A010188",
        "INE002A0101-", "İNE002A01018", "INE002A٠١٠18",
    ):
        assert not valid_isin(bad), bad


def test_calendar_number_change_no_conflict_and_true_isin_change_conflict(tmp_path):
    # Fresh loader stores the company ISIN for an SME running number.
    db, home = tmp_path / "bm.sqlite", tmp_path / "bm-home"
    make_db(db, [])
    with closing(sqlite3.connect(db)) as con, con:
        company_tables(con, [
            ("INSERT INTO symbol_isin_history VALUES('NSE','SME1',?,'2019-01-01','2026-12-31',100)", (ISIN_A,)),
        ])
    files = calendar_files(sme=[bm_item(isin="81464")])
    assert store.ingest(db, home, "results_calendar", DAY, PRIOR, lambda key, _d: files[key]) == 1
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("SELECT isin FROM board_meetings").fetchall() == [(ISIN_A,)]
        assert store.verified(con, home, "results_calendar", DAY)

    # Same meeting, NSE renumbers 81464 -> 61574: resolves to the same company ISIN, no conflict.
    changed = calendar_files(sme=[bm_item(isin="61574")])
    assert store.ingest(db, home, "results_calendar", DAY, PRIOR, lambda key, _d: changed[key], refresh=True) == 0
    receipt = json.loads((home / "receipts" / "results_calendar" / f"{DAY}.json").read_text())
    assert receipt.get("conflicts") is None and receipt.get("derived_differs") == 0
    assert not (home / "conflicts" / "results_calendar" / f"{DAY}.json").exists()

    # A row stored earlier by the old loader keeps the running number; a refresh in which
    # the exchange gives no valid ISIN differs only in our derived isin column: counted, no conflict.
    db2, home2 = tmp_path / "bm-old.sqlite", tmp_path / "bm-old-home"
    make_db(db2, [])
    with closing(sqlite3.connect(db2)) as con, con:
        company_tables(con, [
            ("INSERT INTO symbol_isin_history VALUES('NSE','SME1',?,'2019-01-01','2026-12-31',100)", (ISIN_A,)),
        ])
        con.execute(
            "INSERT INTO board_meetings VALUES('SME1','81464','sme','2026-12-30','Board Meeting Intimation',"
            "'Board meeting to consider financial results','2026-12-22T18:39:39',NULL,"
            "'https://nsearchives.nseindia.in/corporate/xbm.xml',NULL)"
        )
    assert store.ingest(db2, home2, "results_calendar", DAY, PRIOR, lambda key, _d: changed[key], refresh=True) == 0
    receipt = json.loads((home2 / "receipts" / "results_calendar" / f"{DAY}.json").read_text())
    assert receipt.get("conflicts") is None and receipt["derived_differs"] == 1
    assert not (home2 / "conflicts" / "results_calendar" / f"{DAY}.json").exists()

    # A true ISIN filed by the exchange on an equities row: a change stays a conflict.
    db3, home3 = tmp_path / "bm-eq.sqlite", tmp_path / "bm-eq-home"
    make_db(db3, [])
    eq_files = calendar_files(eq=[bm_item(symbol="EQ1", isin=ISIN_A)])
    assert store.ingest(db3, home3, "results_calendar", DAY, PRIOR, lambda key, _d: eq_files[key]) == 1
    with closing(sqlite3.connect(db3)) as con:
        assert con.execute("SELECT isin FROM board_meetings").fetchall() == [(ISIN_A,)]
    eq_changed = calendar_files(eq=[bm_item(symbol="EQ1", isin=ISIN_B)])
    assert store.ingest(db3, home3, "results_calendar", DAY, PRIOR, lambda key, _d: eq_changed[key], refresh=True) == 0
    receipt = json.loads((home3 / "receipts" / "results_calendar" / f"{DAY}.json").read_text())
    assert receipt["conflicts"] == 1 and receipt.get("derived_differs") == 0
    conflicts = json.loads((home3 / "conflicts" / "results_calendar" / f"{DAY}.json").read_text())
    assert conflicts[0]["held"][6] == ISIN_A and conflicts[0]["incoming"][6] == ISIN_B
    with closing(sqlite3.connect(db3)) as con:
        assert con.execute("SELECT isin FROM board_meetings").fetchall() == [(ISIN_A,)]


def test_symbol_reused_by_another_company_uses_notice_day(tmp_path):
    from reality_engine.scripts.board_meeting_isin import BoardMeetingIsinResolver

    db = tmp_path / "bm-reuse.sqlite"
    make_db(db, [])
    with closing(sqlite3.connect(db)) as con, con:
        company_tables(con, [
            ("INSERT INTO symbol_isin_history VALUES('NSE','REUSED',?,'2019-01-01','2020-12-31',100)", (ISIN_A,)),
            ("INSERT INTO symbol_isin_history VALUES('NSE','REUSED',?,'2022-01-01','2026-12-31',100)", (ISIN_B,)),
            ("INSERT INTO master_companies VALUES(?,'REUSED','Current Owner')", (ISIN_B,)),
        ])
        resolver = BoardMeetingIsinResolver(con)
        assert resolver.resolve("111", "REUSED", "2019-06-15", "sme") == ISIN_A   # old owner
        assert resolver.resolve("222", "REUSED", "2023-06-15", "sme") == ISIN_B   # current owner
        assert resolver.resolve("333", "REUSED", "2021-06-15", "sme") is None     # nobody's window
        assert resolver.resolve("444", "REUSED", "2019-06-15", "equities") is None  # true ISIN absent

    # Loader path: the notice day (intimation timestamp) picks the 2019 owner.
    home = tmp_path / "bm-reuse-home"
    day = dt.date(2019, 6, 15)
    files = calendar_files(
        sme=[bm_item(symbol="REUSED", bm_date="30-Jul-2019", stamp="15-Jun-2019 10:00:00", isin="111")], day=day
    )
    assert store.ingest(db, home, "results_calendar", day, dt.date(2019, 6, 14), lambda key, _d: files[key]) == 1
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("SELECT isin FROM board_meetings WHERE symbol='REUSED'").fetchone() == (ISIN_A,)


def test_renamed_company_and_earlier_symbol_resolve(tmp_path):
    from reality_engine.scripts.board_meeting_isin import BoardMeetingIsinResolver

    db = tmp_path / "bm-rename.sqlite"
    make_db(db, [])
    with closing(sqlite3.connect(db)) as con, con:
        company_tables(con, [
            ("INSERT INTO symbol_isin_history VALUES('NSE','OLDNAME',?,'2015-06-29','2015-06-29',1)", (ISIN_A,)),
            ("INSERT INTO symbol_isin_history VALUES('NSE','NEWNAME',?,'2017-05-02','2026-12-31',100)", (ISIN_A,)),
            ("INSERT INTO master_companies VALUES(?,'NEWNAME','Renamed Limited')", (ISIN_A,)),
        ])
        resolver = BoardMeetingIsinResolver(con)
        assert resolver.resolve("10", "OLDNAME", "2015-06-29", "sme") == ISIN_A  # inside old window
        assert resolver.resolve("20", "NEWNAME", "2024-06-15", "sme") == ISIN_A  # current name
        # Earlier symbol outside its dated window: a sole candidate now abstains.
        assert resolver.resolve("30", "OLDNAME", "2016-06-15", "sme") is None
        assert resolver.resolve("31", "OLDNAME", "2024-06-15", "sme") is None


def test_fix_script_dry_run_apply_refuses_changed_row_and_exact_undo(tmp_path):
    from reality_engine.scripts import fix_board_meeting_isin as fix

    db = tmp_path / "fix.sqlite"
    make_db(db, [])
    with closing(sqlite3.connect(db)) as con, con:
        company_tables(con, [
            ("INSERT INTO symbol_isin_history VALUES('NSE','GOOD1',?,'2019-01-01','2026-12-31',100)", (ISIN_A,)),
        ])
        con.execute(
            "INSERT INTO board_meetings VALUES('GOOD1','81464','sme','2027-01-15','Board Meeting Intimation',"
            "'To consider results','2026-12-22T18:39:39',NULL,'att.xml','2026-12-22T20:00:00')"
        )
        con.execute(
            "INSERT INTO board_meetings VALUES('UNKNOWN','106893694','sme','2027-01-28','Board Meeting Intimation',"
            "'To consider other business','2026-12-22T13:35:15',NULL,'att2.xml',NULL)"
        )
        con.execute(
            "INSERT INTO board_meetings VALUES('EQ1',?,'equities','2027-01-15','Board Meeting Intimation',"
            "'Equity notice','2026-12-22T18:39:39',NULL,'att3.xml','2026-12-22T20:00:00')",
            (ISIN_B,),
        )
        con.execute(
            "INSERT INTO board_meetings VALUES('FILED',?,'sme','2027-01-20','Board Meeting Intimation',"
            "'Filed SME notice','2026-12-22T18:39:39',NULL,'att4.xml','2026-12-22T20:00:00')",
            (ISIN_A,),
        )
    before = None
    with closing(sqlite3.connect(db)) as con:
        before = con.execute("SELECT * FROM board_meetings ORDER BY symbol, meeting_date, purpose, intimated_at").fetchall()

    with closing(sqlite3.connect(db)) as plan_con:
        plan = fix.plan_rows(plan_con)
    assert len(plan) == 2
    assert "FILED" not in {r["symbol"] for r in plan}  # a valid filed ISIN is never in the repair plan
    by_sym = {r["symbol"]: r for r in plan}
    assert by_sym["GOOD1"]["new_isin"] == ISIN_A and by_sym["GOOD1"]["reason"] == "matched_date"
    assert by_sym["UNKNOWN"]["new_isin"] is None and by_sym["UNKNOWN"]["reason"] == "no_match"

    csv_path = tmp_path / "plan.csv"
    fix.write_csv(csv_path, plan)
    with csv_path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert {r["symbol"]: r["old_isin"] for r in rows} == {"GOOD1": "81464", "UNKNOWN": "106893694"}

    # Dry run changed nothing.
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("SELECT * FROM board_meetings ORDER BY symbol, meeting_date, purpose, intimated_at").fetchall() == before

    # A row changed since the dry run: apply refuses and changes nothing.
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("UPDATE board_meetings SET description='changed after dry run' WHERE symbol='GOOD1'")
    with closing(sqlite3.connect(db)) as con:
        changed = con.execute("SELECT * FROM board_meetings ORDER BY symbol, meeting_date, purpose, intimated_at").fetchall()
        assert changed != before
    with pytest.raises(ValueError, match="changed since the dry run"):
        fix.apply_plan(db, fix.read_csv(csv_path))
    with closing(sqlite3.connect(db)) as con, con:
        assert con.execute("SELECT * FROM board_meetings ORDER BY symbol, meeting_date, purpose, intimated_at").fetchall() == changed
        con.execute("UPDATE board_meetings SET description='To consider results' WHERE symbol='GOOD1'")

    assert fix.apply_plan(db, fix.read_csv(csv_path)) == 2
    with closing(sqlite3.connect(db)) as con:
        got = dict(con.execute("SELECT symbol, isin FROM board_meetings").fetchall())
    assert got == {"GOOD1": ISIN_A, "UNKNOWN": None, "EQ1": ISIN_B, "FILED": ISIN_A}

    assert fix.undo_plan(db, fix.read_csv(csv_path)) == 2
    with closing(sqlite3.connect(db)) as con:
        after = con.execute("SELECT * FROM board_meetings ORDER BY symbol, meeting_date, purpose, intimated_at").fetchall()
    assert after == before  # every column of every row has the original value

    # Undo refuses if a row changed after apply.
    assert fix.apply_plan(db, fix.read_csv(csv_path)) == 2
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("UPDATE board_meetings SET description='Changed after apply' WHERE symbol='GOOD1'")
    with pytest.raises(ValueError, match="changed since the apply"):
        fix.undo_plan(db, fix.read_csv(csv_path))


def test_compare_rule_all_segments_valid_vs_valid_conflict_and_one_invalid_derived(tmp_path):
    # Two different valid ISINs are always a conflict, including SME rows.
    db, home = tmp_path / "bm-sme-conflict.sqlite", tmp_path / "bm-sme-conflict-home"
    make_db(db, [])
    files_a = calendar_files(sme=[bm_item(symbol="SME1", isin=ISIN_A)])
    assert store.ingest(db, home, "results_calendar", DAY, PRIOR, lambda key, _d: files_a[key]) == 1
    files_b = calendar_files(sme=[bm_item(symbol="SME1", isin=ISIN_B)])
    assert store.ingest(db, home, "results_calendar", DAY, PRIOR, lambda key, _d: files_b[key], refresh=True) == 0
    receipt = json.loads((home / "receipts" / "results_calendar" / f"{DAY}.json").read_text())
    assert receipt["conflicts"] == 1 and receipt.get("derived_differs") == 0
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("SELECT isin FROM board_meetings").fetchall() == [(ISIN_A,)]

    # One side not a valid ISIN (empty filed value) is our derived column, for equities too.
    db2, home2 = tmp_path / "bm-eq-derived.sqlite", tmp_path / "bm-eq-derived-home"
    make_db(db2, [])
    eq_a = calendar_files(eq=[bm_item(symbol="EQ1", isin=ISIN_A)])
    assert store.ingest(db2, home2, "results_calendar", DAY, PRIOR, lambda key, _d: eq_a[key]) == 1
    eq_empty = calendar_files(eq=[bm_item(symbol="EQ1", isin="")])
    assert store.ingest(db2, home2, "results_calendar", DAY, PRIOR, lambda key, _d: eq_empty[key], refresh=True) == 0
    receipt2 = json.loads((home2 / "receipts" / "results_calendar" / f"{DAY}.json").read_text())
    assert receipt2.get("conflicts") is None and receipt2["derived_differs"] == 1


def test_assignment_needs_dated_window_with_45_day_grace(tmp_path):
    from reality_engine.scripts.board_meeting_isin import BoardMeetingIsinResolver

    db = tmp_path / "bm-dated.sqlite"
    make_db(db, [])
    with closing(sqlite3.connect(db)) as con:
        company_tables(con, [
            ("INSERT INTO master_companies VALUES(?,'NODATES','No Dates')", (ISIN_A,)),
            ("INSERT INTO symbol_isin_history VALUES('NSE','LATER',?,'2026-01-01','2026-12-31',100)", (ISIN_A,)),
            ("INSERT INTO symbol_isin_history VALUES('NSE','GRACE',?,'2024-01-01','2024-01-31',20)", (ISIN_A,)),
        ])
        resolver = BoardMeetingIsinResolver(con)
        assert resolver.resolve("1", "NODATES", "2024-01-01", "sme") is None  # sole candidate, no dates
        assert resolver.resolve("2", "LATER", "2025-06-01", "sme") is None  # window starts later
        assert resolver.resolve("3", "GRACE", "2024-03-16", "sme") == ISIN_A  # 45 days after newest end
        assert resolver.resolve("4", "GRACE", "2024-03-17", "sme") is None  # 46 days: abstain
        assert resolver.resolve("5", "GRACE", "2023-12-01", "sme") is None  # before window


def _security_and_rekey(con):
    con.execute(
        "CREATE TABLE security_master(isin TEXT PRIMARY KEY, issuer TEXT, name TEXT, nse_symbol TEXT, "
        "bse_code TEXT, bse_symbol TEXT, first_trade TEXT, last_trade TEXT, last_seen_nse TEXT, last_seen_bse TEXT)"
    )
    con.execute(
        "CREATE TABLE isin_rekey_log(db TEXT, table_name TEXT, symbol TEXT, old_isin TEXT, "
        "new_isin TEXT, n_rows INTEGER, ts TEXT)"
    )


def test_contradiction_bse_windows_take_unique_predecessor(tmp_path):
    from reality_engine.scripts.board_meeting_isin import BoardMeetingIsinResolver

    cases = (
        ("KSOLVES", "543599", "2022-06-21", "2025-02-06", "2024-07-01", "2025-02-05"),
        ("ABINFRA", "544281", "2024-11-05", "2025-10-17", "2024-11-08", "2025-10-16"),
    )
    for symbol, bse, notice, cand_start, pred_start, pred_end in cases:
        db = tmp_path / f"bm-{symbol}.sqlite"
        make_db(db, [])
        with closing(sqlite3.connect(db)) as con:
            company_tables(con, [
                ("INSERT INTO master_companies VALUES(?,'" + symbol + "','Current Limited')", (ISIN_B,)),
                ("INSERT INTO symbol_isin_history VALUES('NSE',?,?,'2026-01-01','2026-12-31',100)", (symbol, ISIN_B)),
                ("INSERT INTO symbol_isin_history VALUES('BSE',?,?,?,'2026-12-31',100)", (bse, ISIN_B, cand_start)),
                ("INSERT INTO symbol_isin_history VALUES('BSE',?,?,?,?,100)", (bse, ISIN_A, pred_start, pred_end)),
            ])
            resolver = BoardMeetingIsinResolver(con)
            assert resolver.resolve("81464", symbol, notice, "sme") == ISIN_A
            assert resolver.resolve_detail("81464", symbol, notice, "sme")[1] == "matched_predecessor"


def test_contradiction_rekey_and_predecessor_window_without_nse_symbol(tmp_path):
    from reality_engine.scripts.board_meeting_isin import BoardMeetingIsinResolver

    # isin_rekey_log dates the change after the notice day: predecessor wins over the sole candidate.
    db = tmp_path / "bm-rekey.sqlite"
    make_db(db, [])
    with closing(sqlite3.connect(db)) as con:
        company_tables(con, [
            ("INSERT INTO master_companies VALUES(?,'CUR','Current Limited')", (ISIN_B,)),
            ("INSERT INTO symbol_isin_history VALUES('NSE','CUR',?,'2026-01-01','2026-12-31',100)", (ISIN_B,)),
        ])
        _security_and_rekey(con)
        con.execute("INSERT INTO security_master(isin,issuer,name,nse_symbol) VALUES(?,?,?,?)", (ISIN_A, "ISS1", "Old Limited", None))
        con.execute("INSERT INTO security_master(isin,issuer,name,nse_symbol) VALUES(?,?,?,?)", (ISIN_B, "ISS1", "Current Limited", "CUR"))
        con.execute(
            "INSERT INTO isin_rekey_log VALUES('db','table','CUR',?,?,1,'2025-01-01T00:00:00')",
            (ISIN_A, ISIN_B),
        )
        resolver = BoardMeetingIsinResolver(con)
        assert resolver.resolve("1", "CUR", "2024-06-01", "sme") == ISIN_A

    # A same-company predecessor whose window covers the day, even with no NSE symbol of its own.
    db2 = tmp_path / "bm-predwin.sqlite"
    make_db(db2, [])
    with closing(sqlite3.connect(db2)) as con:
        company_tables(con, [
            ("INSERT INTO master_companies VALUES(?,'CUR2','Current Two')", (ISIN_B,)),
            ("INSERT INTO symbol_isin_history VALUES('NSE','CUR2',?,'2026-01-01','2026-12-31',100)", (ISIN_B,)),
            ("INSERT INTO symbol_isin_history VALUES('BSE','999999',?,'2024-01-01','2024-12-31',50)", (ISIN_A,)),
        ])
        _security_and_rekey(con)
        con.execute("INSERT INTO security_master(isin,issuer,name,nse_symbol) VALUES(?,?,?,?)", (ISIN_A, "ISS2", "Old Two", None))
        con.execute("INSERT INTO security_master(isin,issuer,name,nse_symbol) VALUES(?,?,?,?)", (ISIN_B, "ISS2", "Current Two", "CUR2"))
        resolver = BoardMeetingIsinResolver(con)
        assert resolver.resolve("2", "CUR2", "2024-06-01", "sme") == ISIN_A


def test_gap_between_different_issuers_is_empty_not_the_predecessor(tmp_path):
    from reality_engine.scripts.board_meeting_isin import BoardMeetingIsinResolver

    db = tmp_path / "bm-gap.sqlite"
    make_db(db, [])
    with closing(sqlite3.connect(db)) as con:
        company_tables(con, [
            ("INSERT INTO symbol_isin_history VALUES('NSE','X',?,'2020-01-01','2022-12-31',100)", (ISIN_A,)),
            ("INSERT INTO symbol_isin_history VALUES('BSE','111',?,'2020-01-01','2023-12-31',100)", (ISIN_A,)),
            ("INSERT INTO symbol_isin_history VALUES('NSE','X','INE0D6I01023','2025-02-06','2026-12-31',100)", ()),
            ("INSERT INTO symbol_isin_history VALUES('BSE','222','INE0D6I01015','2024-07-01','2025-02-05',100)", ()),
            ("INSERT INTO symbol_isin_history VALUES('BSE','222','INE0D6I01023','2025-02-06','2026-12-31',100)", ()),
            ("INSERT INTO master_companies VALUES('INE0D6I01023','X','Current X Limited')", ()),
        ])
        resolver = BoardMeetingIsinResolver(con)
        assert resolver.resolve("1", "X", "2022-12-31", "sme") == ISIN_A
        assert resolver.resolve_detail("2", "X", "2023-01-01", "sme") == (None, "issuer_changed")
        assert resolver.resolve("3", "X", "2025-02-06", "sme") == "INE0D6I01023"


def test_ticker_of_two_companies_never_projects_an_earlier_isin(tmp_path):
    """Review 8: the nearest windows agree, the ticker still passed to another company later."""
    from reality_engine.scripts.board_meeting_isin import BoardMeetingIsinResolver

    db = tmp_path / "bm-two-companies.sqlite"
    make_db(db, [])
    old, new, later = "INE002A01018", "INE0D6I01015", "INE0D6I01023"
    with closing(sqlite3.connect(db)) as con:
        company_tables(con, [("INSERT INTO symbol_isin_history VALUES(?,?,?,?,?,100)", row) for row in (
            ("NSE", "Y", old, "2019-01-01", "2021-12-31"), ("NSE", "Y", old, "2023-01-01", "2023-12-31"),
            ("BSE", "444", old, "2019-01-01", "2023-12-31"), ("NSE", "Y", later, "2025-01-01", "2026-12-31"),
            ("BSE", "333", new, "2024-01-01", "2024-12-31"), ("BSE", "333", later, "2025-01-01", "2026-12-31"))])
        resolver = BoardMeetingIsinResolver(con)
        for day in ("2018-06-01", "2022-07-01", "2024-07-01"):
            assert resolver.resolve_detail("1", "Y", day, "sme") == (None, "issuer_changed"), day
        assert resolver.resolve("2", "Y", "2023-05-01", "sme") == old
        assert resolver.resolve("3", "Y", "2025-05-01", "sme") == later


def test_projected_isin_yields_to_a_dated_window_of_another_isin(tmp_path):
    """Review 9: one company, but BSE 444 names INE0D6I01114 on the day; the 2024 ISIN must not be given."""
    from reality_engine.scripts.board_meeting_isin import BoardMeetingIsinResolver

    db = tmp_path / "bm-covered.sqlite"
    make_db(db, [])
    first, mid, last = "INE0D6I01114", "INE0D6I01023", "INE0D6I01031"
    with closing(sqlite3.connect(db)) as con:
        company_tables(con, [("INSERT INTO symbol_isin_history VALUES(?,?,?,?,?,100)", row) for row in (
            ("NSE", "Y", first, "2019-01-01", "2021-12-31"), ("NSE", "Y", last, "2025-01-01", "2026-12-31"),
            ("BSE", "444", first, "2019-01-01", "2023-12-31"),
            ("BSE", "333", mid, "2024-01-01", "2024-12-31"), ("BSE", "333", last, "2025-01-01", "2026-12-31"))])
        resolver = BoardMeetingIsinResolver(con)
        assert resolver.resolve("1", "Y", "2022-07-01", "sme") is None
        assert resolver.resolve("2", "Y", "2020-07-01", "sme") == first
        assert resolver.resolve("3", "Y", "2024-07-01", "sme") == mid


@pytest.mark.parametrize("own_bse,other_nse", [(True, True), (True, False), (False, True)])
def test_a_dvr_beside_the_ordinary_share_keeps_its_own_isin(tmp_path, own_bse, other_nse):
    from reality_engine.scripts.board_meeting_isin import BoardMeetingIsinResolver

    db = tmp_path / "bm-dvr.sqlite"
    make_db(db, [])
    share, dvr = "INE224E01028", "INE224E01036"
    rows = [("NSE", "GDVR", dvr, "2025-01-01", "2026-12-31"), ("BSE", "531723", share, "2020-01-01", "2026-12-31")]
    rows += [("BSE", "570005", dvr, "2025-01-01", "2026-12-31")] if own_bse else []
    rows += [("NSE", "GATE", share, "2020-01-01", "2026-12-31")] if other_nse else []
    with closing(sqlite3.connect(db)) as con:
        company_tables(con, [("INSERT INTO symbol_isin_history VALUES(?,?,?,?,?,100)", row) for row in rows]
                       + [("INSERT INTO master_companies VALUES(?,?,'Gate Limited')", row) for row in ((share, "GATE"), (dvr, "GDVR"))])
        assert BoardMeetingIsinResolver(con).resolve("1", "GDVR", "2026-06-01", "sme") == dvr


def test_gap_between_same_company_issuers_still_uses_the_predecessor(tmp_path):
    from reality_engine.scripts.board_meeting_isin import BoardMeetingIsinResolver

    db = tmp_path / "bm-same-gap.sqlite"
    make_db(db, [])
    with closing(sqlite3.connect(db)) as con:
        company_tables(con, [
            ("INSERT INTO symbol_isin_history VALUES('NSE','X','INE0D6I01015','2020-01-01','2022-12-31',100)", ()),
            ("INSERT INTO symbol_isin_history VALUES('NSE','X','INE0D6I01023','2025-02-06','2026-12-31',100)", ()),
            ("INSERT INTO symbol_isin_history VALUES('BSE','222','INE0D6I01015','2020-01-01','2025-02-05',100)", ()),
            ("INSERT INTO symbol_isin_history VALUES('BSE','222','INE0D6I01023','2025-02-06','2026-12-31',100)", ()),
        ])
        resolver = BoardMeetingIsinResolver(con)
        assert resolver.resolve("1", "X", "2023-01-01", "sme") == "INE0D6I01015"


def test_contradiction_multiple_predecessors_or_none_is_empty(tmp_path):
    from reality_engine.scripts.board_meeting_isin import BoardMeetingIsinResolver

    # Two earlier ISINs of the same company: no single predecessor, so abstain.
    db = tmp_path / "bm-two-preds.sqlite"
    make_db(db, [])
    with closing(sqlite3.connect(db)) as con:
        company_tables(con, [
            ("INSERT INTO master_companies VALUES(?,'CUR3','Current Three')", (ISIN_B,)),
            ("INSERT INTO symbol_isin_history VALUES('NSE','CUR3',?,'2026-01-01','2026-12-31',100)", (ISIN_B,)),
            ("INSERT INTO symbol_isin_history VALUES('BSE','777777',?,'2025-02-06','2026-12-31',100)", (ISIN_B,)),
            ("INSERT INTO symbol_isin_history VALUES('BSE','777777',?,'2020-01-01','2021-12-31',100)", (ISIN_A,)),
            ("INSERT INTO symbol_isin_history VALUES('BSE','777777',?,'2022-01-01','2023-12-31',100)", ("INE144J01027",)),
        ])
        _security_and_rekey(con)
        for isin in (ISIN_B, ISIN_A, "INE144J01027"):
            con.execute("INSERT INTO security_master(isin,issuer,name,nse_symbol) VALUES(?,?,?,?)",
                        (isin, "ISS3", "Current Three", "CUR3" if isin == ISIN_B else None))
        resolver = BoardMeetingIsinResolver(con)
        assert resolver.resolve("3", "CUR3", "2022-06-01", "sme") is None

    # Contradicted candidate with no predecessor: empty, not the candidate.
    db2 = tmp_path / "bm-no-pred.sqlite"
    make_db(db2, [])
    with closing(sqlite3.connect(db2)) as con:
        company_tables(con, [
            ("INSERT INTO master_companies VALUES(?,'CUR4','Current Four')", (ISIN_B,)),
            ("INSERT INTO symbol_isin_history VALUES('NSE','CUR4',?,'2026-01-01','2026-12-31',100)", (ISIN_B,)),
            ("INSERT INTO symbol_isin_history VALUES('BSE','888888',?,'2025-02-06','2026-12-31',100)", (ISIN_B,)),
        ])
        _security_and_rekey(con)
        con.execute("INSERT INTO security_master(isin,issuer,name,nse_symbol) VALUES(?,?,?,?)", (ISIN_B, "ISS4", "Current Four", "CUR4"))
        resolver = BoardMeetingIsinResolver(con)
        assert resolver.resolve("4", "CUR4", "2022-06-01", "sme") is None
