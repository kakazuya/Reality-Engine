"""The server skips a prices-only truth snapshot that lacks security_master (3 Dec 2026)."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import core  # noqa: E402


def make(path: Path, tables: list[str]) -> None:
    con = duckdb.connect(str(path))
    for t in tables:
        con.execute(f"CREATE TABLE {t}(x INTEGER)")
    con.close()


class SnapshotChoice(unittest.TestCase):
    def pick(self, layout: dict[str, list[str]]) -> str:
        with tempfile.TemporaryDirectory() as d:
            snaps = Path(d) / "snapshots"
            snaps.mkdir()
            for name, tables in layout.items():
                make(snaps / name, tables)
            core._cached_snapshot_path.cache_clear()
            try:
                with mock.patch.object(core, "DATA", Path(d)):
                    return core._cached_snapshot_path().name
            finally:
                core._cached_snapshot_path.cache_clear()

    def test_prices_only_newer_snapshot_skipped(self):
        got = self.pick({"truth_2026-11-04.duckdb": ["security_master", "prices"],
                         "truth_2026-11-09.duckdb": ["prices"]})
        self.assertEqual(got, "truth_2026-11-04.duckdb")

    def test_newest_full_snapshot_wins(self):
        got = self.pick({"truth_2026-11-04.duckdb": ["security_master"],
                         "truth_2026-11-09.duckdb": ["security_master"]})
        self.assertEqual(got, "truth_2026-11-09.duckdb")

    def test_no_full_snapshot_falls_back_to_newest(self):
        got = self.pick({"truth_2026-11-04.duckdb": ["prices"], "truth_2026-11-09.duckdb": ["prices"]})
        self.assertEqual(got, "truth_2026-11-09.duckdb")


if __name__ == "__main__":
    unittest.main()
