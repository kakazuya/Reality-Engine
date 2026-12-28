"""Adjusted prices and total returns for the days since a fixed anchor, without a full price-file rebuild (T-266).

    python -B -m reality_engine.scripts.price_tail build
    python -B -m reality_engine.scripts.price_tail prices --from 2027-01-05 --to 2027-02-01 --out prices.csv

`build` runs the price file's own steps (build_truth_snapshot.build) in memory on the rows since `ANCHOR` minus a
look-back and writes a small side file of the days from `ANCHOR`. An adjustment factor only moves prices before its
ex-date, so for any window that starts on or after the anchor the ratios are the ones a full rebuild gives.
The live database is read only. The file carries `data_through`: the last session whose prices and corporate actions
the daily ingest has verified.
"""

import argparse
import csv
import datetime as dt
import json
import os
import sys
from pathlib import Path

import duckdb

from reality_engine import config as cfg
from reality_engine.scripts import daily_store
from reality_engine.research import freshness
from reality_engine.scripts import build_truth_snapshot as bts

ANCHOR = "2026-12-01"
LOOKBACK_DAYS = 200  # previous closes, late ex-dates and long gaps before the anchor
TAIL_PATH = cfg.DATA_DIR / "research" / "price_tail.duckdb"
INGEST_HOME = Path(os.environ.get("REALITY_DAILY_INGEST_HOME", r"D:\RealityEngine\controller\daily_ingest")) / "receipts-v1"
FEEDS = ("nse_full", "bse_equity", "corporate_actions", "nse_tri", "bse_benchmarks")
FIRST_RECEIPT = dt.date(2026, 12, 23)  # older sessions were loaded before the daily ingest wrote receipts
COLUMNS = ("exch", "entity_id", "date", "isin", "symbol", "segment", "open", "high", "low", "close", "volume",
           "value_inr", "cum_price_factor", "cum_div_factor", "adj_open", "adj_high", "adj_low", "adj_close",
           "tr_open", "tr_close")
BENCHMARKS = ("NIFTY 500", "NIFTY 50", "NIFTY MIDCAP 150", "NIFTY SMALLCAP 250", "BSE Sensex", "BSE 250 SmallCap")


def build_sessions(now: dt.datetime) -> list[dt.date]:
    # The evening writer needs today's close before readers start requiring it at 21:30.
    if now.time() >= dt.time(21):
        now = max(now, dt.datetime.combine(now.date(), freshness.PUBLISHED))
    return freshness.due_sessions(now)


def receipt_ok(home: Path, feed: str, day: dt.date) -> bool:
    try:
        receipt = json.loads((home / "receipts" / feed / f"{day}.json").read_bytes())
        return ((receipt["feed"], receipt["session"], receipt["checks"]) == (feed, str(day), "passed")
                and not daily_store.open_items(home, feed, day))
    except (OSError, KeyError, TypeError, ValueError):
        return False


def data_through(home: Path, now: dt.datetime, last_price: dt.date) -> tuple[dt.date, str]:
    """The last due session up to which every price and corporate-action receipt exists, and why it stops there."""
    good = min(last_price, FIRST_RECEIPT - dt.timedelta(days=1))
    for day in build_sessions(now):
        if day < FIRST_RECEIPT:
            continue
        missing = [f for f in FEEDS if not receipt_ok(home, f, day)]
        if day > last_price:
            missing.append("price rows")
        if missing:
            return good, f"{day}: missing {', '.join(missing)}"
        good = day
    return good, ""


