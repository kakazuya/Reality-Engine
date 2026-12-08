"""Tests for build_security_master incremental preservation, split/ISIN edge cases, and SSD write rules."""
from __future__ import annotations

import csv
import io
import json
import sqlite3
import zipfile
from pathlib import Path

import duckdb

from reality_engine.scripts import build_security_master as bsm
from reality_engine.scripts import ssd_write_lint


def _write_nse_udiff_zip(folder: Path, trad_dt: str, rows: list[tuple[str, str, str, str]]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    ymd = trad_dt.replace("-", "")
    zp = folder / f"BhavCopy_NSE_CM_0_0_0_{ymd}_F_0000.csv.zip"
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["TradDt", "TckrSymb", "SctySrs", "ISIN", "FinInstrmNm"])
    for sym, series, isin, nm in rows:
        w.writerow([trad_dt, sym, series, isin, nm])
    with zipfile.ZipFile(zp, "w") as z:
        z.writestr(f"BhavCopy_{ymd}.csv", buf.getvalue())
    return zp


def _init_raw_tree(raw: Path) -> None:
    masters = raw / "masters"
    masters.mkdir(parents=True, exist_ok=True)
    (masters / "bse_scrips_Equity_Active.json").write_text(
        json.dumps([
            {"ISIN_NUMBER": "INE296A01032", "Status": "Active", "Segment": "Equity", "SCRIP_CD": "500034",
             "scrip_id": "BAJFINANCE", "Issuer_Name": "BAJAJ FINANCE LIMITED"},
        ]),
        encoding="utf-8",
    )
    with open(masters / "nse_EQUITY_L.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["SYMBOL", "NAME OF COMPANY", "DATE OF LISTING", "ISIN NUMBER"])
        w.writerow(["BAJFINANCE", "Bajaj Finance Limited", "01-APR-2003", "INE296A01032"])
    with open(masters / "nse_SME_EQUITY_L.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["SYMBOL", "NAME OF COMPANY", "DATE OF LISTING", "ISIN NUMBER"])


def _init_sqlite_db(db_path: Path) -> None:
    con = sqlite3.connect(db_path)
    con.execute("CREATE TABLE master_companies (isin TEXT PRIMARY KEY)")
    con.execute("INSERT INTO master_companies VALUES ('INE296A01032')")
    con.execute("CREATE TABLE mkt_nse_eq_daily (date TEXT, symbol TEXT, series TEXT, isin TEXT)")
    con.executemany(
        "INSERT INTO mkt_nse_eq_daily VALUES (?,?,?,?)",
        [
            ("2016-09-08", "BAJFINANCE", "EQ", "INE296A01016"),
            ("2016-09-09", "BAJFINANCE", "EQ", "INE296A01024"),
            ("2021-10-29", "BAJFINANCE", "EQ", "INE296A01024"),
            ("2021-10-29", "TATAMOTORS", "EQ", "INE155A01022"),
        ],
    )
    con.execute("CREATE TABLE mkt_bse_eq_daily (date TEXT, sc_code TEXT, isin TEXT, symbol TEXT, name TEXT)")
    con.executemany(
        "INSERT INTO mkt_bse_eq_daily VALUES (?,?,?,?,?)",
        [
            ("2025-06-13", "500034", "INE296A01024", "BAJFINANCE", "BAJAJ FINANCE LTD"),
            ("2025-06-16", "500034", "INE296A01032", "BAJFINANCE", "BAJAJ FINANCE LTD"),
        ],
    )
    con.execute("CREATE TABLE mkt_nse_full_daily (date TEXT, symbol TEXT, series TEXT)")
    con.execute("INSERT INTO mkt_nse_full_daily VALUES ('2026-12-04', 'BAJFINANCE', 'EQ')")
    con.commit()
    con.close()


def test_ssd_write_lint_clean():
    src = Path(bsm.__file__).read_text(encoding="utf-8")
    assert ssd_write_lint.lint_source(src, "reality_engine/scripts/build_security_master.py") == []


def test_union_run_adds_disjoint_runs_and_never_double_counts():
    seed = ("2019-01-01", "2020-12-31", 500)
    assert bsm.union_run(("2022-01-01", "2025-12-31", 1000), seed) == ("2019-01-01", "2025-12-31", 1500)
    assert bsm.union_run(seed, ("2019-06-01", "2020-06-01", 250)) == ("2019-01-01", "2020-12-31", 500)   # nested
    first, last, n = bsm.union_run(seed, ("2020-01-01", "2021-12-31", 500))                              # partial
    assert (first, last) == ("2019-01-01", "2021-12-31") and 740 <= n <= 760


def test_seed_with_a_separate_window_adds_its_days_once(tmp_path):
    """The second check's case: 500 seed days + 1,000 live days that do not overlap used to give 1,000."""
    raw = tmp_path / "raw_market"
    _init_raw_tree(raw)
    db_path = tmp_path / "equity.db"
    con = sqlite3.connect(db_path)
    con.execute("CREATE TABLE symbol_isin_history (exchange TEXT, symbol TEXT, isin TEXT, first_date TEXT, "
                "last_date TEXT, n_days INTEGER)")
    con.execute("INSERT INTO symbol_isin_history VALUES "
                "('NSE','GAPCO','INE555A01011','2022-01-03','2025-12-31',1000)")
    con.commit()
    con.close()
    snap = tmp_path / "seed.duckdb"
    dcon = duckdb.connect(str(snap))
    dcon.execute("CREATE TABLE symbol_isin_history (exchange VARCHAR, symbol VARCHAR, isin VARCHAR, "
                 "first_date VARCHAR, last_date VARCHAR, n_days INTEGER)")
    dcon.execute("INSERT INTO symbol_isin_history VALUES ('NSE','GAPCO','INE555A01011','2019-01-01','2020-12-31',500)")
    dcon.execute("CREATE TABLE security_master (isin VARCHAR, name VARCHAR, nse_symbol VARCHAR, last_seen_nse VARCHAR)")
    dcon.close()
    # one observed day in the gap between the two runs, one inside the live run
    _write_nse_udiff_zip(raw / "nse_cm_isin", "2021-06-01", [("GAPCO", "EQ", "INE555A01011", "GAP CO")])
    _write_nse_udiff_zip(raw / "nse_cm_isin", "2025-12-31", [("GAPCO", "EQ", "INE555A01011", "GAP CO")])

    def run():
        bsm.build(db_path=db_path, raw=raw, seed_snapshot=snap)
        db = sqlite3.connect(db_path)
        try:
            return db.execute("SELECT first_date, last_date, n_days FROM symbol_isin_history "
                              "WHERE symbol='GAPCO'").fetchone()
        finally:
            db.close()

    assert run() == ("2019-01-01", "2025-12-31", 1501)
    assert run() == ("2019-01-01", "2025-12-31", 1501)   # the same seed again changes nothing


def test_incremental_rebuild_preserves_history_and_splits(tmp_path):
    raw = tmp_path / "raw_market"
    _init_raw_tree(raw)
    db_path = tmp_path / "equity.db"
    _init_sqlite_db(db_path)

    # Seed snapshot holds 2019..2026-10-16 NSE runs (simulating archived historical zips)
    snap_path = tmp_path / "seed.duckdb"
    dcon = duckdb.connect(str(snap_path))
    dcon.execute(
        "CREATE TABLE symbol_isin_history (exchange VARCHAR, symbol VARCHAR, isin VARCHAR, "
        "first_date VARCHAR, last_date VARCHAR, n_days INTEGER)"
    )
    dcon.executemany(
        "INSERT INTO symbol_isin_history VALUES (?,?,?,?,?,?)",
        [
            ("NSE", "BAJFINANCE", "INE296A01024", "2019-01-01", "2025-06-13", 1605),
            ("NSE", "BAJFINANCE", "INE296A01032", "2025-06-16", "2026-10-16", 334),
            ("NSE", "ZOMATO", "INE758T01015", "2021-07-23", "2025-04-08", 931),
            ("NSE", "ETERNAL", "INE758T01015", "2025-04-09", "2026-10-16", 397),
            ("NSE", "TATAMOTORS", "INE155A01022", "2019-01-01", "2025-10-23", 1694),
        ],
    )
    dcon.execute(
        "CREATE TABLE security_master (isin VARCHAR, name VARCHAR, nse_symbol VARCHAR, last_seen_nse VARCHAR)"
    )
    dcon.executemany(
        "INSERT INTO security_master VALUES (?,?,?,?)",
        [
            ("INE155A01022", "TATA MOTORS LTD", "TATAMOTORS", "2025-10-23"),
            ("INE758T01015", "ETERNAL LIMITED", "ETERNAL", "2026-10-16"),
        ],
    )
    dcon.close()

    # On-disk zips cover only 2026-12-03..2026-12-04 (plus ETF INE-non-01 row that must be excluded)
    _write_nse_udiff_zip(raw / "nse_cm_isin", "2026-12-03", [
        ("BAJFINANCE", "EQ", "INE296A01032", "BAJAJ FINANCE LIMITED"),
        ("ETERNAL", "EQ", "INE758T01015", "ETERNAL LIMITED"),
        ("NIFTYBEES", "EQ", "INF204KB14I2", "NIFTY BEES"),
    ])
    _write_nse_udiff_zip(raw / "nse_cm_isin", "2026-12-04", [
        ("BAJFINANCE", "EQ", "INE296A01032", "BAJAJ FINANCE LIMITED"),
        ("ETERNAL", "EQ", "INE758T01015", "ETERNAL LIMITED"),
    ])

    res = bsm.build(db_path=db_path, raw=raw, seed_snapshot=snap_path, run_quick_check=True)
    assert res["quick_check"] == "ok"
    assert res["unmapped_2026"] == 0

    con = sqlite3.connect(db_path)
    baj = con.execute(
        "SELECT isin, first_date, last_date, n_days FROM symbol_isin_history "
        "WHERE exchange='NSE' AND symbol='BAJFINANCE' ORDER BY first_date"
    ).fetchall()
    # Pre-2019 eq_daily day (2016-09-09) + 1605 seed days = 1606 (2021-10-29 inside seed window not double-counted)
    assert baj == [
        ("INE296A01016", "2016-09-08", "2016-09-08", 1),
        ("INE296A01024", "2016-09-09", "2025-06-13", 1606),
        ("INE296A01032", "2025-06-16", "2026-12-04", 336),
    ]
    # Delisted/renamed TATAMOTORS preserved even without on-disk zips (2021-10-29 inside window not double-counted)
    tata = con.execute(
        "SELECT first_date, last_date, n_days FROM symbol_isin_history "
        "WHERE exchange='NSE' AND symbol='TATAMOTORS'"
    ).fetchone()
    assert tata == ("2019-01-01", "2025-10-23", 1694)
    # ZOMATO -> ETERNAL rename preserves two symbol runs for same ISIN
    zom = con.execute(
        "SELECT symbol, first_date, last_date, n_days FROM symbol_isin_history "
        "WHERE exchange='NSE' AND isin='INE758T01015' ORDER BY first_date"
    ).fetchall()
    assert zom == [
        ("ZOMATO", "2021-07-23", "2025-04-08", 931),
        ("ETERNAL", "2025-04-09", "2026-12-04", 399),
    ]
    # security_master keeps delisted/pre-split ISINs, names, and last_seen_nse while excluding ETFs
    sm = {r[0]: r[1:] for r in con.execute(
        "SELECT isin, name, nse_symbol, last_seen_nse, source FROM security_master"
    ).fetchall()}
    assert sm["INE155A01022"] == ("TATA MOTORS LTD", "TATAMOTORS", "2025-10-23", "nse_px")
    assert sm["INE758T01015"][2] == "2026-12-04"
    assert "INE296A01016" in sm and "INE296A01024" in sm and "INE296A01032" in sm
    assert "INF204KB14I2" not in sm
    con.close()

    # Incremental re-run after old zips are deleted (only 2026-12-04 + 2026-12-05 on disk) + backup check
    for zp in (raw / "nse_cm_isin").glob("*.zip"):
        zp.unlink()
    _write_nse_udiff_zip(raw / "nse_cm_isin", "2026-12-04", [("BAJFINANCE", "EQ", "INE296A01032", "BAJAJ FINANCE LIMITED")])
    _write_nse_udiff_zip(raw / "nse_cm_isin", "2026-12-05", [("BAJFINANCE", "EQ", "INE296A01032", "BAJAJ FINANCE LIMITED")])

    backup_path = tmp_path / "backups" / "sm_backup.db"
    res2 = bsm.build(db_path=db_path, raw=raw, backup_path=backup_path, run_quick_check=True)
    assert res2["quick_check"] == "ok"
    assert res2["backed_up"] == {"symbol_isin_history": 8, "security_master": 5}

    con = sqlite3.connect(db_path)
    baj2 = con.execute(
        "SELECT isin, first_date, last_date, n_days FROM symbol_isin_history "
        "WHERE exchange='NSE' AND symbol='BAJFINANCE' ORDER BY first_date"
    ).fetchall()
    # 2026-12-04 is NOT double-counted; only 2026-12-05 increments n_days 336 -> 337
    assert baj2[-1] == ("INE296A01032", "2025-06-16", "2026-12-05", 337)
    # Earlier symbols missing from Dec 4-5 zips stay intact
    assert con.execute("SELECT COUNT(*) FROM symbol_isin_history WHERE symbol='ZOMATO'").fetchone()[0] == 1
    con.close()

    bcon = sqlite3.connect(backup_path)
    assert bcon.execute("PRAGMA journal_mode").fetchone()[0].lower() == "delete"
    assert bcon.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    assert bcon.execute("SELECT COUNT(*) FROM symbol_isin_history").fetchone()[0] == 8
    bcon.close()

    # Re-running with an existing --backup target refuses to overwrite the pre-rebuild backup
    import pytest
    with pytest.raises(FileExistsError):
        bsm.build(db_path=db_path, raw=raw, backup_path=backup_path)

    # Re-running with an older --seed-snapshot after zips are archived preserves live-only NSE runs
    for zp in (raw / "nse_cm_isin").glob("*.zip"):
        zp.unlink()
    _write_nse_udiff_zip(raw / "nse_cm_isin", "2026-12-06", [("NEWIPO", "EQ", "INE999Z01011", "NEW IPO LTD")])
    res3 = bsm.build(db_path=db_path, raw=raw, seed_snapshot=snap_path, run_quick_check=True)
    assert res3["quick_check"] == "ok"
    con = sqlite3.connect(db_path)
    baj3 = con.execute(
        "SELECT isin, first_date, last_date, n_days FROM symbol_isin_history "
        "WHERE exchange='NSE' AND symbol='BAJFINANCE' ORDER BY first_date"
    ).fetchall()
    assert baj3[-1] == ("INE296A01032", "2025-06-16", "2026-12-05", 337)
    assert con.execute("SELECT COUNT(*) FROM symbol_isin_history WHERE symbol='NEWIPO'").fetchone()[0] == 1
    con.close()
