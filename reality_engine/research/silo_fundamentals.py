"""Silo B (W1, T-270): fundamentals / reporting-basis snapshot tables.

Builds ONE new DuckDB file owning only Silo B tables -- results_key, results_facts,
results_filings, ar_docs, ar_facts, deck_sources, deck_pages, deck_facts,
deck_chart_trends, share_counts_clean, freshness and build_run -- from a source
truth snapshot (read-only). Existing table/column names are kept; columns are only
added. Every row carries run_id and a source (src_doc/src_page or src_row).

    python -m reality_engine.research.silo_fundamentals --silo fundamentals \
        --out D:/RealityEngine/rebuild_2026-12/fundamentals_2026-12-09/silo.duckdb \
        [--snapshot <truth.duckdb>] [--limit-entities N]

Phase 1 (no full build): --limit-entities proves the transform end to end on a slice.
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from reality_engine.research import factor_weights as fw
from reality_engine.research import forward_fundamentals_store as ffs
from reality_engine.research.build_run import BuildRun
from reality_engine.scripts.snapshot_research_tables import MACROS, add_freshness

SILO_NAME = "fundamentals"
OWNED_TABLES = ["results_key", "results_facts", "results_filings", "ar_docs", "ar_facts",
                "deck_sources", "deck_pages", "deck_facts", "deck_chart_trends",
                "share_counts_clean"]
SYNTHETIC_FILTER = ("coalesce({col},'') NOT LIKE 'INE_AUTO%' AND coalesce({col},'') NOT LIKE 'PHASE5%' "
                    "AND coalesce({col},'') NOT LIKE 'DEMO%'")
UNIT_MULT = {"crore": 1e7, "lakh": 1e5, "million": 1e6, "billion": 1e9, "thousand": 1e3, "INR": 1.0}


def unit_norm_py(u) -> tuple[str | None, float | None]:
    """Canonical (unit_norm, scale_mult) for one raw unit string; mirrors the SQL macro."""
    if u is None:
        return None, None
    s = str(u).strip().lower()
    if s in ("", "-"):
        return None, None
    if "crore" in s or re.search(r"\bcrs?\b", s):
        name = "crore"
    elif "lakh" in s or re.search(r"\blacs?\b", s):
        name = "lakh"
    elif "million" in s or re.search(r"\b(mn|mln|mio|mm)\b", s):
        name = "million"
    elif "billion" in s or re.search(r"\bbn\b", s):
        name = "billion"
    elif "thousand" in s or "000" in s:
        name = "thousand"
    elif "%" in s:
        name = "percent"
    elif "share" in s:
        name = "shares"
    elif "pure" in s:
        name = "pure"
    elif re.search(r"rs|inr|rupee", s):
        name = "INR"
    else:
        name = "other"
    return name, UNIT_MULT.get(name)


def basis_norm_py(b) -> str | None:
    if b is None:
        return None
    s = str(b).strip().lower()
    if s.startswith("consolida"):
        return "consolidated"
    if s.startswith("standalone") or s in ("", "-"):
        return "standalone"
    return "other"


def period_norm_py(p) -> str | None:
    if p is None:
        return None
    s = str(p).strip()
    if not s:
        return None
    m = re.search(r"\d{4}\s*[-–/]\s*\d{2,4}", s) or re.search(r"\d{2}\s*[-–/]\s*\d{4}", s)
    if m:
        return m.group(0)
    m = re.search(r"(?i)fy\s*'?\s*(20)?\d{2,4}", s)
    return m.group(0).upper() if m else s


def audited_norm_py(v):
    s = str(v or "").strip().lower()
    if "unaudit" in s or s.startswith("un-audit"):
        return "Unaudited"
    if s == "audited":
        return "Audited"
    return v


def consolidated_norm_py(v):
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return None
    return "Consolidated" if str(v).strip().lower() == "consolidated" else "Standalone"


def reporting_quarter_norm_py(v):
    return {"Fifth quarter": "Fourth quarter", "Q3": "Third quarter"}.get(v, v)


def _filename_known_utc(file: str):
    """UTC timestamp from an XBRL filename's YYYYMMDDHHMMSS (IST), or None."""
    m = re.search(r"(\d{8})(\d{6})", str(file or ""))
    if not m:
        return pd.NaT
    ts = pd.to_datetime(m.group(1) + m.group(2), format="%Y%m%d%H%M%S", errors="coerce")
    if pd.isna(ts):
        return pd.NaT
    return ts.tz_localize("Asia/Kolkata").tz_convert("UTC").tz_localize(None)


