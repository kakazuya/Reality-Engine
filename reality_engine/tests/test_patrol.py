"""Small snapshots from the Dec 22 patrol, stripped of identifying data."""
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from reality_engine.scripts import patrol as p


RUN = {"state": "running", "filings": {"done": 9, "partial": 5, "reading": 2},
       "batches": {"quarantined": {"pages": 5}, "valid": {"pages": 463}},
       "last_10_min": {"pages": 116}, "workers_now": 44}


def poll(rows, seen=None, now=100):
    return p.changes(rows, {}, {}, seen or {}, now)


class PatrolTests(unittest.TestCase):
    def test_stall_ignores_rolling_counts_and_recovers(self):
        row = p.reading("HP", "deck_held3", json.dumps(RUN))
        self.assertEqual(row["numbers"]["done"], 14)
        _, _, seen = poll([row])
        row["numbers"]["pages10"] = 0
        line, code, seen = poll([row], seen, 1300)
        self.assertTrue(line.startswith("stalled"))
        self.assertEqual(code, 10)
        row["numbers"]["valid"] += 1
        self.assertEqual(poll([row], seen, 1400)[1], 0)

    def test_dead_reader_stalls_at_first_look_after_gap(self):
        # 23 Dec night: MSI reader died 04:59, no patrol ticks until 05:41;
        # counters had moved since the last tick (04:39), so `since` reset
        # and the stall needed another expected_s. The row's own `at` (04:59)
        # must stall it at the first look, not 20 minutes later.
        from datetime import datetime, timezone
        def at(ts):
            return datetime.fromtimestamp(ts, timezone.utc).isoformat()
        def row(ts_updated, done):
            raw = json.dumps(RUN | {"at": at(ts_updated),
                                    "filings": {"done": done, "partial": 5, "reading": 2}})
            return p.reading("MSI", "deck_full", raw)
        t_dead, t_gap = 1_700_100_000, 1_700_100_000 + 42 * 60
        _, _, seen = poll([row(t_dead - 300, 132)], now=t_dead - 300)
        line, _, _ = poll([row(t_dead, 148)], seen, t_gap)
        self.assertTrue(line.startswith("stalled"), line)
        # A live reader (fresh `at`, counters still moving) never stalls.
        _, _, seen = poll([row(t_gap, 148)], now=t_gap)
        line, code, _ = poll([row(t_gap + 300, 149)], seen, t_gap + 300)
        self.assertEqual(code, 0, line)

    def test_present_returns_all_severe_now(self):
        def at(ts):
            from datetime import datetime, timezone
            return datetime.fromtimestamp(ts, timezone.utc).isoformat()
        dead = p.reading("MSI", "deck_full", json.dumps(
            RUN | {"at": at(1000), "filings": {"done": 148, "partial": 5, "reading": 2}}))
        rows = [dead, p.record("HP", "ratings", "failed"), p.record("HP", "unreachable", "failed"),
                p.record("PC", "daily-ingest", "done", commit="db2b2bca7"),
                p.record("HP", "material", "done", commit="abc123456789"),
                p.record("PC", "board-x", "blocked")]
        got = {(c["machine"], c["job"], c["kind"]) for c in p.present(rows, {}, {}, {}, 2400)[0]}
        self.assertEqual(got, {("MSI", "deck_full", "stalled"), ("HP", "ratings", "failed"),
                               ("HP", "unreachable", "unreachable"), ("HP", "material", "review"),
                               ("PC", "board-x", "decision")})  # no review PC/...
        self.assertEqual(p.present([p.record("HP", "ok", "working")], {}, {}, {}, 100)[0], [])

    def test_finish_and_stop_marker(self):
        raw = json.dumps(RUN | {"state": "finished", "filings": {"done": 10, "partial": 6}})
        row = p.reading("HP", "deck_held3", raw)
        self.assertTrue(poll([row])[0].startswith("review"))
        self.assertEqual(p.reading("HP", "deck_held3", raw + '\n{}')["state"], "failed")

    def test_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp)/"ledger.db"
            with p.closing(sqlite3.connect(db)) as c:
                c.executescript("""create table ledger(result,time);
                    insert into ledger values ('paused',null),('uploaded','2026-12-22T22:08:03'),
                    ('',null),('skipped_title',null),('same_as',null);
                    create table exchange_state(stage);
                    insert into exchange_state values(1);""")
            row = p.fetch(db)
            self.assertEqual(row["numbers"]["pending"], 2)
            self.assertEqual(row["numbers"]["refusals"], 1)
            self.assertTrue(poll([row])[0].startswith("decision"))

    def test_unreachable_and_return(self):
        with patch.object(p.subprocess, "check_output", side_effect=subprocess.TimeoutExpired("ssh", 20)) as ssh:
            rows, _ = p.remote("MSI")
            self.assertEqual(ssh.call_count, 1)
            self.assertEqual(ssh.call_args.kwargs["timeout"], 20)
        line, code, seen = poll(rows)
        self.assertEqual((line, code), ("MSI unreachable", 20))
        self.assertEqual(poll(rows, seen)[:2], ("No changes", 20))
        self.assertIn("reachable again", poll([], seen)[0])

    def test_board_closure_only_after_seen_open(self):
        row = p.record("PC", "board-labels", "done")
        self.assertEqual(poll([row])[0], "No changes")
        _, _, seen = poll([row | {"state": "working"}])
        self.assertTrue(poll([row], seen)[0].startswith("review"))

    def test_quota_countdown_alone_is_quiet(self):
        row = p.record("PC", "quota-1", numbers={"hours": 2, "pct": 30, "reset_utc": 7200})
        _, _, seen = poll([row])
        row["numbers"]["hours"] = 1
        self.assertEqual(poll([row], seen)[0], "No changes")
        row["numbers"]["pct"] = 20
        self.assertIn("pct=20", poll([row], seen)[0])

    def test_failed_limit_reading_never_wakes_but_a_failed_job_does(self):
        rows = [p.record("PC", "quota-8", "failed", blocker="muse unavailable"), p.record("HP", "calls", "failed")]
        got = [c["job"] for c in p.present(rows, {}, {}, {}, 100)[0]]
        self.assertEqual(got, ["calls"])

    def test_no_change(self):
        row = p.record("PC", "job", "done")
        _, _, seen = poll([row])
        row["updated"] = "2026-12-22T16:15:00Z"
        self.assertEqual(poll([row], seen, 200)[:2], ("No changes", 0))

    def test_priority_cap_and_deferred_rows(self):
        rows = [p.record("PC", str(i), next="x"*200) for i in range(40)]
        rows += [p.record("MSI", "bad", "failed"), p.record("HP", "ask", "blocked")]
        line, code, seen = poll(rows)
        self.assertTrue(line.startswith("decision"))
        self.assertEqual(code, 10)
        self.assertLessEqual(len(line.splitlines()), 25)
        self.assertLessEqual(len(line.replace("\n", "\r\n"))+2, 2500)
        self.assertNotEqual(poll(rows, seen)[0], "No changes")
        self.assertEqual(len(poll([p.record("PC", str(i)) for i in range(40)])[0].splitlines()), 25)

    def test_idle_requires_open_area(self):
        row = p.record("HP", "job", thread="sample")
        self.assertEqual(p.changes([row], {}, {"sample": "idle"}, {}, 10)[1], 0)
        self.assertIn("thread idle", p.changes([row], {"job": "HP"}, {"sample": "idle"}, {}, 10)[0])

    def test_tidy_keeps_state_and_refuses_secrets(self):
        row = p.record("HP", "calls", "done", updated="2026-12-23T05:44:08+05:30", not_checked="x\n" * 900,
                       numbers={"rows": 20163, "kinds": {"<null>": 2}, "expected_s": 60}
                       | {f"n{i}": i for i in range(40)})
        out = p.check(p.tidy(row))
        self.assertEqual((out["state"], out["updated"]), ("done", "2026-12-23T00:14:08+00:00"))
        self.assertEqual((out["numbers"]["rows"], out["numbers"]["expected_s"]), (20163, 60))
        self.assertNotIn("kinds", out["numbers"])
        for bad in (dict(row, updated="2026-12-23T05:44:08"), dict(row, not_checked="z" * 500 + " password"),
                    dict(row, numbers={"kinds": {"a": "token=1"}})):
            with self.assertRaises(ValueError):
                p.check(p.tidy(bad))

    def test_record_bounds(self):
        row = p.record("PC", "test")
        for bad in ({"next": "₹"*501}, {"numbers": {"x": []}}, {"job": "../file"},
                    {"next": "bearer secret"}, {"state": "running"}, {"numbers": {"x": float("nan")}}):
            with self.assertRaises(ValueError):
                p.check(row | bad)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"test.json"
            p.atomic(path, p.encode(p.check(row)))
            self.assertEqual(json.loads(path.read_bytes()), row)
            self.assertEqual(list(path.parent.iterdir()), [path])


