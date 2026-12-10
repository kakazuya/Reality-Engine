"""Silo B (W1, T-270): fundamentals / reporting-basis snapshot tables.

Builds ONE new DuckDB file owning only Silo B tables -- results_key, results_facts,
results_filings, identity_quarantine, value_accept_log, ar_docs, ar_facts, deck_sources,
deck_pages, deck_facts, deck_chart_trends, share_counts_clean, freshness and build_run --
from a source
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

from reality_engine.identity import entity_for_isin, isin_entity_windows_sql
from reality_engine.research import factor_weights as fw
from reality_engine.research import forward_fundamentals_store as ffs
from reality_engine.research import serve_clean as sc
from reality_engine.research.build_run import BuildRun
from reality_engine.scripts.snapshot_research_tables import MACROS, add_freshness

SILO_NAME = "fundamentals"
OWNED_TABLES = ["results_key", "results_facts", "results_filings", "identity_quarantine", "value_accept_log",
                "quarantine_log", "ar_docs", "ar_facts",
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
    """Timestamp from an XBRL filename's date+time stamp, in the snapshot's convention.

    Allows a separator between date and time (`..._20261020_191249443.xml`,
    the integrated-filing naming that left 325 trial-build rows undated), and
    both date orders in held filenames: YYYYMMDD (`..._20261020_191249...`)
    and DDMMYYYY (`INDAS_..._25012019012548`, `INTEGRATED_..._23102026081509`).

    One-clock convention (B_check_3 defect 3): backfilled stamps must sit on
    the same clock as the snapshot's dated rows they are ordered against.
    Empirically (truth_2026-12-08 results_filings, 9 Dec 2026): dated
    INTEGRATED rows equal filename stamp +06:30 exactly (28,937 of 35,008;
    the snapshot builder's conversion), while the 8 dated IF_ separator rows
    equal stamp -05:30 (true IST->UTC). So INTEGRATED filenames backfill at
    stamp +06:30 and all other families at true IST->UTC (stamp -05:30),
    each matching its own dated rows. The previous uniform IST->UTC put
    INTEGRATED backfills ~12h before snapshot-stamped INTEGRATED rows.
    The returned value is tz-naive, stored in known_at_utc like the snapshot.
    """
    m = re.search(r"(\d{8})[_\s]?(\d{6})", str(file or ""))
    if not m:
        return pd.NaT
    stamp = m.group(1) + m.group(2)
    ts = pd.to_datetime(stamp, format="%Y%m%d%H%M%S", errors="coerce")
    if pd.isna(ts):
        ts = pd.to_datetime(stamp, format="%d%m%Y%H%M%S", errors="coerce")
    if pd.isna(ts):
        return pd.NaT
    if "INTEGRATED" in str(file or "").upper():
        return ts + pd.Timedelta(hours=6, minutes=30)
    return ts.tz_localize("Asia/Kolkata").tz_convert("UTC").tz_localize(None)


def _entity_map(src: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    tables = {r[0] for r in src.execute("SELECT table_name FROM information_schema.tables").fetchall()}
    if "isin_entity" in tables:
        # Segment windows included (T-307 r3) so dated merges pick one segment.
        return src.execute(isin_entity_windows_sql(src)).df()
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


def _clean_trading_isin(filings: pd.DataFrame, src: duckdb.DuckDBPyConnection,
                        ent_map: dict | None = None,
                        isin_windows: dict | None = None) -> pd.DataFrame:
    """trading_isin_clean by filing identity authority (F17 round 2); same_issuer_clean.

    Decision per filing (trial build: 363 filings whose own XBRL ISIN is a different
    valid company than the symbol-window ISIN):
    - The filing's own ISIN is the authority when it is valid-format and mapped to an
      entity (``identity_source='own_isin'``), unless the symbol window containing
      period_end maps to a different entity AND the symbol's majority own-ISIN entity
      (over all its mapped filings) is the window's entity -- then the window wins
      (``symbol_window``; e.g. GILLETTE/ASHAPURMIN integrated filings with a wrong
      own ISIN). A majority for neither side quarantines the filing
      (``identity_source='quarantine'``, clean ISIN NULL, listed in
      ``identity_quarantine``).
    - Own ISIN valid but unmapped (stale pre-rekey ISINs such as TECILCHEM's
      INE346301018, or O/0-typo ISINs from the integrated index): the containing
      symbol window wins when mapped, else the filed trading_isin.
    - Own ISIN missing/malformed: symbol window containing period_end, else the
      filed trading_isin, else unresolved NULL. Never a future window (B_check
      defect 3), never fiat-True: same_issuer_clean is 1/0 only for a valid own
      ISIN with a resolved clean ISIN, else NULL with same_issuer_clean_reason.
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
    if ent_map is None:
        ent_map = {}
        if "isin_entity" in tables:
            em = src.execute(isin_entity_windows_sql(src)).df()
            if isin_windows is None:
                isin_windows = fw._windows_from_map(em)
            # Dateless fallback dict (T-307 r3): latest segment per ISIN.
            ent_map = {str(k): entity_for_isin(isin_windows, k, None, dateless="latest")
                       for k in isin_windows}

    def ent_of(isin, day):
        """Entity of one filing's ISIN (T-307 r3): segment holding period_end when timed."""
        if isin is None:
            return None
        if isin_windows:
            return entity_for_isin(isin_windows, str(isin), day)
        return ent_map.get(str(isin))
    filed = out.get("trading_isin", pd.Series([None] * len(out), index=out.index))
    filing_isin = out["isin"] if "isin" in out else pd.Series([None] * len(out), index=out.index)
    symbols = out["symbol"].astype("string") if "symbol" in out else pd.Series([None] * len(out), index=out.index)
    period_end = pd.to_datetime(out["period_end"], errors="coerce") if "period_end" in out else pd.Series(pd.NaT, index=out.index)
    own_valid_all = (filing_isin.astype("string").str.match(r"^IN[E9F][A-Z0-9]{9}$")
                     & filing_isin.ne("IN0000000000")).fillna(False)
    # Majority own-ISIN entity per symbol over mapped filings (held evidence for conflicts).
    majority_ent: dict[str, str] = {}
    _tmp = pd.DataFrame({"symbol": symbols, "own": filing_isin.astype("string"), "valid": own_valid_all})
    if isin_windows:
        _tmp["ent"] = [entity_for_isin(isin_windows, own, pe)
                       for own, pe in zip(_tmp["own"], period_end)]
    else:
        _tmp["ent"] = _tmp["own"].map(ent_map)
    _mapped = _tmp[_tmp["valid"] & _tmp["ent"].notna()]
    for sym, g in _mapped.groupby("symbol", sort=False):
        majority_ent[str(sym)] = str(g["ent"].value_counts().idxmax())
    clean_vals: list = []
    source_vals: list[str] = []
    reason_vals: list[str] = []
    quarantined_vals: list[bool] = []
    window_vals: list = []
    for i in range(len(out)):
        own = filing_isin.iloc[i] if pd.notna(filing_isin.iloc[i]) else None
        own_str = str(own) if own is not None else None
        own_valid = bool(own_valid_all.iloc[i])
        pe = period_end.iloc[i]
        own_ent = ent_of(own_str, pe) if own_valid else None
        cand = by_symbol.get(str(symbols.iloc[i]), [])
        inside = [c for c in cand if pd.notna(c.f) and pd.notna(c.l) and pd.notna(pe)
                  and pd.Timestamp(c.f) <= pe <= pd.Timestamp(c.l)]
        pick = (sorted(inside, key=lambda c: (pd.Timestamp(c.f), pd.Timestamp(c.l), str(c.isin)))[0].isin
                if inside else None)
        pick_str = str(pick) if pick is not None else None
        pick_ent = ent_of(pick_str, pe) if pick_str else None
        filed_i = filed.iloc[i] if pd.notna(filed.iloc[i]) else None
        filed_str = str(filed_i) if filed_i is not None else None
        filed_ent = ent_of(filed_str, pe) if filed_str else None
        window_vals.append(pick_str)
        if own_valid and own_ent:
            if pick_ent is None or pick_ent == own_ent:
                clean_vals.append(own_str); source_vals.append("own_isin")
                reason_vals.append("own_isin_mapped"); quarantined_vals.append(False)
            else:
                maj = majority_ent.get(str(symbols.iloc[i]))
                if maj == pick_ent:
                    clean_vals.append(pick_str); source_vals.append("symbol_window")
                    reason_vals.append("majority_symbol_entity"); quarantined_vals.append(False)
                elif maj == own_ent:
                    clean_vals.append(own_str); source_vals.append("own_isin")
                    reason_vals.append("majority_own_entity"); quarantined_vals.append(False)
                else:
                    clean_vals.append(None); source_vals.append("quarantine")
                    reason_vals.append("identity_conflict"); quarantined_vals.append(True)
        elif own_valid:
            if pick_ent:
                clean_vals.append(pick_str); source_vals.append("symbol_window")
                reason_vals.append("own_isin_unmapped"); quarantined_vals.append(False)
            elif filed_str:
                clean_vals.append(filed_str); source_vals.append("filed_trading_isin")
                reason_vals.append("own_isin_unmapped_filed"); quarantined_vals.append(False)
            else:
                # No window and no filed ISIN: the valid own ISIN is the only held
                # evidence and stands as authority (entity by ISIN prefix; the
                # snapshot's isin_entity is incomplete for former ISINs).
                clean_vals.append(own_str); source_vals.append("own_isin")
                reason_vals.append("own_isin_unmapped_kept"); quarantined_vals.append(False)
        else:
            if pick:
                clean_vals.append(pick_str); source_vals.append("symbol_window")
                reason_vals.append("own_isin_invalid"); quarantined_vals.append(False)
            elif filed_str:
                clean_vals.append(filed_str); source_vals.append("filed_trading_isin")
                reason_vals.append("own_isin_invalid_filed"); quarantined_vals.append(False)
            else:
                clean_vals.append(None); source_vals.append("unresolved")
                reason_vals.append("own_isin_invalid_no_window"); quarantined_vals.append(False)
    clean = pd.Series(clean_vals, index=out.index, dtype="string")
    out["trading_isin_clean"] = clean
    out["identity_source"] = source_vals
    out["identity_reason"] = reason_vals
    out["identity_quarantined"] = quarantined_vals
    out["identity_window_isin"] = window_vals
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


FACT_MONEY_CONCEPTS = tuple(sc.FACT_CONCEPTS)
# EAV concepts that duplicate a results_key line: served by that line's verdict.
RK_EAV_CONCEPTS = tuple(sorted({(c[4:] if c.startswith("ytd_") else c)
                                for spec in sc.RK_LINES.values() for c in spec["cols"]}))


def _results_key_transform(src: duckdb.DuckDBPyConnection, ent_map: pd.DataFrame,
                           ents: set | None) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """results_key SERVED by construction (round 7): returns (rk, quarantine_log, line_state).

    The standard line columns hold the served value (filed value, or NULL when quarantined);
    the filed value is in ``<column>_raw`` (audit only). A value accepted later is a revision
    row (``revision_reason='value_accepted'``, ``known_at_utc`` = confirming filing's
    known_at, ``src_row`` = the original file). See research/serve_clean.py.
    """
    rk = src.execute("SELECT * FROM results_key").df()
    if "valid_from" in ent_map.columns:
        # Time-aware (T-307 r3): segment whose window holds known_at_utc; the merge
        # below fanned a reused ISIN's filings onto both segments in the silo.
        rk = fw._attach_entity(rk, src, isin_col="trading_isin", date_col="known_at_utc",
                               how="left", out_col="entity_id_map")
    else:
        rk = rk.merge(ent_map.rename(columns={"entity_id": "entity_id_map"}),
                      left_on="trading_isin", right_on="isin", how="left")
    rk["entity_id"] = rk["entity_id_map"].fillna(rk["trading_isin"].astype("string").str[:7])
    rk = rk.drop(columns=["entity_id_map", "isin"], errors="ignore")
    if ents is not None:
        rk = rk[rk["entity_id"].isin(ents)].copy()
    rk["period_end"] = pd.to_datetime(rk["period_end"], errors="coerce")
    rk["known_at_utc"] = pd.to_datetime(rk["known_at_utc"], utc=True, errors="coerce")
    # F08 round 2: integrated filings carry no known_at in the snapshot (325 trial
    # rows); backfill from the filename timestamp (same rule as results_filings)
    # so the revision chain is dated. Undated rows sort last, tie-broken by file.
    miss = rk["known_at_utc"].isna()
    if miss.any():
        backfill = pd.to_datetime([_filename_known_utc(f) for f in rk.loc[miss, "file"]], utc=True, errors="coerce")
        rk.loc[miss, "known_at_utc"] = pd.Series(backfill, index=rk.index[miss]).to_numpy()
        if "known_at_precision" in rk:
            rk["known_at_precision"] = rk["known_at_precision"].astype("string")
            rk.loc[miss & rk["known_at_utc"].notna(), "known_at_precision"] = "second"
    rk["fy_start"] = rk["fy_start"].astype("string")
    rk["basis_family"] = fw.basis_family(rk)
    facts = None
    marks = ",".join("'%s'" % c for c in (*FACT_MONEY_CONCEPTS,))
    _tables = {r[0] for r in src.execute(
        "SELECT table_name FROM information_schema.tables").fetchall()}
    if "results_facts" not in _tables:
        facts = None  # minimal sources (unit tests) without an EAV store
    elif ents is None:
        facts = src.execute(f"SELECT file, concept, context, value, unit FROM results_facts "
                            f"WHERE concept IN ({marks}) AND value IS NOT NULL").df()
    else:
        src.register("_rk_files", pd.DataFrame({"file": rk["file"].unique()}))
        facts = src.execute(f"SELECT file, concept, context, value, unit FROM results_facts "
                            f"WHERE concept IN ({marks}) AND value IS NOT NULL "
                            f"AND file IN (SELECT file FROM _rk_files)").df()
    served, log, line_state = sc.serve_clean_full(rk, facts)
    rk = served.drop(columns=["basis"])
    rk["is_latest_revision"] = False

    # causal basis on the served stream (accepted-value rows are not extra filings)
    ann = rk.dropna(subset=["entity_id", "period_end", "known_at_utc"]).copy()
    annotated = fw.annotate_causal_basis(ann)
    rk["causal_basis_at_known"] = pd.Series(pd.NA, index=rk.index, dtype="string")
    rk["served_basis"] = False
    rk.loc[annotated.index, "causal_basis_at_known"] = annotated["causal_basis_at_known"].to_numpy()
    rk.loc[annotated.index, "served_basis"] = annotated["served_basis"].to_numpy()

    # Deterministic revision order: known_at (undated last), real filing before the accepted-value
    # row of the same instant, then file name (trial build: 44 groups had no single open revision).
    rk["_acc"] = rk["revision_reason"].eq("value_accepted").astype(int)
    rk = rk.sort_values(["entity_id", "period_end", "basis_family", "known_at_utc", "_acc", "file"],
                        kind="mergesort", na_position="last").reset_index(drop=True)
    g = rk.groupby(["entity_id", "period_end", "basis_family"], sort=False, dropna=False)
    rk["revision_no"] = g.cumcount() + 1
    rk["superseded_at_utc"] = g["known_at_utc"].shift(-1)
    rk["is_latest_revision"] = rk["revision_no"] == g["revision_no"].transform("max")
    grp_max_known = g["known_at_utc"].transform("max")
    fill = rk["known_at_utc"].fillna(grp_max_known)
    open_mask = rk["superseded_at_utc"].isna() & ~rk["is_latest_revision"]
    rk.loc[open_mask, "superseded_at_utc"] = fill[open_mask]
    rk = rk.drop(columns=["_acc"])
    # legacy side columns are gone: judgement lives in value_accept_log / quarantine_log only
    rk["audited_norm"] = rk["audited"].map(audited_norm_py)
    rk["consolidated_norm"] = rk["consolidated"].map(consolidated_norm_py)
    return rk, log, line_state


def _share_counts_clean(rk: pd.DataFrame, src: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Cleaned share-count series per (entity, period_end) via ffs.clean_share_counts (F19).

    Reads the SERVED paid-up / face value (round 7), so a quarantined pu or fv can never
    produce a share count, and the quarantine is causal (judged per line at its known_at).
    """
    d = rk.dropna(subset=["entity_id", "period_end", "known_at_utc"]).copy()
    d["shares"] = (pd.to_numeric(d["PaidUpValueOfEquityShareCapital"], errors="coerce")
                   / pd.to_numeric(d["FaceValueOfEquityShareCapital"], errors="coerce").where(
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

    Reads the silo's SERVED results_key (round 7: the standard columns are the served values;
    accepted-later values are revision rows) and returns fw.quarter_facts output; the
    assembly merges share_counts_clean onto it exactly as forward_fundamentals_store does
    today (quarter_series). No consumer-side cleaning, gating or valid_from logic exists.
    """
    rk = con.execute("SELECT * FROM results_key").df()
    d = rk.rename(columns={"RevenueFromOperations": "rev", "ProfitLossForPeriod": "pat",
                           "ytd_RevenueFromOperations": "ytd_rev", "ytd_ProfitLossForPeriod": "ytd_pat",
                           "Expenses": "expense", "FinanceCosts": "fin_cost",
                           "DepreciationDepletionAndAmortisationExpense": "dep",
                           "PaidUpValueOfEquityShareCapital": "pu", "FaceValueOfEquityShareCapital": "fv"})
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

        rk, qlog, line_state = _results_key_transform(src, ent_map, ents)
        rk["run_id"] = run.run_id
        rk["src_row"] = rk["src_row"].astype("string")  # filed rows: own file; revision rows: the original file
        con.register("_rk", rk)
        con.execute("CREATE TABLE results_key AS SELECT * FROM _rk")

        filings = src.execute("SELECT * FROM results_filings").df()
        isin_windows = fw._windows_from_map(ent_map) if "valid_from" in ent_map.columns else None
        ent_dict = ({str(k): entity_for_isin(isin_windows, k, None, dateless="latest")
                     for k in isin_windows} if isin_windows else
                    dict(zip(ent_map["isin"].astype(str), ent_map["entity_id"].astype(str))))
        filings = _clean_trading_isin(filings, src, ent_dict, isin_windows)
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
        filings["revision_reason"] = "filed"
        filings["src_row"] = filings["file"].astype("string")
        acc = rk.loc[rk["revision_reason"].eq("value_accepted"), ["file", "src_row", "known_at_utc"]]
        if len(acc):  # one results_filings row per accepted-value revision row (same label columns)
            copy = filings.merge(acc.rename(columns={"file": "_rfile", "src_row": "_orig", "known_at_utc": "_rknown"}),
                                 left_on="file", right_on="_orig", how="inner")
            copy["file"] = copy["_rfile"]
            copy["known_at_utc"] = copy["_rknown"].dt.tz_convert("UTC").dt.tz_localize(None)
            copy["revision_reason"] = "value_accepted"
            copy = copy.drop(columns=["_rfile", "_orig", "_rknown"])
            for c in filings.columns:
                if c not in copy:
                    copy[c] = None
            filings = pd.concat([filings, copy[filings.columns]], ignore_index=True)
        filings["run_id"] = run.run_id
        con.register("_fil", filings)
        con.execute("CREATE TABLE results_filings AS SELECT * FROM _fil")
        # F17 round 2: genuinely ambiguous identities listed with a reason.
        con.execute(f"""CREATE TABLE identity_quarantine AS
            SELECT file, symbol, isin AS own_isin, identity_window_isin AS window_isin,
                   trading_isin AS filed_trading_isin, identity_reason AS reason,
                   '{run.run_id}' AS run_id, CAST(file AS VARCHAR) AS src_row
            FROM _fil WHERE identity_quarantined""")
        # Round 7 audit tables (never read by a consumer): value_accept_log = lines judged suspect
        # and later CONFIRMED as a genuine level shift (valid_from = confirming known_at);
        # quarantine_log = lines served NULL for good (unconfirmed, expired, unit-suspect, bound).
        qlog = qlog.copy()
        qlog["run_id"] = run.run_id
        qlog["src_row"] = qlog["file"].astype("string")
        con.register("_acc_log", qlog[qlog["reason"].eq("confirmed_new_level")])
        con.register("_quar_log", qlog[~qlog["served_ever"]])
        con.execute("CREATE TABLE value_accept_log AS SELECT * FROM _acc_log")
        con.execute("CREATE TABLE quarantine_log AS SELECT * FROM _quar_log")

        shares = _share_counts_clean(rk, src)
        shares["run_id"] = run.run_id
        con.register("_sh", shares)
        con.execute("CREATE TABLE share_counts_clean AS SELECT * FROM _sh")

        # results_facts: `value` is the SERVED value (NULL = quarantined), `value_raw` the filed one.
        # Quarantined = the line's verdict (line_state), a unit-suspect filing's INR facts, or the
        # per-fact suspect rule. value_clean is kept as an alias of value for old readers.
        ls = line_state.copy()
        ls["served_from_ns"] = ls["served_from_ns"].astype("int64")
        ls = ls.groupby(["file", "concept", "context"], as_index=False)["served_from_ns"].max()
        con.register("_ls", ls)
        slip = rk.loc[rk["unit_quarantine"].astype(bool), ["file"]].drop_duplicates()
        con.register("_slip", slip)
        revs = rk.loc[rk["revision_reason"].eq("value_accepted"), ["file", "src_row", "known_at_utc"]].copy()
        revs["T_ns"] = revs["known_at_utc"].astype("int64") if revs["known_at_utc"].dt.tz is None else \
            revs["known_at_utc"].dt.tz_convert("UTC").dt.tz_localize(None).astype("int64")
        con.register("_revs", revs.rename(columns={"file": "rfile"})[["rfile", "src_row", "T_ns"]])
        files_expr = ("file IN (SELECT file FROM _rk)" if ents is not None else "TRUE")
        eav_concepts = ",".join("'%s'" % c for c in sorted({*FACT_MONEY_CONCEPTS, *RK_EAV_CONCEPTS}))
        con.execute(f"""CREATE TABLE results_facts AS
            SELECT f.* REPLACE (CASE WHEN {SUSPECT_CASE} = 1 THEN NULL
                                     WHEN f.file IN (SELECT file FROM _slip) AND (f.unit IS NULL OR f.unit = 'INR') THEN NULL
                                     WHEN EXISTS (SELECT 1 FROM _ls l WHERE l.file = f.file AND l.concept = f.concept
                                                  AND (l.context = '' OR l.context = f.context)) THEN NULL
                                     ELSE f.value END AS value),
                   f.value AS value_raw, '{run.run_id}' AS run_id, CAST(f.file AS VARCHAR) AS src_row,
                   f.file IN (SELECT file FROM _slip) AS file_quarantined,
                   {SUSPECT_CASE} AS suspect
            FROM src.results_facts f WHERE {files_expr}""")
        con.execute("ALTER TABLE results_facts ADD COLUMN value_clean DOUBLE")
        con.execute("UPDATE results_facts SET value_clean = value")
        # Revision rows carry the served money facts of the original filing as at their known_at.
        con.execute(f"""INSERT INTO results_facts
            SELECT f.* REPLACE (CASE WHEN {SUSPECT_CASE} = 1 THEN NULL
                                     WHEN EXISTS (SELECT 1 FROM _ls l WHERE l.file = f.file AND l.concept = f.concept
                                                  AND (l.context = '' OR l.context = f.context)
                                                  AND l.served_from_ns > r.T_ns) THEN NULL
                                     ELSE f.value END AS value, r.rfile AS file),
                   f.value AS value_raw, '{run.run_id}' AS run_id, CAST(r.src_row AS VARCHAR) AS src_row,
                   FALSE AS file_quarantined, {SUSPECT_CASE} AS suspect, NULL AS value_clean
            FROM src.results_facts f JOIN _revs r ON f.file = r.src_row
            WHERE f.concept IN ({eav_concepts})""")
        con.execute("UPDATE results_facts SET value_clean = value WHERE value_clean IS NULL AND value IS NOT NULL")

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
                "bad_files": int(rk["unit_quarantine"].astype(bool).sum()), "entities": len(ents) if ents else None}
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
