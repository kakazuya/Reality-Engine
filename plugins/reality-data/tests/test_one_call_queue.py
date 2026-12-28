"""Calls that share a store's one SQLite connection must never overlap (24 Dec 2026)."""
import re
import sys
import threading
import time
import unittest
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parents[1] / "server"
sys.path.insert(0, str(SERVER_DIR))
import core  # noqa: E402
import server as srv  # noqa: E402


class OneCallQueue(unittest.TestCase):
    def test_calls_never_overlap_and_errors_release_the_queue(self):
        inside, worst, out = [], [], []

        def body():
            inside.append(1)
            worst.append(len(inside))
            time.sleep(0.01)
            inside.pop()
            raise core.DataError("x", "y")

        threads = [threading.Thread(target=lambda: out.append(srv._safe_one(body))) for _ in range(8)]
        [t.start() for t in threads]
        [t.join(10) for t in threads]
        self.assertEqual(max(worst), 1)
        self.assertEqual([r["ok"] for r in out], [False] * 8)

    def test_every_tool_on_a_shared_store_uses_the_queue(self):
        text = (SERVER_DIR / "server.py").read_text(encoding="utf-8")
        users = [p.stem for p in SERVER_DIR.glob("*.py") if p.stem not in ("server", "core")
                 and re.search(r"import lookups_pilot3", p.read_text(encoding="utf-8"))] + ["lookups_pilot3", "universe"]
        self.assertIn("lookups_ratings", users)
        names = [m.group(2) for m in re.finditer(r"(?m)^\s*import (\w+) as (\w+)", text) if m.group(1) in users]
        self.assertGreaterEqual(len(names), 5)
        self.assertEqual(re.findall(rf"_safe\(lambda: (?:{'|'.join(names)}|_catalog)\.\w+", text), [])
        self.assertGreater(len(re.findall(r"_safe_one\(lambda: ", text)), 15)

    def test_a_database_fault_is_never_read_as_no_rating(self):
        import sqlite3
        from unittest import mock
        import lookups_pilot3
        import lookups_ratings
        with mock.patch.object(lookups_pilot3, "resolve_symbol", side_effect=sqlite3.InterfaceError("busy")):
            with self.assertRaises(sqlite3.InterfaceError):
                lookups_ratings._candidates("no such company at all")


if __name__ == "__main__":
    unittest.main()
