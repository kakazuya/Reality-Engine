"""Fill empty ISINs of dated NSE rows from ``symbol_isin_history``.

    python -B -m reality_engine.scripts.fill_history_isin --csv plan.csv            # plan, read-only
    python -B -m reality_engine.scripts.fill_history_isin --csv plan.csv --apply
    python -B -m reality_engine.scripts.fill_history_isin --csv plan.csv --undo

A row dated 2019-2026 with no ISIN gets the one INE code its NSE symbol stood for
that day, or, between two runs, the code both neighbouring runs agree on.  Else it
stays empty, with the reason.  A stored ISIN is never overwritten: a differing one
is listed (``action=differs``) with the exchange's runs as evidence; this includes
rows that carry a company's later ISIN by convention.

An offer paper (DRHP, RHP, prospectus, addendum) names its issuer, which need not be
the company of the symbol it is filed under: it and its chunks stay empty unless its
title or cover names the company of that code.

``--apply`` and ``--undo`` are one transaction each.  Apply refuses a plan that the
rows, the history or the offer rule have left.  Undo checks only the rows (symbol,
day, code), so it still reverses a plan after the history has changed.
``intelligence_fts`` is not updated and keeps its old text and ISIN.
"""

from __future__ import annotations

import argparse
import csv
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from reality_engine.db.readonly import connect_ro

DB = Path(__file__).resolve().parents[1] / "data/equity_intelligence.db"
FIRST_DAY, LAST_DAY = "2019-01-01", "2026-12-31"
BATCH = 2000
# table: (day expression, NSE filter or None).  Price stores are left out: their ISIN comes with the price file.
TABLES: dict[str, tuple[str, str | None]] = {
    "board_meetings": ("coalesce(nullif(intimated_at,''), meeting_date)", None),
    "shp_index": ("quarter_end", None),
    "bulk_block_deals": ("deal_date", "exchange='NSE'"),
    "insider_trades_v2": ("coalesce(nullif(trade_from,''), intimation_date)", "source LIKE 'nse%'"),
    "raw_documents": ("coalesce(nullif(event_date,''), published_date)", None),
    "document_chunks": ("coalesce(nullif(event_date,''), published_date)", None),
    "corporate_actions": ("coalesce(nullif(ex_date,''), broadcast_date)", "source='nse_official'"),
    "corporate_documents": ("coalesce(nullif(event_date,''), doc_date)", "source='nse_official'"),
    "tg_orders": ("known_at", None),
    "tg_pead_signals": ("post_ts_utc", None),
    "tg_company_mentions": ("post_ts_utc", None),
}
# Too large to compare every row: only rows without an ISIN are planned.
MISSING_ONLY = {"document_chunks"}
COLUMNS = ("table", "rowid", "symbol", "day", "old", "new", "action", "reason", "evidence")
NULL = "NULL"
OFFER_REASON = "offer: issuer not proven by the symbol"
OFFER_TITLE = re.compile(r"(?<![a-z])(drhp|rhp|prospectus|addendum|corrigendum|offer document)(?![a-z])", re.I)
DOC_TABLES = ("raw_documents", "document_chunks")

Runs = dict[str, list[tuple[str, str, str, int]]]


def load_runs(con: sqlite3.Connection) -> Runs:
    runs: Runs = defaultdict(list)
    for symbol, isin, first, last, days in con.execute(
        "SELECT symbol, isin, first_date, last_date, n_days FROM symbol_isin_history "
        "WHERE exchange='NSE' AND isin LIKE 'INE%'"
    ):
        runs[symbol].append((first, last, isin, days))
    return runs


