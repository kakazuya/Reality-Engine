"""Repair of the lost NSE symbol-ISIN runs, and the guard that refuses a lossy rebuild (made-up data only)."""
import sqlite3
import zipfile

import duckdb
import pytest

from reality_engine.scripts import build_security_master as builder
from reality_engine.scripts import repair_symbol_isin_history as repair
from reality_engine.scripts.build_truth_snapshot import check_history
from reality_engine.scripts.history_guard import history_losses

REN, OLD, NEW, U1, U2 = ("INE000A01011", "INE111B01012", "INE111B01020", "INE222C01013", "INE333D01014")


def make_db(path, eq=(), full=(), history=()):
    db = sqlite3.connect(path)
    db.executescript("""
    CREATE TABLE mkt_nse_eq_daily (date TEXT, symbol TEXT, series TEXT, isin TEXT);
    CREATE TABLE mkt_nse_full_daily (date TEXT, symbol TEXT, series TEXT);
    CREATE TABLE master_companies (isin TEXT, company_name TEXT);
    CREATE TABLE symbol_isin_history (exchange TEXT, symbol TEXT, isin TEXT, first_date TEXT, last_date TEXT,
        n_days INTEGER, PRIMARY KEY (exchange, symbol, isin, first_date));
    CREATE TABLE security_master (isin TEXT PRIMARY KEY, issuer TEXT, name TEXT, nse_symbol TEXT, bse_code TEXT,
        bse_symbol TEXT, bse_status TEXT, segment TEXT, nse_listing_date TEXT, first_trade TEXT, last_trade TEXT,
        last_seen_nse TEXT, last_seen_bse TEXT, in_master_companies INTEGER, source TEXT);
    """)
    db.executemany("INSERT INTO mkt_nse_eq_daily VALUES (?,?,'EQ',?)", eq)
    db.executemany("INSERT INTO mkt_nse_full_daily VALUES (?,?,'EQ')", full)
    db.executemany("INSERT INTO symbol_isin_history VALUES (?,?,?,?,?,?)", history)
    db.commit()
    db.close()
    return path


def dump(path):
    db = sqlite3.connect(path)
    out = [db.execute(f"SELECT * FROM {t} ORDER BY 1,2,3,4").fetchall()
           for t in ("symbol_isin_history", "security_master")]
    db.close()
    return out


def plan(path, tmp_path):
    csv_path = tmp_path / "plan.csv"
    repair.main(["--plan", str(csv_path), "--db", str(path), "--raw", str(tmp_path / "raw")])
    return csv_path, [(r[0], *r[2:]) for r in repair.read_plan(csv_path, ["action", *repair.HISTORY])]


def test_renamed_split_and_reused_symbols(tmp_path):
    db = make_db(tmp_path / "t.db", eq=[
        ("2019-01-01", "OLDNAME", REN), ("2019-01-02", "OLDNAME", REN),
        ("2019-01-03", "NEWNAME", REN),                                    # renamed, same ISIN
        ("2019-01-01", "SPLIT", OLD), ("2019-01-02", "SPLIT", NEW),        # ISIN changed by a split
        ("2019-01-01", "REUSE", U1), ("2020-05-01", "REUSE", U2),          # symbol later another company
        ("2019-01-01", "NOISIN", ""),
    ])
    before = dump(db)
    csv_path, rows = plan(db, tmp_path)
    assert rows == [("insert", *r) for r in (
        ("NEWNAME", REN, "2019-01-03", "2019-01-03", 1), ("OLDNAME", REN, "2019-01-01", "2019-01-02", 2),
        ("REUSE", U1, "2019-01-01", "2019-01-01", 1), ("REUSE", U2, "2020-05-01", "2020-05-01", 1),
        ("SPLIT", OLD, "2019-01-01", "2019-01-01", 1), ("SPLIT", NEW, "2019-01-02", "2019-01-02", 1))]
    assert dump(db) == before                                              # dry run writes nothing

    repair.main(["--apply", "--plan", str(csv_path), "--db", str(db)])
    assert len(dump(db)[0]) == 6 and {r[0] for r in dump(db)[1]} == {REN, OLD, NEW, U1, U2}
    with pytest.raises(SystemExit, match="nothing changed"):               # second apply of a stale plan
        repair.main(["--apply", "--plan", str(csv_path), "--db", str(db)])
    repair.main(["--undo", "--plan", str(csv_path), "--db", str(db)])
    assert dump(db) == before                                              # undo restores exactly


