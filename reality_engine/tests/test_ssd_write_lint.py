"""T-248: SSD write protocol enforcement - lint rules, waiver, staged spans, shell guard, daily budget."""
import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

from reality_engine.scripts import ops_gate, rule_guard, ssd_write_lint as lint

INDEX_FIRST = '''
def build(con, rows):
    con.execute("CREATE INDEX ix ON obs(isin)")
    con.executemany("INSERT INTO obs VALUES (?,?)", rows)
'''
INDEX_AFTER = '''
def build(con, rows):
    con.executemany("INSERT INTO obs VALUES (?,?)", sorted(rows))
    con.execute("CREATE INDEX ix ON obs(isin)")
'''
SCHEMA_CONST = '''
SCHEMA = "CREATE TABLE obs(a); CREATE INDEX ix ON obs(a);"
def build(con, rows):
    con.executescript(SCHEMA)
    for r in rows:
        con.execute("INSERT INTO obs VALUES (?)", r)
'''
ROW_COMMIT = '''
def load(con, rows):
    for r in rows:
        con.execute("INSERT INTO obs VALUES (?)", r)
        con.commit()
'''
BATCH_COMMIT = '''
def load(con, batches):
    for b in batches:
        con.executemany("INSERT INTO obs VALUES (?)", b)
        con.commit()
'''
VACUUM = '''
def tidy(con):
    con.execute("VACUUM")
    con.execute("PRAGMA auto_vacuum=NONE")
'''
COPY = '''
import shutil
def snap(src):
    shutil.copy2(src, "work/obs_copy.db")
    shutil.copy("notes.md", "b.md")
'''


def rules(src, path="reality_engine/v2/x.py"):
    return [(f.rule, f.line) for f in lint.lint_source(src, path)]


class LintRules(unittest.TestCase):
    def test_index_before_inserts_flagged(self):
        self.assertEqual(rules(INDEX_FIRST), [("SSD-INDEX-FIRST", 3)])

    def test_index_after_load_passes(self):
        self.assertEqual(rules(INDEX_AFTER), [])

    def test_schema_constant_resolved(self):
        got = {r for r, _ in rules(SCHEMA_CONST)}
        self.assertIn("SSD-INDEX-FIRST", got)

    def test_row_commit_in_loop_flagged_batch_commit_passes(self):
        self.assertEqual(rules(ROW_COMMIT), [("SSD-ROW-COMMIT", 5)])
        self.assertEqual(rules(BATCH_COMMIT), [])

    def test_vacuum_flagged_auto_vacuum_pragma_not(self):
        self.assertEqual(rules(VACUUM), [("SSD-VACUUM", 3)])

    def test_store_copy_flagged_other_copy_not(self):
        self.assertEqual(rules(COPY), [("SSD-STORE-COPY", 4)])

    def test_waiver_needs_reason(self):
        waived = INDEX_FIRST.replace('ON obs(isin)")', 'ON obs(isin)")  # ssd-ok: 40-row lookup table')
        self.assertEqual(rules(waived), [])
        bare = INDEX_FIRST.replace('ON obs(isin)")', 'ON obs(isin)")  # ssd-ok:')
        self.assertEqual(rules(bare), [("SSD-INDEX-FIRST", 3)])

    def test_tests_exempt(self):
        self.assertEqual(rules(INDEX_FIRST, "reality_engine/tests/test_x.py"), [])


class Staged(unittest.TestCase):
    def diff(self, lines):
        hunks = "".join(f"@@ -0,0 +{n},1 @@\n+x\n" for n in lines)
        return f"diff --git a/m.py b/m.py\n--- a/m.py\n+++ b/m.py\n{hunks}"

    def test_only_touched_findings_block(self):
        self.assertEqual(lint.staged_findings(self.diff([10]), read=lambda p: INDEX_FIRST), [])
        # touching the insert line (inside the index-first span) makes the legacy finding new
        got = lint.staged_findings(self.diff([4]), read=lambda p: INDEX_FIRST)
        self.assertEqual([f.rule for f in got], ["SSD-INDEX-FIRST"])

    def test_added_lines_parser(self):
        d = "+++ b/a.py\n@@ -1,0 +5,3 @@\n+a\n+b\n+c\n+++ /dev/null\n@@ -1 +0,0 @@\n"
        self.assertEqual(lint.added_lines(d), {"a.py": {5, 6, 7}})


