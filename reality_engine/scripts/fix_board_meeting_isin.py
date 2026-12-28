"""One-time repair of board_meetings.isin for the 12,574 invalid SME rows.

The old loaders stored NSE's running number (81464, 106893694) in ``isin`` for every
SME board meeting.  Each SME row whose stored value is not a valid ISIN now gets
the ISIN of the company that carried the NSE symbol on the day of the notice (or
NULL when the shared rule gives none), using ``board_meeting_isin.py``.  Rows
whose stored value is already a valid ISIN are never in the plan and stay untouched.

    python -B -m reality_engine.scripts.fix_board_meeting_isin                    # dry run on live store, read-only
    python -B -m reality_engine.scripts.fix_board_meeting_isin --csv plan.csv     # dry run, write the old values CSV
    python -B -m reality_engine.scripts.fix_board_meeting_isin --csv plan.csv --apply
    python -B -m reality_engine.scripts.fix_board_meeting_isin --csv plan.csv --undo

Dry run never writes the store.  ``--apply`` and ``--undo`` are one transaction
each, verify every row against the dry-run CSV first, and refuse if any row changed
since then.
"""

from __future__ import annotations

import argparse
import csv
import random
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from reality_engine.db.readonly import connect_ro
from reality_engine.scripts.board_meeting_isin import (
    BoardMeetingIsinResolver,
    iso_day,
    valid_isin,
)

DB = Path(__file__).resolve().parents[1] / "data/equity_intelligence.db"
ROW_COLUMNS = (
    "symbol",
    "isin",
    "idx",
    "meeting_date",
    "purpose",
    "description",
    "intimated_at",
    "industry",
    "attachment",
    "fetched_at",
)
CSV_COLUMNS = (
    "symbol",
    "old_isin",
    "idx",
    "meeting_date",
    "purpose",
    "description",
    "intimated_at",
    "industry",
    "attachment",
    "fetched_at",
    "new_isin",
)
SELECT = "SELECT " + ", ".join(ROW_COLUMNS) + " FROM board_meetings WHERE idx='sme'"
NULL_CELL = "\\N"
SAMPLE_N = 30
SAMPLE_SEED = 20261223
NULL_REASONS = {
    "no_match": "symbol not found in master_companies, symbol_isin_history or security_master",
    "ambiguous": "more than one ISIN for the symbol and no symbol_isin_history window covers the notice day",
    "ambiguous_date": "more than one ISIN window covers the notice day",
    "invalid_exchange_isin": "not an SME row / no valid ISIN",
    "no_dated_evidence": "sole candidate has no dated symbol_isin_history window for this symbol",
    "window_starts_later": "symbol_isin_history window starts after the notice day",
    "outside_window": "notice day lies outside the symbol's dated windows (beyond the 45-day allowance)",
    "no_date": "notice day is missing",
    "contradicted": "other dated sources show the candidate ISIN did not exist yet and no single predecessor fits",
    "ambiguous_predecessor": "other dated sources show the candidate ISIN did not exist yet and several predecessors fit",
    "issuer_changed": "no dated record covers the notice day and the ticker has belonged to more than one company",
}


def _encode_cell(value: object) -> str:
    if value is None:
        return NULL_CELL
    text = str(value)
    return "\\\\N" if text == NULL_CELL else text


def _decode_cell(text: str) -> str | None:
    if text == NULL_CELL:
        return None
    if text == "\\\\N":
        return NULL_CELL
    return text


def plan_rows(conn: sqlite3.Connection) -> list[dict]:
    """Proposed rows for every stored SME row (old values, new_isin, reason)."""
    resolver = BoardMeetingIsinResolver(conn)
    rows = conn.execute(SELECT + " ORDER BY symbol, meeting_date, purpose, intimated_at").fetchall()
    out = []
    for values in rows:
        item = dict(zip(ROW_COLUMNS, values, strict=True))
        if valid_isin(item["isin"]):
            continue  # a valid filed value is kept untouched
        note_day = iso_day(item["intimated_at"])
        new_isin, reason = resolver.resolve_detail(item["isin"], item["symbol"], note_day, item["idx"])
        out.append(
            {
                "symbol": item["symbol"],
                "old_isin": item["isin"],
                "idx": item["idx"],
                "meeting_date": item["meeting_date"],
                "purpose": item["purpose"],
                "description": item["description"],
                "intimated_at": item["intimated_at"],
                "industry": item["industry"],
                "attachment": item["attachment"],
                "fetched_at": item["fetched_at"],
                "new_isin": new_isin,
                "reason": reason,
            }
        )
    return out


