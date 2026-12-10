"""T-118: which point-in-time facts explain forward 6m / 12m / 24m excess returns.

Research prototype, not pipeline code. Reads the dated DuckDB snapshot read-only,
builds a monthly panel (universe x factors x forward total returns) and reports
rank-IC, quintile spread and Fama-MacBeth coefficients per horizon.

Point in time is the whole value of the study: a fact is usable only from the
first trading session on which it was public, and a filing published after
15:30 IST is usable from the next session.

    python -m reality_engine.research.factor_weights --out .tmp/t118

Outputs (only under --out): factor_ic.csv, fama_macbeth.csv, coverage_by_year.csv,
T-118_factor_weights.html.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
import warnings
from datetime import timedelta, timezone
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from reality_engine.identity import entity_for_isin, isin_entity_sql, isin_entity_windows_sql, segment_windows

IST = timezone(timedelta(hours=5, minutes=30))
CLOSE_IST_SECONDS = 15 * 3600 + 30 * 60  # 15:30 IST; a filing after this counts next session
SNAPSHOT_NAME = "truth_2026-12-11.duckdb"
BENCHMARK = "NIFTY 500"
MIN_VALUE_CRORE = 1.0
MIN_HISTORY_SESSIONS = 250
MIN_SECTOR_NAMES = 5  # names a sector needs before its median multiple is used
PEAK_WINDOW_MONTHS = 60
PEAK_MIN_MONTHS = 24

HORIZONS = {"6m": 126, "12m": 252, "24m": 504}
NW_LAGS = {"6m": 5, "12m": 11, "24m": 23}

# factor -> human label. Every one is either in the snapshot or derived from a
# filing we hold; the report lists the factors the ticket asked for that are not.
FACTORS = {
    "ttm_rev_yoy": "TTM revenue YoY",
    "ttm_pat_yoy": "TTM PAT YoY",
    "q_pat_yoy": "latest-quarter PAT YoY",
    "pat_accel": "PAT growth acceleration",
    "op_margin": "TTM operating margin",
    "op_margin_chg": "TTM operating margin YoY change",
    "fin_cost_to_rev": "TTM finance cost / revenue",
    "earnings_yield": "TTM earnings yield",
    "sales_yield": "TTM sales yield",
    "ps_ratio": "log P/S (market cap / TTM sales)",
    "ps_chg_3m": "log P/S change, 3 months",
    "ps_chg_6m": "log P/S change, 6 months",
    "ps_chg_12m": "log P/S change, 12 months",
    "pe_ratio": "log P/E (positive TTM PAT only)",
    "pe_chg_3m": "log P/E change, 3 months",
    "pe_chg_6m": "log P/E change, 6 months",
    "pe_chg_12m": "log P/E change, 12 months",
    "rerating_share_12m": "12m price move from P/S re-rating (share)",
    "sales_share_12m": "12m price move from sales growth (share)",
    "sector_ps_chg_12m": "sector median log P/S change, 12 months",
    "sector_ps_chg_36m": "sector median log P/S change, 36 months",
    "sector_pe_chg_12m": "sector median log P/E change, 12 months",
    "sector_pe_chg_36m": "sector median log P/E change, 36 months",
    "ps_vs_sector": "log P/S minus sector median",
    "op_margin_pctile": "TTM operating margin percentile, own 5 years",
    "pat_pctile": "TTM PAT percentile, own 5 years",
    "peak_growth_trap": "PAT growth top tercile x margin percentile > 80%",
    "promoter_chg_1q": "promoter % change, 1 quarter (pp)",
    "promoter_chg_4q": "promoter % change, 4 quarters (pp)",
    "insider_net_to_mcap": "insider net buy / market cap, prior 3 months",
    "mom_12_1": "12-1 month momentum",
    "reversal_1m": "1-month reversal",
    "vol_12m": "12-month volatility",
    "size": "log market cap",
    "delivery_3m": "delivery % 3-month mean",
}
GROWTH_FACTORS = ["ttm_rev_yoy", "ttm_pat_yoy", "q_pat_yoy", "pat_accel"]


# --------------------------------------------------------------------------- #
# Point in time
# --------------------------------------------------------------------------- #
def pit_sessions(known_at_utc: pd.Series, sessions: pd.DatetimeIndex) -> pd.Series:
    """First trading session on which each UTC timestamp was usable.

    Same session when published at or before 15:30 IST on a trading day, the next
    session otherwise (weekends and holidays included). NaT past the last session.
    """
    src = pd.Series(known_at_utc)
    ts = pd.to_datetime(src, utc=True, errors="coerce")
    ist = ts.dt.tz_convert(IST)
    day = ist.dt.tz_localize(None).dt.normalize().to_numpy(dtype="datetime64[ns]")
    secs = ist.dt.hour.to_numpy() * 3600 + ist.dt.minute.to_numpy() * 60 + ist.dt.second.to_numpy()
    after_close = secs > CLOSE_IST_SECONDS
    days = pd.DatetimeIndex(sessions).to_numpy(dtype="datetime64[ns]")
    pos = np.searchsorted(days, day, side="left")
    pos = np.minimum(pos, len(days))
    on_session = (pos < len(days)) & (days[np.minimum(pos, len(days) - 1)] == day)
    pos = pos + (after_close & on_session).astype(np.int64)
    out = np.full(len(day), np.datetime64("NaT", "ns"), dtype="datetime64[ns]")
    ok = pos < len(days)
    out[ok] = days[pos[ok]]
    return pd.Series(pd.to_datetime(out), index=src.index)


def ist_date(ts: pd.Series) -> pd.Series:
    """UTC timestamps -> the calendar date in IST (naive)."""
    s = pd.to_datetime(ts, utc=True, errors="coerce")
    return s.dt.tz_convert(IST).dt.tz_localize(None).dt.normalize()


def utc_ns(ts: pd.Series) -> pd.Series:
    """UTC timestamps as float nanoseconds (pandas 3 datetimes are microsecond based)."""
    s = pd.to_datetime(pd.Series(ts), utc=True, errors="coerce").astype("datetime64[ns, UTC]")
    return s.astype("int64").astype(float)


def ns_to_date(values: pd.Series) -> pd.Series:
    """Float nanoseconds -> the IST calendar date."""
    return ist_date(pd.to_datetime(values, unit="ns", utc=True))


def ns_to_avail_date(values: pd.Series, sessions: pd.DatetimeIndex | None = None) -> pd.Series:
    """Float UTC nanoseconds -> the first date a fact known then was usable (naive IST date).

    A fact known after 15:30 IST (``CLOSE_IST_SECONDS``) cannot be traded on that day's
    close, so it counts from the next day; at or before 15:30:00 it counts that day.
    With ``sessions`` the answer is the first trading session on or after that moment
    (``pit_sessions``: weekends and holidays roll forward; NaT past the last session).
    Without it the answer is the IST calendar day, plus one day after the close. That is
    exact for the as-of join in ``attach_asof``, whose rebalance dates are sessions: a
    session R sees the fact iff R > day (after the close) or R >= day (otherwise), the
    same test the session date gives.
    """
    ts = pd.to_datetime(values, unit="ns", utc=True)
    if sessions is not None:
        return pit_sessions(ts, pd.DatetimeIndex(sessions))
    ist = ts.dt.tz_convert(IST)
    secs = ist.dt.hour * 3600 + ist.dt.minute * 60 + ist.dt.second
    day = ist.dt.tz_localize(None).dt.normalize()
    return day + pd.to_timedelta((secs > CLOSE_IST_SECONDS).astype("int64"), unit="D")


# --------------------------------------------------------------------------- #
# Statistics helpers (numpy only: scipy is not installed in this checkout)
# --------------------------------------------------------------------------- #
def newey_west_tstat(x, lags: int) -> float:
    """t-stat of the mean with a Bartlett-kernel (Newey-West) variance."""
    v = np.asarray(pd.Series(x).dropna(), dtype=float)
    n = len(v)
    if n < 3:
        return float("nan")
    mu = v.mean()
    e = v - mu
    var = float(e @ e) / n
    lags = max(1, min(int(lags), n - 1))
    for lag in range(1, lags + 1):
        weight = 1.0 - lag / (lags + 1.0)
        var += 2.0 * weight * float(e[lag:] @ e[:-lag]) / n
    if var <= 0:
        return float("nan")
    return float(mu / np.sqrt(var / n))


def spearman_ic(x, y, min_n: int = 20) -> float:
    """Rank correlation of two same-length series; NaN when the sample is useless."""
    s = pd.DataFrame({"x": pd.Series(x).astype(float).to_numpy(), "y": pd.Series(y).astype(float).to_numpy()})
    s = s.dropna()
    if len(s) < min_n or s["x"].nunique() < 2 or s["y"].nunique() < 5:
        return float("nan")
    return float(s["x"].rank().corr(s["y"].rank()))


def monthly_ic(frame: pd.DataFrame, factor: str, target: str) -> pd.Series:
    """Spearman IC per rebalance date."""
    d = frame[["date", factor, target]].dropna()
    if d.empty:
        return pd.Series(dtype=float)
    return d.groupby("date", sort=True).apply(lambda g: spearman_ic(g[factor], g[target]))


def winsor_z(panel: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
    """Winsorise at 1/99 within date, then z-score within date (NaN-safe)."""
    out = panel.copy()
    key = out["date"]
    for c in cols:
        x = pd.to_numeric(out[c], errors="coerce").replace([np.inf, -np.inf], np.nan)
        low = x.groupby(key).transform(lambda s: s.quantile(0.01))
        high = x.groupby(key).transform(lambda s: s.quantile(0.99))
        x = x.clip(low, high)
        mean = x.groupby(key).transform("mean")
        sd = x.groupby(key).transform("std")
        out[c] = x
        out[c + "_z"] = (x - mean) / sd.replace(0.0, np.nan)
    return out


def sector_z(panel: pd.DataFrame, cols: list[str], min_names: int = 5) -> pd.DataFrame:
    """z within (date, sector); NaN where a sector has fewer than `min_names` names."""
    out = panel.copy()
    key = [out["date"], out["sector"].fillna("<none>")]
    for c in cols:
        x = pd.to_numeric(out[c], errors="coerce")
        mean = x.groupby(key, observed=True).transform("mean")
        sd = x.groupby(key, observed=True).transform("std")
        n = x.notna().astype(float).groupby(key, observed=True).transform("sum")
        out[c + "_sn"] = ((x - mean) / sd.replace(0.0, np.nan)).where(n >= min_names)
    return out


# --------------------------------------------------------------------------- #
# Facts: one basis series per company, quarters, TTM with its availability date
# --------------------------------------------------------------------------- #
CONSOLIDATED = "Consolidated"
STANDALONE = "Standalone"
CAUSAL_CONSOLIDATED_MIN_PERIODS = 4  # distinct Consolidated periods public before Consolidated is served (F01)


def basis_family(fin: pd.DataFrame) -> pd.Series:
    """'Consolidated' / 'Standalone' per row (Standalone and Non-Consolidated are one family)."""
    return pd.Series(
        np.where(fin["consolidated"].astype("string").eq(CONSOLIDATED).fillna(False).to_numpy(dtype=bool), CONSOLIDATED, STANDALONE),
        index=fin.index,
    )


def causal_basis_series(fin: pd.DataFrame) -> pd.Series:
    """Causal reporting basis per row (F01): the basis served at that row's known_at.

    Consolidated once at least CAUSAL_CONSOLIDATED_MIN_PERIODS distinct Consolidated
    periods are public and Consolidated filings known by then number at least the
    Standalone ones; Standalone while a Standalone series exists and that test fails;
    Consolidated when only Consolidated filings are public. Uses only filings with
    known_at_utc <= the row's own timestamp, so no future filing can decide the basis
    served on an earlier date (the pre-F01 full-history count did).
    """
    fam = basis_family(fin)
    out = pd.Series(pd.NA, index=fin.index, dtype="string")
    known = pd.to_datetime(fin["known_at_utc"], utc=True, errors="coerce")
    work = pd.DataFrame({"entity_id": fin["entity_id"].to_numpy(), "known": known.to_numpy(),
                         "period_end": pd.to_datetime(fin["period_end"], errors="coerce").to_numpy(),
                         "fam": fam.to_numpy(), "idx": np.arange(len(fin))})
    # Round 7: an accepted-value revision row repeats a filing already counted; it is served the
    # basis of its own instant but never counts as another filing (no skew of the Consolidated/
    # Standalone comparison).
    if "revision_reason" in fin:
        work["acc"] = fin["revision_reason"].eq("value_accepted").to_numpy()
    else:
        work["acc"] = False
    work = work[work["known"].notna()].sort_values(["entity_id", "known"], kind="mergesort")
    vals = np.full(len(fin), None, dtype=object)
    for _, g in work.groupby("entity_id", sort=False):
        knowns = g["known"].to_numpy()
        is_c = (g["fam"] == CONSOLIDATED).to_numpy()
        periods = g["period_end"].to_numpy()
        accepted_row = g["acc"].to_numpy(dtype=bool)
        idxs = g["idx"].to_numpy()
        nc = ns = 0
        c_periods: set = set()
        i = 0
        while i < len(g):
            j = i
            while j < len(g) and knowns[j] == knowns[i]:
                if accepted_row[j]:
                    pass
                elif is_c[j]:
                    nc += 1
                    c_periods.add(periods[j])
                else:
                    ns += 1
                j += 1
            served = CONSOLIDATED if (ns == 0 or (len(c_periods) >= CAUSAL_CONSOLIDATED_MIN_PERIODS and nc >= ns)) else STANDALONE
            for k in range(i, j):
                vals[idxs[k]] = served
            i = j
    out[:] = vals
    return out


def annotate_causal_basis(fin: pd.DataFrame) -> pd.DataFrame:
    """Rows plus basis, causal_basis_at_known and served_basis (basis == causal then)."""
    work = fin.copy()
    work["basis"] = basis_family(work)
    work["causal_basis_at_known"] = causal_basis_series(work)
    work["served_basis"] = work["basis"].eq(work["causal_basis_at_known"])
    return work


def pick_basis(fin: pd.DataFrame) -> pd.DataFrame:
    """Filings on the basis causal at their known_at (F01; supersedes the full-history pick).

    Compatibility shape: the served rows only, with a ``basis`` column. Panel builders
    that need parallel causal series should pass :func:`annotate_causal_basis` output
    to :func:`quarter_facts` instead of this filtered frame.
    """
    if fin.empty:
        raise ValueError("results_key has no usable consolidated/standalone flag")
    work = annotate_causal_basis(fin)
    return work[work["served_basis"]].copy()


def fiscal_key(period_end: pd.Series, fy_start: pd.Series) -> pd.Series:
    """Fiscal-year label; falls back to the Indian fiscal year of period_end."""
    derived = np.where(
        period_end.dt.month >= 4, period_end.dt.year, period_end.dt.year - 1
    )
    return fy_start.astype("string").fillna(pd.Series(derived, index=period_end.index).astype("string"))


QUARTER_KEEP = [
    "entity_id", "period_end", "avail_date", "ttm_rev", "ttm_rev_prev", "ttm_rev_yoy",
    "ttm_pat", "ttm_pat_prev", "ttm_pat_yoy", "q_pat_yoy", "pat_accel", "ttm_op",
    "ttm_op_prev", "ttm_fin", "shares",
]


def _quarter_facts_bitemporal(d: pd.DataFrame, sessions: pd.DatetimeIndex | None) -> pd.DataFrame:
    """Single-basis TTM emissions with restatements kept (F08).

    One emission per filing trigger: its own period, plus a refresh of the newest
    period public at that moment (a late revision of an old quarter changes the
    newest TTM). Each emission's inputs are, per window period, the latest filing
    with known_at <= the trigger, so an as-of join at date t never sees a revision
    filed after t and never loses the original filing in the gap before its revision.
    """
    d = d.copy()
    d["period_end"] = pd.to_datetime(d["period_end"])
    d["known_at_utc"] = pd.to_datetime(d["known_at_utc"], utc=True)
    d = d.sort_values(["entity_id", "period_end", "known_at_utc"], kind="mergesort").reset_index(drop=True)
    d["seq"] = d.groupby("entity_id", sort=False)["period_end"].rank(method="dense").astype(int)
    d["fy"] = fiscal_key(d["period_end"], d["fy_start"].astype("string"))
    seq_period = d.drop_duplicates(["entity_id", "seq"])[["entity_id", "seq", "period_end"]]

    by_known = d.sort_values(["entity_id", "known_at_utc"], kind="mergesort")
    smax = by_known.groupby("entity_id", sort=False)["seq"].cummax()
    d["smax"] = smax.reindex(d.index)

    em = pd.concat([
        d[["entity_id", "seq", "known_at_utc"]].rename(columns={"seq": "target_seq"}),
        d[["entity_id", "smax", "known_at_utc"]].rename(columns={"smax": "target_seq"}),
    ], ignore_index=True).drop_duplicates(["entity_id", "target_seq", "known_at_utc"])
    em = em.merge(seq_period.rename(columns={"seq": "target_seq", "period_end": "period_end_t"}),
                  on=["entity_id", "target_seq"], how="left")
    em = em.sort_values(["known_at_utc", "entity_id", "target_seq"], kind="mergesort").reset_index(drop=True)
    em["_em"] = np.arange(len(em))

    cols = ["rev", "pat", "ytd_rev", "ytd_pat", "expense", "fin_cost", "dep", "pu", "fv", "fy"]
    base = d[["entity_id", "seq", "known_at_utc", *cols]].sort_values("known_at_utc", kind="mergesort")
    lags: dict[int, pd.DataFrame] = {}
    for j in range(9):
        left = em.assign(_tseq=em["target_seq"] - j).sort_values("known_at_utc", kind="mergesort")
        right = base.rename(columns={"seq": "_tseq"})
        got = pd.merge_asof(left, right, left_on="known_at_utc", right_on="known_at_utc",
                            by=["entity_id", "_tseq"], direction="backward", allow_exact_matches=True)
        lags[j] = got.sort_values("_em", kind="mergesort").set_index("_em").loc[em["_em"]].reset_index(drop=True)

    def col(j, name):
        s = lags[j][name] if name in lags[j] else pd.Series(np.nan, index=em.index)
        return pd.Series(pd.to_numeric(s, errors="coerce").to_numpy(), index=em.index) if name != "fy" else s.reset_index(drop=True)

    fy = {j: lags[j]["fy"].astype("string").fillna("") for j in range(9)}
    rev_q, pat_q, op_q, fin_q = {}, {}, {}, {}
    # Round 7 NULL arithmetic: a quarantined (NULL) cost is NOT a zero. A cost line (finance
    # cost, depreciation) that is absent from EVERY one of the 8 quarters of the window is
    # structurally absent (banks file no finance-cost line) and counts as 0; a NULL among
    # filed quarters stays NaN, so ttm_fin / ttm_op become NaN instead of a partial sum.
    def _cost(name):
        qs = [col(j, name) for j in range(8)]
        absent = pd.concat([q.isna() for q in qs], axis=1).all(axis=1)
        return {j: qs[j].where(~absent, 0.0) for j in range(8)}
    fc_all, dep_all = _cost("fin_cost"), _cost("dep")
    for j in range(8):
        same_fy = fy[j].eq(fy[j + 1])
        rq = col(j, "rev").fillna((col(j, "ytd_rev") - col(j + 1, "ytd_rev")).where(same_fy))
        rq = rq.fillna(col(j, "ytd_rev").where(~same_fy))
        pq = col(j, "pat").fillna((col(j, "ytd_pat") - col(j + 1, "ytd_pat")).where(same_fy))
        pq = pq.fillna(col(j, "ytd_pat").where(~same_fy))
        fc = fc_all[j]
        rev_q[j], pat_q[j] = rq, pq
        fin_q[j] = fc
        op_q[j] = (rq - (col(j, "expense") - fc - dep_all[j])).where(col(j, "expense").notna())

    def ttm(qs, lo, hi):
        out = qs[lo]
        for j in range(lo + 1, hi + 1):
            out = out + qs[j]
        return out

    pe = {j: lags[j]["period_end"] if "period_end" in lags[j] else pd.Series(pd.NaT, index=em.index) for j in range(9)}
    # period_end per lag target comes from the seq_period map, not the filing row.
    pe_map = {(e, s): p for e, s, p in zip(seq_period["entity_id"], seq_period["seq"], seq_period["period_end"])}
    for j in range(9):
        pe[j] = pd.Series([pe_map.get((e, t - j)) for e, t in zip(em["entity_id"], em["target_seq"])],
                          index=em.index, dtype="datetime64[ns]")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        span4 = (pe[0] - pe[3]).dt.days
        span8 = (pe[0] - pe[7]).dt.days
        span4_prev = (pe[1] - pe[4]).dt.days
    ok4 = span4.between(250, 290)
    ok8 = span8.between(620, 660)
    ok4_prev = span4_prev.between(250, 290)

    ttm_rev, ttm_pat, ttm_op, ttm_fin = ttm(rev_q, 0, 3), ttm(pat_q, 0, 3), ttm(op_q, 0, 3), ttm(fin_q, 0, 3)
    prev_rev, prev_pat, prev_op = ttm(rev_q, 4, 7), ttm(pat_q, 4, 7), ttm(op_q, 4, 7)

    out = pd.DataFrame({
        "entity_id": em["entity_id"].to_numpy(),
        "period_end": em["period_end_t"].to_numpy(),
        "_known_ns": utc_ns(em["known_at_utc"]).to_numpy(),
        "ttm_rev": ttm_rev.where(ok4).to_numpy(),
        "ttm_rev_prev": prev_rev.where(ok4 & ok8).to_numpy(),
        "ttm_pat": ttm_pat.where(ok4).to_numpy(),
        "ttm_pat_prev": prev_pat.where(ok4 & ok8).to_numpy(),
        "ttm_op": ttm_op.where(ok4).to_numpy(),
        "ttm_op_prev": prev_op.where(ok4 & ok8).to_numpy(),
        "ttm_fin": ttm_fin.where(ok4).to_numpy(),
    })
    pat_yoy = (pat_q[0] / pat_q[4] - 1.0).where(pat_q[0] > 0)
    pat_yoy_prev = (pat_q[1] / pat_q[5] - 1.0).where(pat_q[1] > 0)
    out["q_pat_yoy"] = pat_yoy.where(ok4).to_numpy()
    out["pat_accel"] = (pat_yoy - pat_yoy_prev.where(ok4_prev)).where(ok4).to_numpy()
    out["ttm_rev_yoy"] = (ttm_rev / prev_rev - 1.0).where(ok4 & ok8 & (prev_rev > 0)).to_numpy()
    out["ttm_pat_yoy"] = (ttm_pat / prev_pat - 1.0).where(ok4 & ok8 & (prev_pat > 0)).to_numpy()
    fv0 = col(0, "fv").where(col(0, "fv") > 0)
    out["shares"] = (col(0, "pu") / fv0).to_numpy()
    out["avail_date"] = ns_to_avail_date(pd.Series(out["_known_ns"].to_numpy()), sessions).to_numpy()
    return out.dropna(subset=["avail_date"]).reset_index(drop=True)


def quarter_facts(fin: pd.DataFrame, sessions: pd.DatetimeIndex | None = None) -> pd.DataFrame:
    """Quarter series -> bitemporal TTM facts on parallel causal basis series (F01+F08).

    A quarter's value is the reported quarter figure, else the YTD delta
    (ytd_p - ytd_{p-1} inside one fiscal year), else the first-quarter YTD.
    A TTM needs four consecutive quarters (span 250-290 days) and the YoY
    columns need eight (620-660 days).

    Each basis family is computed separately, revisions kept: at any date t the
    inputs are the latest filings per period with known_at <= t. When both bases
    are present only emissions whose basis is the entity's causal basis at the
    trigger filing (see :func:`causal_basis_series`) are served, so no TTM ever
    mixes bases and no future filing decides an earlier basis. Availability is
    the session the trigger (latest input) was usable from (``ns_to_avail_date``).
    """
    need = ["entity_id", "period_end", "fy_start", "known_at_utc"]
    d = fin.dropna(subset=need).copy()
    if d.empty:
        return pd.DataFrame(columns=QUARTER_KEEP + ["basis"])
    if "consolidated" in d:
        fam = basis_family(d)
        parts = []
        for name, sub in d.groupby(fam, sort=False):
            part = _quarter_facts_bitemporal(sub, sessions)
            part["basis"] = name
            parts.append(part)
        if len(parts) == 1:
            out = parts[0].drop(columns=["_known_ns"])
            return out[QUARTER_KEEP + ["basis"]].sort_values(
                ["entity_id", "avail_date", "period_end"], kind="mergesort").reset_index(drop=True)
        em = pd.concat(parts, ignore_index=True)
        steps = d.assign(_c=causal_basis_series(d),
                         _k=pd.to_datetime(d["known_at_utc"], utc=True).astype("datetime64[ns, UTC]"))
        steps = (steps.dropna(subset=["_c", "_k"]).sort_values(["entity_id", "_k"], kind="mergesort")
                 .groupby(["entity_id", "_k"], as_index=False)["_c"].first()
                 .sort_values("_k", kind="mergesort"))  # merge_asof needs the on-key globally sorted
        em["_k"] = pd.to_datetime(em["_known_ns"], unit="ns", utc=True)
        em = em.sort_values("_k", kind="mergesort")
        merged = pd.merge_asof(em, steps, on="_k", by="entity_id", direction="backward", allow_exact_matches=True)
        served = merged[merged["basis"].eq(merged["_c"])]
        return served[QUARTER_KEEP + ["basis"]].sort_values(
            ["entity_id", "avail_date", "period_end"], kind="mergesort").reset_index(drop=True)
    part = _quarter_facts_bitemporal(d.assign(consolidated=STANDALONE), sessions)
    part["basis"] = STANDALONE
    return part.drop(columns=["_known_ns"])[QUARTER_KEEP + ["basis"]].sort_values(
        ["entity_id", "avail_date", "period_end"], kind="mergesort").reset_index(drop=True)


def promoter_history(shp: pd.DataFrame, sessions: pd.DatetimeIndex | None = None) -> pd.DataFrame:
    """Quarterly promoter %, with 1q and 4q changes and their availability date.

    The date follows the 15:30 IST rule of ``ns_to_avail_date`` (``sessions`` optional).
    """
    s = shp.dropna(subset=["entity_id", "quarter_end", "known_at_utc", "promoter_pct"]).copy()
    s["quarter_end"] = pd.to_datetime(s["quarter_end"])
    s["known_at_utc"] = pd.to_datetime(s["known_at_utc"], utc=True)
    s = s.sort_values(["entity_id", "quarter_end", "known_at_utc"]).drop_duplicates(
        ["entity_id", "quarter_end"], keep="last"
    )
    s = s.sort_values(["entity_id", "quarter_end"]).reset_index(drop=True)
    ent = s["entity_id"]
    s["promoter_chg_1q"] = s["promoter_pct"] - s.groupby("entity_id", sort=False)["promoter_pct"].shift(1)
    s["promoter_chg_4q"] = s["promoter_pct"] - s.groupby("entity_id", sort=False)["promoter_pct"].shift(4)
    known = utc_ns(s["known_at_utc"])
    avail = known.groupby(ent, sort=False).transform(lambda x: x.rolling(5, min_periods=1).max())
    s["avail_date"] = ns_to_avail_date(avail, sessions)
    return s[["entity_id", "quarter_end", "avail_date", "promoter_pct", "promoter_chg_1q", "promoter_chg_4q"]]


def attach_asof(panel: pd.DataFrame, facts: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
    """Attach the newest fact row whose availability date is on/before the rebalance."""
    left = panel.assign(date=pd.to_datetime(panel["date"]).astype("datetime64[ns]"))
    left = left.sort_values(["date", "entity_id"]).reset_index(drop=True)  # merge_asof needs the on-key sorted
    right = facts.dropna(subset=["avail_date"]).assign(
        avail_date=lambda f: pd.to_datetime(f["avail_date"]).astype("datetime64[ns]")
    )
    right = right.sort_values(["avail_date", "entity_id"]).reset_index(drop=True)
    merged = pd.merge_asof(
        left,
        right[["entity_id", "avail_date", *cols]],
        left_on="date",
        right_on="avail_date",
        by="entity_id",
        direction="backward",
    )
    return merged.drop(columns=["avail_date"]).sort_values(["date", "entity_id"]).reset_index(drop=True)


# --------------------------------------------------------------------------- #
# Panel from the DuckDB snapshot
# --------------------------------------------------------------------------- #
def default_snapshot() -> Path:
    root = os.environ.get("REALITY_DATA_ROOT")
    candidates = []
    if root:
        candidates.append(Path(root) / "snapshots" / SNAPSHOT_NAME)
    candidates.append(Path("D:/RealityEngine/rebuild_2026-12") / SNAPSHOT_NAME)
    candidates.append(
        Path(r"C:/Users/warri/Downloads/Info_Diffusion_Model/reality_engine/data/snapshots") / SNAPSHOT_NAME
    )
    for path in candidates:
        if path.exists():
            return path
    raise FileNotFoundError(f"{SNAPSHOT_NAME} not found in {[str(c) for c in candidates]}")


def connect(snapshot: Path, memory_limit: str = "2GB", threads: int = 2) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(str(snapshot), read_only=True)
    con.execute(f"SET memory_limit='{memory_limit}'")
    con.execute(f"SET threads={int(threads)}")
    con.execute("SET preserve_insertion_order=false")
    return con


def _isin_entity(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Date-blind (isin, entity_id) map. A reused ISIN has one row per segment entity here;
    dated consumers must use ``_attach_entity`` instead so a filing lands on one segment,
    and dateless label consumers must use ``_attach_entity(..., date_col=<source date or
    None>, dateless='latest')`` (T-307 r3) -- never merge this map date-blind."""
    return con.execute(isin_entity_sql(con)).df()


