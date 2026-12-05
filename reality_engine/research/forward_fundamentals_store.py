"""T-260: point-in-time (PIT) 1-year forward fundamentals store.

Month-end panel (T-118 universe) with trailing facts as public that day, the
realised TTM one year ahead (ground truth, stamped with the session it became
public) and deterministic 1-year estimates trained only on targets already public.

Reads the dated DuckDB snapshot read-only and writes two files under --out:
forward_panel.parquet and store_summary.json. Method: docs/research/T-260_forward_store.md.

    python -m reality_engine.research.forward_fundamentals_store --out D:/RealityEngine/t260
"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

import numpy as np
import pandas as pd
import psutil

from reality_engine.research import factor_weights as fw

SNAPSHOT_NAME = "truth_2026-12-05.duckdb"
PANEL_START = "2019-01-01"  # earliest XBRL known_at in the snapshot is 2019-01-11
PANEL_END = "2026-11-30"  # last complete month-end in the snapshot
EST_START = "2021-01-01"

OCF_CONCEPT = "CashFlowsFromUsedInOperatingActivities"
EQUITY_CONCEPTS = ("Equity", "EquityAttributableToOwnersOfParent", "ShareholdersFunds")  # priority
H1_DAYS = (170, 195)  # period_end - fy_start
FY_DAYS = (350, 380)
MATCH_TOLERANCE_DAYS = 7  # prior FY / prior H1 period_end match
FWD_GAP_DAYS = (330, 400)
MAX_QUARTER_AGE_DAYS = 270  # an older TTM is stale: not served
MAX_HALF_YEAR_AGE_DAYS = 300  # OCF and equity are filed half-yearly

MIN_TRAIN_ROWS = 500
RIDGE_ALPHA = 10.0
TARGET_CLIP = (0.02, 0.98)  # quantiles of the training targets only
MIN_SCALE_REV = 1e7  # Rs 1 crore: below this a growth / margin ratio is noise
MAX_PLAUSIBLE_MCAP = 3e13  # Rs 30 lakh crore; above it the filed capital / face value is wrong

COLUMNS = [
    "entity_id", "isin", "date", "sector", "close", "tr_close", "shares", "mcap", "adv_20d",
    "ret_ex_6m", "ret_ex_12m", "ret_ex_24m", "known_6m", "known_12m", "known_24m",
    "ttm_rev", "ttm_pat", "ttm_op", "ttm_ocf", "equity", "ttm_rev_yoy", "ttm_pat_yoy", "q_pat_yoy",
    "op_margin", "op_margin_chg", "roe", "ocf_to_pat", "earnings_yield", "ocf_yield", "pe_ratio",
    "ps_ratio", "op_margin_pctile", "pat_pctile", "promoter_chg_1q", "promoter_chg_4q",
    "insider_net_to_mcap", "mom_12_1", "reversal_1m", "vol_12m", "size", "delivery_3m",
    "fwd_1y_rev", "fwd_1y_pat", "fwd_1y_ocf", "fwd_1y_known_date",
    "est_rev_naive", "est_pat_naive", "est_ocf_naive", "est_pat_trend",
    "est_rev_1y", "est_pat_1y", "est_ocf_1y",
    "fwd_pe_1y", "fwd_ey_1y", "fwd_ocf_yield_1y", "implied_pat_growth", "fwd_vs_ttm_ey_spread",
]
DATE_COLUMNS = ["date", "known_6m", "known_12m", "known_24m", "fwd_1y_known_date"]
STRING_COLUMNS = ["entity_id", "isin", "sector"]


# --------------------------------------------------------------------------- #
# Point in time
# --------------------------------------------------------------------------- #
def session_known(known_at_utc: pd.Series, sessions: pd.DatetimeIndex) -> pd.Series:
    """Move each timestamp to 11:30 IST of the first session on which it was usable.

    factor_weights.quarter_facts / promoter_history date availability by the IST
    calendar day, so an after-close filing would count at that day's close. Feeding
    them the session-shifted timestamp applies the 15:30 IST rule. NaT when no
    session has followed yet.
    """
    session = fw.pit_sessions(known_at_utc, sessions)
    return (session + pd.Timedelta(hours=6)).dt.tz_localize("UTC")


def latest_filing(frame: pd.DataFrame, keys: list[str]) -> pd.DataFrame:
    """Last filed row per key, ordered on the original timestamp."""
    return frame.sort_values([*keys, "known_at_utc"]).drop_duplicates(keys, keep="last")


def monotone_periods(facts: pd.DataFrame) -> pd.DataFrame:
    """Drop rows that become public after a later period is already public.

    Without this a late revision of an old quarter replaces the newer one in an
    as-of join.
    """
    f = facts.dropna(subset=["avail_date", "period_end"]).sort_values(["entity_id", "avail_date", "period_end"])
    ordinal = f["period_end"].astype("datetime64[ns]").astype("int64")
    return f[ordinal >= ordinal.groupby(f["entity_id"], sort=False).cummax()].reset_index(drop=True)


# --------------------------------------------------------------------------- #
# Half-yearly facts: TTM operating cash flow and equity
# --------------------------------------------------------------------------- #
def _match_period(rows: pd.DataFrame, other: pd.DataFrame, want: pd.Series, prefix: str) -> pd.DataFrame:
    """For each row, the same entity's `other` row with period_end nearest `want`."""
    left = rows.assign(_want=want.astype("datetime64[ns]"), _row=np.arange(len(rows)))
    right = other[["entity_id", "period_end", "ocf", "known"]].rename(
        columns={"period_end": f"{prefix}_end", "ocf": f"{prefix}_ocf", "known": f"{prefix}_known"}
    )
    right[f"{prefix}_end"] = right[f"{prefix}_end"].astype("datetime64[ns]")
    out = pd.merge_asof(
        left.sort_values("_want"),
        right.sort_values(f"{prefix}_end"),
        left_on="_want",
        right_on=f"{prefix}_end",
        by="entity_id",
        direction="nearest",
        tolerance=pd.Timedelta(days=MATCH_TOLERANCE_DAYS),
    )
    return out.sort_values("_row").drop(columns=["_want", "_row"]).reset_index(drop=True)


