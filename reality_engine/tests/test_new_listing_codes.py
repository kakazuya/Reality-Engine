"""Tests for NSE new-listing ISIN resolution in build_truth_snapshot and the non-equity plan CSV."""

import csv
import sqlite3
from pathlib import Path

import duckdb
import pytest

from reality_engine.scripts import build_truth_snapshot as snap
from reality_engine.scripts import repair_symbol_isin_history as repair

PLAN_CSV = Path(__file__).resolve().parents[1] / "scripts" / "plans" / "new_listing_codes_plan.csv"
CO1 = "INE0PF101013"
CO2 = "INE563X01029"
REN = "INE534A01028"
FUND = "INF846K01X63"
RE_ISIN = "INE0VTV20012"
PP_ISIN = "IN9155A01020"
GOVT_ISIN = "IN0020200010"


def _make_sqlite(path: Path) -> Path:
    db = sqlite3.connect(path)
    db.executescript("""
    CREATE TABLE mkt_nse_eq_daily (
        date TEXT, symbol TEXT, series TEXT, isin TEXT,
        open REAL, high REAL, low REAL, close REAL, prev_close REAL,
        volume REAL, turnover_inr REAL, num_trades INTEGER,
        deliverable_qty REAL, delivery_pct REAL
    );
    CREATE TABLE daily_price_delivery (
        date TEXT, symbol TEXT, series TEXT, isin TEXT
    );
    CREATE TABLE mkt_nse_full_daily (
        date TEXT, symbol TEXT, series TEXT,
        open REAL, high REAL, low REAL, close REAL, prev_close REAL,
        volume REAL, turnover_lacs REAL, num_trades INTEGER,
        deliverable_qty REAL, delivery_pct REAL
    );
    CREATE TABLE symbol_isin_history (
        exchange TEXT, symbol TEXT, isin TEXT, first_date TEXT, last_date TEXT, n_days INTEGER,
        PRIMARY KEY (exchange, symbol, isin, first_date)
    );
    """)
    # Old-format rows (<= 2021-10-26) including a fund and a company.
    db.executemany(
        "INSERT INTO mkt_nse_eq_daily VALUES (?,?,?,?,10,11,9,10,10,100,1000,10,50,50.0)",
        [
            ("2021-10-25", "OLDFUND", "EQ", FUND),
            ("2021-10-25", "REUSED", "EQ", CO1),
        ],
    )
    # Full-report rows (> 2021-10-26): new listing, renamed symbol, reused symbol,
    # fund, rights entitlement, partly-paid, govt, overlapping symbol-day, and unmapped.
    full_rows = [
        ("2026-12-18", "NEWCO", "EQ"),
        ("2026-12-22", "OLDNAME", "BE"),
        ("2026-12-23", "NEWNAME", "BE"),
        ("2026-01-10", "REUSED", "EQ"),
        ("2026-12-20", "REUSED", "EQ"),
        ("2026-06-15", "MYETF", "EQ"),
        ("2026-09-10", "MYCO-RE", "ST"),
        ("2026-12-23", "MYPP", "EQ"),
        ("2026-12-23", "MYGOV", "EQ"),
        ("2026-12-23", "CLASH", "EQ"),
        ("2026-12-23", "UNKNOWNCO", "SM"),
    ]
    db.executemany(
        "INSERT INTO mkt_nse_full_daily VALUES (?,?,?,100,105,95,102,100,1000,1.0,20,500,50.0)",
        full_rows,
    )
    db.executemany(
        "INSERT INTO symbol_isin_history VALUES (?,?,?,?,?,?)",
        [
            ("NSE", "NEWCO", CO1, "2026-12-18", "2026-12-18", 1),
            ("NSE", "OLDNAME", REN, "2026-01-01", "2026-12-22", 10),
            ("NSE", "NEWNAME", REN, "2026-12-23", "2026-12-23", 1),
            ("NSE", "REUSED", CO1, "2021-10-25", "2026-06-30", 50),
            ("NSE", "REUSED", CO2, "2026-07-01", "2026-12-24", 50),
            ("NSE", "MYETF", FUND, "2026-01-01", "2026-12-24", 100),
            ("NSE", "MYCO-RE", RE_ISIN, "2026-09-09", "2026-09-11", 3),
            ("NSE", "MYPP", PP_ISIN, "2026-12-23", "2026-12-23", 1),
            ("NSE", "MYGOV", GOVT_ISIN, "2026-12-23", "2026-12-23", 1),
            # Overlapping rows on same symbol-day: company must win without duplicating px_nse.
            ("NSE", "CLASH", FUND, "2026-12-23", "2026-12-23", 1),
            ("NSE", "CLASH", CO2, "2026-12-23", "2026-12-23", 1),
            # Synthetic placeholder must never be trusted.
            ("NSE", "UNKNOWNCO", "INE_AUTO_UNKNOWNCO", "2026-12-23", "2026-12-23", 1),
            # BSE row must be ignored for NSE mapping.
            ("BSE", "UNKNOWNCO", CO1, "2026-12-23", "2026-12-23", 1),
        ],
    )
    db.commit()
    db.close()
    return path


