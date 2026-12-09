"""Harness for the W1 audit-finding tests (T-268). One test per finding, read-only.

Each test proves ONE finding from ``D:/RealityEngine/t3_wf08/db_audit/findings.csv``
(and the reading-audit findings F35-F39 in ``DB_AUDIT_REPORT.md``). A test FAILS on the old
data (``truth_2026-12-08.duckdb`` / ``t260_v5``) and PASSES on the rebuilt snapshot.

Run (opt-in, so the normal suite stays green until the rebuilt snapshot is accepted)::

    W1_AUDIT=1 python -m pytest -q reality_engine/tests/data_audit -k F02
    W1_AUDIT=1 W1_SNAPSHOT=D:/.../truth_X.duckdb W1_PANEL=D:/.../forward_panel.parquet python -m pytest -q ...

Environment: ``W1_SNAPSHOT`` (DuckDB), ``W1_PANEL`` (forward panel parquet), ``W1_DATA`` (folder of the
SQLite stores, default ``reality_engine/data``), ``W1_SILO_DIR`` (a silo build folder, optional).
Tests name themselves ``test_F<nn>_<what>`` so ``-k F02`` selects one finding. Tests never write.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
OLD_SNAPSHOT = REPO / "reality_engine/data/snapshots/truth_2026-12-08.duckdb"
OLD_PANEL = Path("D:/RealityEngine/t260_v5/forward_panel.parquet")


def snapshot_path() -> Path:
    return Path(os.environ.get("W1_SNAPSHOT", OLD_SNAPSHOT))


def panel_path() -> Path:
    return Path(os.environ.get("W1_PANEL", OLD_PANEL))


def data_dir() -> Path:
    return Path(os.environ.get("W1_DATA", REPO / "reality_engine/data"))


def pytest_collection_modifyitems(config, items):
    if os.environ.get("W1_AUDIT"):
        return
    skip = pytest.mark.skip(reason="W1 audit tests are opt-in: set W1_AUDIT=1 (they fail on the old data by design)")
    for item in items:
        if "tests/data_audit" in str(item.fspath).replace("\\", "/"):
            item.add_marker(skip)


@pytest.fixture(scope="session")
def snap():
    """Read-only DuckDB connection to the snapshot under test."""
    duckdb = pytest.importorskip("duckdb")
    p = snapshot_path()
    if not p.is_file():
        pytest.skip(f"snapshot not found: {p}")
    con = duckdb.connect(str(p), read_only=True)
    yield con
    con.close()


@pytest.fixture(scope="session")
def panel_file() -> Path:
    p = panel_path()
    if not p.is_file():
        pytest.skip(f"panel not found: {p}")
    return p


@pytest.fixture(scope="session")
def panel_con(panel_file):
    """In-memory DuckDB with a view ``panel`` over the parquet (columns are read on demand)."""
    duckdb = pytest.importorskip("duckdb")
    con = duckdb.connect(":memory:")
    con.execute(f"CREATE VIEW panel AS SELECT * FROM read_parquet('{panel_file.as_posix()}')")
    yield con
    con.close()


@pytest.fixture(scope="session")
def sqlite_ro():
    """Factory: ``sqlite_ro('results_xbrl.db')`` -> read-only sqlite3 connection (URI mode=ro)."""
    import sqlite3

    opened = []

    def _open(name: str):
        p = data_dir() / name
        if not p.is_file():
            pytest.skip(f"store not found: {p}")
        con = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
        opened.append(con)
        return con

    yield _open
    for c in opened:
        c.close()
