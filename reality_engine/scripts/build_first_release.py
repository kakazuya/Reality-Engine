"""Deterministic builder for the two-times release table (T-266).

Read-only over truth snapshot DuckDB + SQLite stores. Never reads prices or returns.
The command reads filings from the live results_xbrl.db, board meetings from the live database, and the days after
the snapshot from the price side file (price_tail.py); the snapshot gives only the slow parts (security master, older
sessions).
Outputs first_release.csv.gz (gzip mtime=0) and summary.json (sorted keys, no wall time).
"""
import argparse
from collections import Counter, defaultdict
from datetime import date, timedelta
import json
import os
from pathlib import Path
import re
import sys

import duckdb
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from reality_engine.db.readonly import connect_ro
from reality_engine.research import first_release as fr
from reality_engine.research import freshness

SNAPSHOT_DIR = ROOT / "reality_engine/data/snapshots"
DEFAULT_BSE_DB = ROOT / "reality_engine/data/bse_announcements.db"
DEFAULT_EQ_DB = ROOT / "reality_engine/data/equity_intelligence.db"
DEFAULT_RESULTS_DB = ROOT / "reality_engine/data/results_xbrl.db"
DEFAULT_TAIL = ROOT / "reality_engine/data/research/price_tail.duckdb"
LIQUID_FLOOR_INR = 100_000_000.0  # Rs 10 crore avg daily traded value (5 prior sessions)


def _load_resolver_and_symbols(kcon, econ):
    sm_rows = kcon.execute(
        "SELECT isin, issuer, coalesce(nse_symbol, bse_symbol), bse_code, first_trade, last_trade "
        "FROM security_master"
    ).fetchall()
    sih_rows = econ.execute(
        "SELECT exchange, symbol, isin, first_date, last_date FROM symbol_isin_history"
    ).fetchall()
    bci_rows = kcon.execute(
        "SELECT sc_code, isin, first_date, last_date FROM bse_code_isin"
    ).fetchall()
    resolver = fr.IsinResolver(sm_rows, sih_rows, bci_rows)
    latest_sym = {}
    for ent, sym in kcon.execute("SELECT entity_id, latest_symbol FROM entity").fetchall():
        if ent and sym:
            latest_sym[ent] = sym
    for _, ent, sym, _, _, _ in sm_rows:
        if ent and sym and ent not in latest_sym:
            latest_sym[ent] = sym
    return resolver, latest_sym


def _join_tail(kcon, tail_path):
    """Define `px`: the snapshot's days before the side file starts, and the side file's days."""
    columns = "entity_id, date, symbol, value_inr, volume"
    if not tail_path:
        kcon.execute(f"CREATE TEMP VIEW px AS SELECT {columns} FROM px_daily")
        return None
    kcon.execute(f"ATTACH '{Path(tail_path).as_posix()}' AS tail (READ_ONLY)")
    info = json.loads(kcon.execute("SELECT info FROM tail.meta").fetchone()[0])
    held = kcon.execute("SELECT max(date) FROM px_daily").fetchone()[0]
    if str(held) < info["anchor"]:
        raise RuntimeError(f"the price file ends {held}, before the side file starts {info['anchor']}")
    kcon.execute(f"CREATE TEMP VIEW px AS SELECT {columns} FROM px_daily WHERE date < DATE '{info['anchor']}' "
                 f"UNION ALL SELECT {columns} FROM tail.px_daily")
    return info


def _load_sessions(kcon):
    # Strictly non-price column: distinct session dates from px_daily (weekends included).
    session_dates = [
        r[0] for r in kcon.execute("SELECT DISTINCT date FROM px ORDER BY date").fetchall()
    ]
    return session_dates, fr.build_session_closes(session_dates), fr.build_session_opens(session_dates)


