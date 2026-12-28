"""Repair NSE rows of symbol_isin_history / security_master from the exchange's own daily files (24 Dec 2026).

Evidence: the NSE bhavcopy zips of 2019 on under --raw (folders nse_cm, nse_cm_isin), each carrying the ISIN of the day;
mkt_nse_eq_daily fills a day no zip has. daily_price_delivery and px_nse ISINs were filled in by symbol: not evidence.
An unreadable zip stops the run. Nothing is inferred between observations.

The plan (--plan out.csv) holds, per history row:
  insert          a run of observed days no held row covers
  delete          a held row the exchange contradicts: inside its dates the symbol trades on another ISIN, or the ISIN
                  under another symbol and not this one
  insert (basis trimmed) the parts of that row that stay
  delete + insert (basis recount) a held row whose n_days is below the distinct days seen in the originals
Otherwise a held row keeps its dates (a gap in trading is not a contradiction): it says which ISIN the symbol stood for
from first_date to last_date, and n_days the days it was really seen trading. out.uncounted.csv lists rows not recounted.
Beside it: out.master.csv (companies to add), out.updates.csv (first_trade / last_trade / last_seen_nse to widen),
out.partly_paid.csv (IN9 lines, which trade under the share's symbol: applied only with --partly-paid, because a symbol
then has two ISINs on one day), out.uncovered.csv, out.conflicts.csv.

    python -m reality_engine.scripts.repair_symbol_isin_history --plan out.csv --raw DIR      # dry run (read only)
    python -m reality_engine.scripts.repair_symbol_isin_history --apply --plan out.csv --db PATH [--partly-paid]
    python -m reality_engine.scripts.repair_symbol_isin_history --undo  --plan out.csv --db PATH [--partly-paid]

--apply re-plans nothing: it makes exactly the changes in the plan files in one transaction and refuses the whole plan
if the database has moved on. --undo reverses exactly them.
"""
import argparse
import csv
import re
import sqlite3
import sys
from bisect import bisect_left, bisect_right
from datetime import date, datetime, timedelta
from pathlib import Path

from reality_engine import config as cfg
from reality_engine.db.readonly import connect_ro
from reality_engine.scripts.build_security_master import MASTER, nse_rows

START = "2019-01-01"
SERIES = ("EQ", "BE", "BZ", "SM", "ST")
EQ_ISIN = re.compile(r"INE[0-9A-Z]{4}01[0-9A-Z]{3}")
PARTLY_PAID = re.compile(r"IN9[0-9A-Z]{4}01[0-9A-Z]{3}")
HISTORY = ["exchange", "symbol", "isin", "first_date", "last_date", "n_days"]
ACTION = ["action", *HISTORY, "basis"]
UPDATED = ["first_trade", "last_trade", "last_seen_nse"]
UPDATES = ["isin", *(f"old_{c}" for c in UPDATED), *(f"new_{c}" for c in UPDATED)]


def observations(db, raws):
    """(shares, partly paid, seen, years). The first two are {symbol: {date: isin}} from own-ISIN rows from START on,
    one ISIN per symbol and day, share series first. `seen` is {(symbol, isin): {date}} over every day of the originals
    under the `raws` folders (any year), `years` the years they cover. The zips are read once."""
    seen, years = {}, set()

    def keep(rows, record):
        best = ({}, {})
        for day, symbol, series, isin in rows:
            kind = 0 if EQ_ISIN.fullmatch(isin or "") else 1 if PARTLY_PAID.fullmatch(isin or "") else None
            if not symbol or kind is None:
                continue
            day = sys.intern(day)
            if record:
                seen.setdefault((symbol, isin), set()).add(day)
                years.add(day[:4])
            if day >= START:
                held = best[kind].get((symbol, day))
                rank = (SERIES.index(series) if series in SERIES else len(SERIES), isin)
                if held is None or rank < held:
                    best[kind][(symbol, day)] = rank
        return best

    best = keep(db.execute("SELECT date, symbol, series, isin FROM mkt_nse_eq_daily WHERE date >= ?", (START,)), False)
    zipped = keep((r[:4] for raw in raws for r in nse_rows(raw)), True)
    out = ({}, {})
    for table, from_zip, days in zip(best, zipped, out):
        table.update(from_zip)          # the exchange's file wins over the loaded table for the days it has
        for (symbol, day), (_, isin) in table.items():
            days.setdefault(symbol, {})[day] = isin
    return *out, seen, years