def test_contradicted_row_is_trimmed_dates_widened_and_undone(tmp_path):
    held = [("NSE", "B", U1, "2015-01-01", "2020-12-31", 900), ("NSE", "A", REN, "2019-01-02", "2019-01-02", 1)]
    db = make_db(tmp_path / "t.db", history=held, eq=[
        ("2019-03-01", "B", U1), ("2019-04-01", "B", U2), ("2019-05-01", "B", U2), ("2019-06-01", "B", U1),
        ("2019-01-01", "A", REN), ("2019-01-02", "A", REN), ("2019-01-03", "A", REN)])
    con = sqlite3.connect(db)
    con.execute("INSERT INTO security_master (isin, first_trade, last_trade) VALUES (?, '2019-01-02', '2019-01-02')",
                (REN,))
    con.commit()
    con.close()
    before = dump(db)
    csv_path, rows = plan(db, tmp_path)
    assert ("delete", "B", U1, "2015-01-01", "2020-12-31", 900) in rows
    assert ("insert", "B", U1, "2015-01-01", "2019-03-01", 899) in rows
    assert ("insert", "B", U1, "2019-06-01", "2020-12-31", 1) not in rows   # nothing after the last observed day
    assert ("insert", "B", U2, "2019-04-01", "2019-05-01", 2) in rows
    assert ("insert", "A", REN, "2019-01-01", "2019-01-01", 1) in rows
    repair.main(["--apply", "--plan", str(csv_path), "--db", str(db)])
    after = dump(db)
    assert held[1] in after[0] and held[0] not in after[0]
    assert [r for r in after[1] if r[0] == REN][0][9:11] == ("2019-01-01", "2019-01-03")
    repair.main(["--undo", "--plan", str(csv_path), "--db", str(db)])
    assert dump(db) == before


def test_partly_paid_line_is_its_own_row_and_never_replaces_the_share(tmp_path):
    part = "IN9081A01010"
    db = make_db(tmp_path / "t.db", eq=[("2019-01-01", "TS", U1), ("2019-01-01", "TS", part)])
    csv_path, rows = plan(db, tmp_path)
    assert rows == [("insert", "TS", U1, "2019-01-01", "2019-01-01", 1)]
    repair.main(["--apply", "--plan", str(csv_path), "--db", str(db)])
    repair.main(["--undo", "--plan", str(csv_path), "--db", str(db)])
    repair.main(["--apply", "--partly-paid", "--plan", str(csv_path), "--db", str(db)])
    assert {r[2] for r in dump(db)[0]} == {U1, part} and {r[0] for r in dump(db)[1]} == {U1}


def write_zip(raw, year, symbols):
    folder = raw / "nse_cm_isin"
    folder.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(folder / f"BhavCopy_NSE_CM_0_0_0_{year}0102_F_0000.csv.zip", "w") as z:
        z.writestr("x.csv", "TradDt,TckrSymb,SctySrs,ISIN,FinInstrmNm\n"
                   + "".join(f"{year}-01-02,{s},EQ,{i},{s}\n" for s, i in symbols))


def test_zip_is_evidence_two_digit_year_read_and_unreadable_refused(tmp_path):
    write_zip(tmp_path / "raw", 2024, [("ZIPCO", U1)])
    with zipfile.ZipFile(tmp_path / "raw" / "nse_cm_isin" / "cm13JUL2020bhav.csv.zip", "w") as z:
        z.writestr("x.csv", f"SYMBOL,SERIES,CLOSE,TIMESTAMP,ISIN\nOLDCO,EQ,1,13-Jul-20,{U2}\n")
    db = make_db(tmp_path / "t.db")
    _, rows = plan(db, tmp_path)
    assert rows == [("insert", "OLDCO", U2, "2020-07-13", "2020-07-13", 1),
                    ("insert", "ZIPCO", U1, "2024-01-02", "2024-01-02", 1)]
    (tmp_path / "raw" / "nse_cm_isin" / "broken.zip").write_bytes(b"not a zip")
    with pytest.raises(SystemExit, match="broken.zip"):
        plan(db, tmp_path)