def _lookup_liquidity_and_symbol(kcon, keys, latest_sym):
    """Return {(entity_id, ref_date): (price_eligible, symbol)} via sorted numpy slices.

    Reads only entity_id, date, value_inr, volume, symbol — never price or return columns.
    Weekly floor: mean value_inr of the 5 sessions strictly before ref_date >= Rs 10 crore.
    """
    unique_keys = sorted({(e, d) for e, d in keys if e and d})
    out = {}
    if not unique_keys:
        return out
    df = kcon.execute(
        "SELECT entity_id, date, symbol, value_inr, volume FROM px "
        "WHERE date >= '2020-09-01' ORDER BY entity_id, date"
    ).fetchdf()
    ents = df["entity_id"].to_numpy()
    dates = df["date"].to_numpy(dtype="datetime64[D]")
    syms = df["symbol"].to_numpy()
    val = df["value_inr"].to_numpy(dtype=np.float64)
    vol = df["volume"].fillna(0).to_numpy(dtype=np.float64)
    clean = np.where((~np.isfinite(val)) | (val < 0) | ((vol == 0) & (val > 0)), np.nan, val)

    # Locate contiguous slice for each entity_id.
    slices = {}
    if len(ents) > 0:
        changes = np.flatnonzero(ents[1:] != ents[:-1]) + 1
        starts = np.concatenate(([0], changes))
        ends = np.concatenate((changes, [len(ents)]))
        for s, e in zip(starts, ends):
            slices[ents[s]] = (s, e)

    for ent, rd in unique_keys:
        sym = latest_sym.get(ent, "")
        rng = slices.get(ent)
        if rng is None:
            out[(ent, rd)] = (False, sym)
            continue
        s, e = rng
        edates = dates[s:e]
        target = np.datetime64(rd, "D")
        idx = int(np.searchsorted(edates, target, side="left"))
        if idx < len(edates) and edates[idx] == target and syms[s + idx]:
            sym = str(syms[s + idx])
        elif idx > 0 and syms[s + idx - 1]:
            sym = str(syms[s + idx - 1])
        if idx < 5:
            out[(ent, rd)] = (False, sym)
            continue
        win = clean[s + idx - 5: s + idx]
        elig = bool(np.all(np.isfinite(win)) and float(win.mean()) >= LIQUID_FLOOR_INR)
        out[(ent, rd)] = (elig, sym)
    return out


def _load_notices(kcon, bcon, resolver, stats):
    subs = sorted(fr.RESULT_SUBCATS | fr.OUTCOME_SUBCATS | fr.MEDIA_SUBCATS)
    never = sorted(fr.NEVER_LOOSE)
    words = "financial result|earnings|audited result|quarter ended|profit|ebitda|business update|operational update|provisional|sales|production|deposits|advances|disbursement"
    where = (
        f"(SUBCATNAME IN ({','.join('?' * len(subs))}) OR (coalesce(SUBCATNAME,'') NOT IN ({','.join('?' * len(never))}) "
        "AND regexp_matches(lower(coalesce(NEWSSUB,'') || ' ' || coalesce(HEADLINE,'')), ?)))"
    )
    cols = "NEWSID, SCRIP_CD, symbol, SUBCATNAME, NEWSSUB, HEADLINE, DissemDT"
    max_dt = kcon.execute("SELECT MAX(DissemDT) FROM bse_ann").fetchone()[0] or ""
    by_ent, seen, resolved = defaultdict(list), set(), {}

    def add(nid, code, sym, sub, subj, head, ts):
        if nid in seen:
            return
        seen.add(nid)
        key = (code, sym, str(ts or "")[:10])
        if key not in resolved:
            resolved[key] = resolver.resolve(scrip_code=code, symbol=sym, ref_date=key[2])
        ent, _, st = resolved[key]
        if st != "resolved" or not ent:
            stats[f"ann_{st}"] += 1
            return
        stats["ann_resolved"] += 1
        by_ent[ent].append({"row_id": nid, "subcat": sub, "subject": subj, "headline": head, "ts": ts})

    cur = kcon.execute(f"SELECT {cols} FROM bse_ann WHERE DissemDT >= '2021-01-01' AND {where}", [*subs, *never, words])
    while batch := cur.fetchmany(50000):
        for r in batch:
            add(*r)
    # Rows newer than the snapshot; SQLite has no regexp, so filter here.
    pat = re.compile(words)
    since = (date.fromisoformat(max_dt[:10]) - timedelta(days=7)).isoformat()  # indexed bound
    for r in bcon.execute(f"SELECT {cols} FROM ann WHERE DT_TM >= ? AND DissemDT > ?", [since, max_dt]):
        if r[3] in subs or (r[3] not in never and pat.search(f"{r[4] or ''} {r[5] or ''}".lower())):
            add(*r)
    return by_ent


