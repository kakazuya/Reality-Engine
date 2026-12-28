"""Invented rows only."""
import sqlite3

from reality_engine.scripts import ar_side as s


def test_out_points_to_v2():
    assert s.OUT.name == "ar_side_v2.db"


def test_schema_has_no_polarity_table():
    side = sqlite3.connect(":memory:")
    side.executescript(s.SCHEMA)
    tables = {r[0] for r in side.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"document", "company_year", "isin_rekey", "built"} <= tables
    assert "polarity" not in tables


def test_kind():
    full = {"audit": 3, "statements": 8, "board": 3}
    assert s.kind_of(120, 120, "done", 50, full)[0] == "annual_report"
    assert s.kind_of(3, 3, "done", 5, {"notice": 2})[0] == "notice_only"
    assert s.kind_of(120, 0, "done", 5, {"notice": 2})[0] == "unknown"
    assert s.kind_of(12, 12, "done", 20, {"statements": 8})[0] == "extract"
    assert s.kind_of(200, 200, "no_text", 0, {})[0] == "unknown"


def _doc(i, filed, pages=200, sha=None, kind="annual_report"):
    return {"doc_id": i, "filed_at": filed, "n_pages": pages, "sha256": sha or str(i), "kind": kind}


def test_later_report_wins_from_its_own_date():
    rows = s.pick([_doc(1, "2025-07-01"), _doc(2, "2025-07-02"), _doc(3, "2025-09-10", 202),
                   _doc(4, "2025-09-11", 40), _doc(5, "2025-06-01", kind="notice_only")])
    by = {r["doc_id"]: r for r in rows}
    assert by[2]["why_not"].startswith("duplicate") and by[4]["why_not"].startswith("much shorter")
    assert by[5]["why_not"] == "wrong kind: notice_only"
    side = sqlite3.connect(":memory:")
    side.executescript(s.SCHEMA)
    side.executemany("INSERT INTO company_year VALUES('X','X',2025,?,?,?,?,?,'',0,NULL)",
                     [(r["doc_id"], r["counts"], r["valid_from"], r["valid_to"], r["why_not"]) for r in rows])
    assert s.report_for(side, "X", 2025, "2025-06-30") is None
    assert s.report_for(side, "X", 2025, "2025-08-01") == 1
    assert s.report_for(side, "X", 2025, "2025-09-10") == 3


def test_reading_order():
    order = [s.read_rank(v, y) for v, y in ((2e8, 2026), (2e8, 2025), (2e7, 2026), (2e7, 2025), (1e6, 2026))]
    assert order == sorted(order) and s.read_rank(2e8, 2024) > s.read_rank(1e6, 2025)


def test_report_for_same_day_tie_breaks_by_doc_id():
    side = sqlite3.connect(":memory:")
    side.executescript(s.SCHEMA)
    side.execute("INSERT INTO company_year VALUES('X','X',2025,20,1,'2025-07-01',NULL,NULL,'report',0,NULL)")
    side.execute("INSERT INTO company_year VALUES('X','X',2025,30,1,'2025-07-01',NULL,NULL,'report',0,NULL)")
    assert s.report_for(side, "X", 2025, "2025-08-01") == 30
