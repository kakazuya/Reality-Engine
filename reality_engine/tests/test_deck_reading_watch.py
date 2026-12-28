"""Tests for deck_reading_watch.py on temporary captures."""
from __future__ import annotations
import datetime as dt, gzip, hashlib, json, os, pathlib, sqlite3, subprocess, sys, tempfile, unittest
REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "reality_engine/scripts"))
import deck_reading_watch as W
import patrol
SCRIPT = REPO / "reality_engine/scripts/deck_reading_watch.py"


def rec(rid, sha, first, last, at, seconds, rows_pp, tn, tf, model=W.EXPECTED_MODELS[0], rows=None):
    return {"record_id": rid, "doc": {"sha256": sha}, "pages": {"first": first, "last": last, "of": 20},
            "completed_at": at.isoformat(), "seconds": seconds, "model": {"served": model},
            "checks": {"rows_per_page": rows_pp, "text_numbers": tn, "text_numbers_found": tf, "rows": rows if rows is not None else sum(rows_pp.values())}}


def write_archive(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "ab") as f:
        for r in records:
            f.write(gzip.compress((json.dumps(r) + "\n").encode()))


def make_capture(td):
    root = pathlib.Path(td); cap = root / "capture"; (cap / "archive/valid").mkdir(parents=True)
    (cap / "archive/quarantine").mkdir(parents=True)
    now = dt.datetime(2026, 12, 22, 16, 0, 0).astimezone()
    h15 = now - dt.timedelta(hours=1)
    db = sqlite3.connect(cap / "state.db")
    db.execute("CREATE TABLE batch(sha256 TEXT,first INT,last INT,status TEXT,problems TEXT,rows INT,seconds REAL,finished_at TEXT)")
    db.execute("CREATE TABLE filing(key TEXT PRIMARY KEY,status TEXT,done_at TEXT)")
    sha = "a" * 64
    db.execute("INSERT INTO batch VALUES(?,?,?,?,?,?,?,?)", (sha, 1, 2, "valid", "", 10, 100.0, h15.isoformat()))
    db.execute("INSERT INTO batch VALUES(?,?,?,?,?,?,?,?)", (sha, 3, 3, "quarantined", "low_number_recall", 0, 50.0, (h15 + dt.timedelta(minutes=1)).isoformat()))
    db.execute("INSERT INTO filing VALUES('k1','done',?)", (h15.isoformat(),))
    db.execute("INSERT INTO filing VALUES('k2','new',NULL)")
    db.commit(); db.close()
    (root / "written.json").write_text(json.dumps({"bytes": 123_000_000}), encoding="utf-8")
    write_archive(cap / "archive/valid" / f"valid_{h15.astimezone().strftime('%Y%m%d_%H%M%S')}_000000.jsonl.gz",
                  [rec("r1", sha, 1, 2, h15, 100.0, {"1": 5, "2": 5}, 10, 9)])
    write_archive(cap / "archive/quarantine" / f"quarantine_{h15.astimezone().strftime('%Y%m%d_%H%M%S')}_000001.jsonl.gz",
                  [rec("r2", sha, 3, 3, h15 + dt.timedelta(minutes=1), 50.0, {"3": 0}, 5, 0, model="other-model"), rec("r3", sha, 3, 3, h15 + dt.timedelta(minutes=1), 50.0, {}, 0, 0, model=None)
                   | {"checks": {"problems": ["stream_cut", "not_a_json_array"]}}])
    return root, cap, now