def _isin_windows(con: duckdb.DuckDBPyConnection) -> dict:
    """{isin: ((valid_from, valid_to, entity_id), ...)} segment windows (identity.segment_windows)."""
    rows = con.execute(isin_entity_windows_sql(con)).df()
    return segment_windows(zip(rows["isin"], rows["entity_id"], rows["valid_from"], rows["valid_to"]))


def _windows_from_map(map_df: pd.DataFrame) -> dict:
    """Segment windows from an (isin, entity_id[, valid_from, valid_to]) frame.

    Frames without window columns (legacy fixtures/callers) get open windows: a
    single-segment ISIN still picks its only entity, and a reused ISIN picks
    deterministically (see identity.entity_for_isin) instead of fanning out.
    """
    valid_from = map_df["valid_from"] if "valid_from" in map_df else [None] * len(map_df)
    valid_to = map_df["valid_to"] if "valid_to" in map_df else [None] * len(map_df)
    return segment_windows(zip(map_df["isin"], map_df["entity_id"], valid_from, valid_to))


def _panel_isin_windows(panel: pd.DataFrame) -> dict:
    """Segment windows from a panel's own (isin, entity_id, date) rows (T-307 r3).

    The panel is already segment-resolved per row, so each (isin, entity) pair's
    min/max panel date is that segment's window *in the panel*. Extra-feature
    frames keyed by isin pick their segment through this map instead of a
    dateless modal-isin dict (whose reused-ISIN winner was row-count order).
    """
    if not {"isin", "entity_id", "date"} <= set(panel.columns):
        return {}
    sub = panel.dropna(subset=["isin", "entity_id", "date"]).copy()
    if sub.empty:
        return {}
    sub["isin"] = sub["isin"].astype(str)
    sub["entity_id"] = sub["entity_id"].astype(str)
    sub["_d"] = pd.to_datetime(sub["date"], errors="coerce")
    sub = sub.dropna(subset=["_d"])
    g = sub.groupby(["isin", "entity_id"], sort=False)["_d"].agg(["min", "max"]).reset_index()
    # A segment's first panel row is the month-end on/after its start, so a known_at
    # during that first month precedes min(date); widen valid_from by 31d so such
    # rows pick the new segment instead of falling into the earlier segment's gap.
    return segment_windows(zip(g["isin"], g["entity_id"], g["min"] - pd.Timedelta(days=31), g["max"]))