def test_rebuild_keeps_years_whose_raw_files_are_gone(tmp_path, monkeypatch):
    raw, path = tmp_path / "raw", tmp_path / "t.db"
    (raw / "masters").mkdir(parents=True)
    db = sqlite3.connect(path)
    db.executescript("CREATE TABLE mkt_bse_eq_daily (date TEXT, sc_code TEXT, isin TEXT, symbol TEXT, name TEXT);"
                     "CREATE TABLE master_companies (isin TEXT);"
                     "CREATE TABLE mkt_nse_full_daily (date TEXT, symbol TEXT, series TEXT);")
    db.commit()
    db.close()
    monkeypatch.setattr(builder, "RAW", raw)
    monkeypatch.setattr(builder, "DB", path)
    write_zip(raw, 2018, [("AAA", U1), ("GONE", U2)])
    write_zip(raw, 2022, [("AAA", U1), ("MID", REN)])
    builder.main()
    before = dump(path)
    for f in (raw / "nse_cm_isin").glob("*.zip"):
        f.unlink()
    write_zip(raw, 2026, [("AAA", U1), ("NEWCO", OLD)])
    builder.main()
    history, master = dump(path)
    assert ("NSE", "AAA", U1, "2018-01-02", "2026-01-02", 3) in history
    assert {"GONE", "MID", "NEWCO"} <= {r[1] for r in history}
    assert {r[0] for r in before[1]} < {r[0] for r in master}
    builder.main()
    again = dump(path)
    assert again[0] == history, set(history) ^ set(again[0])              # running again changes nothing
    assert again[1] == master, set(master) ^ set(again[1])


def test_merge_folds_daily_rows_but_not_across_another_isin():
    rows = [("NSE", "S", U1, "2026-01-01", "2026-01-05", 3), ("NSE", "S", U1, "2026-01-06", "2026-01-06", 1),
            ("NSE", "S", U2, "2026-02-01", "2026-02-01", 1), ("NSE", "S", U1, "2026-03-01", "2026-03-01", 1)]
    assert builder.merge_history(rows, [("NSE", "S", U1, "2026-01-03")]) == [
        ("NSE", "S", U1, "2026-01-01", "2026-01-06", 4), rows[2], rows[3]]


def test_undercounted_run_is_recounted_from_distinct_days_and_undone(tmp_path):
    held = [("NSE", "CO", U1, "2018-01-02", "2024-12-31", 1), ("NSE", "GAP", U2, "2017-01-02", "2019-01-02", 1),
            ("NSE", "CO", U1, "2025-01-03", "2025-01-03", 1)]
    for year in (2018, 2019):
        write_zip(tmp_path / "raw", year, [("CO", U1), ("GAP", U2)])
        write_zip(tmp_path / "raw2", year, [("CO", U1)])          # the same day twice is one day
    for year in (2020, 2021, 2022, 2023, 2024, 2025):
        write_zip(tmp_path / "raw", year, [("CO", U1)])
    db = make_db(tmp_path / "t.db", history=held)
    before = dump(db)
    csv_path = tmp_path / "plan.csv"
    repair.main(["--plan", str(csv_path), "--db", str(db), "--raw", str(tmp_path / "raw"),
                 "--raw", str(tmp_path / "raw2")])
    repair.main(["--apply", "--plan", str(csv_path), "--db", str(db)])
    rows = dump(db)[0]
    assert ("NSE", "CO", U1, "2018-01-02", "2024-12-31", 7) in rows
    assert held[1] in rows                                       # no original for 2017: left alone and listed
    assert "GAP" in repair.sidecar(csv_path, "uncounted").read_text()
    repair.main(["--undo", "--plan", str(csv_path), "--db", str(db)])
    assert dump(db) == before


@pytest.mark.parametrize("exchange", ["NSE", "BSE"])
def test_merge_never_joins_over_another_isin_of_the_same_class(exchange):
    d1, d2, d3 = "2026-12-21", "2026-12-22", "2026-12-23"
    bridged = [(exchange, "S", OLD, d1, d3, 2)]                   # a held row already bridges the day
    want = [(exchange, "S", OLD, d1, d1, 1), (exchange, "S", NEW, d2, d2, 1), (exchange, "S", OLD, d3, d3, 1)]
    assert builder.merge_history(bridged, [(exchange, "S", NEW, d2)]) == want
    apart = [want[0], want[2]]
    assert builder.merge_history(apart, [(exchange, "S", NEW, d2)]) == want
    assert builder.merge_history(apart, []) == [bridged[0]]        # no trading seen between: identity does not lapse
    other_class = (exchange, "S", "IN9111B01012", d2, d2, 1)      # a partly paid line neither splits nor blocks
    assert builder.merge_history([*apart, other_class], []) == [other_class, bridged[0]]


