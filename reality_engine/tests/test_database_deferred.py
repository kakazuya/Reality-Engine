"""Importing the package must not open or write the live store; first use prepares it once."""
import os
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from reality_engine.db.database import DatabaseManager

ROOT = Path(__file__).resolve().parents[2]
PROBE = """
import sqlite3, sys
opened = []
real = sqlite3.connect
def guard(*a, **k):
    opened.append(str(a[0] if a else k.get("database")))
    return real(":memory:")
sqlite3.connect = guard
import importlib
importlib.import_module(sys.argv[1])
print("OPENED", opened)
"""


@pytest.mark.parametrize("module", ["reality_engine.db.database", "reality_engine.ingestion"])
def test_import_opens_no_store(module):
    out = subprocess.run([sys.executable, "-B", "-c", PROBE, module], cwd=ROOT, text=True,
                         capture_output=True, timeout=120, env={**os.environ, "PYTHONPATH": str(ROOT)})
    assert out.returncode == 0, out.stderr[-1500:]
    assert "OPENED []" in out.stdout


def test_deferred_creates_nothing_then_prepares_on_first_use(tmp_path):
    path = tmp_path / "sub" / "a.db"
    m = DatabaseManager(path, deferred=True)
    assert not path.parent.exists()
    with m.session() as con:
        assert con.execute("SELECT COUNT(*) FROM master_companies").fetchone()[0] == 0


def test_plain_manager_still_prepares_at_once(tmp_path):
    path = tmp_path / "b.db"
    DatabaseManager(path)
    con = sqlite3.connect(path)
    assert con.execute("SELECT 1 FROM sqlite_master WHERE name='master_companies'").fetchone()
    con.close()


def test_explicit_first_init_is_the_one_preparation_and_can_be_repeated(tmp_path, monkeypatch):
    calls, real = [], DatabaseManager._apply_schema
    monkeypatch.setattr(DatabaseManager, "_apply_schema", lambda self: (calls.append(1), real(self)))
    m = DatabaseManager(tmp_path / "d.db", deferred=True)
    m.init_db()
    m.get_connection().close()
    assert len(calls) == 1
    m.init_db()
    assert len(calls) == 2


def test_threads_prepare_once_and_failure_is_retried(tmp_path, monkeypatch):
    m = DatabaseManager(tmp_path / "c.db", deferred=True)
    calls, real = [], DatabaseManager._apply_schema

    def flaky(self):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("busy")
        real(self)

    monkeypatch.setattr(DatabaseManager, "_apply_schema", flaky)
    with pytest.raises(RuntimeError):
        m.get_connection()
    seen = []

    def use():
        with m.session() as con:
            seen.append(con.execute("SELECT COUNT(*) FROM master_companies").fetchone()[0])

    threads = [threading.Thread(target=use) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert seen == [0] * 4 and len(calls) == 2