def write_csv(path: Path, plan: list[dict]) -> None:
    """Write the dry-run plan and old values; never overwrite an earlier plan."""
    with path.open("x", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(CSV_COLUMNS)
        for item in plan:
            writer.writerow([_encode_cell(item[col]) for col in CSV_COLUMNS])


def read_csv(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        if tuple(reader.fieldnames or ()) != CSV_COLUMNS:
            raise ValueError(f"unexpected CSV header in {path}")
        out = []
        for raw in reader:
            item = {col: _decode_cell(raw[col] or "") for col in CSV_COLUMNS}
            if item["idx"] != "sme":
                raise ValueError("CSV row is not an SME row")
            if item["new_isin"] is not None and not valid_isin(item["new_isin"]):
                raise ValueError(f"invalid new_isin in CSV: {item['new_isin']!r}")
            out.append(item)
    keys = [(r["symbol"], r["meeting_date"], r["purpose"], r["intimated_at"]) for r in out]
    if len(set(keys)) != len(keys):
        raise ValueError("duplicate row key in CSV")
    return out


def _old_tuple(item: dict) -> tuple:
    return (
        item["symbol"],
        item["old_isin"],
        item["idx"],
        item["meeting_date"],
        item["purpose"],
        item["description"],
        item["intimated_at"],
        item["industry"],
        item["attachment"],
        item["fetched_at"],
    )


def _new_tuple(item: dict) -> tuple:
    return (
        item["symbol"],
        item["new_isin"],
        item["idx"],
        item["meeting_date"],
        item["purpose"],
        item["description"],
        item["intimated_at"],
        item["industry"],
        item["attachment"],
        item["fetched_at"],
    )


def _current_rows(db: sqlite3.Connection) -> dict[tuple, tuple]:
    rows = db.execute(SELECT).fetchall()
    return {(r[0], r[3], r[4], r[6]): tuple(r) for r in rows}


def _connect_rw(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.expanduser().resolve().as_uri() + "?mode=rw", uri=True, timeout=5)


def apply_plan(db_path: Path, plan: list[dict]) -> int:
    """Apply one dry-run plan in one transaction; refuse if any row changed."""
    with closing(_connect_rw(db_path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        current = _current_rows(db)
        planned = {(r["symbol"], r["meeting_date"], r["purpose"], r["intimated_at"]): r for r in plan}
        missing = set(planned) - set(current)
        extra = {key for key in set(current) - set(planned) if not valid_isin(current[key][1])}
        if missing or extra:
            raise ValueError(
                f"store rows differ from the dry run (missing={len(missing)}, extra={len(extra)}); nothing changed"
            )
        for key, item in planned.items():
            if current[key] != _old_tuple(item):
                raise ValueError(f"row {key!r} changed since the dry run; nothing changed")
        for key, item in planned.items():
            done = db.execute(
                "UPDATE board_meetings SET isin=? WHERE symbol IS ? AND meeting_date IS ? "
                "AND purpose IS ? AND intimated_at IS ? AND idx='sme' AND isin IS ?",
                (item["new_isin"], item["symbol"], item["meeting_date"], item["purpose"],
                 item["intimated_at"], item["old_isin"]),
            ).rowcount
            if done != 1:
                raise ValueError(f"row {key!r} not updated exactly once; nothing changed")
        after = _current_rows(db)
        for key, item in planned.items():
            if after[key] != _new_tuple(item):
                raise ValueError(f"row {key!r} readback mismatch; nothing changed")
    return len(plan)


def undo_plan(db_path: Path, plan: list[dict]) -> int:
    """Reverse exactly what apply_plan wrote, in one transaction, only if untouched since."""
    with closing(_connect_rw(db_path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        current = _current_rows(db)
        planned = {(r["symbol"], r["meeting_date"], r["purpose"], r["intimated_at"]): r for r in plan}
        missing = set(planned) - set(current)
        extra = {key for key in set(current) - set(planned) if not valid_isin(current[key][1])}
        if missing or extra:
            raise ValueError(
                f"store rows differ from the saved plan (missing={len(missing)}, extra={len(extra)}); nothing changed"
            )
        for key, item in planned.items():
            if current[key] != _new_tuple(item):
                raise ValueError(f"row {key!r} changed since the apply; nothing changed")
        for key, item in planned.items():
            done = db.execute(
                "UPDATE board_meetings SET isin=? WHERE symbol IS ? AND meeting_date IS ? "
                "AND purpose IS ? AND intimated_at IS ? AND idx='sme' AND isin IS ?",
                (item["old_isin"], item["symbol"], item["meeting_date"], item["purpose"],
                 item["intimated_at"], item["new_isin"]),
            ).rowcount
            if done != 1:
                raise ValueError(f"row {key!r} not reversed exactly once; nothing changed")
        after = _current_rows(db)
        for key, item in planned.items():
            if after[key] != _old_tuple(item):
                raise ValueError(f"row {key!r} undo readback mismatch; nothing changed")
    return len(plan)


def _table_has(con: sqlite3.Connection, name: str) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _company_name(con: sqlite3.Connection, isin: str | None, symbol: str) -> str:
    if isin:
        if _table_has(con, "master_companies"):
            row = con.execute("SELECT company_name FROM master_companies WHERE isin=?", (isin,)).fetchone()
            if row and row[0]:
                return str(row[0])
        if _table_has(con, "security_master"):
            row = con.execute("SELECT name FROM security_master WHERE isin=?", (isin,)).fetchone()
            if row and row[0]:
                return str(row[0])
    if _table_has(con, "security_master"):
        row = con.execute("SELECT name FROM security_master WHERE nse_symbol=? AND name IS NOT NULL LIMIT 1", (symbol,)).fetchone()
        if row and row[0]:
            return str(row[0])
    if _table_has(con, "mkt_nse_sme_daily"):
        row = con.execute(
            "SELECT security FROM mkt_nse_sme_daily WHERE symbol=? AND security IS NOT NULL "
            "ORDER BY date DESC LIMIT 1",
            (symbol,),
        ).fetchone()
        if row and row[0]:
            return str(row[0])
    return "(no company name)"


def _print_dry_run(con: sqlite3.Connection, plan: list[dict], sample_seed: int = SAMPLE_SEED) -> None:
    got = [r for r in plan if r["new_isin"] is not None]
    nulls = [r for r in plan if r["new_isin"] is None]
    reasons: dict[str, int] = {}
    for row in nulls:
        reasons[row["reason"]] = reasons.get(row["reason"], 0) + 1
    print(f"SME rows: {len(plan)}; get ISIN: {len(got)}; stay NULL: {len(nulls)}")
    for reason, count in sorted(reasons.items(), key=lambda kv: (-kv[1], kv[0])):
        print(f"  NULL {reason}: {count} rows - {NULL_REASONS.get(reason, reason)}")
    if _table_has(con, "board_meetings"):
        bad_other = sum(
            1
            for (isin,) in con.execute("SELECT isin FROM board_meetings WHERE idx<>'sme' AND isin IS NOT NULL")
            if not valid_isin(isin)
        )
        if bad_other:
            print(
                f"note: {bad_other} non-SME rows hold an invalid ISIN (e.g. IN0000000000); "
                "this script changes only the 12,574 SME rows"
            )
    sample = random.Random(sample_seed).sample(plan, min(SAMPLE_N, len(plan)))
    print(f"sample {len(sample)} of {len(plan)} (seed {sample_seed}):")
    for i, row in enumerate(sample, 1):
        name = _company_name(con, row["new_isin"], row["symbol"])
        new = row["new_isin"] or "NULL"
        print(
            f"  {i:2d}. {row['symbol']} | {str(row['intimated_at'])[:10]} | old {row['old_isin']} -> {new} "
            f"| {row['reason']} | {name}"
        )


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DB)
    parser.add_argument("--csv", type=Path, help="dry-run plan CSV (written by dry run, read by --apply/--undo)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--undo", action="store_true")
    opts = parser.parse_args(argv)
    if opts.apply or opts.undo:
        if opts.csv is None:
            parser.error("--apply and --undo need --csv from the dry run")
        plan = read_csv(opts.csv)
        if opts.apply:
            changed = apply_plan(opts.db, plan)
            print(f"changed {changed} SME rows; old values in {opts.csv}")
        else:
            reversed_ = undo_plan(opts.db, plan)
            print(f"restored {reversed_} SME rows from {opts.csv}")
        return 0
    with closing(connect_ro(str(opts.db))) as con:
        plan = plan_rows(con)
        if opts.csv is not None:
            write_csv(opts.csv, plan)
        _print_dry_run(con, plan)
    if opts.csv is not None:
        print(f"wrote plan CSV with old values: {opts.csv}")
    else:
        print("dry run (read-only); nothing changed; use --csv FILE to save the old values, then --apply or --undo")
    return 0


if __name__ == "__main__":
    sys.exit(main())
