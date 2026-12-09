"""F36: deck page-number furniture stored as facts; garbled pages.

Audit (reading sample): deck page/agenda numbers stored as metrics
(~0.49M deck rows by sample estimate); garbled font-encoded AR pages.
Clean state: reading_flags.db deck_furniture_flags reject/flag every
furniture row (metric == slide/page number), each with a reason; the
page_evidence_ok/garbled helper flags garbled pages (see F39 test).
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]


def _data_dir() -> Path:
    return Path(os.environ.get("W1_DATA", REPO / "reality_engine/data"))


def test_F36_deck_furniture_flagged():
    p = _data_dir() / "reading_flags.db"
    if not p.is_file():
        raise AssertionError(
            "F36: no reading_flags.db under W1_DATA (audit: ~0.49M deck rows are "
            "page/agenda furniture by sample estimate). Build reading flags in silo_hygiene.")
    con = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "deck_furniture_flags" in tables, f"F36: reading_flags.db lacks deck_furniture_flags (tables={sorted(tables)})"
        cols = {r[1] for r in con.execute('PRAGMA table_info("deck_furniture_flags")')}
        assert {"src_row", "reason"} <= cols, f"F36: deck_furniture_flags cols={sorted(cols)}"
        unreasoned = con.execute(
            "SELECT count(*) FROM deck_furniture_flags WHERE reason IS NULL OR trim(reason)=''").fetchone()[0]
        assert unreasoned == 0, f"F36: {unreasoned} furniture flags without a reason"
    finally:
        con.close()
