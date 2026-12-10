"""Repair deck facts whose bracket-negative number with a trailing unit was stored positive (T-307, 10 Dec 2026).

Before 10 Dec 2026 `extract_deck_figures.parse_number` negated a bracketed number only when the raw string ended
with ')' after stripping '%', so '(463) Bps' was stored +463 (F20 check 2, item 4). The parser is fixed; this script
re-parses every stored fact whose raw_number starts with '(' and whose value is positive, and negates the value
where the fixed parser says negative. Every change is logged in `facts_sign_fix` (old and new value), so it is
reversible and idempotent (a fixed row has value < 0 and is not selected again).

    python -m reality_engine.scripts.fix_deck_bracket_signs [--db PATH] [--dry-run]
"""
import argparse
import sqlite3
import time
from datetime import datetime, timezone

from reality_engine.scripts.extract_deck_figures import DATA, parse_number

DDL = """CREATE TABLE IF NOT EXISTS facts_sign_fix (fact_rowid INTEGER PRIMARY KEY, raw_number TEXT,
         old_value REAL, new_value REAL, how TEXT, fixed_at TEXT)"""


def find(con):
    rows = con.execute("SELECT rowid, raw_number, value FROM facts "
                       "WHERE substr(raw_number, 1, 1) = '(' AND value > 0").fetchall()
    return [(rid, raw, v, parse_number(raw)) for rid, raw, v in rows if (parse_number(raw) or 0) < 0]


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default=str(DATA / "deck_figures.db"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--how", default="bracket_unit_parse_fix",
                    help="label logged in facts_sign_fix.how (v2 = descriptor-after-unit rule, 11 Dec 2026)")
    a = ap.parse_args()
    con = sqlite3.connect(a.db, timeout=60)
    t0 = time.time()
    fix = find(con)
    print(f"bracket-unit rows stored positive: {len(fix):,} ({time.time() - t0:.0f}s)")
    if a.dry_run or not fix:
        return
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with con:
        con.execute(DDL)
        con.executemany("INSERT OR IGNORE INTO facts_sign_fix VALUES (?,?,?,?,?,?)",
                        [(rid, raw, v, nv, a.how, now) for rid, raw, v, nv in fix])
        con.executemany("UPDATE facts SET value = ? WHERE rowid = ? AND value > 0", [(nv, rid) for rid, _, _, nv in fix])
    print(f"fixed {len(fix):,} rows; logged in facts_sign_fix")


if __name__ == "__main__":
    main()