def resolve(runs: Runs, symbol: str, day: str) -> tuple[str | None, str]:
    """(ISIN or None, reason) for one NSE symbol on one day."""
    own = runs.get(symbol)
    if not own:
        return None, "symbol_has_no_INE_history"
    on_day = {isin for first, last, isin, _ in own if first <= day <= last}
    if on_day:
        return (on_day.pop(), "run_on_day") if len(on_day) == 1 else (None, "two_codes_on_day")
    before = [(last, isin) for _, last, isin, _ in own if last < day]
    after = [(first, isin) for first, _, isin, _ in own if first > day]
    if not before:
        return None, "before_first_run"
    if not after:
        return None, "after_last_run"
    left = {isin for last, isin in before if last == max(before)[0]}
    right = {isin for first, isin in after if first == min(after)[0]}
    if len(left) == 1 and left == right:
        return left.pop(), "between_runs_same_code"
    return None, "code_differs_across_gap"


def _evidence(runs: Runs, symbol: str) -> str:
    return "; ".join(f"{i} {f}..{l} ({n}d)" for f, l, i, n in sorted(runs.get(symbol, ())))


def _words(text: object) -> str:
    words = re.sub(r"[^a-z0-9]+", " ", str(text or "").lower().replace("&", " and "))
    return f" {re.sub(r'\bltd\b', 'limited', words).strip()} "


class OfferGuard:
    """True when a document row is an offer paper that does not name the company of the code."""

    def __init__(self, con: sqlite3.Connection):
        self.con = con
        self.seen: dict[tuple[int, str], bool] = {}
        self.tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    def blocks(self, table: str, rowid: int, code: str) -> bool:
        if table not in DOC_TABLES or "raw_documents" not in self.tables:
            return False
        doc = rowid
        if table == "document_chunks":
            doc = self.con.execute("SELECT doc_id FROM document_chunks WHERE rowid=?", (rowid,)).fetchone()[0]
        if (doc, code) not in self.seen:
            self.seen[doc, code] = self._unproven(doc, code)
        return self.seen[doc, code]

    def _unproven(self, doc: int, code: str) -> bool:
        found = self.con.execute("SELECT source_type, title FROM raw_documents WHERE doc_id=?", (doc,)).fetchone()
        if not found or not (found[0] == "OFFER_DOCUMENT" or OFFER_TITLE.search(found[1] or "")):
            return False
        # Only the title and cover: a long offer paper lists related companies further in.
        text = found[1] or ""
        if "document_chunks" in self.tables:
            cover = self.con.execute(
                "SELECT content FROM document_chunks WHERE doc_id=? ORDER BY chunk_index LIMIT 1", (doc,)
            ).fetchone()
            text += " " + (cover[0] or "" if cover else "")
        names = []
        for table, column in (("master_companies", "company_name"), ("security_master", "name")):
            if table in self.tables:
                names += [r[0] for r in self.con.execute(f"SELECT {column} FROM {table} WHERE isin=?", (code,))]
        text = _words(text)
        return not any(name and _words(name) in text for name in names)


def _day(value: object) -> str:
    text = str(value or "")[:10]
    return text if len(text) == 10 and text[4] == text[7] == "-" else ""