def _attach_entity_df(df: pd.DataFrame, windows: dict, *, isin_col: str,
                      day_col: str | None = None, how: str = "left",
                      out_col: str = "entity_id", dateless: str = "earliest") -> pd.DataFrame:
    """Map each row to its segment entity by (isin, IST day) from a windows dict.

    ``day_col`` holds IST calendar dates (session/avail dates, IST days) or None for
    dateless rows. Use ``_attach_entity`` instead when the date is a UTC instant
    (``known_at_utc``) and a snapshot connection is at hand -- this helper is for
    callers that already carry an isin_entity frame. Row count never fans out:
    a reused ISIN's row lands on exactly one segment (identity.entity_for_isin).
    """
    if day_col:
        days = pd.to_datetime(df[day_col], errors="coerce")
    else:
        days = pd.Series([None] * len(df), index=df.index, dtype=object)
    picked = [entity_for_isin(windows, isin, day, dateless=dateless)
              for isin, day in zip(df[isin_col], days)]
    out = df.assign(**{out_col: picked})
    if how == "inner":
        out = out.loc[[e is not None for e in picked]].reset_index(drop=True)
    return out


def _attach_entity(df: pd.DataFrame, con: duckdb.DuckDBPyConnection, *, isin_col: str,
                   date_col: str | None, how: str = "left", out_col: str = "entity_id",
                   dateless: str = "earliest") -> pd.DataFrame:
    """Map each row to its segment entity by (isin, filing date) -- the T-307 r2 time-aware merge.

    The day is the IST calendar date of ``date_col`` (known_at_utc values are UTC instants;
    segment windows are IST trading dates). ``how='left'`` keeps unmapped rows with a NULL
    entity; ``how='inner'`` drops them. Row count never fans out: a reused ISIN's filing
    lands on exactly the segment whose window holds its date (identity.entity_for_isin).
    ``date_col=None`` + ``dateless='latest'`` is the dateless-label rule (T-307 r3):
    the segment whose window holds the label's source date, else the latest segment.
    """
    windows = _isin_windows(con)
    days = ist_date(df[date_col]) if date_col else pd.Series([None] * len(df), index=df.index)
    picked = [entity_for_isin(windows, isin, day, dateless=dateless)
              for isin, day in zip(df[isin_col], days)]
    out = df.assign(**{out_col: picked})
    if how == "inner":
        out = out.loc[[e is not None for e in picked]].reset_index(drop=True)
    return out