def _load_filings_and_expected(kcon, resolver, stats, results=None, live=None):
    rf_by_ent, expected = defaultdict(list), defaultdict(dict)
    filings_sql = ("SELECT file, isin, symbol, scrip_code, period_end, board_meeting, broadcast_ts, dissem_ts "
                   "FROM {} WHERE period_end >= '2020-12-01' ORDER BY file")
    source, table = (kcon, "results_filings") if results is None else (results, "filings")
    query = filings_sql.format(table)
    if results is not None and results.execute("SELECT 1 FROM sqlite_master WHERE name='filings_isin'").fetchone():
        # The trading ISIN, not the filed one: a filing held with same_issuer=0 names another issuer.
        query = ("SELECT f.file, COALESCE(NULLIF(i.isin, ''), f.isin), f.symbol, f.scrip_code, f.period_end, "
                 "f.board_meeting, f.broadcast_ts, f.dissem_ts FROM filings f LEFT JOIN filings_isin i "
                 "ON i.file = f.file WHERE f.period_end >= '2020-12-01' ORDER BY f.file")
    for fid, isin, sym, code, pe, bm, b_ts, d_ts in source.execute(query).fetchall():
        ent, _, st = resolver.resolve(isin=isin, scrip_code=code, symbol=sym,
                                      ref_date=str(b_ts or d_ts or bm or pe or "")[:10])
        if st != "resolved" or not ent:
            stats[f"rf_{st}"] += 1
            continue
        stats["rf_resolved"] += 1
        rf_by_ent[ent].append({"row_id": fid, "period_end": pe, "board_meeting": bm,
                               "broadcast_ts": b_ts, "dissem_ts": d_ts})
    # The results calendar only says which quarters to expect; it is never release evidence.
    meetings_sql = ("SELECT isin, symbol, meeting_date, purpose, description FROM board_meetings "
                    "WHERE meeting_date >= '2021-01-01' AND lower(purpose) LIKE '%result%' "
                    "ORDER BY meeting_date, symbol, purpose, description")
    meetings = kcon.execute(meetings_sql).fetchall() if live is None else live.execute(meetings_sql).fetchall()
    for isin, sym, md, purpose, desc in meetings:
        d_md = fr._d(md)
        pe = fr.parse_period_end(f"{purpose or ''} | {desc or ''}")
        if not (d_md and pe and pe >= fr.START_PERIOD and pe < d_md):
            continue
        ent, _, st = resolver.resolve(isin=isin, symbol=sym, ref_date=d_md)
        if st == "resolved" and ent:
            expected[ent][pe] = d_md
    return rf_by_ent, expected


def _fill_gaps(rows):
    """A quarter between a company's first and last row is state none, not absent.

    Half-year filers (no June or December quarter anywhere) are filled with March and September only.
    """
    have = {r["period_end"] for r in rows}
    if len(have) < 2:
        return []
    months = (3, 6, 9, 12) if any(p.month in (6, 12) for p in have) else (3, 9)
    lo, hi = min(have), max(have)
    missing = [
        date(y, m, 30 if m in (6, 9) else 31)
        for y in range(lo.year, hi.year + 1) for m in months
    ]
    blank = {k: None for k in ("board_day", "not_before", "public_by", "early_update_at", "known_at")}
    text = {k: "" for k in ("not_before_source", "not_before_id", "public_by_source", "public_by_id", "day_state")}
    return [
        {**blank, **text, "entity_id": rows[0]["entity_id"], "isin": rows[0]["isin"], "period_end": pe, "state": "none"}
        for pe in missing if lo < pe < hi and pe not in have
    ]


