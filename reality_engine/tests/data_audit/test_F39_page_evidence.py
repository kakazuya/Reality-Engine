"""F39: no page-evidence flag / garbled-page flag on extracted stores.

Audit: ar_facts 3,603,616 blank units, 2,663,422 basis '-'; deck 2,908,226
unit '-'; garbled font-encoded pages stored as facts (see F36).
Clean state: reading_flags.db page_evidence_flags carries page_evidence_ok
and garbled_flag per checked page/fact row (helper in silo_hygiene).
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]


def _data_dir() -> Path:
    return Path(os.environ.get("W1_DATA", REPO / "reality_engine/data"))


def test_F39_page_evidence_flags_present():
    p = _data_dir() / "reading_flags.db"
    if not p.is_file():
        raise AssertionError(
            "F39: no reading_flags.db under W1_DATA (audit: no page-evidence flag on "
            "ar/deck stores; 3,603,616 blank-unit AR rows). Add page_evidence_ok/garbled "
            "flags in silo_hygiene.")
    con = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "page_evidence_flags" in tables, f"F39: reading_flags.db lacks page_evidence_flags (tables={sorted(tables)})"
        cols = {r[1] for r in con.execute('PRAGMA table_info("page_evidence_flags")')}
        assert {"page_evidence_ok", "garbled_flag"} <= cols, f"F39: page_evidence_flags cols={sorted(cols)}"
        bad = con.execute(
            "SELECT count(*) FROM page_evidence_flags WHERE page_evidence_ok IS NULL OR garbled_flag IS NULL").fetchone()[0]
        assert bad == 0, f"F39: {bad} page-evidence rows missing verdicts"
    finally:
        con.close()