def test_build_px_nse_uses_symbol_isin_history_and_labels_kinds(tmp_path):
    sqlite_path = _make_sqlite(tmp_path / "live.db")
    con = duckdb.connect(":memory:")
    con.execute("INSTALL sqlite; LOAD sqlite;")
    con.execute(f"ATTACH '{sqlite_path.as_posix()}' AS re (TYPE sqlite, READ_ONLY)")
    # Stale nse_master row for REUSED must not bleed into CO2's dates.
    con.execute("CREATE TABLE nse_master (symbol VARCHAR, isin VARCHAR, name VARCHAR, segment VARCHAR)")
    con.execute("INSERT INTO nse_master VALUES ('REUSED', ?, 'Old Co', 'MAIN')", [CO1])

    snap.build_nse_symbol_isin(con.execute)
    snap.build_px_nse(con.execute)
    con.execute(f"ALTER TABLE px_nse ADD COLUMN entity_id VARCHAR")
    con.execute(f"UPDATE px_nse SET entity_id = substr(isin, 1, 7) WHERE {snap.EQUITY_ISIN_SQL}")

    rows = {
        (str(d), sym): (isin, entity_id, kind, src)
        for d, sym, isin, entity_id, kind, src in con.execute(
            "SELECT date, symbol, isin, entity_id, instrument_kind, src FROM px_nse"
        ).fetchall()
    }
    con.close()

    # Exact row count: 2 old + 11 full, zero duplication from CLASH.
    assert len(rows) == 13
    assert rows[("2026-12-18", "NEWCO")] == (CO1, CO1[:7], "company", "nse_full")
    assert rows[("2026-12-22", "OLDNAME")] == (REN, REN[:7], "company", "nse_full")
    assert rows[("2026-12-23", "NEWNAME")] == (REN, REN[:7], "company", "nse_full")
    assert rows[("2026-01-10", "REUSED")] == (CO1, CO1[:7], "company", "nse_full")
    assert rows[("2026-12-20", "REUSED")] == (CO2, CO2[:7], "company", "nse_full")
    # Non-companies keep their ISIN and label, but entity_id stays NULL.
    assert rows[("2021-10-25", "OLDFUND")] == (FUND, None, "fund", "nse_cm")
    assert rows[("2026-06-15", "MYETF")] == (FUND, None, "fund", "nse_full")
    assert rows[("2026-09-10", "MYCO-RE")] == (RE_ISIN, None, "rights_entitlement", "nse_full")
    assert rows[("2026-12-23", "MYPP")] == (PP_ISIN, None, "partly_paid", "nse_full")
    assert rows[("2026-12-23", "MYGOV")] == (GOVT_ISIN, None, "other", "nse_full")
    # Overlapping day prefers company without duplicating rows.
    assert rows[("2026-12-23", "CLASH")] == (CO2, CO2[:7], "company", "nse_full")
    # Synthetic and BSE rows never map UNKNOWNCO on NSE.
    assert rows[("2026-12-23", "UNKNOWNCO")] == (None, None, None, "nse_full")


def test_plan_csv_integrity_and_apply_undo_via_existing_tool(tmp_path):
    assert PLAN_CSV.is_file()
    with PLAN_CSV.open(encoding="utf-8", newline="") as f:
        plan_rows = list(csv.DictReader(f))
    assert len(plan_rows) > 0
    expected_cols = {"action", "exchange", "symbol", "isin", "first_date", "last_date", "n_days", "basis", "proof"}
    assert expected_cols == set(plan_rows[0].keys())
    # No synthetic codes, every row proven, no overlapping intervals within the plan.
    by_sym: dict[str, list[tuple[str, str, str]]] = {}
    for r in plan_rows:
        assert r["action"] == "insert" and r["exchange"] == "NSE"
        assert not r["isin"].startswith("INE_AUTO")
        assert r["proof"].strip()
        assert r["first_date"] <= r["last_date"]
        assert int(r["n_days"]) >= 1
        by_sym.setdefault(r["symbol"], []).append((r["first_date"], r["last_date"], r["isin"]))
    for sym, spans in by_sym.items():
        spans.sort()
        for (_, l1, _), (f2, _, _) in zip(spans, spans[1:]):
            assert l1 < f2, f"overlapping plan rows for {sym}: {spans}"

    # Apply and undo the exact plan CSV with repair_symbol_isin_history on a fresh synthetic DB.
    db_path = tmp_path / "t.db"
    db = sqlite3.connect(db_path)
    db.executescript("""
    CREATE TABLE symbol_isin_history (
        exchange TEXT, symbol TEXT, isin TEXT, first_date TEXT, last_date TEXT, n_days INTEGER,
        PRIMARY KEY (exchange, symbol, isin, first_date)
    );
    CREATE TABLE security_master (
        isin TEXT PRIMARY KEY, issuer TEXT, name TEXT, nse_symbol TEXT, bse_code TEXT,
        bse_symbol TEXT, bse_status TEXT, segment TEXT, nse_listing_date TEXT, first_trade TEXT,
        last_trade TEXT, last_seen_nse TEXT, last_seen_bse TEXT, in_master_companies INTEGER, source TEXT
    );
    """)
    db.commit()
    db.close()

    repair.main(["--apply", "--plan", str(PLAN_CSV), "--db", str(db_path)])
    db = sqlite3.connect(db_path)
    assert db.execute("SELECT count(*) FROM symbol_isin_history").fetchone()[0] == len(plan_rows)
    assert db.execute("SELECT count(*) FROM security_master").fetchone()[0] == 0
    db.close()

    # Re-applying refuses cleanly.
    with pytest.raises(SystemExit, match="nothing changed"):
        repair.main(["--apply", "--plan", str(PLAN_CSV), "--db", str(db_path)])

    # Undo restores the DB to empty.
    repair.main(["--undo", "--plan", str(PLAN_CSV), "--db", str(db_path)])
    db = sqlite3.connect(db_path)
    assert db.execute("SELECT count(*) FROM symbol_isin_history").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM security_master").fetchone()[0] == 0
    db.close()