def ttm_ocf_series(rows: pd.DataFrame) -> pd.DataFrame:
    """TTM OCF per half-year end from cumulative (year-to-date) cash flow rows.

    `rows`: entity_id, period_end, fy_start, ocf, known (the PIT session date), one
    basis and one row per (entity_id, period_end). The duration is measured from
    fy_start, because many filings tag the context with the quarter's start while
    the value is year-to-date. FY rows are the TTM; H1 rows give
    H1_t + FY_{t-1} - H1_{t-1}. The result is public when its last input is.
    """
    d = rows.dropna(subset=["entity_id", "period_end", "fy_start", "ocf", "known"]).copy()
    for col in ("period_end", "fy_start", "known"):
        d[col] = pd.to_datetime(d[col]).astype("datetime64[ns]")
    days = (d["period_end"] - d["fy_start"]).dt.days
    fy = d[days.between(*FY_DAYS)].reset_index(drop=True)
    h1 = d[days.between(*H1_DAYS)].reset_index(drop=True)

    parts = [fy.assign(ttm_ocf=fy["ocf"], avail_date=fy["known"])]
    if len(h1) and len(fy):
        m = _match_period(h1, fy, h1["fy_start"] - pd.Timedelta(days=1), "fy")
        m = _match_period(m, h1, m["period_end"] - pd.DateOffset(years=1), "h1p")
        m = m.dropna(subset=["fy_ocf", "h1p_ocf"])
        m = m.assign(
            ttm_ocf=m["ocf"] + m["fy_ocf"] - m["h1p_ocf"],
            avail_date=m[["known", "fy_known", "h1p_known"]].max(axis=1),
        )
        parts.append(m)
    out = pd.concat(parts, ignore_index=True)[["entity_id", "period_end", "ttm_ocf", "avail_date"]]
    return out.sort_values(["entity_id", "period_end"]).reset_index(drop=True)


def coalesce_equity(wide: pd.DataFrame) -> pd.Series:
    """First non-zero of Equity, EquityAttributableToOwnersOfParent, ShareholdersFunds."""
    out = pd.Series(np.nan, index=wide.index)
    for concept in EQUITY_CONCEPTS:
        if concept in wide:
            out = out.fillna(pd.to_numeric(wide[concept], errors="coerce").replace(0.0, np.nan))
    return out


# --------------------------------------------------------------------------- #
# Forward targets
# --------------------------------------------------------------------------- #
def forward_match(keys: pd.DataFrame, facts: pd.DataFrame, key_col: str, value_cols: list[str]) -> pd.DataFrame:
    """For each (entity_id, key_col) the facts row 330..400 days later, nearest 365.

    Returns one row per input row (same order): fwd_<col> for each value column and
    fwd_avail, the date that future row became public.
    """
    left = keys[["entity_id", key_col]].reset_index(drop=True).rename(columns={key_col: "_key"})
    left["_row"] = np.arange(len(left))
    right = facts[["entity_id", "period_end", "avail_date", *value_cols]]
    pairs = left.dropna(subset=["_key"]).merge(right, on="entity_id", how="inner")
    gap = (pd.to_datetime(pairs["period_end"]) - pd.to_datetime(pairs["_key"])).dt.days
    pairs = pairs.assign(_dist=(gap - 365).abs())[gap.between(*FWD_GAP_DAYS)]
    pairs = pairs.dropna(subset=value_cols, how="all")
    pairs = pairs.sort_values(["_row", "_dist"]).drop_duplicates("_row").set_index("_row")
    picked = pairs.reindex(np.arange(len(left)))
    out = {f"fwd_{c}": picked[c].to_numpy(dtype=float) for c in value_cols}
    out["fwd_avail"] = pd.to_datetime(picked["avail_date"]).to_numpy(dtype="datetime64[ns]")
    return pd.DataFrame(out)


def attach_forward(panel: pd.DataFrame, quarters: pd.DataFrame, ocf: pd.DataFrame) -> pd.DataFrame:
    """fwd_1y_rev / pat matched off the as-of TTM period, fwd_1y_ocf off the as-of OCF period.

    fwd_1y_known_date is the latest availability among the targets present, so no
    target is ever older than the date stamped on the row. A target already public
    on the row's own date is not forward and is blanked.
    """
    out = panel.reset_index(drop=True).copy()
    q = forward_match(out, quarters, "period_end", ["ttm_rev", "ttm_pat"])
    c = forward_match(out, ocf, "ocf_period_end", ["ttm_ocf"])
    date = out["date"].to_numpy(dtype="datetime64[ns]")
    q_ok = (q["fwd_avail"].to_numpy() > date)
    c_ok = (c["fwd_avail"].to_numpy() > date)
    out["fwd_1y_rev"] = q["fwd_ttm_rev"].where(q_ok).to_numpy()
    out["fwd_1y_pat"] = q["fwd_ttm_pat"].where(q_ok).to_numpy()
    out["fwd_1y_ocf"] = c["fwd_ttm_ocf"].where(c_ok).to_numpy()
    q_date = q["fwd_avail"].where(out["fwd_1y_rev"].notna() | out["fwd_1y_pat"].notna())
    c_date = c["fwd_avail"].where(out["fwd_1y_ocf"].notna())
    out["fwd_1y_known_date"] = pd.concat([q_date, c_date], axis=1).max(axis=1).to_numpy()
    return out


