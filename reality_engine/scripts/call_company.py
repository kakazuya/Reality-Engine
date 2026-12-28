"""Build the immutable call-company sidecar. Only this offline step needs DuckDB."""
import argparse
import csv
import datetime as dt
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from reality_engine.scripts.call_turns import connect_ro


def documents(store, filings=None):
    with closing(connect_ro(store)) as db:
        if filings:
            with open(filings, encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
        elif db.execute("SELECT 1 FROM sqlite_master WHERE name='filings'").fetchone():
            rows = db.execute("SELECT doc_hash,isin,filed_at,sure FROM filings")
        else:
            rows = ()
        by_hash = defaultdict(set)
        for r in rows:
            by_hash[r["doc_hash"]].add((r["isin"], r["filed_at"], str(r["sure"])))
        for h, sym, day in db.execute("SELECT doc_hash,symbol,call_date_iso FROM documents"):
            matches = by_hash[h]
            if len(matches) > 1:
                yield h, sym, day, None, None, "conflict"
            else:
                yield h, sym, day, *next(iter(matches), (None, None, None))


def _date(value):
    try:
        return dt.date.fromisoformat((value or "")[:10]).isoformat()
    except ValueError:
        return None


def _decide(row, isins, symbols):
    _, sym, day, isin, filed, sure = row
    if sure == "conflict":
        return None, "conflicting filings"
    owners = isins.get((isin or "").strip().upper(), set())
    if len(owners) > 1:
        return None, "conflicting ISIN owners"
    date = _date(filed) or _date(day)
    spans = symbols.get((sym or "").strip().upper(), ())
    dated = {sid for sid, lo, hi in spans if date and (lo or hi)
             and (not lo or lo <= date) and (not hi or date <= hi)}
    if len(dated) > 1 or (dated and owners and dated != owners):
        return None, "conflicting dated owners"
    if isin and sure == "1":
        if not owners:
            return None, "unknown filing ISIN"
        return next(iter(owners)), "filing ISIN"
    if not date:
        return None, "no filing or call date"
    if not spans:
        return None, "unknown symbol"
    if not dated:
        return None, "no dated symbol match"
    return next(iter(dated)), "dated symbol"


def master_aliases(master, isins):
    """Current symbol, company name and dated symbol history, resolved by ISIN."""
    out = set()

    def owner(isin):
        owners = isins.get((isin or "").strip().upper(), set())
        return next(iter(owners)) if len(owners) == 1 else None

    with closing(connect_ro(master)) as db:
        for r in db.execute("SELECT isin,nse_symbol,company_name FROM master_companies"):
            sid = owner(r["isin"])
            for kind, value in (("symbol_today", r["nse_symbol"]), ("master_name", r["company_name"])):
                if sid and value:
                    out.add((sid, kind, value, None, None))
        history = db.execute("SELECT exchange,symbol,isin,first_date,last_date "
                             "FROM symbol_isin_history").fetchall()
    newest = _date(max((r["last_date"] or "" for r in history), default=""))
    # A ticker seen in the last ten days of the history is still in use.
    open_from = (dt.date.fromisoformat(newest) - dt.timedelta(days=10)).isoformat() if newest else None
    for r in history:
        sid = owner(r["isin"])
        if sid and r["symbol"]:
            last = r["last_date"]
            out.add((sid, "nse_symbol" if r["exchange"] == "NSE" else "bse_code", r["symbol"],
                     r["first_date"], None if open_from and last and last >= open_from else last))
    return out


def printed_names(store):
    with closing(connect_ro(store)) as db:
        return {r["doc_hash"]: r["company_printed"] for r in
                db.execute("SELECT doc_hash,company_printed FROM documents")}


def printed_aliases(printed, decisions):
    """A printed name is an alias only where all its sure calls have one owner."""
    owners = defaultdict(set)
    for doc, sid, _name, _method, sure in decisions:
        name = " ".join((printed.get(doc) or "").split())
        if sure and name and not name.lower().startswith("unknown"):
            owners[name.casefold()].add((sid, name))
    return {(sid, "printed", name, None, None)
            for found in owners.values() if len({s for s, _ in found}) == 1
            for sid, name in found}


def build(rows, identity, output, master=None, printed=None):
    import duckdb
    with closing(duckdb.connect(str(identity), read_only=True)) as source:
        securities = source.execute(
            "SELECT security_id,name_current,isin_current,nse_symbol_current FROM security").fetchall()
        aliases = set(source.execute(
            "SELECT security_id,attr,value,CAST(valid_from AS VARCHAR),CAST(valid_to AS VARCHAR) "
            "FROM security_name WHERE value IS NOT NULL AND security_id IS NOT NULL").fetchall())
    names = {}
    for sid, name, isin, sym in securities:
        names[sid] = name
        for kind, value in (("name", name), ("isin", isin), ("nse_symbol", sym)):
            if value:
                aliases.add((sid, kind, value, None, None))
    isins, symbols = defaultdict(set), defaultdict(list)
    for sid, kind, value, lo, hi in aliases:
        key = value.strip().upper()
        if kind == "isin":
            isins[key].add(sid)
        elif kind in ("nse_symbol", "bse_code"):
            symbols[key].append((sid, lo, hi))
    decisions = []
    for row in rows:
        sid, reason = _decide(row, isins, symbols)
        if sid and not names.get(sid):
            sid, reason = None, "missing current name"
        decisions.append((row[0], sid, names.get(sid), reason, int(bool(sid))))
    # Added after the document decisions: these aliases never assign a call.
    if master:
        aliases |= master_aliases(master, isins)
    if printed:
        aliases |= printed_aliases(printed, decisions)
    # Never replace an existing sidecar. Publish only after a complete transaction.
    path = Path(output)
    tmp = path.with_name(path.name + ".building")
    if path.exists():
        raise FileExistsError(path)
    tmp.touch(exist_ok=False)
    with closing(sqlite3.connect(tmp)) as db:
        db.execute("PRAGMA journal_mode=OFF")
        db.execute("PRAGMA synchronous=OFF")
        db.execute("CREATE TABLE call_company(doc_hash TEXT PRIMARY KEY NOT NULL, company_id TEXT,"
                   "name_today TEXT, method TEXT NOT NULL, sure INTEGER NOT NULL) WITHOUT ROWID")
        db.execute("CREATE TABLE alias(company_id TEXT, kind TEXT, value TEXT COLLATE NOCASE,"
                   "valid_from TEXT, valid_to TEXT, name_today TEXT)")
        db.executemany("INSERT INTO call_company VALUES (?,?,?,?,?)", sorted(decisions))
        db.executemany("INSERT INTO alias VALUES (?,?,?,?,?,?)",
                       ((*a, names.get(a[0])) for a in sorted(aliases, key=str)))
        db.execute("CREATE INDEX owner ON call_company(company_id,doc_hash)")
        db.execute("CREATE INDEX lookup ON alias(value)")
        db.execute("CREATE INDEX by_company ON alias(company_id)")
        db.commit()
    tmp.rename(path)
    return Counter(r[3] for r in decisions)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("store")
    parser.add_argument("identity")
    parser.add_argument("output")
    parser.add_argument("--filings")
    parser.add_argument("--master", help="equity_intelligence.db: symbols, names, symbol history")
    args = parser.parse_args()
    print(build(documents(args.store, args.filings), args.identity, args.output,
                master=args.master, printed=printed_names(args.store)))
