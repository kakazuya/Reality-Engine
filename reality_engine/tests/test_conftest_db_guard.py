"""T-255: the session guard keeps a test run off the live stores.

The guard lives in :mod:`reality_engine.tests.conftest`: it points
``REALITY_DATA_ROOT``/``REALITY_ENGINE_DATA_DIR`` at a scratch directory before
``reality_engine.config`` binds its constants, and wraps ``sqlite3.connect`` so
a write connection into any live root raises.  These tests register a fake live
root under ``tmp_path`` (by patching ``conftest._LIVE_ABS_ROOTS``) and never
touch a real store.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest

from reality_engine.tests import conftest


@pytest.fixture()
def fake_live_root(tmp_path, monkeypatch):
    """A writable directory registered as a live store root for one test."""
    root = tmp_path / "live_checkout" / "reality_engine" / "data"
    root.mkdir(parents=True)
    monkeypatch.setattr(conftest, "_LIVE_ABS_ROOTS", (root,))
    return root


def test_guard_blocks_write_into_live_root(fake_live_root):
    target = fake_live_root / "equity_intelligence.db"
    with pytest.raises(RuntimeError, match="T-255"):
        sqlite3.connect(target)
    assert not target.exists(), "the guard must refuse before SQLite creates the file"


def test_guard_blocks_write_uri_into_live_root(fake_live_root):
    target = fake_live_root / "write_uri.db"
    with pytest.raises(RuntimeError, match="T-255"):
        sqlite3.connect(f"file:{target.as_posix()}?mode=rwc", uri=True)
    assert not target.exists()


def test_guard_allows_temp_path_write(tmp_path):
    target = tmp_path / "scratch.db"
    con = sqlite3.connect(target)
    try:
        con.execute("CREATE TABLE t (x INTEGER)")
        con.execute("INSERT INTO t VALUES (1)")
        con.commit()
        assert con.execute("SELECT x FROM t").fetchone() == (1,)
    finally:
        con.close()
    assert target.exists()


def test_guard_allows_readonly_uri_on_live_path(fake_live_root):
    target = fake_live_root / "read_only.db"
    target.write_bytes(b"")  # a zero-byte file is a valid empty SQLite database
    con = sqlite3.connect(f"file:{target.as_posix()}?mode=ro", uri=True)
    try:
        assert con.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] == 0
    finally:
        con.close()


def test_guard_allows_memory_connections():
    con = sqlite3.connect(":memory:")
    try:
        con.execute("CREATE TABLE t (x INTEGER)")
        assert con.execute("SELECT count(*) FROM t").fetchone() == (0,)
    finally:
        con.close()


def test_live_roots_cover_the_checkout_and_the_default_store_roots():
    roots = [str(root).lower() for root in conftest.live_data_roots()]
    assert any("reality_engine" in root and root.endswith("data") for root in roots)
    assert any(root.startswith(r"d:\realityengine") for root in roots)
    assert conftest.is_live_store_path(conftest.live_data_roots()[0] / "ar_facts.db")
    assert not conftest.is_live_store_path(Path(r"C:\somewhere\tmp\scratch.db"))


def test_session_isolates_data_root():
    root = os.environ.get("REALITY_DATA_ROOT")
    assert root, "the T-255 fixture must point REALITY_DATA_ROOT at a scratch directory"
    assert not conftest.is_live_store_path(root)
    from reality_engine.config import DATA_DIR

    assert not conftest.is_live_store_path(DATA_DIR)
    # A write through the redirected data dir is allowed and lands outside the live roots.
    target = Path(DATA_DIR) / "_t255_probe.db"
    con = sqlite3.connect(target)
    con.execute("CREATE TABLE t (x INTEGER)")
    con.commit()
    con.close()
    assert target.exists()