def _coverage(rows):
    """Liquid company-quarters by year of quarter end: count per state and median width."""
    by_year = defaultdict(list)
    for r in rows:
        if r["price_eligible"] and 2021 <= r["period_end"].year <= 2026:
            by_year[str(r["period_end"].year)].append(r)
    by_year["all"] = [r for y in list(by_year) for r in by_year[y]]
    out = {}
    for year, rs in sorted(by_year.items()):
        c = Counter(r["state"] for r in rs)
        widths = sorted((r["public_by"] - r["not_before"]).total_seconds() / 3600 for r in rs if r["public_by"])
        out[year] = {
            "rows": len(rs), **{k: c.get(k, 0) for k in ("usable", "wide", "text_only", "none")},
            "usable_pct": round(100 * c.get("usable", 0) / len(rs), 1) if rs else 0.0,
            "median_width_hours": round(widths[len(widths) // 2], 2) if widths else None,
        }
    return out


def newest_snapshot(folder=SNAPSHOT_DIR):
    found = sorted(Path(folder).glob("truth_????-??-??.duckdb"))
    if not found:
        raise FileNotFoundError(f"no truth_YYYY-MM-DD.duckdb in {folder}")
    return found[-1]


def build(snapshot_path, bse_db_path, eq_db_path, out_dir, results_db_path=None, tail_path=None, filings_through=None):
    """With `results_db_path`, filings come from it and board meetings from `eq_db_path`, not from the snapshot."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    kcon = duckdb.connect(str(snapshot_path), read_only=True)
    kcon.execute("SET memory_limit='2GB'")
    bcon = connect_ro(str(bse_db_path))
    econ = connect_ro(str(eq_db_path))
    results = connect_ro(str(results_db_path)) if results_db_path else None

    def _log(msg):
        print(f"[build_first_release] {msg}", file=sys.stderr, flush=True)

    try:
        stats = Counter()
        resolver, latest_sym = _load_resolver_and_symbols(kcon, econ)
        tail = _join_tail(kcon, tail_path)
        session_dates, closes, opens = _load_sessions(kcon)
        _log(f"sessions {len(session_dates)}")
        notices = _load_notices(kcon, bcon, resolver, stats)
        _log(f"notices {stats['ann_resolved']}")
        filings, expected = _load_filings_and_expected(kcon, resolver, stats, results, econ if results else None)
        _log(f"filings {stats['rf_resolved']}")
        rows = []
        for ent in sorted(set(notices) | set(filings) | set(expected)):
            found = fr.resolve_entity(
                ent, resolver._active_isin(ent, None) or "", notices.pop(ent, []), filings.get(ent, []),
                expected.get(ent, {}), closes, resolver=resolver,
            )
            rows.extend(found + _fill_gaps(found))
        _log(f"rows {len(rows)}")
        keys = [
            (r["entity_id"], r["not_before"].date() if r["not_before"]
             else expected.get(r["entity_id"], {}).get(r["period_end"], r["period_end"]))
            for r in rows
        ]
        liq = _lookup_liquidity_and_symbol(kcon, keys, latest_sym)
        for r, key in zip(rows, keys):
            r["price_eligible"], r["symbol"] = liq.get(key, (False, latest_sym.get(key[0], "")))
            start = fr.reaction_start(r, closes)
            enter = fr.entry_open(r, opens)
            r["reaction_start"], r["entry_open"] = (start.date() if start else None), enter
        if not any(r["public_by"] for r in rows):
            raise RuntimeError("no release found in any row: the last good table is kept")
        fr.write_csv_gz(rows, out_dir / "first_release.csv.gz")
        summary = {
            "snapshot": Path(snapshot_path).name,
            # the older of the two inputs that move every day
            "data_through": min(filter(None, (tail["data_through"] if tail else str(max(session_dates)), filings_through))),
            "filings_through": filings_through,
            "total_rows": len(rows),
            "states": dict(sorted(Counter(r["state"] for r in rows).items())),
            "day_states": dict(sorted(Counter(r["day_state"] or "none" for r in rows).items())),
            "public_by_source": dict(sorted(Counter(r["public_by_source"] or "none" for r in rows).items())),
            "liquid_by_year": _coverage(rows),
            "resolve_stats": dict(sorted(stats.items())),
        }
        tmp = out_dir / f"summary.json.{os.getpid()}.tmp"
        tmp.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, out_dir / "summary.json")
        return summary
    finally:
        kcon.close()
        bcon.close()
        econ.close()
        if results:
            results.close()


def read_tail_through(path):
    with duckdb.connect(str(path), read_only=True) as con:
        return json.loads(con.execute("SELECT info FROM meta").fetchone()[0])["data_through"]


def parser():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--snapshot", help="default: the newest truth_*.duckdb")
    ap.add_argument("--bse-db", default=str(DEFAULT_BSE_DB))
    ap.add_argument("--eq-db", default=str(DEFAULT_EQ_DB))
    ap.add_argument("--results-db", default=str(DEFAULT_RESULTS_DB), help="'none': filings from the snapshot")
    ap.add_argument("--tail", default=str(DEFAULT_TAIL), help="price side file; 'none': the snapshot's days only")
    ap.add_argument("--out-dir", default=str(fr.TABLE_PATH.parent), help="default: the table everybody reads")
    return ap


def main(argv=None):
    args = parser().parse_args(argv)
    results = None if args.results_db == "none" else args.results_db
    tail = None if args.tail == "none" else args.tail
    if tail and not Path(tail).exists():
        raise FileNotFoundError(f"price side file absent: {tail}; build it: python -B -m reality_engine.scripts.price_tail build")
    if tail:
        freshness.require_fresh("price side file", read_tail_through(tail))
    through = None
    if results and Path(results) == DEFAULT_RESULTS_DB:
        # Live receipts are provided by january-path-r2. Never fall back to snapshot dates.
        from reality_engine.scripts import daily_results
        through = daily_results.data_through()
        freshness.require_fresh("results filings (daily_results)", through)
    summary = build(args.snapshot or newest_snapshot(), args.bse_db, args.eq_db, args.out_dir, results, tail, through)
    print(json.dumps({k: summary[k] for k in ("snapshot", "total_rows", "states", "day_states", "liquid_by_year")}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
