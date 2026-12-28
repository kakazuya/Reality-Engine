"""Write the separate development file: nothing after the cut date is in it.

``python -m reality_engine.harness.cut_snapshot --until 2025-12-31``

Only the tables and columns the four cards need. A row is taken by its trade
date, or by its PROVEN publication time; a document without one is only
counted. The development runner knows this file and no other.
"""
import argparse
from collections import Counter
import csv
import gzip
import json
from pathlib import Path

import pandas as pd

from .data import ROOT, as_date, as_ist, file_sha256

OUT = Path("D:/RealityEngine/experiments/step5_20261226/step5_development.duckdb")
END = "2025-12-31"
# table: (columns, date column or None). Absent optional columns are skipped.
TRADE_TABLES = {
    "px_daily": (("date", "entity_id", "isin", "exch", "segment", "value_inr", "close", "adj_open",
                  "adj_high", "adj_low", "adj_close", "adj_volume", "deliverable_qty",
                  "delivery_pct", "cum_div_factor", "cum_price_factor", "tr_close"), "date"),
    "px_nse": (("date", "entity_id", "isin", "close"), "date"),
    "px_bse": (("date", "entity_id", "isin", "close"), "date"),
    "index_tri": (("index_name", "date", "tri", "method"), "date"),
    "tax_rules": (("rule", "value", "effective_from", "effective_to"), "effective_from"),
    "corporate_actions": (("isin", "action_type", "ex_date"), "ex_date"),
    "unexplained_jumps": (("entity_id", "date"), "date"),
    "circuit_hits": (("date", "symbol", "series", "high_low"), "date"),
    "price_bands": (("date", "symbol", "series", "band"), "date"),
}
# table: (columns, which rows count as proven publications)
DOCUMENT_TABLES = {
    "cc_docs": (("isin", "status", "known_at_utc", "known_at_precision"),
                "status='ok' AND known_at_precision='second'"),
    "ar_docs": (("isin", "status", "known_at_utc", "known_at_precision", "filed_at_source"),
                "status='done' AND filed_at_source IN ('bse_ar_api','bse_feed','bse_ar_filename_dmy') "
                "AND coalesce(known_at_precision,'unknown')<>'unknown'"),
    "results_filings": (("trading_isin", "status", "known_at_utc", "known_at_precision", "same_issuer"),
                        "status='ok' AND same_issuer=1 AND known_at_precision='second'"),
}


def _day(column):
    return f'try_cast(left(cast("{column}" AS VARCHAR),10) AS DATE)'


# Second family only.
RESULTS_FILING_EXTRA = ("file", "period_start", "period_end")
RESULTS_KEY = ("file", "taxonomy", "consolidated", "ProfitLossForPeriod", "RevenueFromOperations",
               "InterestEarned")
MEETINGS = ("symbol", "isin", "meeting_date", "purpose", "description", "known_at_utc",
            "known_at_precision")
RELEASE = ("entity_id", "isin", "period_end", "not_before", "public_by", "state", "known_at")