def test_another_job_name_inside_the_record_is_no_fault(tmp_path, monkeypatch):
    """23 Dec 2026: ratings.json held job ratings_full and was called failed twice."""
    from reality_engine.scripts import patrol as p
    (tmp_path / "status").mkdir()
    monkeypatch.setitem(p.ROOT, "MSI", tmp_path)
    row = p.record("MSI", "ratings_full", numbers={"read": 3})
    (tmp_path / "status" / "ratings.json").write_bytes(p.encode(row))
    (tmp_path / "status" / "other.json").write_bytes(p.encode({**row, "machine": "HP"}))
    monkeypatch.setattr(p.subprocess, "check_output", lambda *a, **k: (_ for _ in ()).throw(OSError()))
    got = p.collect("MSI")
    rows = {r["job"]: r for r in (got[0].values() if isinstance(got[0], dict) else got[0])}
    assert rows["ratings"]["state"] == "working" and rows["ratings"]["numbers"] == {"read": 3}
    assert rows["other"]["state"] == "failed"


def test_short_status_record_is_a_working_job():
    row = p.check(p.tidy({"job": "audio", "machine": "PC", "state": "running", "updated": "2026-12-23T12:02:34+05:30", "extra": 1}))
    assert (row["state"], row["owner"], row["blocker"], row["numbers"]) == ("working", "PC", "", {})
    for bad in ({"job": "audio", "machine": "PC", "updated": "2026-12-23T12:02:34+05:30"},
                {"job": "audio", "machine": "PC", "state": "working"}):
        try:
            p.check(p.tidy(bad))
        except (ValueError, KeyError):
            continue
        raise AssertionError(bad)


def test_lead_with_a_working_child_is_not_idle(tmp_path, monkeypatch):
    import contextlib, sqlite3
    db = sqlite3.connect(":memory:")
    db.executescript("""
        create table orchestration_v2_projection_runs(thread_id, ordinal, status);
        create table orchestration_v2_projection_runtime_requests(thread_id, resolved_at);
        create table orchestration_v2_projection_subagents(thread_id, child_thread_id, completed_at);
        insert into orchestration_v2_projection_runs values('lead',1,'completed'),('child',1,'completed'),('child',2,'running');
        insert into orchestration_v2_projection_subagents values('lead','child',null);""")
    monkeypatch.setattr(p, "readonly", lambda path: contextlib.nullcontext(db))
    assert p.thread_status("lead") == "running"
    db.execute("update orchestration_v2_projection_runs set status='failed' where ordinal=2")
    assert p.thread_status("lead") == "idle"
