"""Before / after check of the WF-01 company match, on copies only (2026-12-08).

Before = a frozen snapshot as it is. After = what the current code gives for it. Live stores and the frozen snapshot are
read only. Everything is written into --out (a new folder, about 0.4 GB with --panels):

  filings_isin.db   the real resolver (--out) against the live identity tables
  overlay.duckdb    new symbol_isin_history, security_master, results_filings, results_key (trading_isin only), events and
                    isin_entity; every other table is a view of the frozen snapshot
  *.csv, report.json

The price layer is NOT rebuilt: px_daily is the frozen one in both. results_filings / results_key are the frozen rows
with trading_isin swapped, which is the one column the resolver feeds. events and isin_entity run the snapshot SQL.

    python -m reality_engine.scripts.verify_isin_match --data <reality_engine/data> --frozen <truth.duckdb> \
        --out <new folder> [--panels --v3 <forward_panel.parquet> --v4 <forward_panel.parquet>]
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from reality_engine.scripts import resolve_results_isin as rri
from reality_engine.scripts import snapshot_research_tables as srt

NEW_TABLES = {"symbol_isin_history", "security_master", "results_filings", "results_key", "events", "isin_entity"}
OLD_MAP = "SELECT isin, any_value(entity_id) AS entity_id FROM frozen.px_daily WHERE isin IS NOT NULL GROUP BY isin"


def _ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)


def open_overlay(out: Path, frozen: Path, read_only: bool = True) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(str(out / "overlay.duckdb"), read_only=read_only)
    con.execute("SET memory_limit='4GB'")
    con.execute("SET threads=2")
    con.execute(f"SET temp_directory='{(out / 'tmp').as_posix()}'")
    con.execute(f"ATTACH '{frozen.as_posix()}' AS frozen (READ_ONLY)")
    return con


def build_overlay(data: Path, frozen: Path, out: Path) -> dict:
    new_db = out / "filings_isin.db"
    rri.main(["--ei", str(data / "equity_intelligence.db"), "--results-db", str(data / "results_xbrl.db"),
              "--out", str(new_db)])
    con = open_overlay(out, frozen, read_only=False)
    ei, nf, rx = _ro(data / "equity_intelligence.db"), _ro(new_db), _ro(data / "results_xbrl.db")
    try:
        # the stored resolution must be the one inside the frozen snapshot, else "before" is not what we think
        stored = pd.read_sql("SELECT file, isin FROM filings_isin", rx)
        con.register("stored_df", stored)
        drift = con.execute("SELECT count(*) FROM frozen.results_filings f FULL JOIN stored_df s ON s.file = f.file "
                            "WHERE f.trading_isin IS DISTINCT FROM s.isin OR f.file IS NULL OR s.file IS NULL"
                            ).fetchone()[0]
        for table in ("symbol_isin_history", "security_master"):
            con.register("src_df", pd.read_sql(f"SELECT * FROM {table}", ei))
            con.execute(f"CREATE TABLE {table} AS SELECT * FROM src_df")
            con.unregister("src_df")
        con.register("new_df", pd.read_sql("SELECT * FROM filings_isin", nf))
        con.execute("CREATE TABLE new_isin AS SELECT * FROM new_df")
        con.execute("CREATE TABLE results_filings AS SELECT f.* REPLACE (n.isin AS trading_isin, n.method AS "
                    "trading_isin_method, n.same_issuer AS same_issuer) FROM frozen.results_filings f "
                    "LEFT JOIN new_isin n ON n.file = f.file ORDER BY trading_isin, period_end")
        con.execute("CREATE TABLE results_key AS SELECT k.* REPLACE (n.isin AS trading_isin) FROM frozen.results_key k "
                    "LEFT JOIN new_isin n ON n.file = k.file ORDER BY trading_isin, period_end")
        for (name,) in con.execute("SELECT table_name FROM information_schema.tables WHERE table_catalog = 'frozen' "
                                   "AND table_schema = 'main'").fetchall():
            if name not in NEW_TABLES:
                con.execute(f'CREATE VIEW "{name}" AS SELECT * FROM frozen.main."{name}"')
        srt.add_events(con)
        srt.add_isin_entity(con)
    finally:
        for db in (ei, nf, rx):
            db.close()
        con.close()
    return {"stored_filings_isin_rows_differing_from_frozen_snapshot": drift}


def _n(frame: pd.DataFrame) -> dict:
    col = "new_company" if frame["new_company"].notna().any() else "old_company"
    return {"filings": int(len(frame)), "companies": int(frame[col].nunique())}


def filings(con, out: Path) -> dict:
    f = con.execute(f"""
        WITH om AS ({OLD_MAP}), kf AS (SELECT file FROM frozen.results_key WHERE period_end >= '2016-01-01')
        SELECT o.file, o.symbol, o.company, o.period_end, o.isin AS filed_isin, o.trading_isin AS old_isin,
               a.entity_id AS old_company, n.trading_isin AS new_isin, b.entity_id AS new_company,
               x.isin_at_date, d.entity_id AS date_exact_company, x.method, x.same_issuer,
               o.file IN (SELECT file FROM kf) AS in_research_window
        FROM frozen.results_filings o
        JOIN results_filings n ON n.file = o.file
        JOIN new_isin x ON x.file = o.file
        LEFT JOIN om a ON a.isin = o.trading_isin
        LEFT JOIN isin_entity b ON b.isin = n.trading_isin
        LEFT JOIN om d ON d.isin = x.isin_at_date
        ORDER BY o.symbol, o.period_end, o.file""").df()
    lost = f[f["old_company"].notna() & f["new_company"].isna()]
    gained = f[f["old_company"].isna() & f["new_company"].notna()]
    moved = f[f["old_company"].notna() & f["new_company"].notna() & (f["old_company"] != f["new_company"])]
    rewritten = f[f["old_isin"].notna() & (f["old_isin"] != f["new_isin"])]
    for name, frame in (("lost", lost), ("gained", gained), ("moved", moved), ("isin_rewritten", rewritten)):
        frame.to_csv(out / f"filings_{name}.csv", index=False)

    rep = {"all_filings": int(len(f)), "research_window_filings": int(f["in_research_window"].sum())}
    for label, mask in (("all", np.ones(len(f), bool)), ("research_window", f["in_research_window"].to_numpy())):
        idx = f.index[mask]
        w = f.loc[idx]
        g = gained[gained.index.isin(idx)]
        was_old = w[w["old_company"].isna() & w["date_exact_company"].notna()]          # the 1,088 / 72 measure
        would_lose = w[w["old_company"].notna() & w["date_exact_company"].isna()]       # the 393 / 50 measure
        left = w[w["new_company"].isna()]
        extra = g[~g.index.isin(was_old.index)]
        rep[label] = {
            "linked_before": int(w["old_company"].notna().sum()), "linked_after": int(w["new_company"].notna().sum()),
            "LOST": int(len(lost[lost.index.isin(idx)])),
            "gained": _n(g), "moved_to_another_company": int(len(moved[moved.index.isin(idx)])),
            "rerun_without_the_fix_gains": {"filings": int(len(was_old)),
                                            "companies": int(was_old["date_exact_company"].nunique())},
            "of_those_also_gained_here": int(was_old.index.isin(g.index).sum()),
            "gained_here_beyond_those": {**_n(extra),
                                         "old_isin_stored_but_unpriced": int(extra["old_isin"].notna().sum()),
                                         "old_isin_null": int(extra["old_isin"].isna().sum())},
            "rerun_without_the_fix_loses": {"filings": int(len(would_lose)),
                                            "companies": int(would_lose["old_company"].nunique())},
            "of_those_kept_on_the_same_company": int((would_lose["new_company"] == would_lose["old_company"]).sum()),
            "still_unlinked": int(len(left)),
            "still_unlinked_no_isin": int(left["new_isin"].isna().sum()),
            "still_unlinked_company_has_no_price_rows": int(left["new_isin"].notna().sum()),
            "isin_string_rewritten": int(len(rewritten[rewritten.index.isin(idx)])),
        }
    rep["exact_company_join_only_lost"] = int(con.execute(f"""
        WITH om AS ({OLD_MAP})
        SELECT count(*) FROM frozen.results_filings o JOIN om a ON a.isin = o.trading_isin
        JOIN results_filings n ON n.file = o.file LEFT JOIN om b ON b.isin = n.trading_isin
        WHERE b.isin IS NULL""").fetchone()[0])

    moves = []
    for r in moved.itertuples():
        facts = con.execute(
            "SELECT r.file, f.symbol, r.trading_isin, r.PaidUpValueOfEquityShareCapital AS paid_up, "
            "r.FaceValueOfEquityShareCapital AS face FROM frozen.results_key r JOIN frozen.results_filings f "
            "ON f.file = r.file WHERE f.symbol = ? OR substr(r.trading_isin, 1, 7) = ?",
            [r.symbol, r.old_company]).df()
        mine = facts[facts["file"] == r.file]
        moves.append({
            "file": r.file, "symbol": r.symbol, "filing_company_name": r.company, "period_end": str(r.period_end),
            "filed_isin": r.filed_isin, "from_company": r.old_company, "to_company": r.new_company,
            "from_names": con.execute("SELECT list(DISTINCT name) FROM security_master WHERE issuer = ?",
                                      [r.old_company]).fetchone()[0],
            "to_names": con.execute("SELECT list(DISTINCT name) FROM security_master WHERE issuer = ?",
                                    [r.new_company]).fetchone()[0],
            "paid_up_face_this_filing": mine[["paid_up", "face"]].values.tolist(),
            "paid_up_same_symbol_other_filings": sorted(
                facts[(facts["symbol"] == r.symbol) & (facts["file"] != r.file)]["paid_up"].dropna().unique().tolist()),
            "paid_up_old_company_filings": sorted(
                facts[(facts["symbol"] != r.symbol)]["paid_up"].dropna().unique().tolist()),
        })
    rep["moves"] = moves

    names = con.execute("SELECT issuer, list(DISTINCT name ORDER BY name) AS names FROM security_master "
                        "WHERE name IS NOT NULL GROUP BY 1").df()
    links = (gained.assign(filed_issuer_matches=gained["filed_isin"].fillna("").str[:7].eq(gained["new_company"]),
                           filed_isin_blank=gained["filed_isin"].fillna("").eq(""))
             .groupby(["new_company", "symbol"], as_index=False)
             .agg(filings=("file", "size"), filing_names=("company", lambda s: " | ".join(sorted(set(map(str, s))))),
                  filed_isins=("filed_isin", lambda s: " ".join(sorted(set(map(str, s))))),
                  filed_issuer_matches=("filed_issuer_matches", "sum"), filed_isin_blank=("filed_isin_blank", "sum")))
    links = links.merge(names, left_on="new_company", right_on="issuer", how="left").drop(columns="issuer")
    links.to_csv(out / "new_links_by_company.csv", index=False)
    conflict = gained[gained["filed_isin"].fillna("").ne("")
                      & gained["filed_isin"].fillna("").str[:7].ne(gained["new_company"])]
    rep["gained_where_filed_isin_names_another_issuer"] = (
        conflict.groupby(["symbol", "company", "filed_isin", "new_company"]).size().reset_index(name="filings")
        .to_dict("records"))
    rep["gained_with_blank_filed_isin"] = int(gained["filed_isin"].fillna("").eq("").sum())
    return rep


def events(con, out: Path) -> dict:
    for name, table, mapping in (("ev_old", "frozen.events", f"({OLD_MAP})"), ("ev_new", "events", "isin_entity")):
        con.execute(f"""CREATE OR REPLACE TEMP TABLE {name} AS
            SELECT hash(e.kind, e.source_ref, e.known_at_utc, e.summary) AS k, any_value(e.kind) AS kind,
                   any_value(e.source_ref) AS source_ref, any_value(e.summary) AS summary, count(*) AS n,
                   count(e.isin) AS n_isin, count(m.entity_id) AS n_linked,
                   coalesce(list(DISTINCT m.entity_id) FILTER (WHERE m.entity_id IS NOT NULL), []) AS companies
              FROM {table} e LEFT JOIN {mapping} m ON m.isin = e.isin GROUP BY 1""")
    con.execute("""CREATE OR REPLACE TEMP TABLE ev_cmp AS
        SELECT coalesce(o.kind, n.kind) AS kind, coalesce(o.source_ref, n.source_ref) AS source_ref,
               coalesce(o.summary, n.summary) AS summary, o.companies AS old_companies, n.companies AS new_companies,
               coalesce(o.n, 0) AS rows_old, coalesce(n.n, 0) AS rows_new,
               coalesce(o.n_isin, 0) AS isin_old, coalesce(n.n_isin, 0) AS isin_new,
               coalesce(o.n_linked, 0) AS linked_old, coalesce(n.n_linked, 0) AS linked_new,
               coalesce(n.n_linked, 0) > 0 AND len(list_filter(coalesce(o.companies, []),
                   x -> NOT list_contains(n.companies, x))) > 0 AS moved
          FROM ev_old o FULL JOIN ev_new n ON n.k = o.k""")
    table = con.execute("""
        SELECT kind, sum(rows_old) rows_before, sum(rows_new) rows_after, sum(isin_old) isin_before,
               sum(isin_new) isin_after, sum(linked_old) linked_before, sum(linked_new) linked_after,
               sum(greatest(isin_old - isin_new, 0)) lost_isin, sum(greatest(linked_old - linked_new, 0)) LOST,
               sum(greatest(linked_new - linked_old, 0)) gained, count(*) FILTER (WHERE moved) moved
          FROM ev_cmp GROUP BY kind ORDER BY kind""").df()
    table.to_csv(out / "events_by_kind.csv", index=False)
    con.execute("SELECT * FROM ev_cmp WHERE linked_old > linked_new OR moved ORDER BY kind, source_ref"
                ).df().to_csv(out / "events_lost_or_moved.csv", index=False)
    companies = con.execute(f"""
        WITH b AS (SELECT DISTINCT e.kind, m.entity_id FROM frozen.events e JOIN ({OLD_MAP}) m ON m.isin = e.isin),
             a AS (SELECT DISTINCT e.kind, m.entity_id FROM events e JOIN isin_entity m ON m.isin = e.isin)
        SELECT b.kind, count(*) FILTER (WHERE a.entity_id IS NULL) AS companies_lost
          FROM b LEFT JOIN a USING (kind, entity_id) GROUP BY 1""").df()
    gained = con.execute(f"""
        WITH b AS (SELECT DISTINCT e.kind, m.entity_id FROM frozen.events e JOIN ({OLD_MAP}) m ON m.isin = e.isin),
             a AS (SELECT DISTINCT e.kind, m.entity_id FROM events e JOIN isin_entity m ON m.isin = e.isin)
        SELECT a.kind, count(*) FILTER (WHERE b.entity_id IS NULL) AS companies_gained
          FROM a LEFT JOIN b USING (kind, entity_id) GROUP BY 1""").df()
    table = table.merge(companies, on="kind", how="left").merge(gained, on="kind", how="left")
    moved = con.execute("SELECT kind, source_ref, summary, old_companies, new_companies, rows_old FROM ev_cmp "
                        "WHERE moved ORDER BY kind, source_ref").df()
    pairs = {}
    for r in moved.itertuples():
        key = f"{r.kind}: {','.join(r.old_companies)} -> {','.join(r.new_companies)}"
        pairs[key] = pairs.get(key, 0) + 1
    return {"by_kind": json.loads(table.to_json(orient="records")), "moved_company_pairs": pairs}


def panel_filings(con, out: Path, panels: dict[str, Path]) -> dict:
    """Filing links of the companies in the stored panels, before and after."""
    f = pd.concat([pd.read_csv(out / f"filings_{n}.csv") for n in ("lost", "gained", "moved")])
    before = con.execute(f"SELECT m.entity_id, count(*) n FROM frozen.results_key k JOIN ({OLD_MAP}) m "
                         "ON m.isin = k.trading_isin WHERE k.period_end >= '2016-01-01' GROUP BY 1").df()
    after = con.execute("SELECT m.entity_id, count(*) n FROM results_key k JOIN isin_entity m ON m.isin = k.trading_isin "
                        "WHERE k.period_end >= '2016-01-01' GROUP BY 1").df()
    counts = before.merge(after, on="entity_id", how="outer", suffixes=("_before", "_after")).fillna(0)
    rep = {}
    for label, path in panels.items():
        panel = pd.read_parquet(path, columns=["entity_id"])
        names = set(panel["entity_id"])
        mine = counts[counts["entity_id"].isin(names)]
        gained = f[f["new_company"].isin(names) & f["old_company"].isna() & f["in_research_window"]]
        rep[label] = {
            "rows": int(len(panel)), "companies": len(names),
            "companies_with_fewer_filings_after": int((mine["n_after"] < mine["n_before"]).sum()),
            "companies_with_more_filings_after": int((mine["n_after"] > mine["n_before"]).sum()),
            "companies_with_none_before_some_after": int(((mine["n_before"] == 0) & (mine["n_after"] > 0)).sum()),
            "filings_gained": int(len(gained)),
        }
    return rep


def compare_panels(before: pd.DataFrame, after: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(per-column counts, every cell that had a value before and has none after)."""
    keys = ["date", "entity_id"]
    m = before.merge(after, on=keys, how="inner", suffixes=("_b", "_a"))
    stats, lost = [], []
    for col in before.columns:
        if col in keys or col not in after.columns:
            continue
        b, a = m[f"{col}_b"], m[f"{col}_a"]
        gone = b.notna() & a.isna()
        both = b.notna() & a.notna()
        if pd.api.types.is_numeric_dtype(b) and not pd.api.types.is_bool_dtype(b):
            x, y = b[both].astype(float), a[both].astype(float)
            differs = int((~np.isclose(x, y, rtol=1e-9, atol=1e-12, equal_nan=True)).sum())
        else:
            differs = int((b[both].astype(str) != a[both].astype(str)).sum())
        stats.append({"column": col, "had_value": int(b.notna().sum()), "lost": int(gone.sum()),
                      "gained": int((b.isna() & a.notna()).sum()), "changed": differs})
        if gone.any():
            lost.append(m.loc[gone, keys].assign(column=col, value_before=b[gone].astype(str)))
    cells = pd.concat(lost, ignore_index=True) if lost else pd.DataFrame(columns=[*keys, "column", "value_before"])
    return pd.DataFrame(stats), cells


