"""F24 (pilot3 part): NULL isin in kpi_series / transcript_statement.

Audit: kpi_series 38,851/38,851 NULL isin; transcript_statement 23,594/23,594
NULL isin; pilot3.company has 0 NULL isin (7 rows). Clean: backfilled from
company by symbol window, zero NULL isin, run_id/src_row present.
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]


def _data_dir() -> Path:
    return Path(os.environ.get("W1_DATA", REPO / "reality_engine/data"))


def _open_first(names):
    for name in names:
        p = _data_dir() / name
        if p.is_file():
            return sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True), name
    return None, None


def test_F24_pilot3_isin_backfilled():
    con, used = _open_first(["pilot3_clean.db", "pilot3/pilot3.db", "pilot3.db"])
    assert con is not None, "F24: no pilot3 db under W1_DATA"
    try:
        counts = {}
        for t in ("kpi_series", "transcript_statement"):
            total, nulls = con.execute(
                f'SELECT count(*), sum(CASE WHEN isin IS NULL THEN 1 ELSE 0 END) FROM "{t}"').fetchone()
            counts[t] = (total, nulls or 0)
        msg = "; ".join(f"{t}: {n} NULL of {tot}" for t, (tot, n) in counts.items())
        assert all(n == 0 for tot, n in counts.values()), (
            f"F24: NULL isin remains in pilot3 ({msg}) from {used} "
            f"(audit: 38,851 + 23,594). Backfill from pilot3.company.")
        if used == "pilot3_clean.db":
            for t in counts:
                cols = {r[1] for r in con.execute(f'PRAGMA table_info("{t}")')}
                assert {"run_id", "src_row"} <= cols, f"F24: clean {t} lacks run_id/src_row"
    finally:
        con.close()
