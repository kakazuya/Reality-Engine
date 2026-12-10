"""T-279: strictly point-in-time 2Q / 4Q / 8Q revenue and PAT growth targets.

Month-end panel rows carry causal trailing results features (Source 3,
``results_history_surprises``) and forward growth targets whose ground truth
is stamped with the session it became public (``known_date_*``). A target is
kept only when ``known_date > date``, so no label is ever knowable on its own
feature date.

Point in time is enforced bitemporally (the F01/F08 fixes): every filing
version is kept, and the trailing series served at a month-end ``t`` is built
only from versions with ``avail_date <= t`` (avail via
``factor_weights.pit_sessions``: a filing after 15:30 IST counts from the next
session). A later restatement therefore never alters an earlier month-end.
Basis is chosen causally per (entity, date): Consolidated when at least four
distinct Consolidated period_ends are public by then, else Standalone.

    python -m reality_engine.research.forecaster_targets \
        --snapshot D:/RealityEngine/rebuild_2026-12/truth_2026-12-11.duckdb \
        --panel D:/RealityEngine/rebuild_2026-12/panel_2026-12-11/forward_panel.parquet \
        --out D:/RealityEngine/t279/forward_targets.parquet
"""

from __future__ import annotations

import argparse
import os
import re
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from reality_engine.identity import entity_for_isin
from reality_engine.research import factor_weights as fw
from reality_engine.research.forward_fundamentals_store import (
    NONRECURRING_CONCEPTS,
    QUARTER_VALUE_COLS,
    quarantine_scale_glitches,
    recurring_pat,
)

TARGET_NAMES = ("rev_2q", "rev_4q", "rev_8q", "pat_2q", "pat_4q", "pat_8q")

RESULTS_FEATURES = (
    "ttm_rev_yoy",
    "ttm_pat_yoy_rec",
    "q_rev_yoy",
    "q_pat_yoy_rec",
    "q2_rev_yoy",
    "q2_pat_yoy_rec",
    "rev_accel",
    "pat_accel",
    "op_margin",
    "op_margin_chg",
    "pat_margin_rec",
    "pat_margin_chg",
    "q_rev_surprise_yoy",
    "q_pat_surprise_yoy",
    "q_margin_surprise",
    "pead_car_5d",
    "days_since_last_result",
    "log_ttm_rev",
    "roe",
    "ocf_to_pat",
    "net_debt_to_rev",
    "op_margin_pctile",
    "pat_pctile",
    "is_financial",
    "is_exceptional_heavy",
)

ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{5}01[A-Z0-9]{3}$")
SECTOR_EXTRA_CSV = Path("D:/RealityEngine/t260_v7/company_industry_extra.csv")
SECTOR_NORMALIZATION = {
    "AUTOMOBILE": "Automobile and Auto Components",
    "TEXTILES": "Textiles",
    "SERVICES": "Services",
    "CONSUMER GOODS": "Fast Moving Consumer Goods",
    "HEALTHCARE SERVICES": "Healthcare",
    "CONSTRUCTION": "Construction",
}
STALE_DAYS = 270
PAT_FLOOR = 0.02
MIN_H_PREV_REV = 5e6
MIN_TTM_REV = 1e7
TTM_SPAN = (250, 290)
TTM8_SPAN = (620, 660)
Q_YOY_SPAN = (330, 400)
GAP_2Q = (160, 210)
GAP_4Q = (330, 400)
GAP_8Q = (690, 770)

_PANEL_WANT = [
    "entity_id", "isin", "date", "sector", "mcap",
    "ttm_op", "ttm_ocf", "equity", "net_debt", "roe", "ocf_to_pat",
    "op_margin_pctile", "pat_pctile", "is_financial", "is_exceptional_heavy",
]
_SNAPSHOT_FEATURES = [
    "ttm_rev_yoy", "ttm_pat_yoy_rec", "q_rev_yoy", "q_pat_yoy_rec",
    "q2_rev_yoy", "q2_pat_yoy_rec", "rev_accel", "pat_accel",
    "op_margin", "op_margin_chg", "pat_margin_rec", "pat_margin_chg",
    "q_rev_surprise_yoy", "q_pat_surprise_yoy", "q_margin_surprise",
    "log_ttm_rev",
]


def _normalize_sector(values: pd.Series) -> pd.Series:
    s = values.astype("string").str.strip()
    return s.map(lambda v: SECTOR_NORMALIZATION.get(str(v).upper(), v) if pd.notna(v) else v)


def _valid_equity_isin(values: pd.Series) -> pd.Series:
    return values.astype("string").str.match(ISIN_RE, na=False)


def _size_buckets(panel: pd.DataFrame) -> pd.Series:
    mcap = pd.to_numeric(panel["mcap"], errors="coerce") if "mcap" in panel else pd.Series(np.nan, index=panel.index)
    rank = mcap.groupby(panel["date"]).rank(ascending=False, method="min")
    bucket = pd.Series("Micro", index=panel.index, dtype="string")
    bucket = bucket.mask(rank.notna() & (rank <= 500), "Small")
    bucket = bucket.mask(rank.notna() & (rank <= 250), "Mid")
    bucket = bucket.mask(rank.notna() & (rank <= 100), "Large")
    return bucket


def _read_panel(panel_path: Path) -> pd.DataFrame:
    import pyarrow.parquet as pq

    available = pq.ParquetFile(panel_path).schema_arrow.names
    cols = [c for c in _PANEL_WANT if c in available]
    missing = [c for c in ("entity_id", "isin", "date") if c not in available]
    if missing:
        raise ValueError(f"panel {panel_path} is missing required columns {missing}")
    panel = pd.read_parquet(panel_path, columns=cols)
    panel["entity_id"] = panel["entity_id"].astype(str)
    panel["date"] = pd.to_datetime(panel["date"]).dt.normalize()
    panel = panel[_valid_equity_isin(panel["isin"])].copy()
    return panel.sort_values(["date", "entity_id"]).reset_index(drop=True)


def _has_table(con, name: str) -> bool:
    return bool(con.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_name = ?", [name]
    ).fetchone())


