import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from reality_engine.scripts import deck_keep as k

NOW = 1_800_000_000


class KeepTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        (self.root / "capture").mkdir()

    def status(self, age=3600, **v):
        at = datetime.fromtimestamp(NOW - age, timezone.utc).isoformat()
        (self.root / "capture/status.json").write_text(json.dumps({"state": "running", "pid": 5, "at": at} | v))

    def ask(self, up=False):
        return k.decide(self.root, NOW, lambda pid: up)

    def test_dead_reader_is_started(self):
        self.status()
        self.assertEqual(self.ask(), "start")

    def test_living_or_fresh_reader_is_left_alone(self):
        self.status()
        self.assertEqual(self.ask(up=True), "alive")
        self.status(age=60)
        self.assertEqual(self.ask(), "alive")

    def test_wanted_stops_are_respected(self):
        self.status()
        for name in ("STOP", "capture/STOP", "capture/STOPPED.json"):
            (self.root / name).write_text("x")
            self.assertEqual(self.ask(), "stopped on purpose")
            (self.root / name).unlink()
        self.status(state="finished")
        self.assertEqual(self.ask(), "not running by its own word")
        (self.root / "capture/status.json").write_text("{")
        self.assertEqual(self.ask(), "no readable status")

    def test_three_starts_an_hour(self):
        self.status()
        (self.root / "keep.log").write_text("".join(f"{NOW - i} x\n" for i in (10, 20, 4000)))
        self.assertEqual(self.ask(), "start")
        (self.root / "keep.log").write_text("".join(f"{NOW - i} x\n" for i in (10, 20, 30)))
        self.assertEqual(self.ask(), "dies again and again")

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_alive_sees_this_process(self):
        self.assertTrue(k.alive(os.getpid()))
        self.assertFalse(k.alive(4))


if __name__ == "__main__":
    unittest.main()