class ShellGuard(unittest.TestCase):
    def hits(self, cmd):
        return rule_guard.breaches({"tool_name": "Bash", "tool_input": {"command": cmd}})

    def test_vacuum_and_store_copy_blocked(self):
        self.assertIn("ssd_write", self.hits('sqlite3 x.db "VACUUM"'))
        self.assertIn("ssd_write", self.hits("cp a.db b.db"))
        self.assertIn("ssd_write", self.hits("Copy-Item C:/x/store.duckdb D:/y"))

    def test_allowed(self):
        for cmd in ("cp a.db b.db  # ssd-ok protocol-A swap", "rclone copy a.db gdrive:x",
                    'git commit -m "vacuum notes for later"', "cp notes.md x.md"):
            self.assertNotIn("ssd_write", self.hits(cmd), cmd)


class Budget(unittest.TestCase):
    RULES = {"ssd_budget": {"daily_gb": {"h": 100}, "disk": {"h": "d0"}, "state_dir": "x", "source": "t"}}

    def run_at(self, now, written, boot, d):
        return ops_gate.ssd_budget_lines(self.RULES, now, host="h", written=written, boot=boot, state_dir=d)

    def test_once_a_day_and_reboot_carry(self):
        with tempfile.TemporaryDirectory() as d:
            now = dt.datetime(2026, 12, 3, 12)
            boot_today = dt.datetime(2026, 12, 3, 8).timestamp()
            self.assertEqual(self.run_at(now, 60e9, boot_today, d), [])          # boot today: counter is today's
            self.assertEqual(self.run_at(now, 90e9, boot_today + 0.4, d), [])    # jitter is not a reboot
            reboot = dt.datetime(2026, 12, 3, 13).timestamp()
            got = self.run_at(now, 20e9, reboot, d)                               # 90 carried + 20 = 110 > 100
            self.assertEqual(len(got), 1)
            self.assertEqual(self.run_at(now, 50e9, reboot, d), [])               # reported once a day
            st = json.loads(next(Path(d).glob("*.json")).read_text())
            self.assertAlmostEqual(st["carried"] + st["last"] - st["base"], 140e9)

    def test_boot_before_today_counts_from_now(self):
        with tempfile.TemporaryDirectory() as d:
            now = dt.datetime(2026, 12, 3, 12)
            old_boot = dt.datetime(2026, 12, 1, 8).timestamp()
            self.assertEqual(self.run_at(now, 500e9, old_boot, d), [])
            self.assertEqual(len(self.run_at(now, 610e9, old_boot, d)), 1)

    def test_laptop_agavaibh_has_a_budget(self):
        """T-253: the laptop (main since 5 Dec) is checked; one NVMe, C: and D: on the same PhysicalDrive0."""
        live = ops_gate.load_rules()["ssd_budget"]
        self.assertEqual(live["disk"]["agavaibh"], "PhysicalDrive0")
        self.assertEqual(live["daily_gb"]["agavaibh"], 82)
        with tempfile.TemporaryDirectory() as d:
            now, boot = dt.datetime(2026, 12, 5, 12), dt.datetime(2026, 12, 5, 8).timestamp()
            rules = {"ssd_budget": dict(live, state_dir=d)}
            run = lambda w: ops_gate.ssd_budget_lines(rules, now, host="agavaibh", written=w, boot=boot, state_dir=d)  # noqa: E731
            self.assertEqual(run(80e9), [])
            self.assertEqual(len(run(83e9)), 1)

    def test_unknown_host_skipped(self):
        self.assertEqual(ops_gate.ssd_budget_lines(self.RULES, dt.datetime.now(), host="other", written=1, boot=1), [])


if __name__ == "__main__":
    unittest.main()
