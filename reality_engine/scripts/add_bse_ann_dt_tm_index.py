"""One-time index for day lookups on the BSE announcements store. Not run by the daily runner.

`ann` is filtered by DT_TM (one calendar day) by the daily runner's audit, verify and
readback paths. Without an index each such lookup is a full scan of ~2M rows and can
exceed the step watchdog when cold. This creates idx_ann_dt_tm on ann(DT_TM).

    python -m reality_engine.scripts.add_bse_ann_dt_tm_index            # print the plan only
    python -m reality_engine.scripts.add_bse_ann_dt_tm_index --execute  # create it (one time)

Measured 2026-12-23 on a scratch copy of the live table (see docs/DEVELOPER_GUIDE.md,
daily runner section): build seconds and index bytes are printed by --execute and were
recorded there. Run it once, supervised, against the live store; it is idempotent.
"""

import argparse
import sqlite3
import time
from pathlib import Path

STATEMENT = "CREATE INDEX IF NOT EXISTS idx_ann_dt_tm ON ann(DT_TM)"
# Live stores sit beside the Reality-Engine checkout; pass --db explicitly when unsure.
DEFAULT_DB = Path(__file__).resolve().parents[2].parent / "reality_engine/data/bse_announcements.db"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="bse_announcements.db to index")
    parser.add_argument("--execute", action="store_true", help="actually create the index (one-time)")
    args = parser.parse_args(argv)
    print(f"db: {args.db.resolve()}")
    print(STATEMENT)
    if not args.execute:
        print("dry run only; pass --execute to create the index")
        return 0
    started = time.monotonic()
    before = args.db.stat().st_size if args.db.exists() else 0
    with sqlite3.connect(args.db) as db:
        db.execute(STATEMENT)
        db.commit()
        try:
            size = db.execute("SELECT SUM(pgsize) FROM dbstat WHERE name='idx_ann_dt_tm'").fetchone()[0]
        except sqlite3.OperationalError:  # dbstat not compiled in: report file growth instead
            size = None
    after = args.db.stat().st_size
    shown = f"{size / 1e6:.1f} MB" if size else f"{(after - before) / 1e6:.1f} MB file growth"
    print(f"created idx_ann_dt_tm in {time.monotonic() - started:.1f}s, {shown}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
