"""Correct rows stored as MERGER whose subject says demerger. Prepared only: dry run unless told otherwise.

    python -B -m reality_engine.scripts.fix_demerger_types                       # list the rows, change nothing
    python -B -m reality_engine.scripts.fix_demerger_types --apply --saved F     # save ids/keys/old types to F, update
    python -B -m reality_engine.scripts.fix_demerger_types --undo --saved F      # reverse exactly what F lists

A subject that also names a merger or an amalgamation is left alone and listed.
"""

import argparse
import json
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from reality_engine.db.readonly import connect_ro

DB = Path(__file__).resolve().parents[1] / "data/equity_intelligence.db"
KEYS = ("id", "isin", "subject", "ex_date", "action_type")
DEMERGER = re.compile(r"de[- ]?merger|spin off", re.IGNORECASE)
MIXED_IDS = {14098}  # MEGH 2021-05-18, "Merger/Demerger"


def select(db: sqlite3.Connection) -> tuple[list[dict], list[dict]]:
    """(rows to change, rows left out as merger and demerger both)."""
    take, mixed = [], []
    for row in db.execute(f"SELECT {','.join(KEYS)} FROM corporate_actions WHERE action_type='MERGER' ORDER BY id"):
        item = dict(zip(KEYS, row, strict=True))
        subject = item["subject"] or ""
        if not DEMERGER.search(subject):
            continue
        rest = DEMERGER.sub(" ", subject).lower()
        both = item["id"] in MIXED_IDS or "merger" in rest or "amalgamation" in rest
        (mixed if both else take).append(item)
    return take, mixed


def change(path: Path, rows: list[dict], old: str, new: str) -> None:
    """One transaction: every listed row, still holding its keys and `old` type, or nothing."""
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, timeout=5)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        before = db.execute("SELECT count(*) FROM corporate_actions WHERE action_type=?", (new,)).fetchone()[0]
        for row in rows:
            done = db.execute(
                "UPDATE corporate_actions SET action_type=? "
                "WHERE id=? AND isin IS ? AND subject IS ? AND ex_date IS ? AND action_type=?",
                (new, row["id"], row["isin"], row["subject"], row["ex_date"], old),
            ).rowcount
            if done != 1:
                raise ValueError(f"row {row['id']} is not as saved; nothing changed")
        after = db.execute("SELECT count(*) FROM corporate_actions WHERE action_type=?", (new,)).fetchone()[0]
        if after - before != len(rows):
            raise ValueError("count check failed; nothing changed")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DB)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--undo", action="store_true")
    parser.add_argument("--saved", type=Path, help="list of changed rows: written by --apply, read by --undo")
    opts = parser.parse_args(argv)
    if (opts.apply or opts.undo) and opts.saved is None:
        parser.error("--apply and --undo need --saved")
    if opts.undo:
        rows = json.loads(opts.saved.read_bytes())
        change(opts.db, rows, "DEMERGER", "MERGER")
        print(f"reversed {len(rows)} rows")
        return 0
    with closing(connect_ro(str(opts.db))) as db:
        rows, mixed = select(db)
    print(f"{len(rows)} rows MERGER -> DEMERGER; {len(mixed)} left out: {[r['id'] for r in mixed]}")
    if not opts.apply:
        print("ids:", [r["id"] for r in rows])
        print("dry run; nothing changed")
        return 0
    with opts.saved.open("x", encoding="utf8") as out:  # never overwrite an earlier undo list
        json.dump(rows, out)
    change(opts.db, rows, "MERGER", "DEMERGER")
    print(f"changed {len(rows)} rows; undo list {opts.saved}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
