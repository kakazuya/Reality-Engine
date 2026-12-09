import json
import sqlite3

import duckdb

from reality_engine.research.build_run import BuildRun, check_source_columns


def test_build_run_roundtrip_sqlite_and_duckdb(tmp_path):
    for con in (sqlite3.connect(":memory:"), duckdb.connect(":memory:")):
        r = BuildRun.start("unit", __file__, "test", input_files=[__file__])
        r.write(con)
        r.finish(con, bytes_written=5, notes="ok")
        rows = con.execute("select run_id, method, finished_at, bytes_written, input_files from build_run").fetchall()
        assert len(rows) == 1 and rows[0][0] == r.run_id and rows[0][2] and rows[0][3] == 5
        assert json.loads(rows[0][4])[0]["bytes"] > 0


def test_check_source_columns():
    assert check_source_columns(["a", "run_id", "src_doc"]) == []
    assert check_source_columns(["a"]) == ["run_id", "src_doc|src_row"]