@pytest.mark.parametrize("text", ["", "a,b,c\n1,2,3\n", "SYMBOL,SERIES,CLOSE,TIMESTAMP\n",
                                  "TradDt,TckrSymb\n2024-01-02,X\n"])
def test_empty_or_malformed_member_is_refused_by_name(tmp_path, text):
    with zipfile.ZipFile(tmp_path / "cm01JAN2010bhav.csv.zip", "w") as z:
        z.writestr("x.csv", text)
    rows, error = builder.read_zip(tmp_path / "cm01JAN2010bhav.csv.zip")
    assert rows == [] and "cm01JAN2010bhav.csv.zip" in error


def test_guard_counts_lost_symbols_per_year_not_the_net():
    old = [("NSE", "A", U1, "2020-01-01", "2020-12-31", 5)]
    new = [("NSE", "B", U2, "2020-01-01", "2020-12-31", 50)]
    assert history_losses(old, new) == ["NSE 2020: 1 of 1 symbols lost"]
    assert history_losses(old, old) == []


def test_snapshot_is_refused_when_it_loses_a_year(tmp_path):
    held = [("NSE", "A", U1, "2019-01-01", "2019-12-31", 9)]
    live = make_db(tmp_path / "live.db", history=held)

    def snapshot(name, rows):
        con = duckdb.connect(str(tmp_path / name))
        con.execute("CREATE TABLE symbol_isin_history (exchange VARCHAR, symbol VARCHAR, isin VARCHAR, "
                    "first_date VARCHAR, last_date VARCHAR, n_days INTEGER)")
        con.execute("CREATE TABLE security_master (isin VARCHAR)")
        if rows:
            con.executemany("INSERT INTO symbol_isin_history VALUES (?,?,?,?,?,?)", rows)
        con.close()
        return tmp_path / name

    good, bad = snapshot("good.duckdb", held), snapshot("bad.duckdb", [])
    assert check_history(good, None, live) == []
    reasons = check_history(bad, good, live)
    assert any(r.startswith("against good.duckdb: NSE 2019") for r in reasons)
    assert any(r.startswith("against live table") for r in reasons)
@pytest.mark.parametrize("text", [
    "TradDt,TckrSymb,SctySrs,ISIN\n2024-13-44,X,EQ,INE111B01020\n",
    "TradDt,TckrSymb,SctySrs,ISIN\n2024-01-02,X,EQ\n",
    "SYMBOL,SERIES,CLOSE,TIMESTAMP,ISIN\nX,EQ,5,31-FEB-2020,INE111B01020\n",
    "SYMBOL,SERIES,CLOSE,TIMESTAMP,ISIN\nX,EQ,5\n",
])
def test_impossible_date_or_truncated_row_is_refused_by_name(tmp_path, text):
    with zipfile.ZipFile(tmp_path / "bad.csv.zip", "w") as z:
        z.writestr("x.csv", text)
    rows, error = builder.read_zip(tmp_path / "bad.csv.zip")
    assert rows == [] and "bad.csv.zip" in error


@pytest.mark.parametrize("exchange", ["NSE", "BSE"])
def test_split_row_never_claims_more_days_than_it_spans(exchange):
    def merged(last, n, day="2021-01-02"):
        return builder.merge_history([(exchange, "X", OLD, "2021-01-01", last, n)], [(exchange, "X", NEW, day)])
    inner = (exchange, "X", NEW, "2021-01-02", "2021-01-02", 1)
    # only the second part has room for the third held day
    assert merged("2021-01-04", 3) == [(exchange, "X", OLD, "2021-01-01", "2021-01-01", 1), inner,
                                       (exchange, "X", OLD, "2021-01-03", "2021-01-04", 2)]
    with pytest.raises(SystemExit, match="cannot be shared out"):      # either part could hold the third day
        merged("2021-01-09", 3, day="2021-01-05")
    with pytest.raises(SystemExit, match="cannot be shared out"):      # more days than the parts can hold
        merged("2021-01-04", 4)


@pytest.mark.parametrize("exchange", ["NSE", "BSE"])
@pytest.mark.parametrize("days", [["2021-01-01"], ["2021-01-01", "2021-01-02"]])
def test_wholly_contradicted_row_is_refused(exchange, days):
    held = [(exchange, "X", OLD, days[0], days[-1], len(days))]
    with pytest.raises(SystemExit, match="is contradicted on 2021-01-01"):
        builder.merge_history(held, [(exchange, "X", NEW, d) for d in days])