def recount(rows, seen, years):
    """(changes, left): held rows whose n_days is below the distinct days seen in their span, as (row, new count), and
    the rows left alone with why. A one-day row is itself a sighting (the daily job's, after the last original). A span
    with a year that has no original is not recounted."""
    daily = {}
    for _, symbol, isin, first, last, _ in rows:
        if first == last:
            daily.setdefault((symbol, isin), set()).add(first)
    dates = {k: sorted(seen.get(k, set()) | daily.get(k, set())) for k in {(r[1], r[2]) for r in rows}}
    changes, left = [], []
    for row in rows:
        _, symbol, isin, first, last, held_n = row
        d = dates[(symbol, isin)]
        n = bisect_right(d, last) - bisect_left(d, first)
        missing = [str(y) for y in range(int(first[:4]), int(last[:4]) + 1) if str(y) not in years]
        if missing:
            left.append((symbol, isin, first, last, held_n, n, "no original for " + " ".join(missing)))
        elif n > (held_n or 0):
            changes.append((row, n))
        elif n < (held_n or 0):
            left.append((symbol, isin, first, last, held_n, n, "held count above days seen"))
    return changes, left


def _next(day, step=1):
    return (date.fromisoformat(day) + timedelta(days=step)).isoformat()


def observed_runs(obs, held):
    """History rows for evidenced days no held NSE row covers; conflicts where a held row names another ISIN."""
    rows, conflicts = [], []
    for symbol, days in sorted(obs.items()):
        intervals = held.get(symbol, [])
        run, clash = None, {}
        for day in sorted(days):
            isin = days[day]
            covering = {i for i, first, last in intervals if first <= day <= last}
            if covering:
                if isin not in covering:
                    c = clash.setdefault((isin, ",".join(sorted(covering))), [day, day, 0])
                    c[1], c[2] = day, c[2] + 1
                run = None
                continue
            if run and run[2] == isin and not any(run[4] < first and last < day for _, first, last in intervals):
                run[4], run[5] = day, run[5] + 1
            else:
                run = ["NSE", symbol, isin, day, day, 1]
                rows.append(run)
        conflicts += [(symbol, isin, other, *c) for (isin, other), c in clash.items()]
    return [dict(zip(HISTORY, r), basis="observed") for r in rows], conflicts


def trim_contradicted(obs, rows):
    """(delete, keep): held NSE rows the exchange contradicts, and the parts of them that stay."""
    by_isin = {}
    for symbol, days in obs.items():
        for day, isin in days.items():
            by_isin.setdefault(isin, []).append((day, symbol))
    for v in by_isin.values():
        v.sort()
    sorted_days = {s: sorted(d) for s, d in obs.items()}
    first_day = min((d[0] for d in sorted_days.values()), default=START)
    last_day = max((d[-1] for d in sorted_days.values()), default=START)
    delete, keep = [], []
    for row in rows:
        _, symbol, isin, first, last, held_n = row
        days, listed = obs.get(symbol, {}), sorted_days.get(symbol, [])
        inside = listed[bisect_left(listed, first):bisect_right(listed, last)]
        bad = {d for d in inside if days[d] != isin}
        traded = by_isin.get(isin, [])
        bad |= {d for d, s in traded[bisect_left(traded, (first,)):bisect_right(traded, (last, "\uffff"))]
                if s != symbol and d not in days}
        if not bad:
            continue
        delete.append(row)
        good = [d for d in inside if days[d] == isin]
        cuts = sorted(bad)
        for low, high in zip(["", *cuts], [*cuts, "9999"]):
            part = good[bisect_right(good, low):bisect_left(good, high)]
            before = first < first_day and low == ""          # dates older than the evidence are kept as held
            after = last > last_day and high == "9999"
            if not (part or before or after):
                continue
            start = first if low == "" and (before or first not in bad) else part[0] if part else _next(last_day)
            end = last if high == "9999" and (after or last not in bad) else part[-1] if part else _next(first_day, -1)
            n = len(part) + (max((held_n or 0) - len(good), 0) if before or after else 0)
            keep.append(dict(zip(HISTORY, ["NSE", symbol, isin, start, min(end, last), max(n, 1)]), basis="trimmed"))
    return delete, keep


def uncovered(db, spans):
    """Traded (symbol, year) rows from START on that have no ISIN after the plan, with why."""
    found = {}
    for symbol, day in db.execute(
            f"SELECT symbol, date FROM mkt_nse_full_daily WHERE date >= ? AND series IN ({','.join('?' * len(SERIES))})",
            (START, *SERIES)):
        if any(first <= day <= last for _, first, last in spans.get(symbol, ())):
            continue
        u = found.setdefault((symbol, day[:4]), [day, day, set()])
        u[0], u[1] = min(u[0], day), max(u[1], day)
        u[2].add(day)
    return [(s, y, u[0], u[1], len(u[2])) for (s, y), u in sorted(found.items())]


