"""db/duck_sqlite.py without DuckDB's sqlite extension (``native=False``)."""
import datetime as dt
import sqlite3

import duckdb
import pytest

from reality_engine.db.duck_sqlite import SqliteSources, column_kind
from reality_engine.scripts import snapshot_research_tables as srt


@pytest.fixture
def store(tmp_path):
    path = tmp_path / "s.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE t (i INTEGER, r REAL, s TEXT, d DATE, ts TIMESTAMP, u)")
    con.execute("INSERT INTO t VALUES (1, 2, 5, '2026-01-02', '2026-01-02 03:04:05', 'a₹')")
    con.execute("INSERT INTO t VALUES (NULL, NULL, NULL, NULL, NULL, NULL)")
    con.execute("CREATE TABLE mixed (n INTEGER, k INTEGER)")
    con.executemany("INSERT INTO mixed VALUES (?, ?)", [(1, 1), (1.5, 2)])
    con.execute("CREATE TABLE empty (x TEXT)")
    con.commit()
    con.close()
    return path


def _sources(tmp_path, path):
    con = duckdb.connect()
    src = SqliteSources(con, tmp_path / "scratch", log=lambda *_: None, native=False)
    src.attach("ei", path)
    return con, src


def test_types_and_values_follow_the_extension(tmp_path, store):
    con, src = _sources(tmp_path, store)
    src.load_for("SELECT * FROM ei.t JOIN ei.empty ON true")
    assert [r[1] for r in con.execute("DESCRIBE ei.t").fetchall()] == [
        "BIGINT", "DOUBLE", "VARCHAR", "DATE", "TIMESTAMP", "BLOB"]
    row = con.execute("SELECT i, r, s, d, ts, CAST(u AS VARCHAR) FROM ei.t WHERE i = 1").fetchone()
    # untyped columns arrive as bytes, so CAST gives the same escaped text the extension produced
    assert row == (1, 2.0, "5", dt.date(2026, 1, 2), dt.datetime(2026, 1, 2, 3, 4, 5), r"a\xE2\x82\xB9")
    assert con.execute("SELECT count(*) FROM ei.t").fetchone()[0] == 2
    assert con.execute("SELECT count(*) FROM ei.empty").fetchone()[0] == 0
    assert src.counts["ei.t"] == (2, 2) and not src.text_columns


def test_a_column_with_a_value_its_type_cannot_take_becomes_text(tmp_path, store):
    con, src = _sources(tmp_path, store)
    src.load("ei", "mixed")
    assert src.text_columns == ["ei.mixed.n"]
    assert [r[1] for r in con.execute("DESCRIBE ei.mixed").fetchall()] == ["VARCHAR", "BIGINT"]
    assert con.execute("SELECT n, k FROM ei.mixed ORDER BY k").fetchall() == [("1", 1), ("1.5", 2)]


def test_close_removes_the_scratch_copy_and_leaves_the_output_clean(tmp_path, store):
    con = duckdb.connect(str(tmp_path / "out.duckdb"))
    src = SqliteSources(con, tmp_path / "scratch", log=lambda *_: None, native=False)
    src.attach("ei", store)
    src.load("ei", "t")
    con.execute("CREATE TABLE copy AS SELECT * FROM ei.t")
    src.close()
    assert not list((tmp_path / "scratch").iterdir())
    assert [r[0] for r in con.execute("SHOW TABLES").fetchall()] == ["copy"]


def test_ar_item_index_is_optional(monkeypatch):
    """fts blocked or present: ar_facts always gets fact_id; the speed index is only reported as skipped."""
    class NoFts:
        def __init__(self, con):
            self.con = con

        def execute(self, sql, *a):
            if "LOAD fts" in sql:
                raise duckdb.IOException("blocked by policy")
            return self.con.execute(sql, *a)

    con = duckdb.connect()
    con.execute("CREATE TABLE ar_facts AS SELECT 'order book' AS item")
    lines = []
    assert srt.add_ar_item_index(NoFts(con), lines.append) is False
    assert con.execute("SELECT fact_id, item FROM ar_facts").fetchall() == [(1, "order book")]
    assert "SKIPPED" in lines[0]


def test_missing_source_and_unknown_type_fail(tmp_path):
    con = duckdb.connect()
    src = SqliteSources(con, tmp_path, log=lambda *_: None, native=False)
    with pytest.raises(FileNotFoundError):
        src.attach("ei", tmp_path / "absent.db")
    with pytest.raises(ValueError):
        column_kind("MONEY")