class WatchTests(unittest.TestCase):
    def test_limits_and_status_under_1500_chars(self):
        rows = [{"hour": "2026-12-22T15:00:00+05:30", "pages": 600, "valid_pages": 590, "refused_per_1000": 16.7,
                 "refused_by_check_per_1000": {"low_number_recall": 10.0}, "rows_per_page": 28.0,
                 "empty_pages_per_1000": 100.0, "printed_found_share": 0.95, "reply_seconds_median": 150.0,
                 "models": {W.EXPECTED_MODELS[0]: 300}, "examples": {k: [f"abcd1234:{i}" for i in range(10)] for k in ("all", "rows_per_page", "empty", "model")}}]
        self.assertEqual(W.flags_for(rows, {"presentations_left": 5}), [])
        bad = json.loads(json.dumps(rows[0])); bad["hour"] = "2026-12-22T16:00:00+05:30"; bad["rows_per_page"] = 12.0
        self.assertEqual(W.flags_for(rows + [bad], {"presentations_left": 5}), [])  # one hour only: not lasting
        flags = W.flags_for(rows + [bad, {**bad, "hour": "2026-12-22T17:00:00+05:30"}], {"presentations_left": 5})
        self.assertTrue(any(f["measure"] == "rows_per_page" for f in flags))
        st = W.status_record("HP", rows + [bad, {**bad, "hour": "2026-12-22T17:00:00+05:30"}], {"presentations_left": 5, "gb_written": 2.5}, flags)
        self.assertIn(st["state"], ("working", "failed"))
        self.assertEqual(st["state"], "failed")
        self.assertTrue(st["blocker"])
        self.assertLessEqual(len(json.dumps(st, ensure_ascii=False, separators=(",", ":"))), 1500)
        rep = json.loads(st["report"])
        self.assertEqual(rep["measure"], "rows_per_page")
        self.assertEqual(len(rep["examples"]), 10)
        self.assertEqual(len(rep["normal"]), 2)
        model = json.loads(json.dumps(rows[0])); model["models"] = {"other-free-model": 10}
        mf = W.flags_for([model], {"presentations_left": 5})
        self.assertEqual(mf[0]["measure"], "model")
        stop = W.flags_for(rows, {"presentations_left": 3, "stop": True})
        self.assertEqual(stop[0]["measure"], "stop")
        self.assertEqual(W.flags_for(rows, {"presentations_left": 0, "stop": True}), [])
        low_tail = {**rows[0], "valid_pages": 100}
        self.assertEqual(W.flags_for([low_tail, {**low_tail, "hour": "2026-12-22T16:00:00+05:30"}], {"presentations_left": 0}), [])

    def test_read_capture_metrics_and_read_only(self):
        with tempfile.TemporaryDirectory() as td:
            root, cap, now = make_capture(td)
            before = {p: (p.stat().st_size, p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
                      for p in cap.rglob("*") if p.is_file()}
            rows, cur = W.hourly_rows(root, cap, now)
            self.assertEqual(len(rows), 1)
            r = rows[0]
            self.assertEqual((r["pages"], r["valid_pages"], r["refused_pages"], r["refused_per_1000"]), (3, 2, 1, 333.3))
            self.assertEqual(r["refused_by_check_per_1000"], {"low_number_recall": 333.3})
            self.assertEqual(r["rows_per_page"], 5.0)
            self.assertEqual(r["empty_pages_per_1000"], 333.3)
            self.assertEqual(r["printed_found_share"], 0.6)
            self.assertEqual(r["reply_seconds_median"], 100.0)
            self.assertEqual(r["models"], {W.EXPECTED_MODELS[0]: 1, "other-model": 1})
            self.assertEqual(cur["presentations_left"], 1)
            self.assertEqual(cur["gb_written"], 0.12)
            self.assertEqual(len(r["examples"]["all"]), 3)
            flags = W.flags_for(rows, cur)
            self.assertTrue(any(f["measure"] == "model" for f in flags))
            after = {p: (p.stat().st_size, p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
                     for p in cap.rglob("*") if p.is_file()}
            self.assertEqual(before, after)
            # CLI writes only --out and stays under 1500 chars; state is working or failed with blocker
            outp = root / "watch.json"
            cp = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), str(cap), "--now", now.isoformat(), "--out", str(outp)],
                                capture_output=True, text=True, timeout=10)
            self.assertEqual(cp.returncode, 0, cp.stderr)
            raw = outp.read_text(encoding="utf-8")
            self.assertLessEqual(len(raw), 1500)
            st = json.loads(raw)
            self.assertIn(st["state"], ("working", "failed"))
            self.assertEqual(set(st), {"job", "area", "owner", "machine", "state", "updated", "commit", "branch", "numbers", "next", "blocker", "report", "not_checked", "thread"})
            self.assertEqual(after, {p: (p.stat().st_size, p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
                                     for p in cap.rglob("*") if p.is_file()})

    @staticmethod
    def hour(n, **change):
        base = {"hour": f"2026-12-23T{n:02}:00:00+05:30", "pages": 1000, "valid_pages": 980, "refused_per_1000": 20.0, "rows_per_page": 27.0,
                "empty_pages_per_1000": 90.0, "printed_found_share": 0.93, "reply_seconds_median": 150.0, "refused_by_check_per_1000": {},
                "models": {W.EXPECTED_MODELS[0]: 300}, "examples": {"all": ["aaaaaaaa:1"]}}
        return base | change

    def test_flags_need_two_hours_but_model_and_stop_do_not(self):
        cur = {"stop": False, "presentations_left": 5}
        for change in ({"rows_per_page": 13.5}, {"empty_pages_per_1000": 190.0}, {"printed_found_share": 0.5}):
            self.assertEqual(W.flags_for([self.hour(1), self.hour(2, **change)], cur), [])
            self.assertEqual([f["measure"] for f in W.flags_for([self.hour(1, **change), self.hour(2, **change)], cur)], list(change))
        self.assertEqual(W.flags_for([self.hour(1), self.hour(2)], cur), [])
        self.assertEqual([f["measure"] for f in W.flags_for([self.hour(1, models={"other": 3})], cur)], ["model"])
        self.assertEqual([f["measure"] for f in W.flags_for([self.hour(1)], cur | {"stop": True})], ["stop"])

    def test_patrol_accepts_the_record(self):
        cur = {"stop": False, "presentations_left": 5, "gb_written": 1.2}
        bad = [self.hour(1, rows_per_page=13.5), self.hour(2, rows_per_page=13.5)]
        for rows in ([self.hour(1)], bad, []):
            for machine in ("MSI", "HP"):
                patrol.check(W.status_record(machine, rows, cur, W.flags_for(rows, cur)))

    def test_default_is_the_run_written_last(self):
        with tempfile.TemporaryDirectory() as td:
            runs = [pathlib.Path(td) / n for n in ("exam", "full")]
            for k, r in enumerate(runs):
                (r / "capture").mkdir(parents=True); f = r / "capture/state.db"; f.touch(); os.utime(f, (1000 + k, 1000 + k))
            old, W.DEFAULT_PATHS = W.DEFAULT_PATHS, [str(r) for r in runs]
            try:
                self.assertEqual(W._paths(None)[0], runs[1])
                (runs[0] / "capture/state.db-wal").touch()
                self.assertEqual(W._paths(None)[0], runs[0])
            finally:
                W.DEFAULT_PATHS = old


if __name__ == "__main__":
    unittest.main()