# --------------------------------------------------------------------------- #
# Estimates
# --------------------------------------------------------------------------- #
def _ratio(num: pd.Series, den: pd.Series) -> pd.Series:
    return num / den.where(den > 0)


def build_features(panel: pd.DataFrame) -> np.ndarray:
    """Design matrix from facts public on each row's date.

    Company facts are ranked within the date (centred, missing = 0). Sector and
    market medians of trailing growth and margin carry the reversion level.
    """
    scale = panel["ttm_rev"].where(panel["ttm_rev"] >= MIN_SCALE_REV)
    margin = _ratio(panel["ttm_pat"], scale).clip(-1.0, 1.0)
    rev_yoy = panel["ttm_rev_yoy"].clip(-1.0, 3.0)
    sector = panel["sector"].fillna("<none>")
    sector_growth = rev_yoy.groupby([panel["date"], sector]).transform("median")
    sector_margin = margin.groupby([panel["date"], sector]).transform("median")
    company = {
        "rev_yoy": rev_yoy,
        "pat_chg": _ratio(panel["ttm_pat"] - panel["ttm_pat_prev"], scale),
        "q_pat_yoy": panel["q_pat_yoy"],
        "margin": margin,
        "margin_vs_sector": margin - sector_margin,
        "op_margin_pctile": panel["op_margin_pctile"],
        "pat_pctile": panel["pat_pctile"],
        "size": panel["size"],
        "roe": panel["roe"],
        "ocf_to_pat": panel["ocf_to_pat"],
        "ocf_margin": _ratio(panel["ttm_ocf"], scale),
        "accrual": _ratio(panel["ttm_ocf"] - panel["ttm_pat"], scale),
    }
    cols = []
    for values in company.values():
        values = values.replace([np.inf, -np.inf], np.nan)
        cols.append((values.groupby(panel["date"]).rank(pct=True) - 0.5).fillna(0.0).to_numpy())
        cols.append(values.isna().to_numpy(dtype=float))
    market_growth = rev_yoy.groupby(panel["date"]).transform("median")
    for values in (sector_growth, sector_margin, market_growth):
        cols.append(values.fillna(0.0).to_numpy())
    return np.column_stack(cols).astype(float)


def ridge_fit(x: np.ndarray, y: np.ndarray, alpha: float = RIDGE_ALPHA) -> tuple[float, np.ndarray]:
    """Ridge with an unpenalised intercept (closed form)."""
    mx, my = x.mean(axis=0), float(y.mean())
    xc = x - mx
    beta = np.linalg.solve(xc.T @ xc + alpha * np.eye(x.shape[1]), xc.T @ (y - my))
    return my - float(mx @ beta), beta


def model_targets(panel: pd.DataFrame) -> dict[str, tuple[pd.Series, pd.Series]]:
    """name -> (scaled realised change, rows that have the base needed to predict)."""
    scale = panel["ttm_rev"].where(panel["ttm_rev"] >= MIN_SCALE_REV)
    return {
        "rev": ((panel["fwd_1y_rev"] - panel["ttm_rev"]) / scale, scale.notna()),
        "pat": ((panel["fwd_1y_pat"] - panel["ttm_pat"]) / scale, scale.notna() & panel["ttm_pat"].notna()),
        "ocf": ((panel["fwd_1y_ocf"] - panel["ttm_ocf"]) / scale, scale.notna() & panel["ttm_ocf"].notna()),
    }