def _sector_maps(con) -> tuple[dict, dict]:
    """isin -> sector and entity_id -> sector from company_industry (+ extra csv at use site)."""
    by_isin: dict = {}
    by_entity: dict = {}
    if _has_table(con, "company_industry"):
        ind = con.execute(
            "SELECT isin, sector FROM company_industry WHERE sector IS NOT NULL AND trim(sector) <> ''"
        ).df()
        if len(ind):
            by_isin = dict(zip(ind["isin"].astype(str), ind["sector"]))
            # Dateless labels (T-307 r3): latest segment per ISIN, never merge order.
            windows = fw._isin_windows(con)
            for isin, sector in zip(ind["isin"].astype(str), ind["sector"]):
                entity = entity_for_isin(windows, isin, None, dateless="latest")
                if entity is not None:
                    by_entity.setdefault(str(entity), sector)
    return by_isin, by_entity


def _extra_sector_maps(con) -> tuple[dict, dict]:
    if not SECTOR_EXTRA_CSV.exists():
        return {}, {}
    extra = pd.read_csv(SECTOR_EXTRA_CSV, usecols=["isin", "sector"], dtype=str)
    extra = extra[extra["sector"].notna() & (extra["sector"].str.strip() != "")]
    by_isin = dict(zip(extra["isin"], extra["sector"]))
    by_entity: dict = {}
    # Dateless labels (T-307 r3): latest segment per ISIN, never merge order.
    windows = fw._isin_windows(con)
    for isin, sector in zip(extra["isin"].astype(str), extra["sector"]):
        entity = entity_for_isin(windows, isin, None, dateless="latest")
        if entity is not None:
            by_entity.setdefault(str(entity), sector)
    return by_isin, by_entity


def _apply_sectors(panel: pd.DataFrame, con) -> pd.DataFrame:
    by_isin, by_entity = _sector_maps(con)
    extra_isin, extra_entity = _extra_sector_maps(con)
    sector = panel["sector"] if "sector" in panel else pd.Series(pd.NA, index=panel.index, dtype="string")
    sector = sector.astype("string")
    isin_key = panel["isin"].astype("string")
    entity_key = panel["entity_id"].astype("string")
    sector = (sector.fillna(isin_key.map(by_isin)).fillna(entity_key.map(by_entity))
              .fillna(isin_key.map(extra_isin)).fillna(entity_key.map(extra_entity)))
    panel = panel.copy()
    panel["sector"] = _normalize_sector(sector.fillna("Unknown"))
    panel.loc[panel["sector"].isna() | (panel["sector"].astype(str).str.strip() == ""), "sector"] = "Unknown"
    return panel


def _load_sessions(con, panel_dates: pd.Series) -> pd.DatetimeIndex:
    if _has_table(con, "px_daily"):
        try:
            got = con.execute(
                "SELECT DISTINCT date FROM px_daily WHERE exch = 'NSE' ORDER BY date"
            ).df()
            sessions = pd.DatetimeIndex(pd.to_datetime(got["date"])).normalize()
            if len(sessions) >= 20:
                return sessions
        except duckdb.Error:
            pass
    if _has_table(con, "index_tri"):
        got = con.execute(
            "SELECT DISTINCT date FROM index_tri WHERE index_name = 'NIFTY 500' ORDER BY date"
        ).df()
        sessions = pd.DatetimeIndex(pd.to_datetime(got["date"])).normalize()
        if len(sessions):
            return sessions
    return pd.DatetimeIndex(pd.to_datetime(panel_dates).normalize().unique()).sort_values()


def _load_filings(con, sessions: pd.DatetimeIndex) -> pd.DataFrame:
    """All filing versions with causal basis label and PIT avail_date (15:30 IST rule)."""
    raw = con.execute(
        """SELECT file, trading_isin, taxonomy, consolidated, period_end, fy_start, known_at_utc,
                  RevenueFromOperations AS rev, ProfitLossForPeriod AS pat, InterestEarned AS interest,
                  Expenses AS expense, FinanceCosts AS fin_cost,
                  DepreciationDepletionAndAmortisationExpense AS dep,
                  ExceptionalItemsBeforeTax AS excbt_q,
                  ytd_RevenueFromOperations AS ytd_rev, ytd_ProfitLossForPeriod AS ytd_pat,
                  PaidUpValueOfEquityShareCapital AS pu, FaceValueOfEquityShareCapital AS fv
           FROM results_key WHERE period_end >= '2016-01-01'"""
    ).df()
    marks = ",".join("?" * len(NONRECURRING_CONCEPTS))
    facts = con.execute(
        f"""SELECT file, concept, context, max(value) AS value FROM results_facts
            WHERE concept IN ({marks}) AND context IN ('OneD', 'FourD') AND value IS NOT NULL
            GROUP BY ALL""",
        list(NONRECURRING_CONCEPTS),
    ).df()
    if len(facts):
        short = {"ProfitLossFromDiscontinuedOperationsAfterTax": "disc",
                 "ExceptionalItemsBeforeTax": "excbt", "ExceptionalItems": "exc",
                 "ExtraordinaryItems": "extra"}
        facts["col"] = facts["concept"].map(short) + np.where(facts["context"].eq("OneD"), "_q", "_ytd")
        wide = facts.pivot_table(index="file", columns="col", values="value", aggfunc="max").reset_index()
        wide = wide.drop(columns=[c for c in ("excbt_q",) if c in wide])
        raw = raw.merge(wide, on="file", how="left")
    # Time-aware (T-307 r3): segment whose window holds known_at_utc; no fan-out.
    raw = fw._attach_entity(raw, con, isin_col="trading_isin", date_col="known_at_utc", how="left")
    raw = raw.dropna(subset=["entity_id", "period_end", "known_at_utc"]).copy()
    raw["entity_id"] = raw["entity_id"].astype(str)
    raw["rev"] = raw["rev"].fillna(raw["interest"])
    raw["period_end"] = pd.to_datetime(raw["period_end"], errors="coerce").dt.normalize()
    raw = raw.dropna(subset=["period_end"])
    raw = recurring_pat(raw)
    cons = raw["consolidated"].astype("string")
    raw["basis"] = np.where(cons.eq("Consolidated"), "Consolidated",
                            np.where(cons.isin(["Standalone", "Non-Consolidated"]), "Standalone", None))
    raw = raw[raw["basis"].notna()].copy()
    raw["avail_date"] = fw.pit_sessions(raw["known_at_utc"], sessions)
    raw["fy_start"] = pd.to_datetime(raw["fy_start"], errors="coerce")
    raw["fy_label"] = fw.fiscal_key(raw["period_end"], raw["fy_start"]).astype(str)
    return raw.reset_index(drop=True)