def release_rows(path, *, until):
    """Rows of the pinned release table whose whole evidence was public by ``until`` 23:59:59 IST."""
    limit = f"{as_date(until).isoformat()}T23:59:59+05:30"
    opener = gzip.open if str(path).endswith(".gz") else open
    kept, left = [], Counter()
    with opener(path, "rt", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            known = row.get("known_at") or ""
            if known and as_ist(known) <= as_ist(limit):
                kept.append({k: row.get(k) or None for k in RELEASE})
            elif not known:  # no proven time; a later one is simply not there
                left[row["period_end"][:4]] += 1
    return kept, left


def cut(source, out, *, until=END, price_breaks=None, release=None):
    """Cut ``source`` into ``out`` and return ``{table: rows}``. ``out`` must not exist."""
    import duckdb
    until = as_date(until).isoformat()
    source, out = Path(source), Path(out)
    if out.exists():
        raise ValueError(f"Refusing to overwrite {out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    counts = {}
    with duckdb.connect(str(out)) as con:
        con.execute("SET memory_limit='1500MB'")
        con.execute("SET threads=2")
        con.execute("SET preserve_insertion_order=false")
        quoted = str(source).replace("'", "''")
        con.execute(f"ATTACH '{quoted}' AS src (READ_ONLY)")
        have = {r[0] for r in con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_catalog='src'").fetchall()}

        def columns(table, wanted):
            found = {r[0] for r in con.execute(f'DESCRIBE src."{table}"').fetchall()}
            return [c for c in wanted if c in found]

        def copy(table, select, where):
            con.execute(f'CREATE TABLE "{table}" AS SELECT {select} FROM src."{table}" {where}')
            counts[table] = con.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]

        for table, (wanted, date_column) in TRADE_TABLES.items():
            cols = ", ".join(f'"{c}"' for c in columns(table, wanted))
            copy(table, cols, f"WHERE {_day(date_column)} <= DATE '{until}'")
        copy("symbol_isin_history",
             f"exchange, symbol, isin, cast(first_date AS VARCHAR) AS first_date, "
             f"cast(least({_day('last_date')}, DATE '{until}') AS VARCHAR) AS last_date",
             f"WHERE {_day('first_date')} <= DATE '{until}'")
        if "substrate_quarantine" in have:
            copy("substrate_quarantine", "isin", "")
        # 18:30 UTC is midnight in India.
        published = f"known_at_utc < TIMESTAMP '{until} 18:30:00'"
        con.execute("CREATE TABLE unproven_counts(source_table VARCHAR, year VARCHAR, n BIGINT)")
        for table, (wanted, proven) in DOCUMENT_TABLES.items():
            if release is not None and table == "results_filings":
                wanted = (*wanted, *columns(table, RESULTS_FILING_EXTRA))
            good = f"coalesce(({proven}) AND known_at_utc IS NOT NULL, false)"
            copy(table, ", ".join(wanted), f"WHERE {good} AND {published}")
            con.execute(f"""INSERT INTO unproven_counts
                SELECT '{table}', coalesce(cast(year(known_at_utc) AS VARCHAR), 'unknown'), count(*)
                FROM src.{table} WHERE NOT {good} AND (known_at_utc IS NULL OR {published})
                GROUP BY 2""")
        if release is not None:
            copy("results_key", ", ".join(f'"{c}"' for c in columns("results_key", RESULTS_KEY)),
                 "WHERE file IN (SELECT file FROM results_filings)")
            copy("results_facts", "file, concept, context, period_kind, value, unit",
                 "WHERE context='OneD' AND period_kind='quarter' AND concept IN "
                 "('ProfitLossForPeriod','RevenueFromOperations','InterestEarned') "
                 "AND file IN (SELECT file FROM results_filings)")
            copy("board_meetings", ", ".join(columns("board_meetings", MEETINGS)),
                 f"WHERE known_at_precision='second' AND {published}")
            rows, left = release_rows(release, until=until)
            con.execute(f"CREATE TABLE first_release({', '.join(c + ' VARCHAR' for c in RELEASE)})")
            if rows:
                frame = pd.DataFrame(rows, columns=list(RELEASE))
                con.register("release_frame", frame)
                con.execute("INSERT INTO first_release SELECT * FROM release_frame")
                con.unregister("release_frame")
            for year, n in sorted(left.items()):
                con.execute("INSERT INTO unproven_counts VALUES ('first_release', ?, ?)", [year, n])
            counts["first_release"] = len(rows)
        # Identifiers only: every ISIN the cut rows name, so that none depends
        # on a shared prefix for its company.
        copy("security_master", "isin, issuer",
             "WHERE isin IN (SELECT isin FROM px_daily UNION SELECT isin FROM symbol_isin_history "
             "UNION SELECT isin FROM cc_docs UNION SELECT isin FROM ar_docs "
             "UNION SELECT trading_isin FROM results_filings)")
        # Every day whose price factor the source built, recorded action or not.
        if "adj_factor" in have:
            copy("adj_factor", "entity_id, ex_date, kind, price_factor",
                 f"WHERE {_day('ex_date')} <= DATE '{until}'")
        con.execute("CREATE TABLE price_break_rows(entity_id VARCHAR, trade_date VARCHAR, "
                    "factor VARCHAR, kind VARCHAR)")
        if "price_break" in have:  # its factors are already in the prices: breaks only
            con.execute(f"""INSERT INTO price_break_rows
                SELECT entity_id, cast({_day('trade_date')} AS VARCHAR), NULL, 'break' FROM src.price_break
                WHERE lower(trim(kind))='break' AND {_day('trade_date')} <= DATE '{until}'""")
            counts["price_break_rows"] = con.execute("SELECT count(*) FROM price_break_rows").fetchone()[0]
        elif price_breaks is None:
            raise ValueError("No price breaks: neither a price_break table nor the named file")
        else:
            with Path(price_breaks).open("r", encoding="utf-8-sig", newline="") as fh:
                rows = [[r["entity_id"], r["trade_date"], r["factor"], r["kind"]]
                        for r in csv.DictReader(fh) if r["trade_date"].strip()[:10] <= until]
            if rows:
                con.executemany("INSERT INTO price_break_rows VALUES (?,?,?,?)", rows)
            counts["price_break_rows"] = len(rows)
        con.execute("DETACH src")
    return counts


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--until", default=END)
    parser.add_argument("--out", default=str(OUT))
    parser.add_argument("--inputs", default=str(ROOT / "tasks/backtests/STEP5_INPUTS.json"),
                        help="STEP5_INPUTS_F2.json (with a release table) writes the second family's file")
    args = parser.parse_args(argv)
    spec = json.loads(Path(args.inputs).read_text(encoding="utf-8"))
    source = Path(spec["full"]["path"])
    if not source.is_absolute():
        source = ROOT / source
    if not source.exists():  # a worktree holds no snapshot; take the main checkout's
        source = Path("C:/Users/user1/Downloads/Info_Diffusion_Model") / spec["full"]["path"]
    if file_sha256(source) != spec["full"]["sha256"]:
        raise ValueError(f"Full file differs from the named one: {source}")
    csv_path = Path(spec["price_breaks"]["path"]) if "price_breaks" in spec else None
    if csv_path is not None and file_sha256(csv_path) != spec["price_breaks"]["sha256"]:
        raise ValueError(f"Price-break file differs from the named one: {csv_path}")
    release = spec.get("release")
    if release and file_sha256(release["path"]) != release["sha256"]:
        raise ValueError(f"Release table differs from the named one: {release['path']}")
    counts = cut(source, args.out, until=args.until, price_breaks=csv_path,
                 release=release["path"] if release else None)
    print(json.dumps({"path": args.out, "sha256": file_sha256(args.out), "rows": counts}, indent=1))


if __name__ == "__main__":
    main()