def master_plan(db, obs):
    """(companies to add, date widenings) of security_master from the observed days only."""
    held = {r[0]: r[1:] for r in db.execute(f"SELECT isin, {', '.join(UPDATED)} FROM security_master")}
    names = dict(db.execute("SELECT isin, company_name FROM master_companies"))
    found = {}
    for symbol, days in obs.items():
        for day, isin in days.items():
            m = found.setdefault(isin, [day, day, symbol])
            m[0] = min(m[0], day)
            if day >= m[1]:
                m[1], m[2] = day, symbol
    add, update = [], []
    for isin, (first, last, symbol) in sorted(found.items()):
        if isin not in held:
            add.append(dict.fromkeys(MASTER) | {
                "isin": isin, "issuer": isin[:7], "name": names.get(isin), "nse_symbol": symbol, "first_trade": first,
                "last_trade": last, "last_seen_nse": last, "in_master_companies": int(isin in names),
                "source": "nse_px+repair"})
            continue
        old = dict(zip(UPDATED, held[isin]))
        new = {"first_trade": min(filter(None, (old["first_trade"], first))),
               "last_trade": max(filter(None, (old["last_trade"], last))),
               "last_seen_nse": max(filter(None, (old["last_seen_nse"], last)))}
        if new != old:
            update.append({"isin": isin} | {f"old_{c}": old[c] for c in UPDATED} | {f"new_{c}": new[c] for c in UPDATED})
    return add, update


def _spans(rows):
    out = {}
    for _, symbol, isin, first, last, _ in rows:
        out.setdefault(symbol, []).append((isin, first, last))
    return out


def build_plan(db, raws):
    held = [tuple(r) for r in db.execute(f"SELECT {', '.join(HISTORY)} FROM symbol_isin_history WHERE exchange='NSE'")]
    shares = [r for r in held if EQ_ISIN.fullmatch(r[2])]
    obs, partly_obs, seen, years = observations(db, raws)
    delete, keep = trim_contradicted(obs, shares)
    staying = [r for r in shares if r not in set(delete)] + [tuple(r[c] for c in HISTORY) for r in keep]
    inserts, conflicts = observed_runs(obs, _spans(staying))
    history = [dict(zip(HISTORY, r), action="delete", basis="held") for r in delete]
    history += [r | {"action": "insert"} for r in keep + inserts]
    changes, left = recount([r for r in shares if r not in set(delete)], seen, years)
    for row, n in changes:
        history.append(dict(zip(HISTORY, row), action="delete", basis="recount"))
        history.append(dict(zip(HISTORY, (*row[:5], n)), action="insert", basis="recount"))
    after = staying + [tuple(r[c] for c in HISTORY) for r in inserts]
    pp_held = {}
    for _, symbol, isin, first, last, _ in held:
        if PARTLY_PAID.fullmatch(isin):
            pp_held.setdefault(symbol, []).append((isin, first, last))
    partly, _ = observed_runs(partly_obs, pp_held)
    add, update = master_plan(db, obs)
    return history, add, update, [r | {"action": "insert"} for r in partly], uncovered(db, _spans(after)), conflicts, left


def sidecar(plan: Path, name: str) -> Path:
    return plan.with_name(f"{plan.stem}.{name}.csv")


def write_csv(path: Path, header, rows):
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def read_plan(path: Path, columns):
    """Plan rows as tuples in `columns` order; blank -> NULL, the two integer columns back to int."""
    with path.open(newline="", encoding="utf-8") as f:
        return [tuple(None if r[c] == "" else int(r[c]) if c in ("n_days", "in_master_companies") else r[c]
                      for c in columns) for r in csv.DictReader(f)]