def _quarantine(filings: pd.DataFrame) -> pd.DataFrame:
    """Blank unit-glitch filings (per entity+basis, latest version per period decides)."""
    if filings.empty:
        return filings
    work = filings.copy()
    work["_ekey"] = work["entity_id"].astype(str) + "|" + work["basis"].astype(str)
    last = (work.sort_values(["_ekey", "period_end", "known_at_utc"])
            .drop_duplicates(["_ekey", "period_end"], keep="last"))
    probe = last.drop(columns=["entity_id"]).rename(columns={"_ekey": "entity_id"})
    need = ["entity_id", "period_end", "rev", "ytd_rev", "pat", "ytd_pat", "fy_start", "file", "pu", "fv"]
    for c in need:
        if c not in probe:
            probe[c] = np.nan
    _, bad_files, _ = quarantine_scale_glitches(probe[need + [c for c in QUARTER_VALUE_COLS if c in probe and c not in need]])
    out = filings.copy()
    if bad_files:
        mask = out["file"].isin(bad_files)
        cols = [c for c in QUARTER_VALUE_COLS if c in out] + [c for c in ("pu", "fv") if c in out]
        out.loc[mask, cols] = np.nan
    return out


_VAL_COLS = ["rev", "ytd_rev", "pat", "ytd_pat", "pat_rec", "ytd_pat_rec", "expense", "fin_cost", "dep"]


def _fiscal_labels(period_ends: pd.DatetimeIndex, fy_starts: pd.Series) -> np.ndarray:
    lab = fw.fiscal_key(pd.Series(period_ends), fy_starts.reset_index(drop=True))
    return lab.astype(str).to_numpy()


def _q_at(i, known, fy, cur, out):
    """Recompute derived quarters at index i from current known versions."""
    def quarter(reported, ytd):
        if np.isfinite(reported[i]):
            return reported[i]
        if not known[i] or not np.isfinite(ytd[i]):
            return np.nan
        if i > 0 and fy[i] == fy[i - 1]:
            return ytd[i] - ytd[i - 1] if np.isfinite(ytd[i - 1]) else np.nan
        return ytd[i]

    rq = quarter(cur["rev"], cur["ytd_rev"])
    out["rev_q"][i] = rq
    out["pat_q"][i] = quarter(cur["pat"], cur["ytd_pat"])
    out["patrec_q"][i] = quarter(cur["pat_rec"], cur["ytd_pat_rec"])
    exp = cur["expense"][i]
    if np.isfinite(exp) and np.isfinite(rq):
        fin = cur["fin_cost"][i] if np.isfinite(cur["fin_cost"][i]) else 0.0
        dep = cur["dep"][i] if np.isfinite(cur["dep"][i]) else 0.0
        out["op_q"][i] = rq - (exp - fin - dep)
    else:
        out["op_q"][i] = np.nan


def _window_sum(arr, end, periods_ns):
    """TTM sum ending at end (4 quarters, span 250-290d) or NaN."""
    if end < 3:
        return np.nan
    span = (periods_ns[end] - periods_ns[end - 3]) / 86_400_000_000_000
    if not (TTM_SPAN[0] <= span <= TTM_SPAN[1]):
        return np.nan
    w = arr[end - 3:end + 1]
    return float(w.sum()) if np.all(np.isfinite(w)) else np.nan


def _span_days(periods_ns, a, b):
    return (periods_ns[a] - periods_ns[b]) / 86_400_000_000_000


def _ttm_yoy(rev_q, patrec_q, periods_ns, i):
    """(rev_yoy, pat_yoy_rec) at anchor i using the max(|pat|, 2% rev) denominator."""
    if i < 7:
        return np.nan, np.nan
    if not (TTM8_SPAN[0] <= _span_days(periods_ns, i, i - 7) <= TTM8_SPAN[1]):
        return np.nan, np.nan
    rev0, revp = _window_sum(rev_q, i, periods_ns), _window_sum(rev_q, i - 4, periods_ns)
    pat0, patp = _window_sum(patrec_q, i, periods_ns), _window_sum(patrec_q, i - 4, periods_ns)
    rev_yoy = rev0 / revp - 1.0 if np.isfinite(rev0) and np.isfinite(revp) and revp > 0 else np.nan
    pat_yoy = np.nan
    if np.isfinite(pat0) and np.isfinite(patp) and np.isfinite(revp) and revp > 0:
        denom = max(abs(patp), PAT_FLOOR * revp)
        pat_yoy = (pat0 - patp) / denom if denom > 0 else np.nan
    return rev_yoy, pat_yoy


def _pat_change(cur, prev, rev_prev):
    if not (np.isfinite(cur) and np.isfinite(prev) and np.isfinite(rev_prev) and rev_prev > 0):
        return np.nan
    denom = max(abs(prev), PAT_FLOOR * rev_prev)
    return (cur - prev) / denom if denom > 0 else np.nan


