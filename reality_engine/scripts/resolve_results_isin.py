"""Company ISIN for every results XBRL filing (2026-10-19). Table results_xbrl.db `filings_isin`; `filings` is untouched.

Why: filings.isin is the ISIN written inside the XBRL, and many companies keep filing their pre-split / pre-face-value
ISIN for years (BEL files INE263A01016, which stopped trading before 2019; HAL, CANBK, DIXON, HINDZINC the same):
~15% of filings would not join to prices or to the other stores by ISIN.

Rule, per filing, at the dissemination date (the date the market saw it; period_end if missing):
  1 nse_symbol  NSE symbol_isin_history window of filings.symbol containing that date (nearest window otherwise)
  2 bse_code    BSE symbol_isin_history window of filings.scrip_code, same way
  3 filed       the filed ISIN, when security_master knows it
  else          unresolved (isin NULL)
That gives `isin_at_date`. `isin` is the same company's CURRENT ISIN (WF-01, 2026-12-08: latest in symbol_isin_history
with the same 7-character issuer code, see reality_engine/identity.py), because most readers match one company by one
ISIN and a split must not cut a company's filings in two. The step never changes the company.
`same_issuer` = resolved and filed ISIN share the issuer code (chars 3-7, e.g. INE263A); 0 means the symbol now
belongs to another issuer (symbol reuse) or the company changed issuer code - such rows keep method + both ISINs so a
reader can decide; state(isin, t) uses only same_issuer=1 or method='filed'.

    python -m reality_engine.scripts.resolve_results_isin --check                      # summary only, writes nothing
    python -m reality_engine.scripts.resolve_results_isin --out <new.db>              # filings_isin into a new file
    python -m reality_engine.scripts.resolve_results_isin --backup <new_backup.db>    # back up, then update in place
"""
import argparse
import bisect
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

from reality_engine.identity import current_isins

DATA = Path(__file__).resolve().parents[1] / "data"

TABLE = """CREATE TABLE IF NOT EXISTS filings_isin (file TEXT PRIMARY KEY, isin_filed TEXT, isin TEXT, method TEXT,
    same_issuer INTEGER, as_of TEXT, resolved_at TEXT DEFAULT (datetime('now')), isin_at_date TEXT)"""
INDEX = "CREATE INDEX IF NOT EXISTS ix_filings_isin_isin ON filings_isin(isin)"
COLUMNS = "file, isin_filed, isin, method, same_issuer, as_of, isin_at_date"
INSERT = f"INSERT OR REPLACE INTO filings_isin ({COLUMNS}) VALUES (?,?,?,?,?,?,?)"


def windows(ei, exchange):
    w = defaultdict(list)
    for sym, isin, a, b in ei.execute("SELECT symbol, isin, first_date, last_date FROM symbol_isin_history "
                                      "WHERE exchange = ? ORDER BY symbol, first_date", (exchange,)):
        w[sym].append((a, b, isin))
    return w


def pick(wins, day):
    if not wins:
        return None
    starts = [a for a, _, _ in wins]
    i = bisect.bisect_right(starts, day) - 1
    if i >= 0 and day <= wins[i][1]:
        return wins[i][2]
    # nearest window: before the first one -> first; in a gap or after the last -> the one that started before
    return wins[max(i, 0)][2]


def resolve_row(nse, bse, known, file, isin_f, sym, code, pend, dissem):
    """One `filings_isin` row (without resolved_at)."""
    day = (dissem or pend or "")[:10]
    isin, how = pick(nse.get(sym), day), "nse_symbol"
    if not isin:
        isin, how = pick(bse.get(code), day), "bse_code"
    if not isin:
        isin, how = (isin_f, "filed") if isin_f in known else (None, "unresolved")
    same = None if not (isin and isin_f) else int(isin[2:7] == isin_f[2:7])
    return (file, isin_f, isin, how, same, day)


def resolve(ei, filings):
    """Rows in ``COLUMNS`` order for ``filings`` = (file, isin, symbol, scrip_code, period_end, dissem_ts)."""
    nse, bse = windows(ei, "NSE"), windows(ei, "BSE")
    known = {r[0] for r in ei.execute("SELECT isin FROM security_master")}
    current = current_isins(ei.execute("SELECT isin, first_date, last_date FROM symbol_isin_history"))
    rows = []
    for file, isin_f, sym, code, pend, dissem in filings:
        _, _, at_date, how, same, day = resolve_row(nse, bse, known, file, isin_f, sym, code, pend, dissem)
        isin = current.get(at_date[:7], at_date) if at_date else None
        same = None if not (isin and isin_f) else int(isin[2:7] == isin_f[2:7])
        rows.append((file, isin_f, isin, how, same, day, at_date))
    return rows


