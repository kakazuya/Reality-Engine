"""F37: results_notes wrong basis tag (non-standard basis rows).

Audit: 12,072 of 235,761 notes rows (5.12%) non-standard basis ('unknown');
3,307 (1.40%) short body. Clean: basis_clean re-tagged from each chunk's own
page heading (standard values only, 'unknown' kept only when unresolved),
short_body_flag present on every row.
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
STANDARD = ("standalone", "consolidated")


def _data_dir() -> Path:
    return Path(os.environ.get("W1_DATA", REPO / "reality_engine/data"))


def _open(name: str):
    p = _data_dir() / name
    if not p.is_file():
        return None
    return sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)


def test_F37_results_notes_basis_clean():
    con = _open("results_notes_clean.db")
    clean = con is not None
    if con is None:
        con = _open("results_notes.db")
    assert con is not None, "F37: no results_notes.db under W1_DATA"
    try:
        cols = {r[1] for r in con.execute('PRAGMA table_info("notes")')}
        if clean:
            assert "basis_clean" in cols, "F37: clean notes lacks basis_clean"
            assert "short_body_flag" in cols, "F37: clean notes lacks short_body_flag"
            bad = con.execute(
                "SELECT count(*) FROM notes WHERE basis_clean IS NULL OR "
                "lower(trim(basis_clean)) NOT IN ('standalone','consolidated','unknown')").fetchone()[0]
            nullflags = con.execute(
                "SELECT count(*) FROM notes WHERE short_body_flag IS NULL").fetchone()[0]
            assert bad == 0, f"F37: {bad} clean rows with non-standard/NULL basis_clean"
            assert nullflags == 0, f"F37: {nullflags} clean rows with NULL short_body_flag"
            return
        bad = con.execute(
            "SELECT count(*) FROM notes WHERE lower(coalesce(basis,'')) NOT IN ('standalone','consolidated')").fetchone()[0]
        raise AssertionError(
            f"F37: {bad} notes rows with non-standard basis in old store (audit: 12,072 'unknown' "
            f"of 235,761; 3,307 short bodies). Re-tag basis_clean from own-page heading.")
    finally:
        con.close()
