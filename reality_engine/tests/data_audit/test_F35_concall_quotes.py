"""F35: concall items whose value/direction the quote does not support.

Audit (full table): 8,524 direction_supported=0, 1,421 value_in_quote=0,
370,999 period_not_in_quote=0 of 646,563 checks. Clean served rows:
value_in_quote=1 AND direction_supported=1 only.
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]


def _data_dir() -> Path:
    return Path(os.environ.get("W1_DATA", REPO / "reality_engine/data"))


def _open(name: str):
    p = _data_dir() / name
    if not p.is_file():
        return None
    return sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)


def test_F35_concall_served_rows_pass_quote_checks():
    con = _open("concall_facts_clean.db")
    clean = con is not None
    if con is None:
        con = _open("concall_facts.db")
    assert con is not None, "F35: no concall_facts.db under W1_DATA"
    try:
        cols = {r[1] for r in con.execute('PRAGMA table_info("cc_items")')}
        if "value_in_quote" in cols and "direction_supported" in cols:
            bad = con.execute(
                "SELECT count(*) FROM cc_items WHERE coalesce(value_in_quote,0)<>1 "
                "OR coalesce(direction_supported,0)<>1").fetchone()[0]
        else:
            bad = con.execute(
                "SELECT count(*) FROM cc_items i JOIN cc_item_checks c "
                "ON c.doc_id=i.doc_id AND c.list_name=i.list_name AND c.idx=i.idx "
                "WHERE coalesce(c.value_in_quote,0)<>1 OR coalesce(c.direction_supported,0)<>1").fetchone()[0]
        assert bad == 0, (
            f"F35: {bad} served cc_items fail value_in_quote=1/direction_supported=1 "
            f"(audit explicit zeros: 8,524 direction=0 + 1,421 value=0; most checks are NULL-unchecked). "
            f"Gate clean copy and call_signals on both flags.")
    finally:
        con.close()