def _snapshot_features(rev_q, patq, patrec_q, op_q, periods_ns, i0):
    f = {c: np.nan for c in _SNAPSHOT_FEATURES}
    f["ttm_rev_0"] = _window_sum(rev_q, i0, periods_ns)
    f["ttm_pat_rec_0"] = _window_sum(patrec_q, i0, periods_ns)
    f["ttm_pat_rep_0"] = _window_sum(patq, i0, periods_ns)
    f["ttm_op_0"] = _window_sum(op_q, i0, periods_ns)
    f["ttm_rev_prev4"] = _window_sum(rev_q, i0 - 4, periods_ns) if i0 >= 4 else np.nan
    f["ttm_pat_rec_prev4"] = _window_sum(patrec_q, i0 - 4, periods_ns) if i0 >= 4 else np.nan
    if i0 >= 3 and np.isfinite(rev_q[i0 - 3]) and np.isfinite(rev_q[i0 - 2]):
        f["h_prev_rev"] = float(rev_q[i0 - 3] + rev_q[i0 - 2])
    if i0 >= 3 and np.isfinite(patrec_q[i0 - 3]) and np.isfinite(patrec_q[i0 - 2]):
        f["h_prev_pat_rec"] = float(patrec_q[i0 - 3] + patrec_q[i0 - 2])
    rev_yoy, pat_yoy = _ttm_yoy(rev_q, patrec_q, periods_ns, i0)
    f["ttm_rev_yoy"], f["ttm_pat_yoy_rec"] = rev_yoy, pat_yoy
    if i0 >= 1:
        rp, pp = _ttm_yoy(rev_q, patrec_q, periods_ns, i0 - 1)
        f["rev_accel"] = rev_yoy - rp if np.isfinite(rev_yoy) and np.isfinite(rp) else np.nan
        f["pat_accel"] = pat_yoy - pp if np.isfinite(pat_yoy) and np.isfinite(pp) else np.nan
    if i0 >= 4 and Q_YOY_SPAN[0] <= _span_days(periods_ns, i0, i0 - 4) <= Q_YOY_SPAN[1]:
        if np.isfinite(rev_q[i0]) and np.isfinite(rev_q[i0 - 4]) and rev_q[i0 - 4] > 0:
            f["q_rev_yoy"] = rev_q[i0] / rev_q[i0 - 4] - 1.0
        f["q_pat_yoy_rec"] = _pat_change(patrec_q[i0], patrec_q[i0 - 4], rev_q[i0 - 4])
    if i0 >= 5 and Q_YOY_SPAN[0] <= _span_days(periods_ns, i0 - 1, i0 - 5) <= Q_YOY_SPAN[1]:
        r_cur = rev_q[i0] + rev_q[i0 - 1] if np.all(np.isfinite(rev_q[i0 - 1:i0 + 1])) else np.nan
        r_prev = rev_q[i0 - 5] + rev_q[i0 - 4] if np.all(np.isfinite(rev_q[i0 - 5:i0 - 3])) else np.nan
        p_cur = patrec_q[i0] + patrec_q[i0 - 1] if np.all(np.isfinite(patrec_q[i0 - 1:i0 + 1])) else np.nan
        p_prev = patrec_q[i0 - 5] + patrec_q[i0 - 4] if np.all(np.isfinite(patrec_q[i0 - 5:i0 - 3])) else np.nan
        if np.isfinite(r_cur) and np.isfinite(r_prev) and r_prev > 0:
            f["q2_rev_yoy"] = r_cur / r_prev - 1.0
        f["q2_pat_yoy_rec"] = _pat_change(p_cur, p_prev, r_prev)
    ttm_rev0, ttm_pat0, ttm_op0 = f["ttm_rev_0"], f["ttm_pat_rec_0"], f["ttm_op_0"]
    ttm_revp, ttm_patp = f["ttm_rev_prev4"], f["ttm_pat_rec_prev4"]
    ttm_opp = _window_sum(op_q, i0 - 4, periods_ns) if i0 >= 4 else np.nan
    if np.isfinite(ttm_rev0) and ttm_rev0 > 0:
        f["op_margin"] = ttm_op0 / ttm_rev0 if np.isfinite(ttm_op0) else np.nan
        f["pat_margin_rec"] = ttm_pat0 / ttm_rev0 if np.isfinite(ttm_pat0) else np.nan
        f["log_ttm_rev"] = float(np.log(ttm_rev0))
    if np.isfinite(ttm_revp) and ttm_revp > 0:
        prev_opm = ttm_opp / ttm_revp if np.isfinite(ttm_opp) else np.nan
        prev_patpm = ttm_patp / ttm_revp if np.isfinite(ttm_patp) else np.nan
        if np.isfinite(f["op_margin"]) and np.isfinite(prev_opm):
            f["op_margin_chg"] = f["op_margin"] - prev_opm
        if np.isfinite(f["pat_margin_rec"]) and np.isfinite(prev_patpm):
            f["pat_margin_chg"] = f["pat_margin_rec"] - prev_patpm
    if i0 >= 1 and np.isfinite(rev_q[i0]) and rev_q[i0] > 0 and np.isfinite(patrec_q[i0]):
        q_pm = patrec_q[i0] / rev_q[i0]
        lag_rev, lag_pat = _window_sum(rev_q, i0 - 1, periods_ns), _window_sum(patrec_q, i0 - 1, periods_ns)
        if np.isfinite(lag_rev) and lag_rev > 0 and np.isfinite(lag_pat):
            f["q_margin_surprise"] = q_pm - lag_pat / lag_rev
    # surprises need q yoy computed above; recompute now that they exist
    if i0 >= 1:
        rp, pp = _ttm_yoy(rev_q, patrec_q, periods_ns, i0 - 1)
        f["q_rev_surprise_yoy"] = f["q_rev_yoy"] - rp if np.isfinite(f["q_rev_yoy"]) and np.isfinite(rp) else np.nan
        f["q_pat_surprise_yoy"] = f["q_pat_yoy_rec"] - pp if np.isfinite(f["q_pat_yoy_rec"]) and np.isfinite(pp) else np.nan
    return f