def build(source_db: Path, out: Path, anchor: str = ANCHOR, home: Path | None = INGEST_HOME,
          now: dt.datetime | None = None) -> dict:
    """`home=None` (the comparison with a full rebuild) keeps every row and records no receipts."""
    now = now or dt.datetime.now()
    since = str(dt.date.fromisoformat(anchor) - dt.timedelta(days=LOOKBACK_DAYS))
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f"{out.name}.{os.getpid()}.tmp")
    info: dict = {"anchor": anchor}

    def export(con):
        last = con.execute("SELECT max(date) FROM px_daily").fetchone()[0]
        if last is None:
            raise RuntimeError("no price rows since the look-back day")
        through, why = (last, "") if home is None else data_through(home, now, last)
        if home is not None:
            held = {r[0] for r in con.execute("SELECT DISTINCT date FROM px_daily").fetchall()}
            for day in build_sessions(now):
                if max(anchor, str(FIRST_RECEIPT)) <= str(day) and day <= through and day not in held:
                    raise freshness.Stale(f"{day}: missing price rows")
        info.update(data_through=str(through), behind=why)
        con.execute(f"ATTACH '{tmp.as_posix()}' AS side")
        con.execute(f"CREATE TABLE side.px_daily AS SELECT {', '.join(COLUMNS)} FROM px_daily "
                    f"WHERE date >= DATE '{anchor}' AND date <= DATE '{through}' ORDER BY entity_id, date")
        con.execute(f"CREATE TABLE side.adj_factor AS SELECT * FROM adj_factor WHERE ex_date >= DATE '{anchor}'")
        con.execute(f"CREATE TABLE side.div_factor AS SELECT * FROM div_factor WHERE ex_date >= DATE '{anchor}'")
        con.execute(f"CREATE TABLE side.price_break AS SELECT * FROM price_break WHERE ex_date >= DATE '{anchor}'")
        con.execute(f"CREATE TABLE side.index_tri AS SELECT index_name, CAST(date AS DATE) date, tri FROM re.index_tri "
                    f"WHERE date >= '{anchor}' AND CAST(date AS DATE) <= DATE '{through}'")
        info["rows"] = con.execute("SELECT count(*) FROM side.px_daily").fetchone()[0]
        con.execute("CREATE TABLE side.meta AS SELECT ?::VARCHAR AS info", [json.dumps(info)])
        con.execute("DETACH side")

    tmp.unlink(missing_ok=True)
    try:
        bts.build(tmp, source_db, since=since, export=export)
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    return info


def read_info(path: Path = TAIL_PATH) -> dict:
    with duckdb.connect(str(path), read_only=True) as con:
        return json.loads(con.execute("SELECT info FROM meta").fetchone()[0])


def export_prices(path: Path, start: dt.date, end: dt.date, out: Path, ids: set[str] | None = None,
                  now: dt.datetime | None = None) -> int:
    """`date,id,close` for the forecast scorer: total-return closes (splits, bonuses, rights and dividends in them),
    on one basis for the whole file, plus the total-return benchmarks. Refuses a stale side file."""
    info = read_info(path)
    freshness.require_fresh("price side file", info["data_through"], now)
    if str(start) < info["anchor"]:
        raise ValueError(f"the side file starts {info['anchor']}")
    if str(end) > info["data_through"]:
        raise freshness.Stale(f"prices are held only through {info['data_through']}")
    with duckdb.connect(str(path), read_only=True) as con:
        rows = con.execute("SELECT date, isin, entity_id, tr_close FROM px_daily WHERE date BETWEEN ? AND ? "
                           "ORDER BY date, isin", [start, end]).fetchall()
        bench = con.execute("SELECT date, index_name, tri FROM index_tri WHERE date BETWEEN ? AND ? "
                            "AND index_name IN (SELECT unnest(?)) ORDER BY date, index_name",
                            [start, end, list(BENCHMARKS)]).fetchall()
        # a company keeps its id across a face-value change: every ISIN it had in the file names its closes
        other: dict = {}
        for entity, isin in con.execute("SELECT DISTINCT entity_id, isin FROM px_daily").fetchall():
            other.setdefault(entity, set()).add(isin)
    lines = []
    for day, _, entity, close in rows:
        for isin in sorted(other[entity]):
            if ids is None or isin in ids:
                lines.append((str(day), isin, repr(close)))
    lines += [(str(day), name, repr(tri)) for day, name, tri in bench]
    with Path(out).open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(("date", "id", "close"))
        writer.writerows(lines)
    return len(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="step", required=True)
    b = sub.add_parser("build")
    b.add_argument("--db", type=Path, default=cfg.DB_PATH)
    b.add_argument("--out", type=Path, default=TAIL_PATH)
    b.add_argument("--anchor", default=ANCHOR)
    p = sub.add_parser("prices")
    p.add_argument("--tail", type=Path, default=TAIL_PATH)
    p.add_argument("--from", dest="start", type=dt.date.fromisoformat, required=True)
    p.add_argument("--to", dest="end", type=dt.date.fromisoformat, required=True)
    p.add_argument("--ids", type=Path, help="one ISIN per line; default: every share")
    p.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.step == "build":
        info = build(args.db, args.out, args.anchor)
        print(json.dumps(info))
        return 1 if info["behind"] else 0  # written with its older date, and loud
    else:
        ids = set(args.ids.read_text(encoding="utf-8").split()) if args.ids else None
        print(export_prices(args.tail, args.start, args.end, args.out, ids), "lines", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