def _entity_map(src: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    tables = {r[0] for r in src.execute("SELECT table_name FROM information_schema.tables").fetchall()}
    if "isin_entity" in tables:
        return src.execute("SELECT isin, entity_id FROM isin_entity").df()
    rk = src.execute("SELECT DISTINCT trading_isin AS isin FROM results_key WHERE trading_isin IS NOT NULL").df()
    rk["entity_id"] = rk["isin"].str[:7]
    return rk


SUSPECT_CASE = """CASE
        WHEN concept = 'FaceValueOfEquityShareCapital' AND value IS NOT NULL
             AND (value > 1000 OR value <= 0 OR (value > 0 AND value < 0.5)) THEN 1
        WHEN concept = 'PaidUpValueOfEquityShareCapital' AND value <= 0 THEN 1
        WHEN concept LIKE '%EarningsLossPerShare%' AND abs(value) > 10000 THEN 1
        WHEN concept IN ('PercentageOfGrossNpa', 'PercentageOfNpa') AND value > 0 AND value < 1 THEN 1
        ELSE 0 END"""
# Mirrors parse_nse_results_xbrl.fact_suspect at the results_facts (EAV) level (B_check defect 2):
# the snapshot's results_facts carries no suspect column, so the silo computes it per fact row.


def _clean_trading_isin(filings: pd.DataFrame, src: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """trading_isin_clean via symbol windows (F17); same_issuer_clean vs the filing ISIN.

    Only a window containing period_end may supply the clean ISIN (B_check defect 3: the old
    fallback picked the window with the max last_date, applying a future assignment to an
    earlier filing). With no containing window the filed trading_isin stands (NULL stays NULL).
    same_issuer_clean is 1/0 only for a valid filing ISIN with a resolved clean ISIN; an
    invalid filing ISIN or an unresolved clean value stays NULL with an explicit
    same_issuer_clean_reason -- never fiat-True.
    """
    out = filings.copy()
    tables = {r[0] for r in src.execute("SELECT table_name FROM information_schema.tables").fetchall()}
    windows = []
    if "nse_symbol_isin" in tables:
        windows.append(src.execute(
            "SELECT symbol, isin, TRY_CAST(first_date AS DATE) AS f, TRY_CAST(last_date AS DATE) AS l "
            "FROM nse_symbol_isin").df())
    if "symbol_isin_history" in tables:
        windows.append(src.execute(
            "SELECT symbol, isin, TRY_CAST(first_date AS DATE) AS f, TRY_CAST(last_date AS DATE) AS l "
            "FROM symbol_isin_history WHERE exchange='NSE'").df())
    by_symbol: dict[str, list] = {}
    for w in windows:
        for r in w.itertuples(index=False):
            if pd.notna(r.symbol) and pd.notna(r.isin):
                by_symbol.setdefault(str(r.symbol), []).append(r)
    clean = out.get("trading_isin", pd.Series([None] * len(out), index=out.index)).copy()
    filing_isin = out["isin"] if "isin" in out else pd.Series([None] * len(out), index=out.index)
    period_end = pd.to_datetime(out["period_end"], errors="coerce") if "period_end" in out else pd.Series(pd.NaT, index=out.index)
    for i, row in enumerate(out.itertuples(index=False)):
        cand = by_symbol.get(str(getattr(row, "symbol", "")), [])
        if not cand:
            continue
        pe = period_end.iloc[i]
        inside = [c for c in cand if pd.notna(c.f) and pd.notna(c.l) and pd.notna(pe)
                  and pd.Timestamp(c.f) <= pe <= pd.Timestamp(c.l)]
        if not inside:
            continue  # no future-window fallback: leave the filed trading_isin (or NULL) as-is
        pick = sorted(inside, key=lambda c: (pd.Timestamp(c.f), pd.Timestamp(c.l), str(c.isin)))[0]
        cur_isin = filing_isin.iloc[i]
        if pd.isna(clean.iloc[i]) or (pd.notna(cur_isin) and str(clean.iloc[i])[:7] != str(cur_isin)[:7]):
            clean.iloc[i] = pick.isin
    out["trading_isin_clean"] = clean
    valid = (filing_isin.astype("string").str.match(r"^IN[E9F][A-Z0-9]{9}$")
             & filing_isin.ne("IN0000000000")).fillna(False).to_numpy(dtype=bool)
    prefix_eq = clean.astype("string").str[:7].eq(filing_isin.astype("string").str[:7]).fillna(False).to_numpy(dtype=bool)
    resolved = clean.notna().to_numpy()
    same = np.full(len(out), np.nan)
    same[valid & resolved & prefix_eq] = 1.0
    same[valid & resolved & ~prefix_eq] = 0.0
    out["same_issuer_clean"] = same
    out["same_issuer_clean_reason"] = np.select(
        [~valid, valid & ~resolved, valid & resolved & prefix_eq],
        ["invalid_isin", "unresolved", "match"], default="mismatch")
    return out


def _results_key_transform(src: duckdb.DuckDBPyConnection, ent_map: pd.DataFrame,
                           ents: set | None) -> tuple[pd.DataFrame, set]:
    """results_key with causal basis, revision chain, unit quarantine and *_clean columns."""
    rk = src.execute("SELECT * FROM results_key").df()
    rk = rk.merge(ent_map.rename(columns={"entity_id": "entity_id_map"}),
                  left_on="trading_isin", right_on="isin", how="left")
    rk["entity_id"] = rk["entity_id_map"].fillna(rk["trading_isin"].astype("string").str[:7])
    rk = rk.drop(columns=["entity_id_map", "isin"], errors="ignore")
    if ents is not None:
        rk = rk[rk["entity_id"].isin(ents)].copy()
    rk["period_end"] = pd.to_datetime(rk["period_end"], errors="coerce")
    rk["known_at_utc"] = pd.to_datetime(rk["known_at_utc"], utc=True, errors="coerce")
    for c in ("fy_start",):
        rk[c] = rk[c].astype("string")
    ann = rk.dropna(subset=["entity_id", "period_end", "known_at_utc"]).copy()
    annotated = fw.annotate_causal_basis(ann)
    rk["basis_family"] = fw.basis_family(rk)
    rk["causal_basis_at_known"] = pd.Series(pd.NA, index=rk.index, dtype="string")
    rk["served_basis"] = False
    rk.loc[annotated.index, "causal_basis_at_known"] = annotated["causal_basis_at_known"].to_numpy()
    rk.loc[annotated.index, "served_basis"] = annotated["served_basis"].to_numpy()

    rk = rk.sort_values(["entity_id", "period_end", "basis_family", "known_at_utc"], kind="mergesort").reset_index(drop=True)
    g = rk.groupby(["entity_id", "period_end", "basis_family"], sort=False, dropna=False)
    rk["revision_no"] = g.cumcount() + 1
    rk["superseded_at_utc"] = g["known_at_utc"].shift(-1)

    mini = rk.dropna(subset=["entity_id", "period_end", "known_at_utc"]).copy()
    mini = mini.rename(columns={"RevenueFromOperations": "rev", "ProfitLossForPeriod": "pat",
                                "ytd_RevenueFromOperations": "ytd_rev", "ytd_ProfitLossForPeriod": "ytd_pat",
                                "Expenses": "expense", "FinanceCosts": "fin_cost",
                                "DepreciationDepletionAndAmortisationExpense": "dep",
                                "PaidUpValueOfEquityShareCapital": "pu",
                                "FaceValueOfEquityShareCapital": "fv", "basis_family": "basis"})
    latest = ffs.latest_filing(mini, ["entity_id", "period_end", "basis"])
    _, bad_files, _ = ffs.quarantine_scale_glitches(latest)
    fv = pd.to_numeric(rk["FaceValueOfEquityShareCapital"], errors="coerce")
    pu = pd.to_numeric(rk["PaidUpValueOfEquityShareCapital"], errors="coerce")
    eps = pd.to_numeric(rk["BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations"], errors="coerce")
    file_bad = rk["file"].isin(bad_files)
    fv_bad = (fv > 1000) | (fv <= 0) | ((fv > 0) & (fv < 0.5))
    pu_bad = pu.le(0)
    eps_bad = eps.abs() > 10000
    rk["unit_quarantine"] = (file_bad | fv_bad | pu_bad | eps_bad).fillna(False)
    rk["RevenueFromOperations_clean"] = rk["RevenueFromOperations"].where(~file_bad)
    rk["ProfitLossForPeriod_clean"] = rk["ProfitLossForPeriod"].where(~file_bad)
    rk["ytd_RevenueFromOperations_clean"] = rk["ytd_RevenueFromOperations"].where(~file_bad)
    rk["ytd_ProfitLossForPeriod_clean"] = rk["ytd_ProfitLossForPeriod"].where(~file_bad)
    rk["PaidUpValueOfEquityShareCapital_clean"] = rk["PaidUpValueOfEquityShareCapital"].where(~(file_bad | fv_bad | pu_bad))
    rk["FaceValueOfEquityShareCapital_clean"] = rk["FaceValueOfEquityShareCapital"].where(~(file_bad | fv_bad | pu_bad))
    rk["BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations_clean"] = (
        rk["BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations"].where(~eps_bad))
    rk["audited_norm"] = rk["audited"].map(audited_norm_py)
    rk["consolidated_norm"] = rk["consolidated"].map(consolidated_norm_py)
    return rk, bad_files


def _share_counts_clean(rk: pd.DataFrame, src: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Cleaned share-count series per (entity, period_end) via ffs.clean_share_counts (F19)."""
    d = rk.dropna(subset=["entity_id", "period_end", "known_at_utc"]).copy()
    d["shares"] = (pd.to_numeric(d["PaidUpValueOfEquityShareCapital_clean"], errors="coerce")
                   / pd.to_numeric(d["FaceValueOfEquityShareCapital_clean"], errors="coerce").where(
                       lambda s: s > 0))
    d["known"] = d["known_at_utc"].dt.tz_convert("Asia/Kolkata").dt.tz_localize(None).dt.normalize()
    d = (d.assign(_valid=d["shares"].notna())
         .sort_values(["entity_id", "period_end", "_valid", "known"], kind="mergesort")
         .drop_duplicates(["entity_id", "period_end"], keep="last"))
    tables = {r[0] for r in src.execute("SELECT table_name FROM information_schema.tables").fetchall()}
    if "adj_factor" in tables:
        events = src.execute("SELECT entity_id, ex_date, kind, price_factor FROM adj_factor").df()
    else:
        events = pd.DataFrame(columns=["entity_id", "ex_date", "kind", "price_factor"])
    out, _ = ffs.clean_share_counts(d[["entity_id", "period_end", "known", "shares"]], events)
    out = out.merge(d[["entity_id", "period_end", "file"]], on=["entity_id", "period_end"], how="left")
    return out.rename(columns={"file": "src_row"})


def build_quarter_facts_from_silo(con: duckdb.DuckDBPyConnection,
                                  sessions: pd.DatetimeIndex | None = None) -> pd.DataFrame:
    """Forward-panel fundamentals input from this silo: bitemporal causal TTM quarters.

    Reads the silo's cleaned results_key and returns fw.quarter_facts output; the
    assembly merges share_counts_clean onto it exactly as forward_fundamentals_store
    does today (quarter_series). Kept here so assembly never re-derives basis/quarantine.
    """
    rk = con.execute("SELECT * FROM results_key").df()
    d = rk.rename(columns={"RevenueFromOperations_clean": "rev_c", "ProfitLossForPeriod_clean": "pat_c",
                           "ytd_RevenueFromOperations_clean": "ytd_rev_c",
                           "ytd_ProfitLossForPeriod_clean": "ytd_pat_c",
                           "Expenses": "expense", "FinanceCosts": "fin_cost",
                           "DepreciationDepletionAndAmortisationExpense": "dep",
                           "PaidUpValueOfEquityShareCapital_clean": "pu_c",
                           "FaceValueOfEquityShareCapital_clean": "fv_c"})
    # *_clean is authoritative (B_check defect 1): a quarantined value is NaN in
    # *_clean and must stay NaN here -- never fall back to the as-filed raw value.
    d["rev"] = d["rev_c"]
    d["pat"] = d["pat_c"]
    d["ytd_rev"] = d["ytd_rev_c"]
    d["ytd_pat"] = d["ytd_pat_c"]
    d["pu"] = d["pu_c"]
    d["fv"] = d["fv_c"]
    d["fy_start"] = d["fy_start"].astype("string")
    return fw.quarter_facts(d, sessions)


def build_silo(snapshot: Path, out: Path, limit_entities: int | None = None,
               reason: str = "W1 silo B fundamentals (T-270)") -> dict:
    """Build the fundamentals silo DuckDB at ``out`` from the source snapshot."""
    snapshot, out = Path(snapshot), Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        raise FileExistsError(f"refusing to overwrite {out} (SSD protocol: build into a new file)")
    src = duckdb.connect(str(snapshot), read_only=True)
    con = duckdb.connect(str(out))
    con.execute("PRAGMA threads=4")
    run = BuildRun.start(method="silo_fundamentals build", script=__file__, reason=reason,
                         input_files=[snapshot])
    try:
        run.write(con)
        for m in MACROS:
            con.execute(m)
        con.execute(f"ATTACH '{snapshot.as_posix()}' AS src (READ_ONLY)")
        ent_map = _entity_map(src)
        ents = None
        if limit_entities:
            ents = set(sorted(ent_map["entity_id"].dropna().unique())[:limit_entities])
            con.register("_ents", pd.DataFrame({"entity_id": sorted(ents)}))
            ent_where = "substr({c},1,7) IN (SELECT entity_id FROM _ents)"
        else:
            ent_where = "TRUE"

        rk, bad_files = _results_key_transform(src, ent_map, ents)
        rk["run_id"] = run.run_id
        rk["src_row"] = rk["file"].astype("string")
        con.register("_rk", rk)
        con.execute("CREATE TABLE results_key AS SELECT * FROM _rk")

        filings = src.execute("SELECT * FROM results_filings").df()
        filings = _clean_trading_isin(filings, src)
        if ents is not None:
            filings = filings[filings["trading_isin_clean"].astype("string").str[:7].isin(ents)].copy()
        filings["audited_norm"] = filings["audited"].map(audited_norm_py) if "audited" in filings else None
        filings["consolidated_norm"] = (filings["consolidated"].map(consolidated_norm_py)
                                        if "consolidated" in filings else None)
        filings["reporting_quarter_norm"] = (filings["reporting_quarter"].map(reporting_quarter_norm_py)
                                             if "reporting_quarter" in filings else None)
        filings["taxonomy_norm"] = filings["taxonomy"].replace({"IF": "INTEGRATED"}) if "taxonomy" in filings else None
        miss = filings["known_at_utc"].isna() if "known_at_utc" in filings else pd.Series(False, index=filings.index)
        if miss.any():
            filings.loc[miss, "known_at_utc"] = [ _filename_known_utc(f) for f in filings.loc[miss, "file"] ]
            filings.loc[miss, "known_at_precision"] = "second"
        filings["run_id"] = run.run_id
        filings["src_row"] = filings["file"].astype("string")
        con.register("_fil", filings)
        con.execute("CREATE TABLE results_filings AS SELECT * FROM _fil")

        shares = _share_counts_clean(rk, src)
        shares["run_id"] = run.run_id
        con.register("_sh", shares)
        con.execute("CREATE TABLE share_counts_clean AS SELECT * FROM _sh")

        bad_df = pd.DataFrame({"file": sorted(bad_files)})
        con.register("_bad", bad_df)
        files_expr = ("file IN (SELECT file FROM _rk)" if ents is not None else "TRUE")
        con.execute(f"""CREATE TABLE results_facts AS
            SELECT f.*, '{run.run_id}' AS run_id, CAST(f.file AS VARCHAR) AS src_row,
                   f.file IN (SELECT file FROM _bad) AS file_quarantined,
                   {SUSPECT_CASE} AS suspect,
                   CASE WHEN {SUSPECT_CASE} = 1 THEN NULL ELSE f.value END AS value_clean
            FROM src.results_facts f WHERE {files_expr}""")

        con.execute(f"""CREATE TABLE ar_docs AS
            SELECT *, '{run.run_id}' AS run_id, CAST(doc_id AS VARCHAR) AS src_row
            FROM src.ar_docs WHERE {ent_where.format(c='isin')} AND {SYNTHETIC_FILTER.format(col='isin')}""")
        con.execute(f"""CREATE TABLE ar_facts AS
            SELECT *, '{run.run_id}' AS run_id, CAST(doc_id AS VARCHAR) AS src_doc, CAST(page AS VARCHAR) AS src_page,
                   unit_norm(unit) AS unit_norm, scale_mult(unit) AS scale_mult,
                   basis_norm(basis) AS basis_norm, period_norm(period) AS period_norm
            FROM src.ar_facts WHERE {ent_where.format(c='isin')} AND {SYNTHETIC_FILTER.format(col='isin')}""")
        con.execute(f"""CREATE TABLE deck_sources AS
            SELECT *, '{run.run_id}' AS run_id, CAST(isin AS VARCHAR) AS src_row
            FROM src.deck_sources WHERE {ent_where.format(c='isin')}""")
        con.execute(f"""CREATE TABLE deck_pages AS
            SELECT *, '{run.run_id}' AS run_id, CAST(sha256 AS VARCHAR) AS src_doc, CAST(page_no AS VARCHAR) AS src_page
            FROM src.deck_pages WHERE {ent_where.format(c='isin')}""")
        con.execute(f"""CREATE TABLE deck_facts AS
            SELECT *, '{run.run_id}' AS run_id, CAST(sha256 AS VARCHAR) AS src_doc, CAST(page_no AS VARCHAR) AS src_page,
                   unit_norm(unit) AS unit_norm, scale_mult(unit) AS scale_mult, period_norm(period) AS period_norm
            FROM src.deck_facts WHERE {ent_where.format(c='isin')}""")
        con.execute(f"""CREATE TABLE deck_chart_trends AS
            SELECT *, '{run.run_id}' AS run_id, CAST(isin AS VARCHAR) AS src_row
            FROM src.deck_chart_trends WHERE {ent_where.format(c='isin')}""")

        add_freshness(con, log=lambda m: None, run_id=run.run_id)
        counts = {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in OWNED_TABLES}
        run.finish(con, bytes_written=out.stat().st_size if out.exists() else None,
                   notes=f"limit_entities={limit_entities}")
        return {"out": str(out), "run_id": run.run_id, "counts": counts,
                "bad_files": len(bad_files), "entities": len(ents) if ents else None}
    finally:
        con.close()
        src.close()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--silo", required=True, choices=[SILO_NAME])
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--snapshot", type=Path,
                    default=Path("C:/Users/warri/Downloads/Info_Diffusion_Model/reality_engine/data/snapshots/truth_2026-12-08.duckdb"))
    ap.add_argument("--limit-entities", type=int, default=None, help="phase-1 slice: first N entities")
    a = ap.parse_args()
    print(build_silo(a.snapshot, a.out, limit_entities=a.limit_entities))


if __name__ == "__main__":
    main()