def _init_price_tables(con: duckdb.DuckDBPyConnection, start: str, end: str) -> pd.DataFrame:
    """Create the shared calendar, rebalance and benchmark temp tables in DuckDB."""
    statements = [
        """CREATE OR REPLACE TEMP TABLE t118_cal AS
           SELECT date, CAST(row_number() OVER (ORDER BY date) AS BIGINT) AS i
           FROM (SELECT DISTINCT date FROM px_daily WHERE exch = 'NSE')""",
        f"""CREATE OR REPLACE TEMP TABLE t118_rebal AS
            SELECT date, i FROM (
              SELECT date, i, row_number() OVER (PARTITION BY date_trunc('month', date) ORDER BY date DESC) m
              FROM t118_cal WHERE date BETWEEN DATE '{start}' AND DATE '{end}') WHERE m = 1""",
        f"""CREATE OR REPLACE TEMP TABLE t118_bmi AS
            SELECT c.i, t.tri FROM index_tri t JOIN t118_cal c ON c.date = CAST(t.date AS DATE)
            WHERE t.index_name = '{BENCHMARK}' AND t.tri IS NOT NULL""",
    ]
    for sql in statements:
        con.execute(sql)
    cal = con.execute("SELECT date, i FROM t118_cal ORDER BY i").df()
    cal["date"] = pd.to_datetime(cal["date"])
    return cal


def _price_panel_for_entities(con: duckdb.DuckDBPyConnection, entities: list) -> pd.DataFrame:
    """Build the price panel and forward targets for one batch of entity_ids."""
    batch_df = pd.DataFrame({"entity_id": entities})
    con.register("_t118_batch_df", batch_df)
    try:
        con.execute("CREATE OR REPLACE TEMP TABLE t118_batch AS SELECT DISTINCT entity_id FROM _t118_batch_df")
    finally:
        con.unregister("_t118_batch_df")

    statements = [
        """CREATE OR REPLACE TEMP TABLE t118_pxp AS
           SELECT entity_id, date, close, adj_close, tr_close, value_inr, delivery_pct, isin, symbol
           FROM (SELECT p.*, row_number() OVER (PARTITION BY p.entity_id, p.date ORDER BY (p.exch = 'NSE') DESC) rn
                 FROM px_daily p JOIN t118_batch b ON p.entity_id = b.entity_id) WHERE rn = 1""",
        """CREATE OR REPLACE TEMP TABLE t118_pxi AS
           SELECT p.entity_id, p.date, c.i, p.close, p.adj_close, p.tr_close, p.value_inr,
                  p.delivery_pct, p.isin, p.symbol
           FROM t118_pxp p JOIN t118_cal c USING (date)""",
        "DROP TABLE IF EXISTS t118_pxp",
        """CREATE OR REPLACE TEMP TABLE t118_px AS
           SELECT entity_id, date, i, isin, symbol, close, adj_close, tr_close,
                  med_value_60, n_hist_250,
                  (lag(adj_close, 21) OVER w / lag(adj_close, 252) OVER w) - 1 AS mom_12_1,
                  (lag(adj_close, 21) OVER w / adj_close) - 1 AS reversal_1m,
                  lag(adj_close, 252) OVER w AS adj_close_252,
                  stddev_samp(dret) OVER (PARTITION BY entity_id ORDER BY i
                                          ROWS BETWEEN 251 PRECEDING AND CURRENT ROW) AS vol_12m,
                  avg(delivery_pct) OVER (PARTITION BY entity_id ORDER BY i
                                          ROWS BETWEEN 62 PRECEDING AND CURRENT ROW) AS delivery_3m
           FROM (SELECT entity_id, date, i, isin, symbol, close, adj_close, tr_close, delivery_pct,
                        quantile_cont(value_inr, 0.5) OVER (PARTITION BY entity_id ORDER BY i
                                                            ROWS BETWEEN 59 PRECEDING AND CURRENT ROW) AS med_value_60,
                        count(adj_close) OVER (PARTITION BY entity_id ORDER BY i
                                               ROWS BETWEEN 249 PRECEDING AND CURRENT ROW) AS n_hist_250,
                        ln(adj_close) - ln(lag(adj_close, 1) OVER w) AS dret
                 FROM t118_pxi WINDOW w AS (PARTITION BY entity_id ORDER BY i))
           WINDOW w AS (PARTITION BY entity_id ORDER BY i)""",
        f"""CREATE OR REPLACE TEMP TABLE t118_univ AS
            SELECT r.date, p.* EXCLUDE (date)
            FROM t118_px p JOIN t118_rebal r ON r.i = p.i
            WHERE p.adj_close > 0
              AND p.med_value_60 >= {MIN_VALUE_CRORE * 1e7}
              AND p.n_hist_250 >= {MIN_HISTORY_SESSIONS}""",
        "DROP TABLE IF EXISTS t118_px",
    ]
    for sql in statements:
        con.execute(sql)

    univ = con.execute(
        """SELECT date, entity_id, isin, symbol, close, adj_close, adj_close_252, tr_close,
                  med_value_60, n_hist_250, mom_12_1, reversal_1m, vol_12m, delivery_3m
           FROM t118_univ ORDER BY date, entity_id"""
    ).df()

    for h in HORIZONS.values():
        fwd = con.execute(
            f"""SELECT u.date, u.entity_id,
                       p1.tr_close / u.tr_close - 1.0 AS tr_ret,
                       b1.tri / b0.tri - 1.0 AS bm_ret
                FROM t118_univ u
                JOIN t118_pxi p1 ON p1.entity_id = u.entity_id AND p1.i = u.i + {h}
                JOIN t118_bmi b0 ON b0.i = u.i
                JOIN t118_bmi b1 ON b1.i = u.i + {h}"""
        ).df()
        univ = univ.merge(
            fwd.assign(excess=fwd["tr_ret"] - fwd["bm_ret"])[["date", "entity_id", "excess"]],
            on=["date", "entity_id"],
            how="left",
        ).rename(columns={"excess": f"excess_{h}"})

    for tbl in ("t118_pxi", "t118_univ", "t118_batch"):
        con.execute(f"DROP TABLE IF EXISTS {tbl}")
    univ["date"] = pd.to_datetime(univ["date"])
    return univ