def _rows(con: sqlite3.Connection, table: str, day: str, where: str | None):
    """(rowid, symbol, isin, day) in short statements, so a read-only store is never held long."""
    select = f"SELECT rowid, symbol, isin, {day} FROM {table}"
    extra = f" AND {where}" if where else ""
    if table in MISSING_ONLY:
        ids = [r[0] for test in ("isin IS NULL", "isin=''") for r in con.execute(f"SELECT rowid FROM {table} WHERE {test}")]
        for start in range(0, len(ids), BATCH // 4):
            part = ids[start : start + BATCH // 4]
            yield from con.execute(f"{select} WHERE rowid IN ({','.join('?' * len(part))}){extra}", part).fetchall()
        return
    top = con.execute(f"SELECT max(rowid) FROM {table}").fetchone()[0] or 0
    for low in range(0, top, BATCH):
        yield from con.execute(f"{select} WHERE rowid>? AND rowid<=?{extra}", (low, low + BATCH)).fetchall()


def make_plan(con: sqlite3.Connection) -> list[dict]:
    runs = load_runs(con)
    offers = OfferGuard(con)
    present = offers.tables
    plan = []
    for table, (day_sql, where) in TABLES.items():
        if table not in present:
            continue
        for rowid, symbol, isin, raw_day in _rows(con, table, day_sql, where):
            day = _day(raw_day)
            if not symbol or not FIRST_DAY <= day <= LAST_DAY:
                continue
            code, reason = resolve(runs, symbol, day)
            new, evidence = "", ""
            if not isin and code and offers.blocks(table, rowid, code):
                code, reason = None, OFFER_REASON
            if not isin:
                action = "fill" if code else "empty"
                new = code or ""
            elif code and isin != code:
                action, reason, evidence = "differs", f"history_says_{code}", _evidence(runs, symbol)
            else:
                continue
            plan.append(dict(zip(COLUMNS, (table, rowid, symbol, day, NULL if isin is None else isin,
                                           new, action, reason, evidence), strict=True)))
    return plan


def write_csv(path: Path, plan: list[dict]) -> None:
    with path.open("x", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, COLUMNS)
        writer.writeheader()
        writer.writerows(plan)


def read_csv(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        if tuple(reader.fieldnames or ()) != COLUMNS:
            raise ValueError(f"unexpected CSV header in {path}")
        return [dict(row, rowid=int(row["rowid"])) for row in reader]


def change(db_path: Path, plan: list[dict], *, undo: bool = False) -> int:
    """Apply (or reverse) the fill rows in one transaction; any stale row rolls back all."""
    fills = [r for r in plan if r["action"] == "fill"]
    keys = {(r["table"], r["rowid"]) for r in fills}
    if len(keys) != len(fills):
        raise ValueError("duplicate row in the plan; nothing changed")
    uri = db_path.expanduser().resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, timeout=30)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        runs = load_runs(db)
        offers = OfferGuard(db)
        for row in fills:
            table = row["table"]
            if table not in TABLES:
                raise ValueError(f"unknown table {table!r}; nothing changed")
            day_sql, where = TABLES[table]
            old = None if row["old"] == NULL else row["old"]
            if old or not row["new"]:
                raise ValueError("a fill must go from empty to a code; nothing changed")
            want, to = (row["new"], old) if undo else (old, row["new"])
            now = db.execute(
                f"SELECT symbol, isin, {day_sql} FROM {table} WHERE rowid=?" + (f" AND {where}" if where else ""),
                (row["rowid"],),
            ).fetchone()
            if now is None or (now[0], now[1], _day(now[2])) != (row["symbol"], want, row["day"]):
                raise ValueError(f"stale plan: {table} rowid {row['rowid']} changed; nothing changed")
            if not undo and resolve(runs, row["symbol"], row["day"])[0] != row["new"]:
                raise ValueError(f"stale plan: history changed for {row['symbol']} {row['day']}; nothing changed")
            if not undo and offers.blocks(table, row["rowid"], row["new"]):
                raise ValueError(f"stale plan: {table} rowid {row['rowid']} is an {OFFER_REASON}; nothing changed")
            db.execute(f"UPDATE {table} SET isin=? WHERE rowid=?", (to, row["rowid"]))
    return len(fills)


def summary(plan: list[dict]) -> str:
    count = Counter((r["table"], r["action"], "history_says_other" if r["action"] == "differs" else r["reason"]) for r in plan)
    return "\n".join(f"{t:22} {a:8} {why:28} {n}" for (t, a, why), n in sorted(count.items()))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", type=Path, default=DB)
    parser.add_argument("--csv", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--undo", action="store_true")
    opts = parser.parse_args(argv)
    if opts.apply or opts.undo:
        done = change(opts.db, read_csv(opts.csv), undo=opts.undo)
        print(f"{'undone' if opts.undo else 'applied'}: {done} rows")
        return 0
    with closing(connect_ro(opts.db)) as con:
        plan = make_plan(con)
    write_csv(opts.csv, plan)
    print(summary(plan))
    return 0


if __name__ == "__main__":
    sys.exit(main())
