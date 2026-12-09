"""F18: cc_items exact duplicates + mis-tagged cc_docs period.

Audit: 35,921 dup (doc_id,list_name,quote) rows of 647,516; 44/7,213 ok docs
filed before quarter end. Clean: zero dup groups on
(doc_id,list_name,quote,metric,value); every mis-tagged doc flagged
(period_flag), zero unflagged filed<quarter_end.
"""
from __future__ import annotations

import os
import sqlite3
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]


def _data_dir() -> Path:
    return Path(os.environ.get("W1_DATA", REPO / "reality_engine/data"))


def _open(name: str):
    p = _data_dir() / name
    if not p.is_file():
        return None
    return sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)


def _qend(q, fy):
    # FY27 = 2026-27: Q1 ends Jun 2026, Q2 Sep 2026, Q3 Dec 2026, Q4 Mar 2027.
    fy = int(fy)
    return {1: date(1999 + fy, 6, 30), 2: date(1999 + fy, 9, 30),
            3: date(1999 + fy, 12, 31), 4: date(2000 + fy, 3, 31)}.get(int(q))


def _unflagged_mistagged(con) -> int:
    cols = {r[1] for r in con.execute('PRAGMA table_info("cc_docs")')}
    sel = "doc_id, period_q, period_fy, filed_at" + (", period_flag" if "period_flag" in cols else "")
    bad = 0
    for row in con.execute(f"SELECT {sel} FROM cc_docs WHERE period_q IS NOT NULL AND period_fy IS NOT NULL AND filed_at IS NOT NULL"):
        q, fy, filed = row[1], row[2], row[3]
        flag = row[4] if len(row) > 4 else None
        try:
            if date.fromisoformat(str(filed)[:10]) < _qend(q, fy) and not flag:
                bad += 1
        except Exception:
            continue
    return bad


def test_F18_concall_dedup_and_period_flag():
    con = _open("concall_facts_clean.db")
    clean = con is not None
    if con is None:
        con = _open("concall_facts.db")
    assert con is not None, "F18: no concall_facts.db under W1_DATA"
    try:
        dup_groups, dup_extra = con.execute(
            "SELECT count(*), coalesce(sum(c-1),0) FROM (SELECT count(*) c FROM cc_items "
            "GROUP BY doc_id, list_name, quote, metric, value HAVING c>1)").fetchone()
        mistagged = _unflagged_mistagged(con)
        cols = {r[1] for r in con.execute('PRAGMA table_info("cc_items")')}
        assert dup_groups == 0, (
            f"F18: {dup_groups} duplicate groups ({dup_extra} extra rows) on "
            f"(doc_id,list_name,quote,metric,value) in {'clean' if clean else 'old'} cc_items "
            f"(audit: 35,921 dup rows on the 3-col key (doc,list,quote) / 647,516; "
            f"75 groups on this 5-col key). Deduplicate in silo_hygiene.")
        assert mistagged == 0, (
            f"F18: {mistagged} cc_docs filed before quarter end and unflagged "
            f"(audit: 44 of 7,213). Set period_flag on those rows.")
        if clean:
            assert "run_id" in cols and "src_row" in cols, "F18: clean cc_items lacks run_id/src_row audit columns"
    finally:
        con.close()