def build_price_panel(
    con: duckdb.DuckDBPyConnection, start: str, end: str, entity_batch_size: int = 400
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Universe + price factors per rebalance date, plus the trading calendar.

    Universe: a price that day, median daily traded value over the prior 60
    sessions >= Rs 1 crore, >= 250 sessions of history. Forward returns join on
    the session index, so a company with no price on the horizon date gets no
    target (dropped, never padded).
    """
    cal = _init_price_tables(con, start, end)
    entities = [
        r[0]
        for r in con.execute(
            f"SELECT DISTINCT entity_id FROM px_daily "
            f"WHERE date BETWEEN DATE '{start}' AND DATE '{end}' ORDER BY entity_id"
        ).fetchall()
    ]
    if not entities:
        cols = [
            "date", "entity_id", "isin", "symbol", "close", "adj_close", "adj_close_252",
            "tr_close", "med_value_60", "n_hist_250", "mom_12_1", "reversal_1m",
            "vol_12m", "delivery_3m",
        ] + [f"excess_{h}" for h in HORIZONS.values()]
        univ = pd.DataFrame(columns=cols)
        univ["date"] = pd.to_datetime(univ["date"])
    else:
        chunks = [
            _price_panel_for_entities(con, entities[pos:pos + entity_batch_size])
            for pos in range(0, len(entities), entity_batch_size)
        ]
        univ = pd.concat(chunks, ignore_index=True).sort_values(["date", "entity_id"]).reset_index(drop=True)
    con.execute("DROP TABLE IF EXISTS t118_cal")
    con.execute("DROP TABLE IF EXISTS t118_bmi")
    return univ, cal


def build_facts(con: duckdb.DuckDBPyConnection, cal: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """Filing facts per company-quarter, with their PIT availability date.

    Round 7: results_key holds SERVED values (quarantined = NULL; a value accepted later is a
    revision row at the confirming known_at; bank revenue is already filled from InterestEarned
    where revenue was never filed), so the standard columns are read as they are: no
    ``*_clean`` / ``valid_from`` / interest-fill logic remains in this consumer.
    """
    raw = con.execute(
        """SELECT r.trading_isin, r.consolidated, r.period_end, r.fy_start, r.known_at_utc,
                  r.RevenueFromOperations AS rev, r.ProfitLossForPeriod AS pat,
                  r.Expenses AS expense, r.FinanceCosts AS fin_cost,
                  r.DepreciationDepletionAndAmortisationExpense AS dep,
                  r.ytd_RevenueFromOperations AS ytd_rev, r.ytd_ProfitLossForPeriod AS ytd_pat,
                  r.PaidUpValueOfEquityShareCapital AS pu, r.FaceValueOfEquityShareCapital AS fv
           FROM results_key r WHERE r.period_end >= '2016-01-01'"""
    ).df()
    raw = _attach_entity(raw, con, isin_col="trading_isin", date_col="known_at_utc", how="left")
    unmapped = int(raw["entity_id"].isna().sum())
    raw = raw.dropna(subset=["entity_id", "period_end", "known_at_utc"])
    raw["avail_date"] = pit_sessions(raw["known_at_utc"], pd.DatetimeIndex(cal["date"])).to_numpy()
    raw["fy_start"] = raw["fy_start"].astype(str)
    annotated = annotate_causal_basis(raw)  # F01: parallel causal series inside quarter_facts
    return quarter_facts(annotated, pd.DatetimeIndex(cal["date"])), {
        "filings": int(len(raw)),
        "unmapped_isin": unmapped,
        "chosen_basis_rows": int(annotated["served_basis"].sum()),
    }


def symbol_windows(*maps: pd.DataFrame) -> pd.DataFrame:
    """One (symbol, isin) window spanning every mapping table that lists the pair.

    Columns: symbol, isin, first_date, last_date, n_days (the largest run length any
    table reports for the pair; it ranks competing ISINs of one symbol).
    """
    both = pd.concat([m for m in maps if len(m)], ignore_index=True)
    if both.empty:
        return pd.DataFrame(columns=["symbol", "isin", "first_date", "last_date", "n_days"])
    both = both.dropna(subset=["symbol", "isin"]).assign(
        first_date=lambda f: pd.to_datetime(f["first_date"]),
        last_date=lambda f: pd.to_datetime(f["last_date"]),
    )
    return both.groupby(["symbol", "isin"], as_index=False).agg(
        first_date=("first_date", "min"), last_date=("last_date", "max"), n_days=("n_days", "max")
    )


def nse_symbol_windows(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """NSE symbol -> ISIN windows from ``symbol_isin_history`` plus ``nse_symbol_isin``.

    ``symbol_isin_history`` is truncated in truth_2026-12-05 (NSE windows start 2026-11,
    see docs/research/T-260_v2_upstream_fixes.md), so the older windows come from
    ``nse_symbol_isin`` (``build_truth_snapshot.py``) when the snapshot holds it. Its
    ``nse_listing`` rows (a guessed 2019-01-01 .. today window for a symbol never seen
    trading) get n_days 0, so they fill gaps and never outrank an observed ISIN.
    """
    tables = {r[0] for r in con.execute("SELECT table_name FROM information_schema.tables").fetchall()}
    dates = "TRY_CAST(first_date AS DATE) AS first_date, TRY_CAST(last_date AS DATE) AS last_date"
    cols = {r[0] for r in con.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'symbol_isin_history'"
    ).fetchall()}
    nse_only = " WHERE exchange = 'NSE'" if "exchange" in cols else ""  # BSE codes never match an NSE symbol
    parts = [con.execute(f"SELECT symbol, isin, {dates}, n_days FROM symbol_isin_history{nse_only}").df()]
    if "nse_symbol_isin" in tables:
        parts.append(
            con.execute(
                f"""SELECT symbol, isin, {dates},
                           CASE WHEN src = 'observed'
                                THEN datediff('day', TRY_CAST(first_date AS DATE), TRY_CAST(last_date AS DATE)) + 1
                                ELSE 0 END AS n_days
                    FROM nse_symbol_isin"""
            ).df()
        )
    return symbol_windows(*parts)


def build_ownership(con: duckdb.DuckDBPyConnection, cal: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Promoter series and 3-month insider net buy per (rebalance date, company).

    W1 F10/F13 (T-271, D5): insider events come from the canonical table
    (``insider_trades_v2``: resolved, deduped, px-validated, superseded filtered) when
    present; the legacy nse_insider path px-validates every value before use (never raw).
    Promoter history requires ``shp_index_clean`` and raises if absent — silently falling
    back to legacy shp_index would re-import mid-quarter filings and the 7405 outlier.
    """
    from reality_engine.research.silo_holdings import (
        normalize_person, resolve_insider_entities, validate_insider_values)

    sessions = pd.DatetimeIndex(cal["date"])
    tables = {r[0] for r in con.execute("SELECT table_name FROM information_schema.tables").fetchall()}
    if "shp_index_clean" not in tables:
        raise RuntimeError("build_ownership: shp_index_clean missing from snapshot "
                           "(Silo C F13 table); refusing legacy shp_index fallback")
    shp = con.execute("SELECT isin, entity_id, quarter_end, promoter_pct, known_at_utc FROM shp_index_clean").df()
    promoter = promoter_history(shp, sessions)

    if "insider_trades_v2" in tables:
        cols = {r[0] for r in con.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name='insider_trades_v2'").fetchall()}
        sup = " AND NOT is_superseded" if "is_superseded" in cols else ""
        ins = con.execute(f"""SELECT entity_id, known_at_utc, transaction_type, securities_value_clean AS securities_value
                              FROM insider_trades_v2
                              WHERE known_at_utc IS NOT NULL AND securities_value_clean > 0
                                AND transaction_type IN ('Buy','Sell'){sup}""").df()
        ins = ins.rename(columns={"securities_value_clean": "securities_value"})
    else:
        ins = con.execute(
            """SELECT symbol, acquirer_name, securities_qty, acquisition_mode, known_at_utc,
                      transaction_type, securities_value FROM nse_insider
               WHERE known_at_utc IS NOT NULL AND securities_value > 0
                 AND transaction_type IN ('Buy', 'Sell')
                 AND coalesce(TRY_CAST(intimation_date AS DATE),
                              CAST(known_at_utc + INTERVAL 330 MINUTE AS DATE)) >= DATE '2018-10-01'"""
        ).df()
        hist = nse_symbol_windows(con)
        ins = resolve_insider_entities(ins, hist).dropna(subset=["isin_resolved"]).drop(columns=["entity_id"], errors="ignore")
        ins["isin"] = ins["isin_resolved"]
        ins["person_norm"] = ins["acquirer_name"].map(normalize_person)
        ins = ins.sort_values(["known_at_utc"], kind="mergesort").drop_duplicates(
            ["isin", "known_at_utc", "securities_value", "transaction_type", "person_norm"], keep="first")
        ins = _attach_entity(ins, con, isin_col="isin", date_col="known_at_utc", how="inner")
        ins["_day"] = ist_date(ins["known_at_utc"])
        keys = ins[["entity_id", "_day"]].drop_duplicates()
        con.register("_fw_ins_keys", keys)
        try:
            px = con.execute("""SELECT k.entity_id, k._day AS day, any_value(p.close) AS close
                                FROM _fw_ins_keys k JOIN px_daily p
                                  ON p.entity_id=k.entity_id AND p.date=k._day AND p.exch='NSE'
                                GROUP BY 1,2""").df()
        finally:
            con.unregister("_fw_ins_keys")
        ins = ins.merge(px, left_on=["entity_id", "_day"], right_on=["entity_id", "day"], how="left")
        ins = validate_insider_values(ins)
        ins["securities_value"] = ins["securities_value_clean"]
    ins["avail_date"] = pit_sessions(ins["known_at_utc"], sessions).to_numpy()
    ins["net_value"] = np.where(ins["transaction_type"].eq("Buy"), ins["securities_value"], -ins["securities_value"])
    events = ins.dropna(subset=["avail_date", "entity_id"])[["entity_id", "avail_date", "net_value"]].copy()
    events["avail_date"] = pd.to_datetime(events["avail_date"])
    con.register("t118_ins_ev", events)
    try:
        insider = con.execute(
            """SELECT r.date, e.entity_id, sum(e.net_value) AS insider_net_3m
               FROM t118_ins_ev e JOIN t118_rebal r
                 ON e.avail_date <= r.date AND e.avail_date > r.date - INTERVAL 91 DAY
               GROUP BY 1, 2"""
        ).df()
    finally:
        con.unregister("t118_ins_ev")
    insider["date"] = pd.to_datetime(insider["date"])
    return promoter, insider


# Source-date columns a sector label may carry, best first (T-307 r3 dateless rule).
_SECTOR_DATE_COLS = ("known_at", "effective_from", "fetched_at")


def build_sectors(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """(entity_id, sector) from company_industry labels -- dateless-label rule (T-307 r3).

    A label belongs to the segment whose window holds the label's source date
    (``known_at``/``effective_from``/``fetched_at`` when the table carries one),
    else to the LATEST segment of its ISIN -- deterministic, never merge order.
    A reused ISIN therefore labels exactly one segment here instead of whichever
    segment the date-blind merge happened to emit first per entity.
    """
    cols = {r[0] for r in con.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'company_industry'").fetchall()}
    date_col = next((c for c in _SECTOR_DATE_COLS if c in cols), None)
    sel = "isin, sector" + (f", {date_col}" if date_col else "")
    ind = con.execute(f"SELECT {sel} FROM company_industry WHERE sector IS NOT NULL").df()
    out = _attach_entity(ind, con, isin_col="isin", date_col=date_col,
                         how="inner", dateless="latest")
    out = out.drop_duplicates("entity_id")
    return out[["entity_id", "sector"]]


def rerating_factors(panel: pd.DataFrame) -> pd.DataFrame:
    """Re-rating / discovery factors (Shivam, 8 Nov).

    P/S and P/E levels are market cap over the TTM figure *known on that date*
    (so a change includes newly reported revenue/earnings). Changes are log
    ratios over a 3/6/12-month panel lag, admitted only when the lag really is
    3/6/12 months. P/E exists only for positive TTM PAT. The 12-month price move
    splits into sales growth and P/S re-rating; their two shares sum to 1 except
    for share issuance and dividends.
    """
    out = panel.sort_values(["entity_id", "date"]).copy()
    mcap = out["shares"] * out["close"]
    ps = (mcap / out["ttm_rev"]).where((mcap > 0) & (out["ttm_rev"] > 0))
    pe = (mcap / out["ttm_pat"]).where((mcap > 0) & (out["ttm_pat"] > 0))
    with np.errstate(divide="ignore", invalid="ignore"):
        out["ps_ratio"] = np.log(ps)
        out["pe_ratio"] = np.log(pe)

    ent = out["entity_id"]

    def lagged(col: str, lag: int):
        return out.groupby("entity_id", sort=False)[col].shift(lag)

    for months, low, high in ((3, 75, 105), (6, 165, 200), (12, 330, 400)):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)  # NaT differences in short histories
            gap = (out["date"] - lagged("date", months)).dt.days
        ok = gap.between(low, high)
        out[f"ps_chg_{months}m"] = (out["ps_ratio"] - lagged("ps_ratio", months)).where(ok)
        out[f"pe_chg_{months}m"] = (out["pe_ratio"] - lagged("pe_ratio", months)).where(ok)

    px12 = np.log(out["adj_close"] / out["adj_close_252"])
    with np.errstate(divide="ignore", invalid="ignore"):
        sales12 = np.log(out["ttm_rev"] / lagged("ttm_rev", 12))
    out["px_log_chg_12m"] = px12  # reporting columns for the sector split, not factors
    out["sales_log_chg_12m"] = sales12.where(out["ttm_rev"] > 0)
    denom = px12.where(px12.abs() >= 0.02)  # a near-flat price cannot be split into shares
    out["rerating_share_12m"] = out["ps_chg_12m"] / denom
    out["sales_share_12m"] = out["sales_log_chg_12m"] / denom
    return out.sort_values(["date", "entity_id"]).reset_index(drop=True)


def _entity_pctiles(panel: pd.DataFrame) -> pd.DataFrame:
    """Trailing 5-year margin and PAT percentiles within each entity."""
    out = panel.sort_values(["entity_id", "date"]).copy()
    for col, name in (("op_margin", "op_margin_pctile"), ("ttm_pat", "pat_pctile")):
        out[name] = out.groupby("entity_id", sort=False)[col].transform(
            lambda s: s.rolling(PEAK_WINDOW_MONTHS, min_periods=PEAK_MIN_MONTHS).rank(pct=True)
        )
    return out.sort_values(["date", "entity_id"]).reset_index(drop=True)


def _sector_medians(panel: pd.DataFrame) -> pd.DataFrame:
    """Per (date, sector) median log P/S and log P/E and their 12m/36m changes."""
    grp = panel.groupby(["date", "sector"], observed=True)
    ps_med = grp["ps_ratio"].median().where(grp["ps_ratio"].count() >= MIN_SECTOR_NAMES)
    pe_med = grp["pe_ratio"].median().where(grp["pe_ratio"].count() >= MIN_SECTOR_NAMES)
    smed = pd.DataFrame({"ps": ps_med, "pe": pe_med}).reset_index().sort_values(["sector", "date"])
    for col in ("ps", "pe"):
        for months, low, high in ((12, 330, 400), (36, 1040, 1160)):
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)  # NaT differences
                gap = (smed["date"] - smed.groupby("sector", sort=False)["date"].shift(months)).dt.days
            change = smed[col] - smed.groupby("sector", sort=False)[col].shift(months)
            smed[f"sector_{col}_chg_{months}m"] = change.where(gap.between(low, high))
    return smed.rename(columns={"ps": "sector_ps_median", "pe": "sector_pe_median"})


def _apply_sector_cross_section(panel: pd.DataFrame, smed: pd.DataFrame) -> pd.DataFrame:
    """Attach sector medians/changes and compute peak_growth_trap within each date."""
    cols = [
        "date", "sector", "sector_ps_median", "sector_pe_median",
        "sector_ps_chg_12m", "sector_ps_chg_36m", "sector_pe_chg_12m", "sector_pe_chg_36m",
    ]
    out = panel.sort_values(["date", "entity_id"]).merge(smed[cols], on=["date", "sector"], how="left")
    out["ps_vs_sector"] = out["ps_ratio"] - out["sector_ps_median"]
    tercile = out.groupby("date")["q_pat_yoy"].transform(
        lambda s: pd.qcut(s, 3, labels=False, duplicates="drop") if s.notna().sum() >= 30 else np.nan
    )
    known = tercile.notna() & out["op_margin_pctile"].notna() & out["q_pat_yoy"].notna()
    hot = (tercile == 2) & (out["op_margin_pctile"] > 0.80)
    out["peak_growth_trap"] = np.where(known, hot.astype(float), np.nan)
    return out


def sector_factors(panel: pd.DataFrame) -> pd.DataFrame:
    """Sector re-rating and the company's position inside its own history (Shivam, 8 Nov).

    (d) The sector's median log P/S (and median log P/E over names with positive
    earnings) each date, over at least MIN_SECTOR_NAMES names, and its 12- and
    36-month change. Both are the same number for every name in the sector that
    month, so their IC is a between-sector effect and their sector-neutral z is
    undefined (NaN). `ps_vs_sector` is company-specific.
    (e) TTM operating margin and TTM PAT as a percentile of the company's own
    trailing five years (60 monthly rows, at least PEAK_MIN_MONTHS), plus the
    "growth still in the top tercile at a peak margin" interaction.
    """
    out = _entity_pctiles(panel)
    smed = _sector_medians(out)
    return _apply_sector_cross_section(out, smed)


def sector_split(panel: pd.DataFrame) -> pd.DataFrame:
    """(f) the 12-month price move split into sales growth and P/S re-rating, by sector.

    Pooled over every company-month and repeated for the latest rebalance date, so a
    sector whose multiple compressed while earnings grew is visible.
    """
    latest = panel["date"].max()
    frames = []
    for label, sub in (("pooled", panel), (str(latest.date()), panel[panel["date"] == latest])):
        rows = []
        sub = sub.dropna(subset=["sales_share_12m"])
        for sector, g in sub.groupby("sector", observed=True):
            rows.append(
                {
                    "window": label,
                    "sector": sector,
                    "names": int(len(g)),
                    "price_12m_log": float(g["px_log_chg_12m"].mean()),
                    "sales_12m_log": float(g["sales_log_chg_12m"].mean()),
                    "ps_12m_log": float(g["ps_chg_12m"].mean()),
                    "sales_share": float(g["sales_share_12m"].mean()),
                    "rerating_share": float(g["rerating_share_12m"].mean()),
                }
            )
        frames.append(pd.DataFrame(rows))
    out = pd.concat(frames, ignore_index=True)
    return out.sort_values(["window", "rerating_share"], ascending=[True, True]).reset_index(drop=True)


def _attach_and_derive(
    price: pd.DataFrame,
    facts: pd.DataFrame,
    promoter: pd.DataFrame,
    insider: pd.DataFrame,
    sectors: pd.DataFrame,
) -> pd.DataFrame:
    """Attach fundamentals/ownership/sectors to a price slice and compute entity-local factors."""
    panel = attach_asof(
        price,
        facts,
        ["ttm_rev", "ttm_rev_prev", "ttm_rev_yoy", "ttm_pat", "ttm_pat_prev", "ttm_pat_yoy",
         "q_pat_yoy", "pat_accel", "ttm_op", "ttm_op_prev", "ttm_fin", "shares", "period_end"],
    )
    panel = attach_asof(panel, promoter, ["promoter_pct", "promoter_chg_1q", "promoter_chg_4q", "quarter_end"])
    panel = panel.merge(insider, on=["date", "entity_id"], how="left")
    panel = panel.merge(sectors, on="entity_id", how="left")

    mcap = panel["shares"] * panel["close"]
    panel["size"] = np.log(mcap.where(mcap > 0))
    panel["earnings_yield"] = (panel["ttm_pat"] / panel["shares"]) / panel["close"]
    panel["sales_yield"] = (panel["ttm_rev"] / panel["shares"]) / panel["close"]
    panel["insider_net_to_mcap"] = panel["insider_net_3m"] / mcap
    panel["op_margin"] = panel["ttm_op"] / panel["ttm_rev"]
    panel["op_margin_chg"] = panel["op_margin"] - panel["ttm_op_prev"] / panel["ttm_rev_prev"]
    panel["fin_cost_to_rev"] = panel["ttm_fin"] / panel["ttm_rev"]

    # margin factors only for non-financials: a bank's "expenses" are not COGS
    is_fin = panel["sector"].fillna("").str.contains("Financial", case=False)
    for col in ("op_margin", "op_margin_chg", "fin_cost_to_rev"):
        panel.loc[is_fin, col] = np.nan

    panel = rerating_factors(panel)
    return _entity_pctiles(panel)


def _arrow_schema_from_df(df: pd.DataFrame):
    """Explicit pyarrow schema so all-null columns in a chunk keep their expected types."""
    import pyarrow as pa

    fields = []
    str_cols = {"entity_id", "isin", "symbol", "sector"}
    dt_cols = {"date", "period_end", "quarter_end"}
    int_cols = {"n_hist_250"}
    for col in df.columns:
        if col in str_cols:
            fields.append(pa.field(col, pa.large_string()))
        elif col in dt_cols or pd.api.types.is_datetime64_any_dtype(df[col]):
            fields.append(pa.field(col, pa.timestamp("ns")))
        elif col in int_cols or pd.api.types.is_integer_dtype(df[col]):
            fields.append(pa.field(col, pa.int64()))
        else:
            fields.append(pa.field(col, pa.float64()))
    return pa.schema(fields)


def _table_from_chunk(df: pd.DataFrame, schema):
    import pyarrow as pa

    work = df.copy()
    for field in schema:
        name = field.name
        if pa.types.is_floating(field.type):
            work[name] = pd.to_numeric(work[name], errors="coerce").astype("float64")
        elif pa.types.is_integer(field.type):
            work[name] = pd.to_numeric(work[name], errors="coerce").astype("int64")
        elif pa.types.is_timestamp(field.type):
            work[name] = pd.to_datetime(work[name]).astype("datetime64[ns]")
        else:
            work[name] = work[name].astype("string")
    return pa.Table.from_pandas(work, schema=schema, preserve_index=False)


def build_panel_parquet(
    snapshot: Path,
    start: str,
    end: str,
    parquet_path: Path,
    entity_batch_size: int = 400,
    memory_limit: str = "2GB",
    threads: int = 2,
) -> dict:
    """Build the monthly panel in entity batches and year chunks, streaming to parquet."""
    import pyarrow.parquet as pq

    parquet_path = Path(parquet_path)
    parquet_path.parent.mkdir(parents=True, exist_ok=True)
    stage1_path = parquet_path.with_suffix(".stage1.parquet")
    tmp_out = parquet_path.with_suffix(".parquet.tmp")
    for p in (stage1_path, tmp_out):
        if p.exists():
            p.unlink()

    con = connect(snapshot, memory_limit=memory_limit, threads=threads)
    try:
        cal = _init_price_tables(con, start, end)
        facts, fact_meta = build_facts(con, cal)
        promoter, insider = build_ownership(con, cal)
        sectors = build_sectors(con)
        entities = [
            r[0]
            for r in con.execute(
                f"SELECT DISTINCT entity_id FROM px_daily "
                f"WHERE date BETWEEN DATE '{start}' AND DATE '{end}' ORDER BY entity_id"
            ).fetchall()
        ]

        writer1 = None
        schema1 = None
        try:
            for pos in range(0, len(entities), entity_batch_size):
                batch = entities[pos:pos + entity_batch_size]
                batch_set = set(batch)
                price_b = _price_panel_for_entities(con, batch)
                if price_b.empty:
                    continue
                chunk = _attach_and_derive(
                    price_b,
                    facts[facts["entity_id"].isin(batch_set)],
                    promoter[promoter["entity_id"].isin(batch_set)],
                    insider[insider["entity_id"].isin(batch_set)],
                    sectors[sectors["entity_id"].isin(batch_set)],
                )
                if schema1 is None:
                    schema1 = _arrow_schema_from_df(chunk)
                    writer1 = pq.ParquetWriter(stage1_path, schema1)
                writer1.write_table(_table_from_chunk(chunk, schema1))
        finally:
            if writer1 is not None:
                writer1.close()
        con.execute("DROP TABLE IF EXISTS t118_cal")
        con.execute("DROP TABLE IF EXISTS t118_rebal")
        con.execute("DROP TABLE IF EXISTS t118_bmi")
    finally:
        con.close()

    del facts, promoter, insider, sectors
    if not stage1_path.exists():
        raise ValueError(f"No panel rows produced for {start}..{end}")

    smed_in = pd.read_parquet(stage1_path, columns=["date", "sector", "ps_ratio", "pe_ratio"])
    smed = _sector_medians(smed_in)
    del smed_in

    dates_col = pd.read_parquet(stage1_path, columns=["date"])["date"]
    years = sorted(int(y) for y in pd.to_datetime(dates_col).dt.year.unique())
    del dates_col

    factor_cols = list(FACTORS)
    writer2 = None
    schema2 = None
    total_rows = 0
    rebalances: set = set()
    companies: set = set()
    min_date, max_date = None, None
    try:
        for yr in years:
            yr_start = pd.Timestamp(f"{yr}-01-01")
            yr_end = pd.Timestamp(f"{yr}-12-31")
            chunk = pd.read_parquet(
                stage1_path,
                filters=[("date", ">=", yr_start), ("date", "<=", yr_end)],
            )
            if chunk.empty:
                continue
            chunk = _apply_sector_cross_section(chunk, smed)
            chunk = winsor_z(chunk, factor_cols)
            chunk = sector_z(chunk, factor_cols)
            chunk = chunk.sort_values(["date", "entity_id"]).reset_index(drop=True)
            total_rows += len(chunk)
            rebalances.update(chunk["date"].unique())
            companies.update(chunk["entity_id"].unique())
            cmin, cmax = chunk["date"].min(), chunk["date"].max()
            min_date = cmin if min_date is None or cmin < min_date else min_date
            max_date = cmax if max_date is None or cmax > max_date else max_date
            if schema2 is None:
                schema2 = _arrow_schema_from_df(chunk)
                writer2 = pq.ParquetWriter(tmp_out, schema2)
            writer2.write_table(_table_from_chunk(chunk, schema2))
    finally:
        if writer2 is not None:
            writer2.close()
        if stage1_path.exists():
            stage1_path.unlink()

    tmp_out.replace(parquet_path)
    return {
        **fact_meta,
        "rebalances": int(len(rebalances)),
        "rows": int(total_rows),
        "companies": int(len(companies)),
        "first_date": str(pd.Timestamp(min_date).date()),
        "last_date": str(pd.Timestamp(max_date).date()),
    }


def build_panel(con: duckdb.DuckDBPyConnection, start: str, end: str) -> tuple[pd.DataFrame, dict]:
    """Full monthly panel: universe x price/fundamental/ownership factors x targets."""
    price, cal = build_price_panel(con, start, end)
    facts, fact_meta = build_facts(con, cal)
    promoter, insider = build_ownership(con, cal)
    sectors = build_sectors(con)
    con.execute("DROP TABLE IF EXISTS t118_rebal")

    panel = _attach_and_derive(price, facts, promoter, insider, sectors)
    panel = _apply_sector_cross_section(panel, _sector_medians(panel))

    factor_cols = list(FACTORS)
    panel = winsor_z(panel, factor_cols)
    panel = sector_z(panel, factor_cols)

    meta = {
        **fact_meta,
        "rebalances": int(panel["date"].nunique()),
        "rows": int(len(panel)),
        "companies": int(panel["entity_id"].nunique()),
        "first_date": str(panel["date"].min().date()),
        "last_date": str(panel["date"].max().date()),
    }
    return panel, meta


# --------------------------------------------------------------------------- #
# Statistics
# --------------------------------------------------------------------------- #
def quintile_spread(frame: pd.DataFrame, factor: str, target: str) -> float:
    """Top minus bottom bucket's mean target; for a low-cardinality factor (the
    peak/growth interaction is 0-1) the two buckets are the values themselves."""
    d = frame[[factor, target]].dropna()
    if len(d) < 25:
        return float("nan")
    if d[factor].nunique() <= 4:
        high, low = d[factor].max(), d[factor].min()
        return float(d[target][d[factor] == high].mean() - d[target][d[factor] == low].mean())
    bucket = pd.qcut(d[factor], 5, labels=False, duplicates="drop")
    if bucket.nunique() < 2:
        return float("nan")
    return float(d[target][bucket == bucket.max()].mean() - d[target][bucket == 0].mean())


def ic_stats(panel: pd.DataFrame, factors: list[str] | None = None) -> pd.DataFrame:
    """Per factor x horizon: monthly rank-IC (raw and sector-neutral), Newey-West
    t-stat, hit rate, top-minus-bottom quintile excess return, coverage, and the
    same IC split by period and by size tercile."""
    factors = factors or list(FACTORS)
    rows = []
    for hlabel, h in HORIZONS.items():
        target = f"excess_{h}"
        for factor in factors:
            if factor not in panel.columns or panel[factor].notna().sum() < 200:
                continue
            base = panel[["date", "entity_id", factor, factor + "_sn", target]].copy()
            base["_size"] = panel["size"].to_numpy()  # control column, never the factor itself
            ic = monthly_ic(base, factor, target)
            if ic.empty:
                continue
            ic_sn = monthly_ic(base, factor + "_sn", target)
            d = base.dropna(subset=[factor, target])
            spread = d.groupby("date").apply(lambda g: quintile_spread(g, factor, target))
            d = d.copy()
            d["bucket"] = d.groupby("date")["_size"].transform(
                lambda s: pd.qcut(s, 3, labels=False, duplicates="drop") if s.notna().sum() >= 30 else np.nan
            )
            by_size = {name: monthly_ic(d[d["bucket"] == b], factor, target).mean()
                       for name, b in (("small", 0), ("mid", 1), ("large", 2))}
            early = ic[ic.index <= pd.Timestamp("2021-12-31")]
            late = ic[ic.index >= pd.Timestamp("2022-01-01")]
            rows.append(
                {
                    "horizon": hlabel,
                    "factor": factor,
                    "label": FACTORS.get(factor, factor),
                    "months": int(ic.notna().sum()),
                    "mean_ic": float(ic.mean()),
                    "t_stat": newey_west_tstat(ic, NW_LAGS[hlabel]),
                    "hit_rate": float((ic > 0).mean()),
                    "q5_minus_q1": float(spread.mean()),
                    "coverage": float(d.groupby("date").size().mean()),
                    "ic_sector_neutral": float(ic_sn.mean()),
                    "ic_2019_2021": float(early.mean()) if len(early) else float("nan"),
                    "ic_2022_2026": float(late.mean()) if len(late) else float("nan"),
                    "ic_small": by_size["small"],
                    "ic_mid": by_size["mid"],
                    "ic_large": by_size["large"],
                }
            )
    out = pd.DataFrame(rows)
    if out.empty:
        return out
    out["abs_t"] = out["t_stat"].abs()
    return out.sort_values(["horizon", "abs_t"], ascending=[True, False]).drop(columns="abs_t").reset_index(drop=True)


def fm_factor_list(panel: pd.DataFrame, horizon: str = "6m", min_names: int = 150) -> list[str]:
    """Factors for that horizon's joint model, best covered first.

    A complete-case regression over all factors leaves about 110 names a month, so
    sparse factors (insider 22%, promoter 65%) are reported univariately instead.
    log P/S and log P/E are inverse transforms of sales and earnings yield, and the
    P/E change is the P/S change net of earnings growth, so one of each pair enters:
    the change block is represented by the P/S windows. A factor stays only while the
    joint sample keeps 75% of that horizon's months and at least `min_names` names.
    """
    mirrors = {"ps_ratio", "pe_ratio", "pe_chg_3m", "pe_chg_6m", "pe_chg_12m"}
    target = f"excess_{HORIZONS[horizon]}"
    dated = panel[target].notna() if target in panel.columns else pd.Series(True, index=panel.index)
    min_months = max(12, int(0.75 * panel.loc[dated, "date"].nunique()))
    candidates = sorted(
        (f for f in FACTORS if f not in mirrors and f + "_z" in panel.columns),
        key=lambda f: panel[f + "_z"].notna().mean(),
        reverse=True,
    )
    chosen: list[str] = []
    for factor in candidates:
        trial = chosen + [factor]
        complete = panel.dropna(subset=[c + "_z" for c in trial])["date"].value_counts()
        complete = complete[complete.index.isin(panel.loc[dated, "date"])]
        if len(complete) >= min_months and float(complete.mean()) >= min_names:
            chosen = trial
    return chosen


def fama_macbeth(
    panel: pd.DataFrame, factors_by_horizon: dict[str, list[str]] | None = None, min_names: int = 100
) -> pd.DataFrame:
    """Monthly cross-sectional OLS of excess return on that horizon's z-scored factors."""
    rows = []
    factors_by_horizon = factors_by_horizon or {h: fm_factor_list(panel, h) for h in HORIZONS}
    for hlabel, h in HORIZONS.items():
        factors = factors_by_horizon.get(hlabel, [])
        if not factors:
            continue
        target = f"excess_{h}"
        zcols = [f + "_z" for f in factors]
        coefs, sizes, months = [], [], []
        for month, g in panel.dropna(subset=zcols + [target]).groupby("date"):
            if len(g) < min_names:
                continue
            X = np.column_stack([np.ones(len(g))] + [g[c].to_numpy(dtype=float) for c in zcols])
            beta, *_ = np.linalg.lstsq(X, g[target].to_numpy(dtype=float), rcond=None)
            coefs.append(beta[1:])
            sizes.append(len(g))
            months.append(month)
        if not coefs:
            continue
        coef = pd.DataFrame(coefs, columns=factors)
        for factor in factors:
            rows.append(
                {
                    "horizon": hlabel,
                    "factor": factor,
                    "label": FACTORS.get(factor, factor),
                    "mean_coef": float(coef[factor].mean()),
                    "t_stat": newey_west_tstat(coef[factor], NW_LAGS[hlabel]),
                    "months": int(coef[factor].notna().sum()),
                    "mean_names": float(np.mean(sizes)),
                    "first_month": str(min(months).date()),
                    "last_month": str(max(months).date()),
                }
            )
    return pd.DataFrame(rows)


def coverage_by_year(panel: pd.DataFrame, factors: list[str]) -> pd.DataFrame:
    """Non-null share of each factor among universe rows, per calendar year."""
    d = panel.assign(year=panel["date"].dt.year)
    cov = d.groupby("year")[factors].apply(lambda g: g.notna().mean())
    cov.insert(0, "companies", d.groupby("year")["entity_id"].nunique())
    cov.insert(0, "rows", d.groupby("year").size())
    return cov.reset_index()


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #
def write_html(
    ic: pd.DataFrame, fm: pd.DataFrame, split: pd.DataFrame, path: Path, meta: dict,
    factor_sets: dict[str, list[str]],
) -> None:
    lines = [
        "<!doctype html><html><head><meta charset='utf-8'><title>T-118 factor weights</title>",
        "<style>body{font-family:-apple-system,Segoe UI,Arial;margin:24px;color:#222}"
        "table{border-collapse:collapse;margin:12px 0 28px;font-size:13px}"
        "th,td{border:1px solid #ccc;padding:4px 7px;text-align:right}"
        "th{background:#eee}td:first-child,th:first-child{text-align:left}"
        "h1{font-size:20px}h2{font-size:16px;margin-top:26px}</style></head><body>",
        "<h1>T-118: which held facts explain forward excess returns</h1>",
        f"<p>Monthly rebalances {meta['first_date']} to {meta['last_date']}, "
        f"{meta['rebalances']} dates, {meta['rows']:,} company-months, "
        f"{meta['companies']:,} companies. Benchmark {BENCHMARK} TRI; total return from tr_close. "
        "Point in time: a fact is used only from the first session at/after it was public "
        "(after 15:30 IST counts from the next session). Factors winsorised 1/99 and "
        "z-scored per date; the sector-neutral column is z within sector."
        + (f" <br><b>{meta['note']}</b>" if meta.get("note") else "") + "</p>",
    ]
    for hlabel in HORIZONS:
        table = ic[ic["horizon"] == hlabel].copy()
        if table.empty:
            continue
        table["abs_t"] = table["t_stat"].abs()
        table = table.sort_values("abs_t", ascending=False).head(15)
        lines.append(f"<h2>{hlabel} excess return</h2><table><tr><th>factor</th><th>mean IC</th>"
                     "<th>t (NW)</th><th>hit rate</th><th>Q5-Q1</th><th>names/month</th>"
                     "<th>IC sector-neutral</th><th>IC 2020-21</th><th>IC 2022-26</th></tr>")
        for _, r in table.iterrows():
            lines.append(
                f"<tr><td>{r['label']}</td><td>{r['mean_ic']:+.3f}</td><td>{r['t_stat']:+.2f}</td>"
                f"<td>{r['hit_rate']:.0%}</td><td>{r['q5_minus_q1']:+.2%}</td>"
                f"<td>{r['coverage']:,.0f}</td><td>{r['ic_sector_neutral']:+.3f}</td>"
                f"<td>{r['ic_2019_2021']:+.3f}</td><td>{r['ic_2022_2026']:+.3f}</td></tr>"
            )
        lines.append("</table>")
    lines.append("<h2>Fama-MacBeth, joint model</h2>")
    for hlabel, factors in factor_sets.items():
        lines.append(f"<p><b>{hlabel}:</b> {len(factors)} factors kept a cross-section of at least "
                     f"150 names over 75% of the horizon's months: {', '.join(factors)}</p>")
    lines.append("<table><tr><th>horizon</th><th>factor</th><th>mean coef</th><th>t (NW)</th>"
                 "<th>months</th><th>names/month</th><th>window</th></tr>")
    for _, r in fm.sort_values(["horizon", "t_stat"], key=lambda s: s.abs() if s.name == "t_stat" else s).iterrows():
        lines.append(
            f"<tr><td>{r['horizon']}</td><td>{r['label']}</td><td>{r['mean_coef']:+.4f}</td>"
            f"<td>{r['t_stat']:+.2f}</td><td>{r['months']}</td><td>{r['mean_names']:,.0f}</td>"
            f"<td>{r['first_month']}..{r['last_month']}</td></tr>"
        )
    lines.append("</table>")
    for window in ("pooled", str(meta["last_date"])):
        table = split[split["window"] == window]
        if table.empty:
            continue
        title = "12-month price move by sector, pooled" if window == "pooled" else f"by sector on {window}"
        lines.append(f"<h2>{title}</h2>")
        lines.append("<p>mean log changes per company-month in that sector; sales share + re-rating share "
                     "= 1 except for share issuance and dividends.</p>")
        lines.append("<table><tr><th>sector</th><th>names</th><th>price 12m</th><th>sales 12m</th>"
                     "<th>P/S 12m</th><th>sales share</th><th>re-rating share</th></tr>")
        for _, r in table.iterrows():
            lines.append(
                f"<tr><td>{r['sector']}</td><td>{r['names']:,}</td><td>{r['price_12m_log']:+.2%}</td>"
                f"<td>{r['sales_12m_log']:+.2%}</td><td>{r['ps_12m_log']:+.2%}</td>"
                f"<td>{r['sales_share']:+.2f}</td><td>{r['rerating_share']:+.2f}</td></tr>"
            )
        lines.append("</table>")
    lines.append("</body></html>")
    path.write_text("\n".join(lines), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="T-118 factor weight study")
    ap.add_argument("--out", default=".tmp/t118")
    ap.add_argument("--snapshot", default=None)
    ap.add_argument("--start", default="2019-06-01")
    ap.add_argument("--end", default="2026-11-03")
    args = ap.parse_args(argv)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    snapshot = Path(args.snapshot) if args.snapshot else default_snapshot()
    t0 = time.time()
    con = connect(snapshot)
    try:
        panel, meta = build_panel(con, args.start, args.end)
    finally:
        con.close()
    print(f"panel: {meta['rows']:,} rows x {meta['companies']:,} companies, "
          f"{meta['rebalances']} rebalances {meta['first_date']}..{meta['last_date']} "
          f"({time.time() - t0:.0f}s)")
    print(f"results_key: {meta['filings']:,} filings, {meta['unmapped_isin']:,} unmapped to a traded company")
    print(f"P/E factor usable on {panel['pe_ratio'].notna().mean():.0%} of company-months "
          f"(needs positive TTM PAT); P/S on {panel['ps_ratio'].notna().mean():.0%}")

    cov = coverage_by_year(panel, list(FACTORS))
    cov.to_csv(out / "coverage_by_year.csv", index=False)
    print("\nuniverse and factor coverage by year (share of company-months with a value):")
    print(cov.to_string(index=False, float_format=lambda v: f"{v:,.2f}"))

    # The growth factors need eight consecutive quarters of filings. The store holds
    # almost no 2017-2018 quarterly results (5 and 2,161 filing rows, 3 companies with
    # eight quarters by 2019-12-31), so no year before 2021 can measure them. Those
    # leading years are dropped from the statistics with a printed reason; a gap after
    # a good year means the panel is broken and the run stops.
    years = cov.set_index("year")
    good = {int(y): bool(all(float(row[g]) >= 0.40 for g in GROWTH_FACTORS)) for y, row in years.iterrows()}
    first_good = min(y for y, ok in good.items() if ok)
    late_bad = sorted(y for y, ok in good.items() if y > first_good and not ok)
    if late_bad:
        print(f"\nSTOP: growth-factor coverage under 40% of the universe in {late_bad}")
        return 2
    dropped = sorted(y for y in good if y < first_good)
    if dropped:
        print(f"\ngrowth factors unusable in {dropped} (needs 8 quarters of filings; the store's "
              f"quarterly coverage starts in 2019): statistics run from {first_good}")
        panel = panel[panel["date"].dt.year >= first_good].reset_index(drop=True)
        meta["first_date"] = str(panel["date"].min().date())
        meta["rows"] = int(len(panel))
        meta["rebalances"] = int(panel["date"].nunique())
        meta["note"] = (f"years {dropped} excluded: an 8-quarter TTM growth factor cannot exist "
                        f"there, the store holds almost no 2017-2018 quarterly filings")

    ic = ic_stats(panel)
    ic.to_csv(out / "factor_ic.csv", index=False)

    factor_sets = {h: fm_factor_list(panel, h) for h in HORIZONS}
    fm = fama_macbeth(panel, factor_sets)
    fm.to_csv(out / "fama_macbeth.csv", index=False)

    split = sector_split(panel)
    split.to_csv(out / "sector_split.csv", index=False)

    write_html(ic, fm, split, out / "T-118_factor_weights.html", meta, factor_sets)
    for hlabel, factors in factor_sets.items():
        sub = fm[fm["horizon"] == hlabel]
        if len(sub):
            print(f"fama-macbeth {hlabel}: {len(factors)} factors, {int(sub['months'].max())} months, "
                  f"{sub['mean_names'].max():,.0f} names/month")
    pooled = split[split["window"] == "pooled"].head(8)
    print("\nsector 12-month split, most compressed multiple first (pooled):")
    print(pooled.to_string(index=False, float_format=lambda v: f"{v:+.3f}"))
    for hlabel in HORIZONS:
        table = ic[ic["horizon"] == hlabel].copy()
        table["abs_t"] = table["t_stat"].abs()
        print(f"\n{hlabel} top factors by |t|:")
        print(table.sort_values("abs_t", ascending=False)
              [["factor", "mean_ic", "t_stat", "hit_rate", "q5_minus_q1", "coverage"]]
              .head(10).to_string(index=False, float_format=lambda v: f"{v:+.3f}"))
    print(f"\nwrote {out}/factor_ic.csv, fama_macbeth.csv, sector_split.csv, coverage_by_year.csv, "
          f"T-118_factor_weights.html ({time.time() - t0:.0f}s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
