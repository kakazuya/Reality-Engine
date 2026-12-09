"""F38: empty-body PIB rows; policy labels not stated in quote.

Audit: PIB 11,343/75,361 (15.05%) metadata-only, no body; policy_events
34/100 sampled labels not in quote, quote_ok catches only 582/21,552.
Clean state: reading_flags.db carries policy_flags.label_and_amount_in_quote
per event and pib_flags.empty_body_flag per PIB row.
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]


def _data_dir() -> Path:
    return Path(os.environ.get("W1_DATA", REPO / "reality_engine/data"))


def test_F38_pib_and_policy_flags_present():
    p = _data_dir() / "reading_flags.db"
    if not p.is_file():
        raise AssertionError(
            "F38: no reading_flags.db under W1_DATA (audit: PIB 11,343/75,361 empty bodies; "
            "policy quote_ok catches only 582/21,552). Build PIB/policy flags in silo_hygiene.")
    con = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "policy_flags" in tables, f"F38: reading_flags.db lacks policy_flags (tables={sorted(tables)})"
        assert "pib_flags" in tables, f"F38: reading_flags.db lacks pib_flags (tables={sorted(tables)})"
        pcols = {r[1] for r in con.execute('PRAGMA table_info("policy_flags")')}
        assert "label_and_amount_in_quote" in pcols, f"F38: policy_flags cols={sorted(pcols)}"
        bcols = {r[1] for r in con.execute('PRAGMA table_info("pib_flags")')}
        assert "empty_body_flag" in bcols, f"F38: pib_flags cols={sorted(bcols)}"
        bad = con.execute("SELECT count(*) FROM policy_flags WHERE label_and_amount_in_quote IS NULL").fetchone()[0]
        assert bad == 0, f"F38: {bad} policy flags without label_and_amount_in_quote verdict"
    finally:
        con.close()
