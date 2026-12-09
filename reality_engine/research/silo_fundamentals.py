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

from reality_engine.research import factor_weights as fw
from reality_engine.research import forward_fundamentals_store as ffs
from reality_engine.research.build_run import BuildRun
from reality_engine.scripts.snapshot_research_tables import MACROS, add_freshness

SILO_NAME = "fundamentals"
OWNED_TABLES = ["results_key", "results_facts", "results_filings", "identity_quarantine", "value_accept_log",
                "ar_docs", "ar_facts",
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


def _clean_trading_isin(filings: pd.DataFrame, src: duckdb.DuckDBPyConnection,
                        ent_map: dict | None = None) -> pd.DataFrame:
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
            em = src.execute("SELECT isin, entity_id FROM isin_entity").df()
            ent_map = dict(zip(em["isin"].astype(str), em["entity_id"].astype(str)))
    filed = out.get("trading_isin", pd.Series([None] * len(out), index=out.index))
    filing_isin = out["isin"] if "isin" in out else pd.Series([None] * len(out), index=out.index)
    symbols = out["symbol"].astype("string") if "symbol" in out else pd.Series([None] * len(out), index=out.index)
    period_end = pd.to_datetime(out["period_end"], errors="coerce") if "period_end" in out else pd.Series(pd.NaT, index=out.index)
    own_valid_all = (filing_isin.astype("string").str.match(r"^IN[E9F][A-Z0-9]{9}$")
                     & filing_isin.ne("IN0000000000")).fillna(False)
    # Majority own-ISIN entity per symbol over mapped filings (held evidence for conflicts).
    majority_ent: dict[str, str] = {}
    _tmp = pd.DataFrame({"symbol": symbols, "own": filing_isin.astype("string"), "valid": own_valid_all})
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
        own_ent = ent_map.get(own_str) if own_valid else None
        pe = period_end.iloc[i]
        cand = by_symbol.get(str(symbols.iloc[i]), [])
        inside = [c for c in cand if pd.notna(c.f) and pd.notna(c.l) and pd.notna(pe)
                  and pd.Timestamp(c.f) <= pe <= pd.Timestamp(c.l)]
        pick = (sorted(inside, key=lambda c: (pd.Timestamp(c.f), pd.Timestamp(c.l), str(c.isin)))[0].isin
                if inside else None)
        pick_str = str(pick) if pick is not None else None
        pick_ent = ent_map.get(pick_str) if pick_str else None
        filed_i = filed.iloc[i] if pd.notna(filed.iloc[i]) else None
        filed_str = str(filed_i) if filed_i is not None else None
        filed_ent = ent_map.get(filed_str) if filed_str else None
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
    for c in ("fy_start",):
        rk[c] = rk[c].astype("string")
    ann = rk.dropna(subset=["entity_id", "period_end", "known_at_utc"]).copy()
    annotated = fw.annotate_causal_basis(ann)
    rk["basis_family"] = fw.basis_family(rk)
    rk["causal_basis_at_known"] = pd.Series(pd.NA, index=rk.index, dtype="string")
    rk["served_basis"] = False
    rk.loc[annotated.index, "causal_basis_at_known"] = annotated["causal_basis_at_known"].to_numpy()
    rk.loc[annotated.index, "served_basis"] = annotated["served_basis"].to_numpy()

    # Deterministic revision order: known_at (undated last), then file name as the
    # tie-break for same-timestamp revisions (trial build: 44 groups had no single
    # open revision because undated successors made superseded_at_utc NULL).
    rk = rk.sort_values(["entity_id", "period_end", "basis_family", "known_at_utc", "file"],
                        kind="mergesort", na_position="last").reset_index(drop=True)
    g = rk.groupby(["entity_id", "period_end", "basis_family"], sort=False, dropna=False)
    rk["revision_no"] = g.cumcount() + 1
    rk["superseded_at_utc"] = g["known_at_utc"].shift(-1)
    rk["is_latest_revision"] = rk["revision_no"] == g["revision_no"].transform("max")
    # A non-latest row whose successor is undated still gets a superseded stamp:
    # its own known_at, else the group's latest dated known_at. Exactly one
    # latest per group is guaranteed by is_latest_revision regardless.
    grp_max_known = g["known_at_utc"].transform("max")
    fill = rk["known_at_utc"].fillna(grp_max_known)
    open_mask = rk["superseded_at_utc"].isna() & ~rk["is_latest_revision"]
    rk.loc[open_mask, "superseded_at_utc"] = fill[open_mask]

    mini = rk.dropna(subset=["entity_id", "period_end", "known_at_utc"]).copy()
    mini = mini.rename(columns={"RevenueFromOperations": "rev", "ProfitLossForPeriod": "pat",
                                "ytd_RevenueFromOperations": "ytd_rev", "ytd_ProfitLossForPeriod": "ytd_pat",
                                "Expenses": "expense", "FinanceCosts": "fin_cost",
                                "DepreciationDepletionAndAmortisationExpense": "dep",
                                "PaidUpValueOfEquityShareCapital": "pu",
                                "FaceValueOfEquityShareCapital": "fv", "basis_family": "basis"})
    latest = ffs.latest_filing(mini, ["entity_id", "period_end", "basis"])
    cleaned_latest, bad_files, _ = ffs.quarantine_scale_glitches(latest)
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
    # F09 round 4: the causal cleaned latest frame is authoritative for its
    # files -- quarantined values are NaN there (never rescaled; the legacy
    # rev/pat_scale_fix column is always NULL, decade ratios live in
    # rev/pat_suspect_factor), and confirmed level shifts carry
    # rev/pat_valid_from_utc = max(own known_at, confirming filing's
    # known_at); readers must not serve the value before it. Non-latest
    # revisions keep the raw file_bad rule above (as-filed history).
    rk["rev_scale_fix"] = pd.array([pd.NA] * len(rk), dtype="Int64")
    rk["pat_scale_fix"] = pd.array([pd.NA] * len(rk), dtype="Int64")
    rk["rev_suspect_factor"] = pd.Series(np.nan, index=rk.index, dtype=float)
    rk["pat_suspect_factor"] = pd.Series(np.nan, index=rk.index, dtype=float)
    rk["rev_valid_from_utc"] = pd.Series(pd.NaT, index=rk.index, dtype="datetime64[ns, UTC]")
    rk["pat_valid_from_utc"] = pd.Series(pd.NaT, index=rk.index, dtype="datetime64[ns, UTC]")
    rk["rev_suspect_reason"] = pd.Series([""] * len(rk), index=rk.index, dtype="string")
    rk["pat_suspect_reason"] = pd.Series([""] * len(rk), index=rk.index, dtype="string")
    rk["ytd_RevenueFromOperations_clean"] = rk["ytd_RevenueFromOperations"].where(~file_bad)
    rk["ytd_ProfitLossForPeriod_clean"] = rk["ytd_ProfitLossForPeriod"].where(~file_bad)
    # Round 6: Expenses/FinanceCosts/Depreciation get the same per-line causal
    # cleaning (cleaned_latest expense/fin_cost/dep) instead of serving raw
    # slipped-unit values into ttm_op (B_check_6 defect 3).
    rk["Expenses_clean"] = rk["Expenses"].where(~file_bad)
    rk["FinanceCosts_clean"] = rk["FinanceCosts"].where(~file_bad)
    rk["DepreciationDepletionAndAmortisationExpense_clean"] = rk["DepreciationDepletionAndAmortisationExpense"].where(~file_bad)
    if "file" in cleaned_latest:
        cmap = cleaned_latest.set_index("file")
        hit = rk["file"].isin(cmap.index)
        if hit.any():
            rk.loc[hit, "RevenueFromOperations_clean"] = rk.loc[hit, "file"].map(cmap["rev"])
            rk.loc[hit, "ProfitLossForPeriod_clean"] = rk.loc[hit, "file"].map(cmap["pat"])
            if "ytd_rev" in cmap:
                rk.loc[hit, "ytd_RevenueFromOperations_clean"] = rk.loc[hit, "file"].map(cmap["ytd_rev"])
            if "ytd_pat" in cmap:
                rk.loc[hit, "ytd_ProfitLossForPeriod_clean"] = rk.loc[hit, "file"].map(cmap["ytd_pat"])
            if "expense" in cmap:
                rk.loc[hit, "Expenses_clean"] = rk.loc[hit, "file"].map(cmap["expense"])
            if "fin_cost" in cmap:
                rk.loc[hit, "FinanceCosts_clean"] = rk.loc[hit, "file"].map(cmap["fin_cost"])
            if "dep" in cmap:
                rk.loc[hit, "DepreciationDepletionAndAmortisationExpense_clean"] = rk.loc[hit, "file"].map(cmap["dep"])
            if "rev_scale_fix" in cmap:
                rk.loc[hit, "rev_scale_fix"] = rk.loc[hit, "file"].map(cmap["rev_scale_fix"]).astype("Int64")
            if "pat_scale_fix" in cmap:
                rk.loc[hit, "pat_scale_fix"] = rk.loc[hit, "file"].map(cmap["pat_scale_fix"]).astype("Int64")
            if "rev_suspect_factor" in cmap:
                rk.loc[hit, "rev_suspect_factor"] = rk.loc[hit, "file"].map(cmap["rev_suspect_factor"]).astype(float)
            if "pat_suspect_factor" in cmap:
                rk.loc[hit, "pat_suspect_factor"] = rk.loc[hit, "file"].map(cmap["pat_suspect_factor"]).astype(float)
            if "rev_valid_from_utc" in cmap:
                rk.loc[hit, "rev_valid_from_utc"] = pd.to_datetime(
                    rk.loc[hit, "file"].map(cmap["rev_valid_from_utc"]), utc=True, errors="coerce").to_numpy()
            if "pat_valid_from_utc" in cmap:
                rk.loc[hit, "pat_valid_from_utc"] = pd.to_datetime(
                    rk.loc[hit, "file"].map(cmap["pat_valid_from_utc"]), utc=True, errors="coerce").to_numpy()
            if "rev_suspect_reason" in cmap:
                rk.loc[hit, "rev_suspect_reason"] = rk.loc[hit, "file"].map(cmap["rev_suspect_reason"]).astype("string")
            if "pat_suspect_reason" in cmap:
                rk.loc[hit, "pat_suspect_reason"] = rk.loc[hit, "file"].map(cmap["pat_suspect_reason"]).astype("string")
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
    # Round 6: expense/fin_cost/dep come from their *_clean columns when the
    # silo carries them (per-line causal cleaning); raw only on old silos
    # without them. Never mix raw expense into a cleaned filing otherwise.
    _ren = {"RevenueFromOperations_clean": "rev_c", "ProfitLossForPeriod_clean": "pat_c",
            "ytd_RevenueFromOperations_clean": "ytd_rev_c",
            "ytd_ProfitLossForPeriod_clean": "ytd_pat_c",
            "PaidUpValueOfEquityShareCapital_clean": "pu_c",
            "FaceValueOfEquityShareCapital_clean": "fv_c"}
    for _raw, _alias in (("Expenses", "expense"), ("FinanceCosts", "fin_cost"),
                         ("DepreciationDepletionAndAmortisationExpense", "dep")):
        _ren[f"{_raw}_clean" if f"{_raw}_clean" in rk else _raw] = _alias
    d = rk.rename(columns=_ren)
    # *_clean is authoritative (B_check defect 1): a quarantined value is NaN in
    # *_clean and must stay NaN here -- never fall back to the as-filed raw value.
    d["rev"] = d["rev_c"]
    d["pat"] = d["pat_c"]
    d["ytd_rev"] = d["ytd_rev_c"]
    d["ytd_pat"] = d["ytd_pat_c"]
    d["pu"] = d["pu_c"]
    d["fv"] = d["fv_c"]
    d["fy_start"] = d["fy_start"].astype("string")
    # F09 round 4: serve a confirmed level shift only from its valid_from
    # (= max(own known_at, confirming filing's known_at)), never earlier.
    # quarter_facts session-shifts this effective known_at itself. The joint
    # max is conservative (a PAT confirmation delays the same filing's
    # revenue) -- safe side, by design.
    eff = pd.to_datetime(d["known_at_utc"], utc=True, errors="coerce")
    for col in ("rev_valid_from_utc", "pat_valid_from_utc"):
        if col in d:
            vf = pd.to_datetime(d[col], utc=True, errors="coerce")
            eff = pd.concat([eff, vf], axis=1).max(axis=1, skipna=True)
    d["known_at_utc"] = eff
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
        ent_dict = dict(zip(ent_map["isin"].astype(str), ent_map["entity_id"].astype(str)))
        filings = _clean_trading_isin(filings, src, ent_dict)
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
        # F17 round 2: genuinely ambiguous identities listed with a reason.
        con.execute(f"""CREATE TABLE identity_quarantine AS
            SELECT file, symbol, isin AS own_isin, identity_window_isin AS window_isin,
                   trading_isin AS filed_trading_isin, identity_reason AS reason,
                   '{run.run_id}' AS run_id, CAST(file AS VARCHAR) AS src_row
            FROM _fil WHERE identity_quarantined""")
        # F09 round 4: bitemporal acceptance log for judged latest values.
        # valid_from_utc is the first instant the clean value may be served
        # (own known_at, or max(own, confirming) known_at for confirmed level
        # shifts; NULL = quarantined, never served). scale_fix is legacy and
        # always NULL (no rescale); suspect_factor is the decade ratio of a
        # suspect value to its reference.
        _log_parts = []
        for _vt, _raw, _cln, _fix, _vf, _rs, _sf in (
                ("rev", "RevenueFromOperations", "RevenueFromOperations_clean", "rev_scale_fix",
                 "rev_valid_from_utc", "rev_suspect_reason", "rev_suspect_factor"),
                ("pat", "ProfitLossForPeriod", "ProfitLossForPeriod_clean", "pat_scale_fix",
                 "pat_valid_from_utc", "pat_suspect_reason", "pat_suspect_factor")):
            _sub = rk[rk["is_latest_revision"] & rk[_rs].fillna("").astype(str).ne("")].copy()
            _sub["value_type"] = _vt
            _sub["raw_value"] = _sub[_raw]
            _sub["clean_value"] = _sub[_cln]
            _sub["scale_fix"] = _sub[_fix]
            _sub["valid_from_utc"] = _sub[_vf]
            _sub["suspect_reason"] = _sub[_rs]
            _sub["suspect_factor"] = _sub[_sf] if _sf in _sub else np.nan
            _log_parts.append(_sub[["entity_id", "period_end", "basis_family", "file", "value_type",
                                    "known_at_utc", "raw_value", "clean_value", "scale_fix",
                                    "valid_from_utc", "suspect_reason", "suspect_factor"]])
        _log = pd.concat(_log_parts, ignore_index=True) if _log_parts else pd.DataFrame()
        _log["run_id"] = run.run_id
        _log["src_row"] = _log["file"].astype("string") if "file" in _log else pd.Series(dtype="string")
        con.register("_accept", _log)
        con.execute("CREATE TABLE value_accept_log AS SELECT * FROM _accept")

        shares = _share_counts_clean(rk, src)
        shares["run_id"] = run.run_id
        con.register("_sh", shares)
        con.execute("CREATE TABLE share_counts_clean AS SELECT * FROM _sh")

        bad_df = pd.DataFrame({"file": pd.Series(sorted(bad_files), dtype="string")})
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