def expanding_estimates(
    panel: pd.DataFrame, start: str = EST_START, min_train: int = MIN_TRAIN_ROWS
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """est_*_1y per month-end, each fitted only on rows with fwd_1y_known_date <= that date.

    Returns the panel with the estimate columns and a log of training sizes and the
    newest target date each fit saw.
    """
    out = panel.reset_index(drop=True).copy()
    x = build_features(out)
    targets = model_targets(out)
    dates = out["date"].to_numpy(dtype="datetime64[ns]")
    known = out["fwd_1y_known_date"].to_numpy(dtype="datetime64[ns]")
    estimates = {name: np.full(len(out), np.nan) for name in targets}
    log = []
    for t in np.unique(dates[dates >= np.datetime64(start, "ns")]):
        usable = known <= t  # NaT compares False
        now = dates == t
        for name, (y_all, base_ok) in targets.items():
            y = y_all.to_numpy(dtype=float)
            train = usable & np.isfinite(y)
            n = int(train.sum())
            if n < min_train:
                continue
            low, high = np.quantile(y[train], TARGET_CLIP)
            intercept, beta = ridge_fit(x[train], np.clip(y[train], low, high))
            predict = now & base_ok.to_numpy()
            estimates[name][predict] = intercept + x[predict] @ beta
            log.append({"date": t, "target": name, "n_train": n, "max_known": known[train].max()})
    rev = out["ttm_rev"].to_numpy(dtype=float)
    out["est_rev_1y"] = np.maximum(rev * (1.0 + estimates["rev"]), 0.0)
    out["est_pat_1y"] = out["ttm_pat"].to_numpy(dtype=float) + estimates["pat"] * rev
    out["est_ocf_1y"] = out["ttm_ocf"].to_numpy(dtype=float) + estimates["ocf"] * rev
    return out, pd.DataFrame(log, columns=["date", "target", "n_train", "max_known"])


def naive_estimates(panel: pd.DataFrame) -> pd.DataFrame:
    """No-change estimates, plus PAT repeating last year's absolute change."""
    out = panel.copy()
    out["est_rev_naive"] = out["ttm_rev"]
    out["est_pat_naive"] = out["ttm_pat"]
    out["est_ocf_naive"] = out["ttm_ocf"]
    out["est_pat_trend"] = out["ttm_pat"] + (out["ttm_pat"] - out["ttm_pat_prev"])
    return out


def guard_mcap(panel: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """shares x close, blanking filed share counts that are plainly in the wrong unit.

    Wrong when the market cap is not positive, above MAX_PLAUSIBLE_MCAP, or below
    one day's average traded value. Uses only same-day facts.
    """
    out = panel.copy()
    mcap = out["shares"] * out["close"]
    bad = mcap.notna() & ((mcap <= 0) | (mcap > MAX_PLAUSIBLE_MCAP) | (mcap < out["adv_20d"]))
    out["mcap"] = mcap.mask(bad)
    out["shares"] = out["shares"].mask(bad)
    return out, int(bad.sum())


def derive_ratios(panel: pd.DataFrame) -> pd.DataFrame:
    """Trailing and forward valuation; NaN wherever a sign or a denominator makes it meaningless."""
    out = panel.copy()
    mcap = out["mcap"].where(out["mcap"] > 0)
    pat = out["ttm_pat"]
    out["size"] = np.log(mcap)
    out["roe"] = pat / out["equity"].where(out["equity"] > 0)
    out["earnings_yield"] = pat / mcap
    out["ocf_yield"] = out["ttm_ocf"] / mcap
    out["pe_ratio"] = np.log(mcap / pat.where(pat > 0))
    out["ps_ratio"] = np.log(mcap / out["ttm_rev"].where(out["ttm_rev"] > 0))
    return out


def derive_forward_valuation(panel: pd.DataFrame) -> pd.DataFrame:
    out = panel.copy()
    mcap = out["mcap"].where(out["mcap"] > 0)
    est = out["est_pat_1y"]
    out["fwd_pe_1y"] = np.log(mcap / est.where(est > 0))
    out["fwd_ey_1y"] = est / mcap
    out["fwd_ocf_yield_1y"] = out["est_ocf_1y"] / mcap
    out["implied_pat_growth"] = est / out["ttm_pat"].where(out["ttm_pat"] > 0) - 1.0
    out["fwd_vs_ttm_ey_spread"] = out["fwd_ey_1y"] - out["earnings_yield"]
    return out


# --------------------------------------------------------------------------- #
# Loading from the snapshot
# --------------------------------------------------------------------------- #
def default_snapshot() -> Path:
    candidates = []
    if os.environ.get("REALITY_DATA_ROOT"):
        candidates.append(Path(os.environ["REALITY_DATA_ROOT"]) / "snapshots" / SNAPSHOT_NAME)
    candidates.append(
        Path("C:/Users/warri/Downloads/Info_Diffusion_Model/reality_engine/data/snapshots") / SNAPSHOT_NAME
    )
    for path in candidates:
        if path.exists():
            return path
    raise FileNotFoundError(f"{SNAPSHOT_NAME} not found in {[str(c) for c in candidates]}")


def load_filings(con, sessions: pd.DatetimeIndex) -> tuple[pd.DataFrame, dict]:
    """One row per (company, period) on the company's single reporting basis."""
    raw = con.execute(
        """SELECT file, trading_isin, consolidated, period_end, fy_start, known_at_utc, known_at_precision,
                  RevenueFromOperations AS rev, ProfitLossForPeriod AS pat, InterestEarned AS interest,
                  Expenses AS expense, FinanceCosts AS fin_cost,
                  DepreciationDepletionAndAmortisationExpense AS dep,
                  ytd_RevenueFromOperations AS ytd_rev, ytd_ProfitLossForPeriod AS ytd_pat,
                  PaidUpValueOfEquityShareCapital AS pu, FaceValueOfEquityShareCapital AS fv
           FROM results_key WHERE period_end >= '2016-01-01'"""
    ).df()
    meta = {"filings": len(raw), "known_at_precision": raw["known_at_precision"].value_counts().to_dict()}
    raw = raw.merge(fw._isin_entity(con), left_on="trading_isin", right_on="isin", how="left")
    meta["unmapped_isin"] = int(raw["entity_id"].isna().sum())
    raw = raw.dropna(subset=["entity_id", "period_end", "known_at_utc"])
    raw["rev"] = raw["rev"].fillna(raw["interest"])  # a bank reports interest earned, not revenue
    raw["period_end"] = pd.to_datetime(raw["period_end"], errors="coerce")
    chosen = fw.pick_basis(raw.dropna(subset=["period_end"]))
    meta["chosen_basis_rows"] = len(chosen)
    chosen["session_utc"] = session_known(chosen["known_at_utc"], sessions)
    return chosen, meta


def quarter_series(chosen: pd.DataFrame) -> pd.DataFrame:
    last = latest_filing(chosen, ["entity_id", "period_end"])
    last = last.assign(known_at_utc=last["session_utc"], fy_start=last["fy_start"].astype("string"))
    return fw.quarter_facts(last)


def half_year_series(con, chosen: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(TTM OCF series, equity series) from results_facts on the chosen basis."""
    concepts = [OCF_CONCEPT, *EQUITY_CONCEPTS]
    marks = ",".join("?" * len(concepts))
    facts = con.execute(
        f"""SELECT file, concept, max(value) AS value FROM results_facts
            WHERE concept IN ({marks}) AND (unit IS NULL OR unit = 'INR') AND value IS NOT NULL
            GROUP BY file, concept""",
        concepts,
    ).df()
    wide = facts.pivot(index="file", columns="concept", values="value").reset_index()
    rows = chosen[["file", "entity_id", "period_end", "fy_start", "known_at_utc", "session_utc"]].merge(
        wide, on="file", how="inner"
    )
    rows["known"] = rows["session_utc"].dt.tz_localize(None).dt.normalize()
    rows["fy_start"] = pd.to_datetime(rows["fy_start"], errors="coerce")
    rows["ocf"] = rows[OCF_CONCEPT].replace(0.0, np.nan) if OCF_CONCEPT in rows else np.nan
    rows["equity"] = coalesce_equity(rows)

    keys = ["entity_id", "period_end"]
    ocf = ttm_ocf_series(latest_filing(rows.dropna(subset=["ocf", "known"]), keys))
    eq = latest_filing(rows.dropna(subset=["equity", "known"]), keys)
    eq = eq[["entity_id", "period_end", "equity"]].assign(avail_date=eq["known"])
    return ocf, eq.reset_index(drop=True)


def load_promoter(con, sessions: pd.DatetimeIndex) -> pd.DataFrame:
    shp = con.execute("SELECT isin, quarter_end, promoter_pct, known_at_utc FROM shp_index").df()
    shp = shp.merge(fw._isin_entity(con), on="isin", how="inner").dropna(subset=["quarter_end", "known_at_utc"])
    shp = latest_filing(shp, ["entity_id", "quarter_end"])
    shp = shp.assign(known_at_utc=session_known(shp["known_at_utc"], sessions))
    return fw.promoter_history(shp)


def symbol_windows(*maps: pd.DataFrame) -> pd.DataFrame:
    """One (symbol, isin) window spanning every mapping table that lists the pair."""
    both = pd.concat(maps, ignore_index=True).dropna(subset=["symbol", "isin"])
    both = both.assign(first_date=pd.to_datetime(both["first_date"]), last_date=pd.to_datetime(both["last_date"]))
    return both.groupby(["symbol", "isin"], as_index=False).agg(
        first_date=("first_date", "min"), last_date=("last_date", "max")
    )


def load_insider(con, sessions: pd.DatetimeIndex) -> pd.DataFrame:
    """Net insider buy value in the 91 days to each rebalance (fw.build_ownership rule).

    Not fw.build_ownership: it maps symbols through symbol_isin_history alone, which
    in truth_2026-12-05 starts only in 2024-07 (most NSE windows in 2026-11), so it
    returns no rows at all. nse_symbol_isin carries the older windows.
    """
    ins = con.execute(
        """SELECT symbol, known_at_utc, transaction_type, securities_value FROM nse_insider
           WHERE known_at_utc IS NOT NULL AND securities_value > 0
             AND transaction_type IN ('Buy', 'Sell')
             AND TRY_CAST(intimation_date AS DATE) >= DATE '2018-10-01'"""
    ).df()
    columns = "symbol, isin, TRY_CAST(first_date AS DATE) AS first_date, TRY_CAST(last_date AS DATE) AS last_date"
    windows = symbol_windows(
        con.execute(f"SELECT {columns} FROM nse_symbol_isin").df(),
        con.execute(f"SELECT {columns} FROM symbol_isin_history WHERE exchange = 'NSE'").df(),
    )
    ins = ins.merge(windows, on="symbol", how="inner")
    day = fw.ist_date(ins["known_at_utc"])
    ins = ins[(day >= ins["first_date"]) & (day <= ins["last_date"])]
    ins = ins.sort_values(
        ["symbol", "known_at_utc", "securities_value", "last_date", "isin", "transaction_type"]
    ).drop_duplicates(["symbol", "known_at_utc", "securities_value"], keep="last")
    ins = ins.merge(fw._isin_entity(con), on="isin", how="inner")
    ins["avail_date"] = fw.pit_sessions(ins["known_at_utc"], sessions)
    ins["net_value"] = np.where(ins["transaction_type"].eq("Buy"), ins["securities_value"], -ins["securities_value"])
    events = ins.dropna(subset=["avail_date", "entity_id"])[["entity_id", "avail_date", "net_value"]]
    con.register("_t260_insider", events)
    try:
        out = con.execute(
            """SELECT r.date, e.entity_id, sum(e.net_value) AS insider_net_3m
               FROM _t260_insider e JOIN t118_rebal r
                 ON e.avail_date <= r.date AND e.avail_date > r.date - INTERVAL 91 DAY
               GROUP BY 1, 2"""
        ).df()
    finally:
        con.unregister("_t260_insider")
    out["date"] = pd.to_datetime(out["date"])
    return out


def adv_20d(con, entities: list) -> pd.DataFrame:
    """Mean traded value of the last 20 sessions the company traded, at each rebalance."""
    con.register("_t260_ent", pd.DataFrame({"entity_id": entities}))
    try:
        out = con.execute(
            """WITH px AS (
                 SELECT p.entity_id, p.date, p.value_inr,
                        row_number() OVER (PARTITION BY p.entity_id, p.date ORDER BY (p.exch = 'NSE') DESC) rn
                 FROM px_daily p JOIN _t260_ent e USING (entity_id)),
               w AS (
                 SELECT px.entity_id, px.date,
                        avg(value_inr) OVER (PARTITION BY px.entity_id ORDER BY c.i
                                             ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS adv_20d
                 FROM px JOIN t118_cal c ON c.date = px.date WHERE px.rn = 1)
               SELECT w.entity_id, w.date, w.adv_20d FROM w JOIN t118_rebal r ON r.date = w.date"""
        ).df()
    finally:
        con.unregister("_t260_ent")
    out["date"] = pd.to_datetime(out["date"])
    return out


def load_price_panel(con, start: str, end: str, batch: int = 400) -> pd.DataFrame:
    entities = [
        r[0]
        for r in con.execute(
            f"SELECT DISTINCT entity_id FROM px_daily WHERE date BETWEEN DATE '{start}' AND DATE '{end}' "
            "ORDER BY entity_id"
        ).fetchall()
    ]
    chunks = []
    for pos in range(0, len(entities), batch):
        part = entities[pos:pos + batch]
        price = fw._price_panel_for_entities(con, part)
        if not price.empty:
            chunks.append(price.merge(adv_20d(con, part), on=["date", "entity_id"], how="left"))
    return pd.concat(chunks, ignore_index=True)


# --------------------------------------------------------------------------- #
# Assembly
# --------------------------------------------------------------------------- #
def attach_facts(
    price: pd.DataFrame, quarters: pd.DataFrame, ocf: pd.DataFrame, equity: pd.DataFrame
) -> tuple[pd.DataFrame, dict]:
    """As-of join of quarterly TTM, TTM OCF and equity, with staleness limits."""
    q_cols = ["period_end", "ttm_rev", "ttm_rev_prev", "ttm_rev_yoy", "ttm_pat", "ttm_pat_prev",
              "ttm_pat_yoy", "q_pat_yoy", "ttm_op", "ttm_op_prev", "shares"]
    panel = fw.attach_asof(price, monotone_periods(quarters), q_cols)

    # OCF / PAT compares the two on the same TTM window, once both are public.
    same = quarters[["entity_id", "period_end", "ttm_pat", "avail_date"]].rename(
        columns={"ttm_pat": "pat_at_ocf", "avail_date": "pat_avail"}
    )
    ocf = ocf.astype({"period_end": "datetime64[ns]"}).merge(
        same.astype({"period_end": "datetime64[ns]"}), on=["entity_id", "period_end"], how="left"
    )
    for frame, cols, period in (
        (ocf, ["ttm_ocf", "pat_at_ocf", "pat_avail"], "ocf_period_end"),
        (equity, ["equity"], "equity_period_end"),
    ):
        facts = monotone_periods(frame)
        facts[period] = facts["period_end"]
        panel = fw.attach_asof(panel, facts, [*cols, period])

    stale = {}
    for period, cols, limit in (
        ("period_end", q_cols[1:], MAX_QUARTER_AGE_DAYS),
        ("ocf_period_end", ["ttm_ocf", "pat_at_ocf"], MAX_HALF_YEAR_AGE_DAYS),
        ("equity_period_end", ["equity"], MAX_HALF_YEAR_AGE_DAYS),
    ):
        old = (panel["date"] - pd.to_datetime(panel[period])).dt.days > limit
        stale[period] = int(old.sum())
        panel.loc[old, cols] = np.nan
        panel.loc[old, period] = pd.NaT
    known = pd.to_datetime(panel.pop("pat_avail")) <= panel["date"]
    pat = panel.pop("pat_at_ocf")
    panel["ocf_to_pat"] = (panel["ttm_ocf"] / pat.where(pat > 0)).where(known)
    return panel, stale


def assemble(con, start: str, end: str) -> tuple[pd.DataFrame, dict]:
    cal = fw._init_price_tables(con, start, end)
    sessions = pd.DatetimeIndex(cal["date"])
    chosen, meta = load_filings(con, sessions)
    quarters = quarter_series(chosen)
    ocf, equity = half_year_series(con, chosen)
    promoter = load_promoter(con, sessions)
    insider = load_insider(con, sessions)
    sectors = fw.build_sectors(con)
    price = load_price_panel(con, start, end)

    panel, meta["stale_rows_blanked"] = attach_facts(price, quarters, ocf, equity)
    panel = fw.attach_asof(panel, promoter, ["promoter_chg_1q", "promoter_chg_4q"])
    panel = panel.merge(insider, on=["date", "entity_id"], how="left")
    panel = panel.merge(sectors, on="entity_id", how="left")

    position = pd.Series(np.arange(len(sessions)), index=sessions)
    at = position.reindex(panel["date"]).to_numpy(dtype=int)
    days = sessions.to_numpy(dtype="datetime64[ns]")
    for label, h in fw.HORIZONS.items():
        panel[f"ret_ex_{label}"] = panel[f"excess_{h}"]
        known = pd.Series(days[np.minimum(at + h, len(days) - 1)], index=panel.index)
        panel[f"known_{label}"] = known.where((at + h < len(days)) & panel[f"excess_{h}"].notna())

    panel, meta["implausible_mcap_rows_blanked"] = guard_mcap(panel)
    panel["insider_net_to_mcap"] = panel["insider_net_3m"] / panel["mcap"]
    panel["op_margin"] = panel["ttm_op"] / panel["ttm_rev"].where(panel["ttm_rev"] > 0)
    panel["op_margin_chg"] = panel["op_margin"] - panel["ttm_op_prev"] / panel["ttm_rev_prev"].where(
        panel["ttm_rev_prev"] > 0
    )
    is_fin = panel["sector"].fillna("").str.contains("Financial", case=False)
    panel.loc[is_fin, ["op_margin", "op_margin_chg"]] = np.nan  # a bank's expenses are not COGS
    panel = derive_ratios(panel)
    panel = fw._entity_pctiles(panel)

    panel = attach_forward(panel, quarters, ocf)
    panel = naive_estimates(panel)
    panel, train_log = expanding_estimates(panel)
    panel = derive_forward_valuation(panel)

    meta["ocf_ttm_points"] = len(ocf)
    meta["equity_points"] = len(equity)
    meta["training"] = training_summary(train_log)
    meta["accuracy"] = accuracy(panel)
    meta["split_bonus_between_period_and_date_rows"] = shares_split_rows(con, panel)
    meta["ar_equity_check"] = ar_equity_check(con, panel, equity)
    return panel.sort_values(["date", "entity_id"]).reset_index(drop=True), meta


# --------------------------------------------------------------------------- #
# Diagnostics
# --------------------------------------------------------------------------- #
def training_summary(log: pd.DataFrame) -> dict:
    out = {"leak_rows": int((log["max_known"] > log["date"]).sum())}
    for target, g in log.groupby("target"):
        out[target] = {
            "first_estimate_date": str(g["date"].min().date()),
            "first_n_train": int(g.sort_values("date")["n_train"].iloc[0]),
            "last_n_train": int(g.sort_values("date")["n_train"].iloc[-1]),
        }
    return out


def accuracy(panel: pd.DataFrame) -> dict:
    """Out-of-sample error of each estimate against the realised TTM, same rows for all."""
    scale = panel["ttm_rev"].where(panel["ttm_rev"] >= MIN_SCALE_REV)
    out = {}
    for name, others in (("rev", ["naive"]), ("pat", ["naive", "trend"]), ("ocf", ["naive"])):
        cols = {"model": f"est_{name}_1y"}
        cols.update({o: f"est_{name}_{o}" for o in others})
        d = panel.assign(_scale=scale).dropna(subset=[f"fwd_1y_{name}", "_scale", *cols.values()])
        if d.empty:
            continue
        stats = {"rows": len(d)}
        actual = (d[f"fwd_1y_{name}"] - d[f"ttm_{name}"]) / d["_scale"]
        for label, col in cols.items():
            err = ((d[col] - d[f"fwd_1y_{name}"]) / d["_scale"]).abs()
            stats[label] = {"median_abs_err_over_rev": round(float(err.median()), 4),
                            "mean_abs_err_over_rev_capped_1": round(float(err.clip(upper=1).mean()), 4)}
            if label != "naive":
                predicted = (d[col] - d[f"ttm_{name}"]) / d["_scale"]
                ic = fw.monthly_ic(d.assign(p=predicted, a=actual), "p", "a")
                stats[label]["mean_monthly_rank_ic_of_change"] = round(float(ic.mean()), 4)
        out[name] = stats
    return out


def shares_split_rows(con, panel: pd.DataFrame) -> int:
    """Rows whose share count predates a split / bonus that the price already reflects."""
    events = con.execute(
        "SELECT entity_id, ex_date FROM adj_factor WHERE kind IN ('split', 'bonus', 'consolidation')"
    ).df()
    events["ex_date"] = pd.to_datetime(events["ex_date"])
    d = panel[["entity_id", "date", "period_end", "mcap"]].dropna().reset_index()
    pairs = d.merge(events, on="entity_id")
    hit = pairs[(pairs["ex_date"] > pairs["period_end"]) & (pairs["ex_date"] <= pairs["date"])]
    return int(hit["index"].nunique())


def ar_equity_check(con, panel: pd.DataFrame, equity: pd.DataFrame) -> dict:
    """Annual-report 'total equity / net worth' facts against XBRL equity (report only)."""
    ar = con.execute(
        """SELECT isin, TRY_CAST(fiscal_year AS DATE) AS fy_end, known_at_utc,
                  value * CASE WHEN lower(unit) LIKE '%crore%' THEN 1e7
                               WHEN lower(unit) LIKE '%lakh%' OR lower(unit) LIKE '%lac%' THEN 1e5
                               WHEN lower(unit) LIKE '%million%' THEN 1e6 END AS value_inr
           FROM ar_facts
           WHERE lower(trim(item)) IN ('total equity', 'net worth', 'networth', 'total net worth',
                                       'shareholders funds', 'total shareholders'' funds')"""
    ).df().dropna(subset=["isin", "fy_end", "value_inr", "known_at_utc"])
    ar = ar.merge(fw._isin_entity(con), on="isin", how="inner")
    ar["fy_end"] = pd.to_datetime(ar["fy_end"])
    pairs = ar.merge(
        equity.rename(columns={"period_end": "fy_end"})[["entity_id", "fy_end", "equity"]],
        on=["entity_id", "fy_end"],
    )
    close = ((pairs["value_inr"] / pairs["equity"] - 1.0).abs() <= 0.01)
    per_year = close.groupby([pairs["entity_id"], pairs["fy_end"]]).any()

    first_known = ar.assign(known=pd.to_datetime(ar["known_at_utc"], utc=True).dt.tz_localize(None))
    first_known = first_known.groupby("entity_id")["known"].min()
    missing = panel[panel["equity"].isna()]
    fillable = (missing["entity_id"].map(first_known) < missing["date"]).sum()
    return {
        "company_years_with_ar_and_xbrl": int(len(per_year)),
        "share_with_an_ar_value_within_1pct": round(float(per_year.mean()), 4) if len(per_year) else None,
        "panel_rows_without_xbrl_equity": int(len(missing)),
        "of_which_company_had_an_earlier_ar_equity_fact": int(fillable),
        "used_to_fill": False,
    }


def column_stats(panel: pd.DataFrame) -> dict:
    out = {}
    for col in ("ttm_ocf", "equity", "roe", "ocf_to_pat", "ocf_yield", "fwd_pe_1y", "implied_pat_growth"):
        values = panel[col].dropna()
        if values.empty:
            out[col] = {"rows": 0}
            continue
        qs = values.quantile([0.01, 0.25, 0.5, 0.75, 0.99])
        out[col] = {"rows": int(len(values)), "negative_share": round(float((values < 0).mean()), 4),
                    **{f"p{int(k * 100):02d}": float(f"{v:.4g}") for k, v in qs.items()}}
    return out


def summarise(panel: pd.DataFrame) -> dict:
    year = panel["date"].dt.year
    key_cols = ["ttm_rev", "ttm_pat", "ttm_ocf", "equity", "roe", "mcap", "sector", "fwd_1y_rev",
                "fwd_1y_pat", "fwd_1y_ocf", "est_rev_1y", "est_pat_1y", "est_ocf_1y", "fwd_pe_1y", "ret_ex_12m"]
    return {
        "rows": len(panel),
        "entities": int(panel["entity_id"].nunique()),
        "month_ends": int(panel["date"].nunique()),
        "first_date": str(panel["date"].min().date()),
        "last_date": str(panel["date"].max().date()),
        "coverage": {c: round(float(panel[c].notna().mean()), 4) for c in COLUMNS},
        "coverage_by_year": {
            str(y): {"rows": int(len(g)), **{c: round(float(g[c].notna().mean()), 3) for c in key_cols}}
            for y, g in panel.groupby(year)
        },
        "stats": column_stats(panel),
    }


def write_panel(panel: pd.DataFrame, path: Path) -> None:
    """One sorted pass to a temp file, then an atomic rename."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    out = panel.sort_values(["date", "entity_id"])[COLUMNS].copy()
    fields = []
    for col in COLUMNS:
        if col in STRING_COLUMNS:
            out[col] = out[col].astype("string")
            fields.append(pa.field(col, pa.large_string()))
        elif col in DATE_COLUMNS:
            out[col] = pd.to_datetime(out[col]).astype("datetime64[ns]")
            fields.append(pa.field(col, pa.timestamp("ns")))
        else:
            out[col] = pd.to_numeric(out[col], errors="coerce").replace([np.inf, -np.inf], np.nan).astype("float64")
            fields.append(pa.field(col, pa.float64()))
    table = pa.Table.from_pandas(out, schema=pa.schema(fields), preserve_index=False)
    tmp = path.with_suffix(".parquet.tmp")
    pq.write_table(table, tmp)
    os.replace(tmp, path)


def build(snapshot: Path, out_dir: Path, start: str = PANEL_START, end: str = PANEL_END) -> dict:
    began = time.time()
    process = psutil.Process()
    written_before = process.io_counters().write_bytes
    out_dir.mkdir(parents=True, exist_ok=True)
    con = fw.connect(snapshot, memory_limit="2GB", threads=2)
    try:
        spill = (out_dir / "tmp").as_posix()
        con.execute(f"SET temp_directory='{spill}'")  # never spill next to the snapshot
        panel, meta = assemble(con, start, end)
    finally:
        con.close()
    parquet = out_dir / "forward_panel.parquet"
    write_panel(panel, parquet)
    summary = {"snapshot": snapshot.name, "build": meta, **summarise(panel)}
    memory = process.memory_info()
    summary["run"] = {
        "seconds": round(time.time() - began, 1),
        "peak_rss_gb": round(getattr(memory, "peak_wset", memory.rss) / 1e9, 2),
        "parquet_bytes": parquet.stat().st_size,
        "write_bytes": process.io_counters().write_bytes - written_before,  # before the summary file
    }
    (out_dir / "store_summary.json").write_text(json.dumps(summary, indent=1, default=str), encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--start", default=PANEL_START)
    parser.add_argument("--end", default=PANEL_END)
    args = parser.parse_args(argv)
    summary = build(args.snapshot or default_snapshot(), args.out, args.start, args.end)
    brief = {k: summary[k] for k in ("rows", "entities", "month_ends", "first_date", "last_date", "stats", "run")}
    print(json.dumps({**brief, "build": summary["build"]}, indent=1, default=str))


if __name__ == "__main__":
    main()
