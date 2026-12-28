"""A full file with its own ``price_break`` table: factors are never applied twice. Made-up data only."""
from datetime import date

import duckdb
import pytest

from reality_engine.harness import step5, step5_data
from reality_engine.harness.cut_snapshot import cut
from reality_engine.tests.step5_support import write_inputs
from reality_engine.tests.test_harness_step5_repair3 import full_file


def built_in(path):
    full_file(path)
    with duckdb.connect(str(path)) as con:
        con.execute("CREATE TABLE price_break(entity_id VARCHAR, trade_date DATE, factor DOUBLE, kind VARCHAR)")
        con.execute("INSERT INTO price_break VALUES ('A','2025-12-10',0.5,'restructure'),"
                    "('A','2025-12-15',9.8,'break'),('A','2026-01-05',3,'break')")
        con.execute("CREATE TABLE adj_factor(entity_id VARCHAR, ex_date TIMESTAMP, kind VARCHAR, price_factor DOUBLE)")
        con.execute("INSERT INTO adj_factor VALUES ('A','2025-12-10','inferred',0.5),('A','2026-01-06','split',0.1)")


def test_only_breaks_come_from_the_builtin_table_and_the_csv_is_ignored(tmp_path):
    built_in(tmp_path / "full.duckdb")
    csv_path = tmp_path / "pb.csv"
    csv_path.write_text("entity_id,trade_date,factor,kind\nA,2025-12-10,0.5,restructure\n")
    cut(tmp_path / "full.duckdb", tmp_path / "dev.duckdb", price_breaks=csv_path)
    inputs = write_inputs(tmp_path, development=tmp_path / "dev.duckdb", full=tmp_path / "full.duckdb")
    snapshot, _ = step5_data.open_development(inputs, root=tmp_path)
    with snapshot:
        assert snapshot.price_breaks.factors == {}
        assert snapshot.price_breaks.breaks == {"A": (date(2025, 12, 15),)}
        assert step5.adjusting_action_days(snapshot.connection) == {("A", date(2025, 12, 10))}


def test_a_file_without_breaks_and_without_the_named_file_is_refused(tmp_path):
    full_file(tmp_path / "full.duckdb")
    with pytest.raises(ValueError, match="No price breaks"):
        cut(tmp_path / "full.duckdb", tmp_path / "dev.duckdb")