def panels(frozen: Path, out: Path, stored: dict[str, Path], workers: int) -> dict:
    from reality_engine.research import factor_weights as fw
    from reality_engine.research import forward_fundamentals_store as ffs

    built = {}
    for label in ("before", "after"):
        if label == "before":
            con = fw.connect(frozen, memory_limit="4GB", threads=2)
            con.execute(f"SET temp_directory='{(out / 'tmp').as_posix()}'")
        else:
            con = open_overlay(out, frozen)
        try:
            panel, _ = ffs.assemble(con, ffs.PANEL_START, ffs.PANEL_END, workers)
        finally:
            con.close()
        ffs.write_panel(panel, out / f"panel_{label}.parquet")
        built[label] = pd.read_parquet(out / f"panel_{label}.parquet")
    before, after = built["before"], built["after"]
    stats, lost = compare_panels(before, after)
    stats.to_csv(out / "panel_columns.csv", index=False)
    lost.to_csv(out / "panel_cells_lost.csv", index=False)
    key = lambda p: set(zip(p["date"], p["entity_id"]))
    inputs = [c for c in stats["column"] if not c.startswith(("_", "est_", "fwd_", "pct_", "known_", "ret_"))]
    rep = {"code_version": ffs.VERSION, "rows_before": len(before), "rows_after": len(after),
           "rows_only_before": len(key(before) - key(after)), "rows_only_after": len(key(after) - key(before)),
           "companies_before": int(before["entity_id"].nunique()), "companies_after": int(after["entity_id"].nunique()),
           "cells_lost": int(stats["lost"].sum()), "cells_gained": int(stats["gained"].sum()),
           "cells_changed": int(stats["changed"].sum()),
           "columns_with_lost_cells": stats[stats["lost"] > 0].to_dict("records"),
           "input_columns": stats[stats["column"].isin(inputs) & ((stats["lost"] + stats["gained"] + stats["changed"]) > 0)]
           .to_dict("records"),
           "companies_losing_any_cell": int(lost["entity_id"].nunique())}
    for label, path in stored.items():
        old = pd.read_parquet(path)
        rep[f"stored_{label}"] = {
            "companies": int(old["entity_id"].nunique()),
            "companies_missing_after": len(set(old["entity_id"]) - set(after["entity_id"])),
            "rows_missing_after": len(key(old) - key(after)),
        }
        s, _ = compare_panels(old, before)
        rep[f"stored_{label}"]["current_code_on_frozen_vs_stored_cells_changed_lost_gained"] = [
            int(s["changed"].sum()), int(s["lost"].sum()), int(s["gained"].sum())]
    return rep


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--frozen", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--v3", type=Path)
    ap.add_argument("--v4", type=Path)
    ap.add_argument("--panels", action="store_true", help="also rebuild the forward panel before and after")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--reuse", action="store_true", help="keep an overlay already built in --out")
    a = ap.parse_args(argv)
    if a.out.resolve() == a.frozen.parent.resolve() or a.out.resolve() == a.data.resolve():
        ap.error("--out must be a scratch folder")
    a.out.mkdir(parents=True, exist_ok=True)
    stored = {label: p for label, p in (("v3", a.v3), ("v4", a.v4)) if p}
    path = a.out / "report.json"
    report = json.loads(path.read_text(encoding="utf-8")) if a.reuse and path.exists() else {}
    if not (a.reuse and (a.out / "overlay.duckdb").exists()):
        report["setup"] = build_overlay(a.data, a.frozen, a.out)

    def save():
        path.write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")

    con = open_overlay(a.out, a.frozen)
    try:
        report["filings"] = filings(con, a.out)
        report["events"] = events(con, a.out)
        report["panel_company_filings"] = panel_filings(con, a.out, stored)
    finally:
        con.close()
    save()
    print(json.dumps(report, indent=1, default=str))
    if a.panels:
        report["panels"] = panels(a.frozen, a.out, stored, a.workers)
        save()
        print(json.dumps(report["panels"], indent=1, default=str))


if __name__ == "__main__":
    main()