def transitions(old, rows):
    """How each filing's company changes against the stored ``{file: isin}``."""
    out = Counter()
    for file, _, isin, *_ in rows:
        before = old.get(file)
        if before == isin:
            out["unchanged"] += 1
        elif not before:
            out["gains an ISIN"] += 1
        elif not isin:
            out["LOSES its ISIN"] += 1
        else:
            out["new ISIN, same company" if before[:7] == isin[:7] else "MOVES to another company"] += 1
    return out


def stored_rows(db):
    """Every column of the current filings_isin, or None when the table does not exist."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='filings_isin'").fetchone():
        return None
    cur = db.execute("SELECT * FROM filings_isin ORDER BY file")
    return [c[0] for c in cur.description], cur.fetchall()


def _new_file(path, create, insert, rows, index=None):
    """Protocol A (docs/SSD_WRITE_PROTOCOL.md): a new file, sorted rows, index after the load. Never overwrites."""
    path = Path(path)
    if path.exists():
        raise FileExistsError(f"target already exists: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    try:
        db.execute("PRAGMA journal_mode=OFF")
        db.execute("PRAGMA synchronous=OFF")
        db.execute(create)
        db.executemany(insert, rows)
        if index:
            db.execute(index)
        db.commit()
        db.execute("PRAGMA journal_mode=DELETE")
    finally:
        db.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="print the summary only, write nothing")
    ap.add_argument("--ei", type=Path, default=DATA / "equity_intelligence.db", help="identity tables (read only)")
    ap.add_argument("--results-db", type=Path, default=DATA / "results_xbrl.db", help="filings")
    ap.add_argument("--out", type=Path, help="write filings_isin into this new file; --results-db stays read only")
    ap.add_argument("--backup", type=Path, help="first copy the stored filings_isin into this new file")
    a = ap.parse_args(argv)
    ei = sqlite3.connect(f"file:{a.ei.as_posix()}?mode=ro", uri=True)
    read_only = a.check or a.out is not None
    rx = (sqlite3.connect(f"file:{a.results_db.as_posix()}?mode=ro", uri=True) if read_only
          else sqlite3.connect(a.results_db, timeout=120))
    try:
        rows = sorted(resolve(ei, rx.execute(
            "SELECT file, isin, symbol, scrip_code, period_end, dissem_ts FROM filings")))
        stored = stored_rows(rx)
        print(f"{len(rows):,} filings")
        by = Counter((r[3], r[4], r[1] == r[2]) for r in rows)
        for (how, same, eq), k in sorted(by.items(), key=lambda x: -x[1]):
            print(f"  {how:<11} same_issuer={same} isin_changed={not eq}: {k:,}")
        if stored:
            col = {c: i for i, c in enumerate(stored[0])}
            print("against the stored filings_isin:")
            for label, k in sorted(transitions({r[col["file"]]: r[col["isin"]] for r in stored[1]}, rows).items()):
                print(f"  {label}: {k:,}")
        if a.check:
            return
        if a.out is not None:
            _new_file(a.out, TABLE, INSERT, rows, INDEX)
            print(f"written {a.out}: {len(rows):,}")
            return
        if a.backup is not None and stored:
            cols, old = stored
            _new_file(a.backup, f"CREATE TABLE filings_isin ({', '.join(cols)})",
                      f"INSERT INTO filings_isin VALUES ({','.join('?' * len(cols))})", old)
            print(f"backup {a.backup}: {len(old):,}")
        rx.execute(TABLE)
        if "isin_at_date" not in {r[1] for r in rx.execute("PRAGMA table_info(filings_isin)")}:
            rx.execute("ALTER TABLE filings_isin ADD COLUMN isin_at_date TEXT")
        held = set(rx.execute(f"SELECT {COLUMNS} FROM filings_isin"))
        changed = [row for row in rows if row not in held]
        print(f"changed rows: {len(changed):,}")
        rx.executemany(INSERT, changed)
        rx.execute(INDEX)
        rx.commit()
        print("written filings_isin:", rx.execute("SELECT COUNT(*) FROM filings_isin").fetchone()[0])
    finally:
        rx.close()
        ei.close()


if __name__ == "__main__":
    main()