def change(db_path: Path, plan: Path, undo: bool, partly_paid: bool = False) -> str:
    """Make (or reverse) exactly the plan's changes in one transaction; any surprise rolls everything back."""
    history = read_plan(plan, ["action", *HISTORY])
    partly = read_plan(sidecar(plan, "partly_paid"), ["action", *HISTORY]) if partly_paid else []
    add, update = read_plan(sidecar(plan, "master"), MASTER), read_plan(sidecar(plan, "updates"), UPDATES)
    if not Path(db_path).is_file():
        raise SystemExit(f"no database at {db_path}")
    deletes = [r[1:] for r in history if r[0] == "delete"]
    inserts = [r[1:] for r in history if r[0] == "insert"]
    word = "undo" if undo else "apply"
    db = sqlite3.connect(db_path, timeout=600, isolation_level=None)

    def remove(table, columns, rows):
        same = " AND ".join(f"{c} IS ?" for c in columns)
        for row in rows:
            n = db.execute(f"DELETE FROM {table} WHERE {same}", row).rowcount
            if n != 1:
                raise SystemExit(f"{word} refused, nothing changed: {n} rows match {row[:4]} in {table}")

    def put(table, columns, rows, same_isin=None):
        for row in rows:
            if table == "symbol_isin_history" and not undo:
                ex, symbol, isin, first, last, _ = row
                extra = " AND isin=?" if same_isin else ""
                if db.execute("SELECT 1 FROM symbol_isin_history WHERE exchange=? AND symbol=? AND first_date<=? "
                              "AND last_date>=? AND substr(isin,1,3)=?" + extra,
                              (ex, symbol, last, first, isin[:3], *((isin,) if same_isin else ()))).fetchone():
                    raise SystemExit(f"apply refused, nothing changed: {symbol} {first}..{last} overlaps a held row; "
                                     f"plan again")
            try:
                db.execute(f"INSERT INTO {table} ({','.join(columns)}) VALUES ({','.join('?' * len(columns))})", row)
            except sqlite3.IntegrityError as e:
                raise SystemExit(f"{word} refused, nothing changed: {row[0]} already in {table} ({e}); plan again")

    def widen(rows, back):
        sets = ", ".join(f"{c}=?" for c in UPDATED)
        same = " AND ".join(f"{c} IS ?" for c in ["isin", *UPDATED])
        for isin, *values in rows:
            old, new = values[:3], values[3:]
            was, then = (new, old) if back else (old, new)
            if db.execute(f"UPDATE security_master SET {sets} WHERE {same}", (*then, isin, *was)).rowcount != 1:
                raise SystemExit(f"{word} refused, nothing changed: {isin} in security_master has moved on")

    try:
        db.execute("BEGIN IMMEDIATE")
        if not undo:
            remove("symbol_isin_history", HISTORY, deletes)
            put("symbol_isin_history", HISTORY, inserts)
            put("symbol_isin_history", HISTORY, [r[1:] for r in partly], same_isin=True)
            put("security_master", MASTER, add)
            widen(update, False)
        else:
            widen(update, True)
            remove("security_master", MASTER, add)
            remove("symbol_isin_history", HISTORY, [r[1:] for r in partly] + inserts)
            put("symbol_isin_history", HISTORY, deletes)
        db.execute("COMMIT")
    finally:
        if db.in_transaction:
            db.execute("ROLLBACK")
        db.close()
    return (f"{word}: history {len(deletes)} deleted, {len(inserts)} inserted, {len(partly)} partly paid; "
            f"security_master {len(add)} added, {len(update)} widened" + (" (reversed)" if undo else ""))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", type=Path, required=True)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--undo", action="store_true")
    ap.add_argument("--db", type=Path, help="required with --apply / --undo; dry run default: the live database")
    ap.add_argument("--raw", type=Path, action="append",
                    help="folder holding nse_cm / nse_cm_isin; repeatable (default: the configured raw_market)")
    ap.add_argument("--partly-paid", action="store_true", help="also apply / undo the IN9 rows")
    args = ap.parse_args(argv)
    if args.apply or args.undo:
        if args.db is None:
            ap.error("--apply and --undo need --db PATH")
        print(change(args.db, args.plan, args.undo, args.partly_paid), args.db)
        return 0
    db = connect_ro(args.db or cfg.DB_PATH, timeout_s=600)
    try:
        history, add, update, partly, missing, conflicts, left = build_plan(db, args.raw or [cfg.RAW_ROOT / "raw_market"])
    finally:
        db.close()
    write_csv(args.plan, ACTION, [[r[c] for c in ACTION] for r in history])
    write_csv(sidecar(args.plan, "partly_paid"), ACTION, [[r[c] for c in ACTION] for r in partly])
    write_csv(sidecar(args.plan, "master"), MASTER, [[r[c] for c in MASTER] for r in add])
    write_csv(sidecar(args.plan, "updates"), UPDATES, [[r[c] for c in UPDATES] for r in update])
    write_csv(sidecar(args.plan, "uncovered"), ["symbol", "year", "first_date", "last_date", "days"], missing)
    write_csv(sidecar(args.plan, "uncounted"),
              ["symbol", "isin", "first_date", "last_date", "n_days", "days_seen", "why"], left)
    write_csv(sidecar(args.plan, "conflicts"),
              ["symbol", "evidenced_isin", "held_isin", "first_date", "last_date", "days"], conflicts)
    print(f"DRY RUN, nothing written to the database ({datetime.now():%H:%M})")
    for action, basis in (("insert", "observed"), ("delete", "held"), ("insert", "trimmed"), ("insert", "recount")):
        rows = [r for r in history if r["action"] == action and r["basis"] == basis]
        print(f"{action} {basis}: {len(rows)} rows; by first year",
              {y: sum(r["first_date"][:4] == str(y) for r in rows) for y in range(2011, 2027)
               if any(r["first_date"][:4] == str(y) for r in rows)})
    print("n_days not recounted:", len(left))
    print(f"security_master: {len(add)} to add, {len(update)} to widen; partly paid rows: {len(partly)}")
    print("still without ISIN (symbols per year):",
          {y: sum(u[1] == str(y) for u in missing) for y in range(2019, 2027)})
    print(f"conflicts with held rows: {len(conflicts)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