def _build_snapshots_and_forward(filings: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Single-pass per (entity, basis) as-of snapshots + final-vintage forward targets."""
    snap_cols = ["entity_id", "basis", "avail_date", "period_end", "q0_avail",
                 "n_periods_known"] + _SNAPSHOT_FEATURES + [
                 "ttm_rev_0", "ttm_pat_rec_0", "ttm_pat_rep_0", "ttm_rev_prev4",
                 "ttm_pat_rec_prev4", "h_prev_rev", "h_prev_pat_rec"]
    fwd_cols = ["entity_id", "basis", "period_end",
                "fwd2_rev", "fwd2_patrec", "known2",
                "fwd4_rev", "fwd4_patrec", "known4",
                "fwd8_rev", "fwd8_patrec", "known8"]
    if filings.empty:
        return pd.DataFrame(columns=snap_cols), pd.DataFrame(columns=fwd_cols)

    f = filings.sort_values(["entity_id", "basis", "period_end", "avail_date", "known_at_utc"]).reset_index(drop=True)
    if "fy_label" not in f.columns:
        f["fy_label"] = fw.fiscal_key(f["period_end"], f["fy_start"]).astype(str)

    ent_arr = f["entity_id"].astype(str).to_numpy()
    bas_arr = f["basis"].astype(str).to_numpy()
    p_ns_all = f["period_end"].to_numpy(dtype="datetime64[ns]").astype("int64")
    av_ts_all = pd.to_datetime(f["avail_date"]).to_numpy(dtype="datetime64[ns]")
    av_ns_all = av_ts_all.astype("int64")
    nat_ns = np.datetime64("NaT", "ns").astype("int64")
    fy_all = f["fy_label"].to_numpy()
    cols_present = [c for c in _VAL_COLS if c in f.columns]
    val_arrs = {c: f[c].to_numpy(dtype=float) for c in cols_present}
    missing_cols = [c for c in _VAL_COLS if c not in cols_present]

    # Identify group boundaries on sorted (entity_id, basis)
    n_rows = len(f)
    grp_change = np.empty(n_rows, dtype=bool)
    grp_change[0] = True
    if n_rows > 1:
        grp_change[1:] = (ent_arr[1:] != ent_arr[:-1]) | (bas_arr[1:] != bas_arr[:-1])
    grp_starts = np.flatnonzero(grp_change)
    grp_ends = np.append(grp_starts[1:], n_rows)

    snap_rows = []
    fwd_rows = []

    for gs, ge in zip(grp_starts, grp_ends):
        entity = ent_arr[gs]
        basis = bas_arr[gs]
        p_sub = p_ns_all[gs:ge]
        # Unique sorted periods in this group
        p_chg = np.empty(ge - gs, dtype=bool)
        p_chg[0] = True
        if ge - gs > 1:
            p_chg[1:] = p_sub[1:] != p_sub[:-1]
        p_idx_starts = np.flatnonzero(p_chg)
        p_idx_ends = np.append(p_idx_starts[1:], ge - gs)
        n = len(p_idx_starts)
        periods_ns = p_sub[p_idx_starts]
        periods_ts = pd.to_datetime(periods_ns, unit="ns")
        fy = fy_all[gs + p_idx_starts]

        # Build snapshots as-of each distinct avail_date in integer ns
        cur = {c: np.full(n, np.nan) for c in _VAL_COLS}
        out = {k: np.full(n, np.nan) for k in ("rev_q", "pat_q", "patrec_q", "op_q")}
        known = np.zeros(n, dtype=bool)
        cur_avail_ns = np.full(n, nat_ns, dtype="int64")
        ptr = np.zeros(n, dtype=int)

        events: dict[int, list[int]] = {}
        for i in range(n):
            a0 = gs + p_idx_starts[i]
            a1 = gs + p_idx_ends[i]
            for r in range(a0, a1):
                av = int(av_ns_all[r])
                if av != nat_ns:
                    events.setdefault(av, []).append(i)

        i0 = -1
        n_known = 0
        for av_ns in sorted(events):
            for i in events[av_ns]:
                a0 = gs + p_idx_starts[i]
                a1 = gs + p_idx_ends[i]
                while ptr[i] < (a1 - a0):
                    r = a0 + ptr[i]
                    rav = int(av_ns_all[r])
                    if rav == nat_ns or rav > av_ns:
                        break
                    for c in cols_present:
                        cur[c][i] = val_arrs[c][r]
                    for c in missing_cols:
                        cur[c][i] = np.nan
                    cur_avail_ns[i] = rav
                    ptr[i] += 1
                if not known[i]:
                    known[i] = True
                    n_known += 1
                _q_at(i, known, fy, cur, out)
                if i + 1 < n:
                    _q_at(i + 1, known, fy, cur, out)
                if i > i0:
                    i0 = i
            if i0 < 0:
                continue
            feats = _snapshot_features(out["rev_q"], out["pat_q"], out["patrec_q"], out["op_q"], periods_ns, i0)
            snap_rows.append({
                "entity_id": entity, "basis": basis,
                "avail_date": pd.Timestamp(av_ns, unit="ns"),
                "period_end": periods_ts[i0],
                "q0_avail": pd.Timestamp(int(cur_avail_ns[i0]), unit="ns") if cur_avail_ns[i0] != nat_ns else pd.NaT,
                "n_periods_known": n_known, **feats,
            })

        # Final-vintage forward targets from last version per period
        cur_f = {c: np.full(n, np.nan) for c in _VAL_COLS}
        avail_latest = np.full(n, nat_ns, dtype="int64")
        known_f = np.ones(n, dtype=bool)
        for i in range(n):
            r_last = gs + p_idx_ends[i] - 1
            for c in cols_present:
                cur_f[c][i] = val_arrs[c][r_last]
            avail_latest[i] = int(av_ns_all[r_last])
        out_f = {k: np.full(n, np.nan) for k in ("rev_q", "pat_q", "patrec_q", "op_q")}
        for i in range(n):
            _q_at(i, known_f, fy, cur_f, out_f)
        rev_qf, pat_qf = out_f["rev_q"], out_f["patrec_q"]

        def _blk(i, start, count):
            end = i + start + count
            if end > n:
                return np.nan, np.nan, pd.NaT
            sl = slice(i + start, end)
            r = rev_qf[sl]
            p = pat_qf[sl]
            if not (np.all(np.isfinite(r)) and np.all(np.isfinite(p))):
                return np.nan, np.nan, pd.NaT
            avs = avail_latest[sl]
            if np.any(avs == nat_ns):
                return float(r.sum()), float(p.sum()), pd.NaT
            return float(r.sum()), float(p.sum()), pd.Timestamp(int(avs.max()), unit="ns")

        for i in range(n):
            rec = {"entity_id": entity, "basis": basis, "period_end": periods_ts[i]}
            r2, p2, k2 = _blk(i, 1, 2)
            gap2 = _span_days(periods_ns, i + 2, i) if i + 2 < n else -1
            ok2 = GAP_2Q[0] <= gap2 <= GAP_2Q[1]
            rec["fwd2_rev"], rec["fwd2_patrec"] = (r2, p2) if ok2 else (np.nan, np.nan)
            rec["known2"] = k2 if ok2 else pd.NaT
            r4, p4, k4 = _blk(i, 1, 4)
            gap4 = _span_days(periods_ns, i + 4, i) if i + 4 < n else -1
            ok4 = GAP_4Q[0] <= gap4 <= GAP_4Q[1]
            rec["fwd4_rev"], rec["fwd4_patrec"] = (r4, p4) if ok4 else (np.nan, np.nan)
            rec["known4"] = k4 if ok4 else pd.NaT
            r8, p8, k8 = _blk(i, 5, 4)
            gap8 = _span_days(periods_ns, i + 8, i) if i + 8 < n else -1
            span8 = _span_days(periods_ns, i + 8, i + 5) if i + 8 < n else -1
            ok8 = GAP_8Q[0] <= gap8 <= GAP_8Q[1] and TTM_SPAN[0] <= span8 <= TTM_SPAN[1]
            rec["fwd8_rev"], rec["fwd8_patrec"] = (r8, p8) if ok8 else (np.nan, np.nan)
            rec["known8"] = k8 if ok8 else pd.NaT
            fwd_rows.append(rec)

    snap_df = pd.DataFrame(snap_rows)
    if not snap_df.empty:
        snap_df["entity_id"] = snap_df["entity_id"].astype(str)
        snap_df = snap_df.sort_values(["entity_id", "basis", "avail_date"]).reset_index(drop=True)
    else:
        snap_df = pd.DataFrame(columns=snap_cols)
    fwd_df = pd.DataFrame(fwd_rows)
    if not fwd_df.empty:
        fwd_df["entity_id"] = fwd_df["entity_id"].astype(str)
        fwd_df = fwd_df.sort_values(["entity_id", "basis", "period_end"]).reset_index(drop=True)
    else:
        fwd_df = pd.DataFrame(columns=fwd_cols)
    return snap_df, fwd_df


def _attach_basis(panel: pd.DataFrame, snap: pd.DataFrame, basis: str, suffix: str) -> pd.DataFrame:
    cols = (["period_end", "q0_avail", "n_periods_known"] + _SNAPSHOT_FEATURES +
            ["ttm_rev_0", "ttm_pat_rec_0", "ttm_pat_rep_0", "ttm_rev_prev4",
             "ttm_pat_rec_prev4", "h_prev_rev", "h_prev_pat_rec"])
    if "basis" not in snap or "avail_date" not in snap:
        right = pd.DataFrame(columns=["entity_id", "avail_date", "period_end", "q0_avail", "n_periods_known"] + cols)
    else:
        right = snap[snap["basis"].eq(basis)].sort_values("avail_date").copy()
    right = right.rename(columns={"avail_date": f"snap_avail{suffix}", "period_end": f"period_end{suffix}",
                                  "q0_avail": f"q0_avail{suffix}", "n_periods_known": f"n_periods{suffix}"})
    rename = {c: f"{c}{suffix}" for c in cols if c not in ("period_end", "q0_avail", "n_periods_known")}
    right = right.rename(columns=rename)
    keep = ["entity_id", f"snap_avail{suffix}", f"period_end{suffix}", f"q0_avail{suffix}", f"n_periods{suffix}"] + \
           [f"{c}{suffix}" for c in cols if c not in ("period_end", "q0_avail", "n_periods_known")]
    left = panel.sort_values("date").reset_index(drop=True)
    if right.empty:
        for c in keep:
            if c not in left:
                is_date = c.startswith(("snap_avail", "period_end", "q0_avail"))
                left[c] = pd.NaT if is_date else np.nan
        return left.sort_values(["date", "entity_id"]).reset_index(drop=True)
    right = right[keep].copy()
    right["entity_id"] = right["entity_id"].astype(str)
    left["entity_id"] = left["entity_id"].astype(str)
    right[f"snap_avail{suffix}"] = pd.to_datetime(right[f"snap_avail{suffix}"]).astype("datetime64[ns]")
    left["date"] = pd.to_datetime(left["date"]).astype("datetime64[ns]")
    merged = pd.merge_asof(left, right.sort_values(f"snap_avail{suffix}"),
                           left_on="date", right_on=f"snap_avail{suffix}", by="entity_id", direction="backward")
    return merged.sort_values(["date", "entity_id"]).reset_index(drop=True)


def _pead(panel: pd.DataFrame, con, sessions: pd.DatetimeIndex) -> pd.Series:
    """5-session excess return over NIFTY 500 TRI after Q0 avail; NaN until avail+5 <= date."""
    out = pd.Series(np.nan, index=panel.index, dtype=float)
    if not _has_table(con, "px_daily") or not _has_table(con, "index_tri") or panel.empty:
        return out
    sess_norm = pd.DatetimeIndex(sessions).normalize()
    q0 = pd.to_datetime(panel["q0_avail"], errors="coerce").dt.normalize()
    dt = pd.to_datetime(panel["date"], errors="coerce").dt.normalize()
    ja = sess_norm.get_indexer(q0)
    je = ja + 5
    sess_ns = sess_norm.to_numpy(dtype="datetime64[ns]")
    dt_ns = dt.to_numpy(dtype="datetime64[ns]")
    valid = (ja >= 0) & (je < len(sess_norm)) & pd.notna(dt)
    end_ok = np.zeros(len(panel), dtype=bool)
    end_ok[valid] = sess_ns[je[valid]] <= dt_ns[valid]
    if not end_ok.any():
        return out
    ents = panel.loc[end_ok, "entity_id"].to_numpy()
    d0 = sess_ns[ja[end_ok]]
    d1 = sess_ns[je[end_ok]]
    pairs = pd.DataFrame({
        "entity_id": np.concatenate([ents, ents]),
        "date": pd.to_datetime(np.concatenate([d0, d1])),
    }).drop_duplicates()
    con.register("_t279_pairs", pairs)
    try:
        px = con.execute(
            """SELECT entity_id, date, tr_close FROM (
                 SELECT p.entity_id, p.date, p.tr_close,
                        row_number() OVER (PARTITION BY p.entity_id, p.date ORDER BY (p.exch = 'NSE') DESC) rn
                 FROM px_daily p JOIN _t279_pairs q USING (entity_id, date)) WHERE rn = 1"""
        ).df()
    finally:
        con.unregister("_t279_pairs")
    px["date"] = pd.to_datetime(px["date"]).dt.normalize()
    px_map = dict(zip(zip(px["entity_id"], px["date"]), px["tr_close"]))
    tri_df = con.execute(
        "SELECT date, tri FROM index_tri WHERE index_name = 'NIFTY 500' AND tri IS NOT NULL"
    ).df()
    tri_df["date"] = pd.to_datetime(tri_df["date"]).dt.normalize()
    tri_map = dict(zip(tri_df["date"], tri_df["tri"].astype(float)))
    d0_ts = pd.to_datetime(d0)
    d1_ts = pd.to_datetime(d1)
    vals = np.full(len(ents), np.nan, dtype=float)
    for k, (ent, s0, s1) in enumerate(zip(ents, d0_ts, d1_ts)):
        p0, p1 = px_map.get((ent, s0)), px_map.get((ent, s1))
        t0, t1 = tri_map.get(s0), tri_map.get(s1)
        if p0 and p1 and t0 and t1 and p0 > 0 and t0 > 0:
            vals[k] = (p1 / p0 - 1.0) - (t1 / t0 - 1.0)
    out.iloc[np.flatnonzero(end_ok)] = vals
    return out


def build_targets_and_results(
    snapshot: Path, panel_path: Path, out_parquet: Path | None = None
) -> pd.DataFrame:
    """Causal trailing results features plus 2Q/4Q/8Q growth targets on the panel grid."""
    snapshot, panel_path = Path(snapshot), Path(panel_path)
    panel = _read_panel(panel_path)
    panel["size_bucket"] = _size_buckets(panel)
    con = duckdb.connect(str(snapshot), read_only=True)
    try:
        panel = _apply_sectors(panel, con)
        sessions = _load_sessions(con, panel["date"])
        filings = _quarantine(_load_filings(con, sessions))
        snap, fwd = _build_snapshots_and_forward(filings)
        merged = _attach_basis(panel, snap, "Consolidated", "_cons")
        merged = _attach_basis(merged, snap, "Standalone", "_stand")
        # PEAD inputs after basis choice below needs q0_avail; attach choice first via temp frame.
        use_cons = merged["n_periods_cons"].fillna(0) >= 4
        chosen = pd.DataFrame(index=merged.index)
        chosen["use_cons"] = use_cons
        for c in _SNAPSHOT_FEATURES + ["ttm_rev_0", "ttm_pat_rec_0", "ttm_pat_rep_0",
                                      "ttm_rev_prev4", "ttm_pat_rec_prev4", "h_prev_rev", "h_prev_pat_rec"]:
            chosen[c] = merged[f"{c}_cons"].where(use_cons, merged[f"{c}_stand"])
        chosen["period_end"] = merged["period_end_cons"].where(use_cons, merged["period_end_stand"])
        chosen["q0_avail"] = merged["q0_avail_cons"].where(use_cons, merged["q0_avail_stand"])
        chosen["snap_avail"] = merged["snap_avail_cons"].where(use_cons, merged["snap_avail_stand"])
        has_snap = chosen["period_end"].notna()
        chosen["basis"] = np.where(use_cons & has_snap, "Consolidated", np.where(has_snap, "Standalone", ""))
        out = pd.concat([merged[["entity_id", "isin", "date", "sector", "size_bucket"]],
                         chosen], axis=1)
        out["entity_id"] = out["entity_id"].astype(str)
        out["basis"] = out["basis"].astype(str)
        if len(fwd):
            fwd["entity_id"] = fwd["entity_id"].astype(str)
            fwd["basis"] = fwd["basis"].astype(str)
            out = out.merge(fwd, on=["entity_id", "basis", "period_end"], how="left")
        else:
            for c in ("fwd2_rev", "fwd2_patrec", "fwd4_rev", "fwd4_patrec", "fwd8_rev", "fwd8_patrec"):
                out[c] = np.nan
            for c in ("known2", "known4", "known8"):
                out[c] = pd.NaT
        age = (out["date"] - pd.to_datetime(out["period_end"])).dt.days
        stale = out["period_end"].isna() | (age > STALE_DAYS)
        out.loc[stale, _SNAPSHOT_FEATURES] = np.nan
        out.loc[stale, ["ttm_rev_0", "ttm_pat_rec_0", "ttm_pat_rep_0", "h_prev_rev", "h_prev_pat_rec"]] = np.nan

        def _known(col):
            k = pd.to_datetime(out[col])
            return k.where(k.notna() & (k > out["date"]))

        out["known_date_2q"] = _known("known2")
        out["known_date_4q"] = _known("known4")
        out["known_date_8q"] = _known("known8")
        h_rev, h_pat = out["h_prev_rev"], out["h_prev_pat_rec"]
        ttm_rev, ttm_pat = out["ttm_rev_0"], out["ttm_pat_rec_0"]
        denom_h = pd.concat([h_pat.abs(), (PAT_FLOOR * h_rev).abs()], axis=1).max(axis=1)
        denom_t = pd.concat([ttm_pat.abs(), (PAT_FLOOR * ttm_rev).abs()], axis=1).max(axis=1)
        out["target_rev_2q"] = ((out["fwd2_rev"] - h_rev) / h_rev).where(
            h_rev.ge(MIN_H_PREV_REV) & out["fwd2_rev"].notna() & out["known_date_2q"].notna() & ~stale)
        out["target_pat_2q"] = ((out["fwd2_patrec"] - h_pat) / denom_h).where(
            (denom_h > 0) & h_rev.gt(0) & out["fwd2_patrec"].notna() & out["known_date_2q"].notna() & ~stale)
        out["target_rev_4q"] = ((out["fwd4_rev"] - ttm_rev) / ttm_rev).where(
            ttm_rev.ge(MIN_TTM_REV) & out["fwd4_rev"].notna() & out["known_date_4q"].notna() & ~stale)
        out["target_pat_4q"] = ((out["fwd4_patrec"] - ttm_pat) / denom_t).where(
            (denom_t > 0) & ttm_rev.gt(0) & out["fwd4_patrec"].notna() & out["known_date_4q"].notna() & ~stale)
        out["target_rev_8q"] = ((out["fwd8_rev"] - ttm_rev) / ttm_rev).where(
            ttm_rev.ge(MIN_TTM_REV) & out["fwd8_rev"].notna() & out["known_date_8q"].notna() & ~stale)
        out["target_pat_8q"] = ((out["fwd8_patrec"] - ttm_pat) / denom_t).where(
            (denom_t > 0) & ttm_rev.gt(0) & out["fwd8_patrec"].notna() & out["known_date_8q"].notna() & ~stale)
        out["naive_rev_2q"] = out["ttm_rev_yoy"]
        out["naive_pat_2q"] = out["ttm_pat_yoy_rec"]
        out["naive_rev_4q"] = out["ttm_rev_yoy"]
        out["naive_pat_4q"] = out["ttm_pat_yoy_rec"]
        out["naive_rev_8q"] = (1.0 + out["ttm_rev_yoy"].clip(-0.8, 2.0)) ** 2 - 1.0
        out["naive_pat_8q"] = 2.0 * out["ttm_pat_yoy_rec"].clip(-1.0, 2.0)
        out.loc[stale, ["naive_rev_2q", "naive_pat_2q", "naive_rev_4q", "naive_pat_4q",
                         "naive_rev_8q", "naive_pat_8q",
                         "target_rev_2q", "target_pat_2q", "target_rev_4q", "target_pat_4q",
                         "target_rev_8q", "target_pat_8q"]] = np.nan
        out["days_since_last_result"] = (out["date"] - pd.to_datetime(out["snap_avail"])).dt.days.astype(float)
        out.loc[stale, "days_since_last_result"] = np.nan
        pead_frame = out[["entity_id", "date", "q0_avail"]].copy()
        pead_frame = pead_frame.where(~stale)
        out["pead_car_5d"] = _pead(pead_frame, con, sessions).to_numpy()
        for c in ("roe", "ocf_to_pat", "op_margin_pctile", "pat_pctile"):
            out[c] = (pd.to_numeric(merged[c], errors="coerce") if c in merged
                      else pd.Series(np.nan, index=out.index, dtype=float))
        net_debt = pd.to_numeric(merged["net_debt"], errors="coerce") if "net_debt" in merged \
            else pd.Series(np.nan, index=out.index, dtype=float)
        out["net_debt_to_rev"] = (net_debt / ttm_rev.where(ttm_rev > 0)).to_numpy()
        if "is_financial" in merged:
            out["is_financial"] = merged["is_financial"].fillna(False).astype(bool).to_numpy()
        else:
            out["is_financial"] = out["sector"].eq("Financial Services").to_numpy()
        if "is_exceptional_heavy" in merged:
            out["is_exceptional_heavy"] = merged["is_exceptional_heavy"].fillna(False).astype(bool).to_numpy()
        else:
            size = np.fmax(ttm_pat.abs().fillna(0), 0.01 * ttm_rev.abs().fillna(0))
            heavy = ((out["ttm_pat_rep_0"] - ttm_pat).abs() > 0.25 * size).where(
                out["ttm_pat_rep_0"].notna() & ttm_pat.notna(), False)
            out["is_exceptional_heavy"] = heavy.fillna(False).astype(bool).to_numpy()
    finally:
        con.close()
    keep = (["entity_id", "isin", "date", "sector", "size_bucket", "basis", "period_end"] +
            list(RESULTS_FEATURES) +
            ["target_rev_2q", "target_rev_4q", "target_rev_8q",
             "target_pat_2q", "target_pat_4q", "target_pat_8q",
             "naive_rev_2q", "naive_pat_2q", "naive_rev_4q", "naive_pat_4q",
             "naive_rev_8q", "naive_pat_8q",
             "known_date_2q", "known_date_4q", "known_date_8q",
             "ttm_rev_0", "ttm_pat_rec_0", "h_prev_rev", "h_prev_pat_rec"])
    for c in keep:
        if c not in out:
            out[c] = np.nan
    result = out[keep].sort_values(["date", "entity_id"]).reset_index(drop=True)
    if out_parquet is not None:
        out_parquet = Path(out_parquet)
        out_parquet.parent.mkdir(parents=True, exist_ok=True)
        tmp = out_parquet.with_suffix(".tmp.parquet")
        result.to_parquet(tmp, index=False)
        os.replace(tmp, out_parquet)
    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="PIT 2Q/4Q/8Q forecaster targets (T-279)")
    ap.add_argument("--snapshot", required=True)
    ap.add_argument("--panel", required=True)
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    df = build_targets_and_results(Path(args.snapshot), Path(args.panel),
                                   Path(args.out) if args.out else None)
    print(f"rows={len(df)}")
    for c in ("target_rev_2q", "target_rev_4q", "target_rev_8q",
              "target_pat_2q", "target_pat_4q", "target_pat_8q"):
        print(f"{c}: {int(df[c].notna().sum())}")
    leaks = 0
    for kc in ("known_date_2q", "known_date_4q", "known_date_8q"):
        leaks += int((pd.to_datetime(df[kc]) <= df["date"]).sum())
    print(f"leak_rows={leaks}")
    print(f"sector_unknown={int(df['sector'].eq('Unknown').sum())}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
