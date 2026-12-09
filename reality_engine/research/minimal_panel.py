"""Minimal month-end panel 2015-2020 for the T-304 holdout (snapshot only).

Built from ``px_daily`` alone: the last trading session of each calendar
month in ``start..end`` (defaults 2015-12-31..2020-12-31), one row per
entity with a valid close that day, columns ``entity_id, isin, date,
close, adv_20d``. ``entity_id`` is the ISIN prefix used by
``px_daily`` and the main forward panel (``isin_entity`` maps full ISINs
to it). ``adv_20d`` is the mean traded value (``value_inr``) of the last
20 valid sessions up to and including the month-end — the same valid-only
causal rule as ``forward_backtest._compute_adv_array``, so the panel
column matches the engine's ADV matrix at the signal date.

Point in time: a month-end row uses only ``px_daily`` rows on or before
that date (close that day, ADV window ending that day). No market cap:
``px_daily`` carries no shares outstanding, and the v1 conviction feature
``buy_to_prior_holding_3m`` does not use market cap (it is a sum of
``qty / before_shares`` over market buys — see
``insider_features.build_monthly_features``); the ``*_to_mcap`` ratio
features come out NaN on this grid, which is fine for the v1 score.

Usage:
    python -m reality_engine.research.minimal_panel \
        --snapshot <truth_*.duckdb> --out <minimal_panel.parquet>
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Optional, Tuple

import numpy as np
import pandas as pd

PANEL_START = "2015-12-31"
PANEL_END = "2020-12-31"
PX_LOAD_START = "2015-01-01"  # >20 sessions of ADV warm-up before 2015-12-31
PANEL_COLUMNS = ["entity_id", "isin", "date", "close", "adv_20d"]


def _valid_adv20(values: np.ndarray) -> np.ndarray:
    """Mean of the last 20 valid (>0, finite) values up to each position."""
    vals = np.asarray(values, dtype=np.float64)
    valid = np.isfinite(vals) & (vals > 0.0)
    out = np.full(len(vals), np.nan, dtype=np.float64)
    vpos = np.flatnonzero(valid)
    if len(vpos) == 0:
        return out
    vcum = np.cumsum(vals[vpos])
    # k = number of valid values at or before each row position.
    k = np.searchsorted(vpos, np.arange(len(vals)), side="right")
    has = k > 0
    lo = np.maximum(k - 20, 0)
    hi_sum = np.where(has, vcum[np.maximum(k - 1, 0)], 0.0)
    lo_sum = np.where(lo > 0, vcum[np.maximum(lo - 1, 0)], 0.0)
    cnt = (k - lo).astype(np.float64)
    out[has] = (hi_sum[has] - lo_sum[has]) / cnt[has]
    return out


def build_minimal_panel_from_px(
    px: pd.DataFrame,
    start: str = PANEL_START,
    end: str = PANEL_END,
) -> pd.DataFrame:
    """Month-end minimal panel from a ``px_daily``-shaped frame (pure).

    ``px`` needs ``entity_id, isin, date, close, value_inr`` (``exch``
    optional; NSE rows win a same-day duplicate, as in
    ``forward_backtest.load_daily_market_from_duckdb``). Rows after a
    month-end never enter that month-end's close or ADV.
    """
    if px.empty:
        return pd.DataFrame(columns=PANEL_COLUMNS)
    work = px.copy()
    work["date"] = pd.to_datetime(work["date"]).dt.normalize()
    work["entity_id"] = work["entity_id"].astype(str)
    work["close"] = pd.to_numeric(work["close"], errors="coerce")
    work["value_inr"] = pd.to_numeric(work["value_inr"], errors="coerce")
    if "exch" in work.columns:
        work["_nse_pref"] = np.where(
            work["exch"].astype(str).str.upper().eq("NSE"), 0, 1)
    else:
        work["_nse_pref"] = 0
    work = work.sort_values(
        ["entity_id", "date", "_nse_pref"], kind="mergesort")
    work = work.drop_duplicates(["entity_id", "date"], keep="first")
    work = work.sort_values(["entity_id", "date"], kind="mergesort").reset_index(drop=True)
    work["adv_20d"] = np.nan
    for _, idx in work.groupby("entity_id", sort=False).groups.items():
        pos = work.index.get_indexer(idx) if False else np.asarray(sorted(idx))
        # idx are row labels of the reset frame, i.e. positions.
        work.loc[work.index[pos], "adv_20d"] = _valid_adv20(
            work["value_inr"].to_numpy(dtype=np.float64)[pos])
    lo, hi = pd.Timestamp(start), pd.Timestamp(end)
    month_max = (
        work.assign(_ym=work["date"].dt.to_period("M"))
        .groupby("_ym")["date"].max()
    )
    month_ends = month_max[(month_max >= lo) & (month_max <= hi)]
    ends = set(month_ends.tolist())
    keep = (
        work["date"].isin(ends)
        & np.isfinite(work["close"]) & (work["close"] > 0.0)
    )
    out = work.loc[keep, PANEL_COLUMNS].copy()
    out["date"] = pd.to_datetime(out["date"])
    return out.sort_values(["entity_id", "date"], kind="mergesort").reset_index(drop=True)[PANEL_COLUMNS]


def load_px_for_minimal_panel(con, end: str = PANEL_END,
                             px_start: str = PX_LOAD_START) -> pd.DataFrame:
    """Read ``px_daily`` rows needed for the panel (read-only snapshot)."""
    return con.execute(
        """
        SELECT entity_id, isin, CAST(date AS VARCHAR) AS date, exch,
               close, value_inr
        FROM px_daily
        WHERE date BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)
        ORDER BY entity_id, date
        """,
        [px_start, end],
    ).df()


def build_minimal_panel(
    snapshot: str | Path,
    start: str = PANEL_START,
    end: str = PANEL_END,
    px_start: str = PX_LOAD_START,
) -> pd.DataFrame:
    """Build the minimal panel from a snapshot (opened read-only)."""
    import duckdb

    con = duckdb.connect(str(snapshot), read_only=True)
    try:
        px = load_px_for_minimal_panel(con, end=end, px_start=px_start)
    finally:
        con.close()
    return build_minimal_panel_from_px(px, start=start, end=end)


def insider_features_for_panel(
    snapshot: str | Path,
    panel: pd.DataFrame,
    *,
    include_bse: bool = True,
) -> Tuple[pd.DataFrame, pd.DataFrame, dict]:
    """Insider features on ``panel``'s grid via ``insider_features``.

    Returns ``(features, events, load_stats)``. With
    ``include_bse=False`` the BSE shard rows that survived dedupe
    (``source='bse_insider'``, ``known_at_quality='shard_fallback'`` —
    shard-only rows; a published duplicate always wins in dedupe) are
    dropped before the monthly build.
    """
    from reality_engine.research import insider_features as ins

    events, load_stats = ins.build_events(snapshot)
    if not include_bse:
        events = events[~events["source"].eq("bse_insider")].reset_index(drop=True)
    import duckdb

    con = duckdb.connect(str(snapshot), read_only=True)
    try:
        sessions = ins.load_sessions(con)
    finally:
        con.close()
    grid = panel[["entity_id", "date"]].copy()
    grid["date"] = pd.to_datetime(grid["date"])
    if "mcap" not in grid.columns:
        grid["mcap"] = np.nan
    features = ins.build_monthly_features(events, grid, sessions)
    return features, events, load_stats


def coverage_by_year(events: pd.DataFrame, features: pd.DataFrame,
                     panel: pd.DataFrame) -> dict:
    """By-year insider coverage on 2016-2020 for the docs table.

    ``events``/``companies`` count deduped events by ``known_at`` year;
    shares are over panel month-end rows of that year: any insider event
    in the trailing 6m (``has_insider_event_6m``) and a positive
    conviction feature (``buy_to_prior_holding_3m > 0``).
    """
    out: dict = {}
    ev = events.copy()
    if len(ev):
        ev["known_at"] = pd.to_datetime(ev["known_at"], errors="coerce")
        ev["year"] = ev["known_at"].dt.year
    f = features.copy()
    f["date"] = pd.to_datetime(f["date"])
    f["year"] = f["date"].dt.year
    for year in range(2016, 2021):
        g = f[f["year"] == year]
        e = ev[ev["year"] == year] if len(ev) else ev
        row = {
            "events": int(len(e)),
            "companies": int(e["entity_id"].nunique()) if len(e) else 0,
            "panel_rows": int(len(g)),
            "month_ends": int(g["date"].nunique()) if len(g) else 0,
            "share_event_6m": float(g["has_insider_event_6m"].mean()) if len(g) else float("nan"),
            "share_buy_to_prior_pos": (
                float((g["buy_to_prior_holding_3m"] > 0).mean()) if len(g) else float("nan")),
            "share_mcap_known": float(g["insider_net_3m_to_mcap"].notna().mean()) if len(g) else float("nan"),
        }
        if len(e):
            row["by_source"] = {
                str(s): int(len(x)) for s, x in e.groupby("source")}
        out[str(year)] = row
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--snapshot", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--start", default=PANEL_START)
    ap.add_argument("--end", default=PANEL_END)
    args = ap.parse_args(argv)
    snap = Path(args.snapshot)
    if not snap.exists():
        print(f"snapshot not found: {snap}", file=sys.stderr)
        return 2
    panel = build_minimal_panel(snap, start=args.start, end=args.end)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    panel.to_parquet(out, index=False)
    print(f"wrote {out} ({len(panel):,} rows, "
          f"{panel['date'].min()}..{panel['date'].max()}, "
          f"{panel['entity_id'].nunique():,} entities)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
