"""T-259: how fast and how much each piece of information moves the price.

Pre-registration, definitions and results: ``docs/research/T-259_info_speed.md``.

For every event type (results with a profit surprise, BSE announcement kinds, promoter trades, bulk/block deals,
SAST disclosures) this module dates the event to the first session it could be traded on (15:30 IST rule), follows
the stock's excess total return over NIFTY 500 TRI from the close before day 0 to sessions 0..60, and measures:

* magnitude: mean |day-0 move| against same-stock placebo sessions;
* speed: share of the 60-session move already in the price at sessions 0/1/5/20, the half-life, and how much of
  day 0 came in the opening gap;
* leakage: the signed run-up over sessions -21..-1;
* drift: whether the move after day 0 continues day 0 (under-reaction) or reverses it (over-reaction), as a
  Fama-MacBeth slope against the placebo's.

Run::

    python -m reality_engine.research.info_speed --snapshot <truth.duckdb> --out <dir>

Writes events.csv.gz (one row per event with its path), summary.csv, drift.csv, results_quintiles.csv,
counts.csv and REPORT.md under --out. Read-only snapshot.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from reality_engine.identity import isin_entity_sql
from reality_engine.research.factor_weights import (
    BENCHMARK, IST, _attach_entity, connect, default_snapshot, newey_west_tstat, pit_sessions,
)
from reality_engine.research.flow_events import bh_adjust, two_sided_p

PATH_K = (0, 1, 2, 3, 5, 10, 20, 40, 60)
ABSORB_K = (0, 1, 5, 20)
DRIFT_K = (5, 20, 60)
RUNUP = 21
PLACEBO_PER_EVENT = 5
PLACEBO_SEED = 20261205
PLACEBO_MIN_GAP = 11
PLACEBO_SPAN = 250
WINSOR = (0.005, 0.995)
MIN_CELL = 30
MOVES_RATIO = 1.2
MOVES_MIN_N = 100
START = "2018-06-01"
OPEN_IST_SECONDS = 9 * 3600 + 15 * 60
CLOSE_IST_SECONDS = 15 * 3600 + 30 * 60
MAX_DAY0_SLIP_DAYS = 5  # a stock that did not trade within 5 days of day 0 has no day 0
PERIODS = (("2019-2022", "2019-01-01", "2022-12-31"), ("2023-2026", "2023-01-01", "2026-12-31"))

ANNOUNCEMENT_TYPES = {
    "Award of Order / Receipt of Order": "order_win",
    "Credit Rating": "credit_rating",
    "Acquisition": "acquisition",
    "Change in Management": "mgmt_change",
    "Resignation of Director": "director_resign",
    "Clarification": "clarification",
    "Press Release / Media Release": "press_release",
    "Analyst / Investor Meet": "investor_meet",
    "Allotment of Equity Shares": "equity_allotment",
    "Earnings Call Transcript": "call_transcript",
    "Dividend": "dividend",
}
RESULT_ANNOUNCEMENTS = ("Financial Results", "Outcome of Board Meeting")
PROMOTER_CATEGORIES = ("Promoters", "Promoter Group")


# --------------------------------------------------------------------------- #
# Small pure helpers (unit-tested)
# --------------------------------------------------------------------------- #
def time_bucket(known_at_utc: pd.Series, sessions: pd.DatetimeIndex) -> pd.Series:
    """pre_open (< 09:15 IST on a session day), market (09:15-15:30), post_close (later, or a non-session day)."""
    ts = pd.to_datetime(pd.Series(known_at_utc), utc=True, errors="coerce").dt.tz_convert(IST)
    secs = ts.dt.hour * 3600 + ts.dt.minute * 60 + ts.dt.second
    day = ts.dt.tz_localize(None).dt.normalize()
    on_session = day.isin(pd.DatetimeIndex(sessions))
    out = np.where(~on_session | (secs > CLOSE_IST_SECONDS), "post_close",
                   np.where(secs < OPEN_IST_SECONDS, "pre_open", "market"))
    return pd.Series(out, index=pd.Series(known_at_utc).index)


def half_life(means: dict[int, float]) -> float:
    """First k whose mean signed move reaches half of the 60-session one; NaN when that move is not positive."""
    final = means.get(60, float("nan"))
    if not np.isfinite(final) or final <= 0:
        return float("nan")
    for k in sorted(means):
        if np.isfinite(means[k]) and means[k] >= 0.5 * final:
            return float(k)
    return float("nan")


def draw_placebos(anchors: pd.DataFrame, max_j: pd.Series, per_event: int = PLACEBO_PER_EVENT,
                  seed: int = PLACEBO_SEED) -> pd.DataFrame:
    """Same-stock placebo sessions: uniform within +-PLACEBO_SPAN, at least PLACEBO_MIN_GAP from day 0.

    ``anchors`` has eid, company, j0; ``max_j`` maps company -> last own session index. Placebos that would lack the
    run-up or the 60-session path are dropped. Deterministic for a seed.
    """
    rng = np.random.default_rng(seed)
    n = len(anchors)
    if n == 0:
        return pd.DataFrame(columns=["eid", "company", "j0"])
    offs = rng.integers(PLACEBO_MIN_GAP, PLACEBO_SPAN + 1, size=(n, per_event))
    signs = np.where(rng.random((n, per_event)) < 0.5, -1, 1)
    j = anchors["j0"].to_numpy()[:, None] + offs * signs
    out = pd.DataFrame({
        "eid": np.repeat(anchors["eid"].to_numpy(), per_event),
        "company": np.repeat(anchors["company"].to_numpy(), per_event),
        "j0": j.ravel(),
    })
    last = out["company"].map(max_j).to_numpy()
    keep = (out["j0"].to_numpy() > RUNUP) & (out["j0"].to_numpy() + 60 <= last)
    return out.loc[keep].reset_index(drop=True)


def fama_macbeth_beta(frame: pd.DataFrame, k: int, min_month: int = 10) -> tuple[float, float, int]:
    """Monthly slope of P(k)-P(0) on P(0), averaged over months; Newey-West t (lags 2); months used."""
    work = frame[["month", "p0", f"p{k}"]].dropna()
    betas = []
    for _, g in work.groupby("month", sort=True):
        if len(g) < min_month:
            continue
        x = g["p0"].to_numpy(dtype=float)
        y = g[f"p{k}"].to_numpy(dtype=float) - x
        vx = float(((x - x.mean()) ** 2).sum())
        if vx <= 0:
            continue
        betas.append(float(((x - x.mean()) * (y - y.mean())).sum() / vx))
    if len(betas) < 3:
        return float("nan"), float("nan"), len(betas)
    b = np.asarray(betas)
    return float(b.mean()), newey_west_tstat(b, lags=2), len(b)


def pick_results(rows: pd.DataFrame) -> pd.DataFrame:
    """First filing per (entity, period_end) on the basis causal at its known_at (F12).

    The entity key is ``entity_id`` when present, else ``isin`` (callers should pass
    entity_id: grouping by raw ISIN breaks YoY matching across ISIN changes). Causal
    basis uses factor_weights' rule (>=4 distinct Consolidated periods public and
    Consolidated filings >= Standalone filings public -> Consolidated; Standalone
    while a Standalone series exists and that fails; Consolidated if only it is public),
    computed from filings public by each row's own known_at -- a later Consolidated
    filing never overrides an earlier Standalone one (the pre-F12 behaviour on
    36,164 period-filings). PAT a year earlier is the same entity+basis PAT as known
    at this row's known_at (latest revision by then; exact year-earlier period_end).
    """
    if rows.empty:
        return rows.assign(basis=[], pat_prev=[], d_pat=[])
    # Round 7 (serve-by-construction): no pat_valid_from gating here. A PAT
    # confirmed later arrives as its own revision row (revision_reason=
    # 'value_accepted') whose known_at_utc IS the confirming filing's time,
    # and the original row serves pat=NULL at its own known_at. The dedupe
    # below must therefore pick the first NON-NULL pat per (entity, period),
    # never let the earlier NULL row shadow the confirmed value.
    r = rows.copy()
    key_col = "entity_id" if "entity_id" in r else "isin"
    r["period_end"] = pd.to_datetime(r["period_end"])
    r["known_at_utc"] = pd.to_datetime(r["known_at_utc"], utc=True, errors="coerce")
    r["basis"] = np.where(r["consolidated"].astype(str).str.lower().eq("consolidated"), "C", "S")
    fake = r.rename(columns={key_col: "entity_id"})
    causal = fw_causal(fake).to_numpy()
    served = r["basis"].to_numpy() == np.where(causal == "Consolidated", "C", "S")
    r = r[served]
    r = r.sort_values([key_col, "period_end", "known_at_utc"], kind="mergesort")
    # First NON-NULL pat per (entity, period_end): an initial filing whose pat
    # is served NULL (quarantined/pending) must not shadow the later
    # value_accepted revision row that confirms it (drop_duplicates keep=
    # "first" on the raw order would keep the NULL row and lose the value).
    # A period with no non-NULL pat at all keeps its first row (pat NaN,
    # d_pat NaN downstream) so truncation comparisons still see the period.
    if "pat" in r:
        _first_any = r.drop_duplicates([key_col, "period_end"], keep="first")
        _first_pat = r[r["pat"].notna()].drop_duplicates([key_col, "period_end"], keep="first")
        _have_pat = pd.MultiIndex.from_frame(_first_pat[[key_col, "period_end"]])
        _null_only = _first_any[~pd.MultiIndex.from_frame(_first_any[[key_col, "period_end"]]).isin(_have_pat)]
        r = pd.concat([_first_pat, _null_only], ignore_index=False).copy()
    else:
        r = r.drop_duplicates([key_col, "period_end"], keep="first").copy()
    # Year-earlier PAT: latest filing of period-1y on the same basis known by now.
    prior = rows.copy()
    prior["period_end"] = pd.to_datetime(prior["period_end"])
    prior["known_at_utc"] = pd.to_datetime(prior["known_at_utc"], utc=True, errors="coerce")
    prior["basis"] = np.where(prior["consolidated"].astype(str).str.lower().eq("consolidated"), "C", "S")
    prior = prior.rename(columns={"period_end": "pe_target", "known_at_utc": "known_prev"})[
        [key_col, "basis", "pe_target", "known_prev", "pat"]].rename(columns={"pat": "pat_prev"})
    r["pe_target"] = r["period_end"] - pd.DateOffset(years=1)
    r = r.sort_values("known_at_utc")
    prior = prior.sort_values("known_prev")
    # Exact year-earlier period (by key), latest revision known by this row's known_at.
    merged = pd.merge_asof(r, prior, left_on="known_at_utc", right_on="known_prev",
                           by=[key_col, "basis", "pe_target"], direction="backward", allow_exact_matches=True)
    merged["d_pat"] = merged["pat"] - merged["pat_prev"]
    return merged.drop(columns=["pe_target", "known_prev"]).reset_index(drop=True)


def fw_causal(frame: pd.DataFrame) -> pd.Series:
    """factor_weights.causal_basis_series, imported lazily to avoid a cycle at module load."""
    from reality_engine.research import factor_weights as _fw

    return _fw.causal_basis_series(frame)


# F12/F10 hook: promoter/insider events must come from the canonical insider table
# (insider_trades_v2, built by the F10 worker), not the static symbol_entity join.
# Until that table lands in the snapshot this returns None and load_promoter_trades
# keeps the legacy path; the results/basis part above does not depend on it.
CANONICAL_INSIDER_TABLE = "insider_trades_v2"


def canonical_insider_events(con: duckdb.DuckDBPyConnection) -> pd.DataFrame | None:
    """Canonical PIT insider events when the F10 table is present, else None (legacy fallback)."""
    tables = {r[0] for r in con.execute("SELECT table_name FROM information_schema.tables").fetchall()}
    if CANONICAL_INSIDER_TABLE not in tables:
        return None
    cols = {r[0] for r in con.execute(
        f"SELECT column_name FROM information_schema.columns WHERE table_name='{CANONICAL_INSIDER_TABLE}'").fetchall()}
    if not {"isin", "known_at_utc"} <= cols:
        return None
    return con.execute(f"SELECT * FROM {CANONICAL_INSIDER_TABLE}").df()


# F12/F10 hook (W1 Silo B left this stub; Silo C T-271 provides the table):
# promoter/insider events must come from the canonical insider table
# (insider_trades_v2, built by reality_engine/research/silo_holdings.py), not the static
# symbol_entity join. Until that table lands in the snapshot this returns None and
# load_promoter_trades keeps the legacy path.
CANONICAL_INSIDER_TABLE = "insider_trades_v2"


def canonical_insider_events(con: duckdb.DuckDBPyConnection, include_superseded: bool = False) -> pd.DataFrame | None:
    """Canonical PIT insider events when the F10 table is present, else None (legacy fallback).

    wf08_candidates.promoter_events (branch t3/wf-08-candidate-books, not on main) should
    call this instead of insider_filings + symbol_entity_windows: rows carry isin,
    entity_id, known_at_utc, transaction_type, acquisition_mode, person_norm and
    securities_value_clean, already deduped (is_superseded) and unit-validated.
    """
    tables = {r[0] for r in con.execute("SELECT table_name FROM information_schema.tables").fetchall()}
    if CANONICAL_INSIDER_TABLE not in tables:
        return None
    cols = {r[0] for r in con.execute(
        f"SELECT column_name FROM information_schema.columns WHERE table_name='{CANONICAL_INSIDER_TABLE}'").fetchall()}
    if not {"isin", "known_at_utc"} <= cols:
        return None
    # D5: superseded (deduped/revised-away) rows are excluded unless explicitly asked.
    where = "" if include_superseded or "is_superseded" not in cols else "WHERE NOT is_superseded"
    return con.execute(f"SELECT * FROM {CANONICAL_INSIDER_TABLE} {where}").df()


def net_by_day(frame: pd.DataFrame, keys: list[str]) -> pd.DataFrame:
    """Net signed value per key; direction is its sign (rows with zero net are dropped)."""
    g = frame.groupby(keys, as_index=False).agg(net=("value", "sum"), known_at_utc=("known_at_utc", "min"))
    g = g[g["net"].abs() > 0].copy()
    g["direction"] = np.sign(g["net"]).astype(int)
    return g


# --------------------------------------------------------------------------- #
# Prices
# --------------------------------------------------------------------------- #
def build_prices(con: duckdb.DuckDBPyConnection, start: str = START) -> pd.DataFrame:
    """Temp table ts_px: each entity's own sessions (NSE where it trades there, else BSE) with the benchmark TRI;
    returns the NSE session calendar."""
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE ts_bm AS
        SELECT DISTINCT CAST(date AS DATE) AS date, tri FROM index_tri
        WHERE index_name = '{BENCHMARK}' AND tri IS NOT NULL AND CAST(date AS DATE) >= DATE '{start}'""")
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE ts_px AS
        WITH prim AS (
            SELECT entity_id, CASE WHEN bool_or(exch = 'NSE') THEN 'NSE' ELSE 'BSE' END AS ex
            FROM px_daily WHERE date >= DATE '{start}' GROUP BY entity_id)
        SELECT p.entity_id, p.date,
               CAST(row_number() OVER (PARTITION BY p.entity_id ORDER BY p.date) AS BIGINT) AS j,
               p.close, p.adj_open, p.adj_close, p.tr_close, b.tri
        FROM px_daily p JOIN prim ON prim.entity_id = p.entity_id AND p.exch = prim.ex
        JOIN ts_bm b ON b.date = p.date
        WHERE p.date >= DATE '{start}' AND p.tr_close > 0 AND p.adj_close > 0""")
    return con.execute("SELECT date FROM ts_bm ORDER BY date").df()


def anchor_events(con: duckdb.DuckDBPyConnection, events: pd.DataFrame) -> pd.DataFrame:
    """Each event's own-session index j0: the stock's first session on or after day 0 (within 5 days)."""
    work = events[["eid", "company", "day0"]].dropna().copy()
    work["day0"] = pd.to_datetime(work["day0"]).dt.date
    con.register("ts_ev_df", work)
    try:
        out = con.execute(f"""
            SELECT e.eid, e.company, p.j AS j0, p.date AS d0
            FROM ts_ev_df e ASOF JOIN ts_px p ON p.entity_id = e.company AND p.date >= e.day0
            WHERE date_diff('day', e.day0, p.date) <= {MAX_DAY0_SLIP_DAYS}""").df()
    finally:
        con.unregister("ts_ev_df")
    return out


def paths(con: duckdb.DuckDBPyConnection, anchors: pd.DataFrame) -> pd.DataFrame:
    """Excess path P(k), run-up R, gap and intraday for each (key, company, j0) anchor."""
    work = anchors[["key", "company", "j0"]].copy()
    con.register("ts_anchor_df", work)
    joins = "\n".join(
        f"LEFT JOIN ts_px p{k} ON p{k}.entity_id = a.company AND p{k}.j = a.j0 + {k}" for k in PATH_K)
    cols = ",\n".join(f"p{k}.tr_close / b.tr_close - p{k}.tri / b.tri AS p{k}" for k in PATH_K)
    try:
        out = con.execute(f"""
            SELECT a.key, b.date AS d_prev, b.close AS close_prev,
                   r.tr_close IS NOT NULL AS has_runup,
                   b.tr_close / r.tr_close - b.tri / r.tri AS runup,
                   p0.adj_open / b.adj_close - 1 AS gap,
                   p0.adj_close / p0.adj_open - 1 AS intraday,
                   {cols}
            FROM ts_anchor_df a
            JOIN ts_px b ON b.entity_id = a.company AND b.j = a.j0 - 1
            LEFT JOIN ts_px r ON r.entity_id = a.company AND r.j = a.j0 - {RUNUP}
            {joins}""").df()
    finally:
        con.unregister("ts_anchor_df")
    return out


# --------------------------------------------------------------------------- #
# Events
# --------------------------------------------------------------------------- #
def isin_entity(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    return con.execute(f"SELECT isin, entity_id AS company FROM ({isin_entity_sql(con)})").df()


def symbol_isin(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """NSE symbol -> ISIN (the symbol's latest ISIN wins for a symbol reused over time)."""
    return con.execute("""
        SELECT s.symbol, any_value(s.isin ORDER BY s.last_date DESC) AS isin
        FROM nse_symbol_isin s
        GROUP BY s.symbol""").df()


def symbol_entity(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """NSE symbol -> entity, dateless-latest segment of the symbol's latest ISIN (T-307 r3).

    Kept for compatibility; dated loaders use ``symbol_isin`` + ``_attach_entity`` so a
    trade lands on the segment whose window holds its known_at_utc.
    """
    rows = symbol_isin(con)
    if rows.empty:
        return rows.assign(company=pd.Series(dtype=object))
    return _attach_entity(rows, con, isin_col="isin", date_col=None,
                          how="inner", out_col="company", dateless="latest")[["symbol", "company"]]


def clean_shares(pu: pd.Series, fv: pd.Series) -> pd.Series:
    """pu/fv only on a plausible face value (F09: 0.5..1000 Rs); unit slips -> NaN."""
    pu, fv = pd.to_numeric(pu, errors="coerce"), pd.to_numeric(fv, errors="coerce")
    ok = (pu > 0) & fv.between(0.5, 1000.0)
    return (pu / fv).where(ok)


def load_results(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Results events input: SERVED standard columns read directly (round 7).

    ``ProfitLossForPeriod`` / paid-up / face value hold the served value
    (NULL when quarantined); a value accepted later is a revision row at the
    confirming known_at. No ``*_clean`` / ``*_valid_from_utc`` columns are
    read or gated on. ``revision_reason`` is carried through when present so
    the announcement-time pull below never moves a value_accepted row
    earlier than its confirming time. On an old snapshot without
    ProfitLossForPeriod the attributable fallback is kept for compatibility.
    """
    have = {r[0] for r in con.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name='results_key'").fetchall()}
    pat_expr = ("ProfitLossForPeriod AS pat" if "ProfitLossForPeriod" in have
                else "coalesce(ProfitOrLossAttributableToOwnersOfParent, ProfitLossForPeriod) AS pat")
    rev_reason = ", revision_reason" if "revision_reason" in have else ""
    rows = con.execute(f"""
        SELECT trading_isin AS isin, consolidated, period_start, period_end, known_at_utc{rev_reason},
               {pat_expr},
               PaidUpValueOfEquityShareCapital AS pu, FaceValueOfEquityShareCapital AS fv
        FROM results_key
        WHERE known_at_utc IS NOT NULL AND trading_isin IS NOT NULL
          AND date_diff('day', CAST(period_start AS DATE), CAST(period_end AS DATE)) BETWEEN 80 AND 100""").df()
    # Time-aware (T-307 r3): segment whose window holds known_at_utc; no fan-out.
    rows = _attach_entity(rows, con, isin_col="isin", date_col="known_at_utc", how="inner")  # F12: by entity
    picked = pick_results(rows)
    picked["rid"] = np.arange(len(picked))
    con.register("ts_res_df", picked[["rid", "isin", "known_at_utc"]])
    try:
        early = con.execute(f"""
            SELECT r.rid, min(e.known_at_utc) AS ann_at
            FROM ts_res_df r
            JOIN events e ON e.kind = 'announcement' AND e.isin = r.isin
                 AND e.known_at_utc BETWEEN r.known_at_utc - INTERVAL 3 DAY AND r.known_at_utc
            JOIN bse_ann b ON b.NEWSID = e.source_ref
                 AND b.SUBCATNAME IN ({", ".join(repr(s) for s in RESULT_ANNOUNCEMENTS)})
            GROUP BY r.rid""").df()
    finally:
        con.unregister("ts_res_df")
    picked = picked.merge(early, on="rid", how="left")
    picked["xbrl_at"] = picked["known_at_utc"]
    picked["known_at_utc"] = picked[["known_at_utc", "ann_at"]].min(axis=1)
    if "revision_reason" in picked:
        # Round 7: a value_accepted row's known_at IS its confirming time; an
        # announcement up to 3 days earlier must never pull its service before
        # confirmation.
        _acc = picked["revision_reason"].eq("value_accepted")
        picked.loc[_acc, "known_at_utc"] = picked.loc[_acc, "xbrl_at"]
    picked["shares"] = clean_shares(picked["pu"], picked["fv"])
    # Segment already picked by the filing's known_at_utc above; the known_at_utc here
    # may have been pulled earlier to the announcement time, so do not re-pick by it.
    out = picked.rename(columns={"entity_id": "company"})
    out["etype"] = "results"
    out["direction"] = np.sign(out["d_pat"]).fillna(0).astype(int)
    return out[["company", "etype", "known_at_utc", "direction", "d_pat", "pat", "shares", "period_end", "xbrl_at"]]


def load_announcements(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    subs = ", ".join(repr(s) for s in ANNOUNCEMENT_TYPES)
    rows = con.execute(f"""
        SELECT e.isin, e.known_at_utc, b.SUBCATNAME AS sub
        FROM events e JOIN bse_ann b ON b.NEWSID = e.source_ref
        WHERE e.kind = 'announcement' AND b.SUBCATNAME IN ({subs})""").df()
    rows["etype"] = rows["sub"].map(ANNOUNCEMENT_TYPES)
    rows["direction"] = 0
    out = _attach_entity(rows, con, isin_col="isin", date_col="known_at_utc", how="inner", out_col="company")
    return out[["company", "etype", "known_at_utc", "direction"]]


def load_promoter_trades(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    cats = ", ".join(repr(c) for c in PROMOTER_CATEGORIES)
    rows = con.execute(f"""
        SELECT symbol, known_at_utc,
               -- buy_value / sell_value hold 0, not NULL, when unfilled (5 Dec: 48,947 of 48,947 rows)
               CASE WHEN transaction_type = 'Buy' THEN coalesce(nullif(buy_value, 0), securities_value)
                    ELSE -coalesce(nullif(sell_value, 0), securities_value) END AS value
        FROM nse_insider
        WHERE person_category IN ({cats}) AND known_at_utc IS NOT NULL
          AND ((transaction_type = 'Buy' AND acquisition_mode = 'Market Purchase')
            OR (transaction_type = 'Sell' AND acquisition_mode = 'Market Sale'))""").df()
    rows = _attach_entity(rows.merge(symbol_isin(con), on="symbol", how="inner"),
                          con, isin_col="isin", date_col="known_at_utc", how="inner", out_col="company").dropna(subset=["value"])
    rows["day"] = pd.to_datetime(rows["known_at_utc"]).dt.tz_localize("UTC").dt.tz_convert(IST).dt.date
    g = net_by_day(rows, ["company", "day"])
    g["etype"] = np.where(g["direction"] > 0, "promoter_buy", "promoter_sell")
    return g[["company", "etype", "known_at_utc", "direction"]]


def load_deals(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    rows = con.execute("""
        SELECT symbol, date, deal_type, known_at_utc,
               CASE WHEN upper(buy_sell) = 'BUY' THEN 1 ELSE -1 END * quantity * price AS value
        FROM nse_deals WHERE known_at_utc IS NOT NULL AND quantity > 0 AND price > 0""").df()
    rows = _attach_entity(rows.merge(symbol_isin(con), on="symbol", how="inner"),
                          con, isin_col="isin", date_col="known_at_utc", how="inner", out_col="company")
    g = net_by_day(rows, ["company", "date", "deal_type"])
    g["etype"] = np.where(g["deal_type"].str.upper().eq("BLOCK"), "block_deal", "bulk_deal")
    return g[["company", "etype", "known_at_utc", "direction"]]


def load_sast(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    rows = con.execute("""
        SELECT symbol, known_at_utc, sale_or_acq FROM nse_sast
        WHERE known_at_utc IS NOT NULL AND lower(acquisition_mode) = 'open market'
          AND sale_or_acq IN ('Acquisition', 'Sale')""").df()
    rows = _attach_entity(rows.merge(symbol_isin(con), on="symbol", how="inner"),
                          con, isin_col="isin", date_col="known_at_utc", how="inner", out_col="company")
    rows["etype"] = np.where(rows["sale_or_acq"].eq("Acquisition"), "sast_acq", "sast_sale")
    rows["direction"] = np.where(rows["sale_or_acq"].eq("Acquisition"), 1, -1)
    return rows[["company", "etype", "known_at_utc", "direction"]]


def load_events(con: duckdb.DuckDBPyConnection, cal: pd.DataFrame, log=print) -> pd.DataFrame:
    parts = []
    for name, fn in (("results", load_results), ("announcements", load_announcements),
                     ("promoter", load_promoter_trades), ("deals", load_deals), ("sast", load_sast)):
        t = time.time()
        part = fn(con)
        log(f"events {name}: {len(part):,} rows {time.time() - t:.0f}s")
        parts.append(part)
    ev = pd.concat(parts, ignore_index=True, sort=False)
    ev["known_at_utc"] = pd.to_datetime(ev["known_at_utc"], utc=True, errors="coerce")
    ev = ev.dropna(subset=["known_at_utc", "company"])
    sessions = pd.DatetimeIndex(cal["date"])
    ev["day0"] = pit_sessions(ev["known_at_utc"], sessions)
    ev["bucket"] = time_bucket(ev["known_at_utc"], sessions)
    ev = ev.dropna(subset=["day0"]).reset_index(drop=True)
    ev["eid"] = np.arange(len(ev))
    return ev


# --------------------------------------------------------------------------- #
# Assembly
# --------------------------------------------------------------------------- #
def dedupe_and_clean(ev: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """One event per (company, type, j0); non-results events within 1 session of a results day 0 dropped."""
    ev = ev.sort_values(["company", "etype", "j0", "known_at_utc"]).drop_duplicates(["company", "etype", "j0"])
    res = ev.loc[ev["etype"].eq("results"), ["company", "j0"]]
    near = set()
    for d in (-1, 0, 1):
        near.update(zip(res["company"], res["j0"] + d))
    keys = list(zip(ev["company"], ev["j0"]))
    hit = np.array([k in near for k in keys]) & ~ev["etype"].eq("results").to_numpy()
    counts = ev.assign(near_results=hit).groupby("etype").agg(
        events=("eid", "size"), near_results=("near_results", "sum")).reset_index()
    return ev.loc[~hit].reset_index(drop=True), counts


def winsorise(frame: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
    for c in cols:
        lo, hi = frame[c].quantile(list(WINSOR))
        frame[c] = frame[c].clip(lo, hi)
    return frame


def add_splits(frame: pd.DataFrame, bench: pd.DataFrame, shares: pd.DataFrame) -> pd.DataFrame:
    frame["d_prev"] = pd.to_datetime(frame["d_prev"]).astype("datetime64[ns]")
    frame["year"] = frame["d_prev"].dt.year
    frame["month"] = frame["d_prev"].dt.to_period("M").astype(str)
    frame["period"] = np.where(frame["d_prev"] < pd.Timestamp(PERIODS[1][1]), PERIODS[0][0], PERIODS[1][0])
    b = bench.sort_values("date").copy()
    b["date"] = pd.to_datetime(b["date"]).astype("datetime64[ns]")
    b["ma200"] = b["tri"].rolling(200, min_periods=200).mean()
    b["regime"] = np.where(b["ma200"].isna(), "na", np.where(b["tri"] >= b["ma200"], "up", "down"))
    frame = frame.merge(b[["date", "regime"]].rename(columns={"date": "d_prev"}), on="d_prev", how="left")
    sh = shares.rename(columns={"entity_id": "company"}).sort_values("avail_date")
    sh["avail_date"] = pd.to_datetime(sh["avail_date"]).astype("datetime64[ns]")
    frame = frame.sort_values("d_prev")
    frame = pd.merge_asof(frame, sh, left_on="d_prev", right_on="avail_date", by="company", direction="backward")
    frame["mcap"] = frame["close_prev"] * frame["shares_out"]
    frame["size"] = "na"
    for y, g in frame.groupby("year"):
        ok = g["mcap"].notna()
        if ok.sum() < 3:
            continue
        lo, hi = g.loc[ok, "mcap"].quantile([1 / 3, 2 / 3])
        frame.loc[g.index[ok], "size"] = np.where(g.loc[ok, "mcap"] <= lo, "small",
                                                  np.where(g.loc[ok, "mcap"] <= hi, "mid", "large"))
    return frame.drop(columns=["avail_date"])


def cell_summary(ev: pd.DataFrame, pl: pd.DataFrame, signed: bool) -> dict:
    """All pre-registered metrics for one cell (events ev, their placebos pl)."""
    out: dict = {"n": len(ev), "n_stocks": ev["company"].nunique(), "n_placebo": len(pl)}
    a0, pa0 = ev["p0"].abs().mean(), pl["p0"].abs().mean()
    out.update(abs_p0=a0, abs_p0_placebo=pa0, abs_p0_ratio=a0 / pa0 if pa0 else np.nan)
    out.update(abs_p1=ev["p1"].abs().mean(), abs_p1_placebo=pl["p1"].abs().mean())
    if signed:
        # Signed path in excess of the event's own placebo sessions (same stock, same sign): a stock that drifts up
        # anyway (small caps 2023-24) must not pass for an event effect.  sp = raw signed, xp = minus placebo.
        s = ev["direction"].to_numpy(dtype=float)
        order = np.argsort(ev["d_prev"].to_numpy(), kind="mergesort")
        means, raw = {}, {}
        for k in PATH_K:
            pm = pl.groupby("eid")[f"p{k}"].mean()
            sv = ev[f"p{k}"].to_numpy(dtype=float) * s
            xv = (sv - ev["eid"].map(pm).to_numpy(dtype=float) * s)[order]
            sv = sv[order]
            sv, xv = sv[np.isfinite(sv)], xv[np.isfinite(xv)]
            raw[k] = float(sv.mean()) if len(sv) else np.nan
            means[k] = float(xv.mean()) if len(xv) else np.nan
            out[f"sp{k}"] = raw[k]
            out[f"xp{k}"] = means[k]
            out[f"xp{k}_t"] = newey_west_tstat(xv, lags=min(max(k, 1), 20)) if len(xv) >= 3 else np.nan
            out[f"xp{k}_hit"] = float((xv > 0).mean()) if len(xv) else np.nan
        ok60 = abs(out.get("xp60_t", 0) or 0) >= 2
        for k in ABSORB_K:
            out[f"absorb_{k}"] = means[k] / means[60] if ok60 and means[60] else np.nan
        out["half_life"] = half_life(means) if (out.get("xp60_t", 0) or 0) >= 2 else np.nan
        sg = ev["gap"].to_numpy(dtype=float) * s
        ok0 = abs(out.get("xp0_t", 0) or 0) >= 2
        out["gap_share"] = float(np.nanmean(sg)) / raw[0] if ok0 and raw[0] else np.nan
        rm = pl.groupby("eid")["runup"].mean()
        sr = ((ev["runup"].to_numpy(dtype=float) - ev["eid"].map(rm).to_numpy(dtype=float)) * s)[order]
        sr = sr[np.isfinite(sr)]
        out["runup_signed"] = float(sr.mean()) if len(sr) else np.nan
        out["runup_t"] = newey_west_tstat(sr, lags=20) if len(sr) >= 3 else np.nan
        out["p_xp60"] = two_sided_p(out.get("xp60_t", np.nan))
    for k in DRIFT_K:
        for tag, fr in (("", ev), ("_placebo", pl)):
            d = np.sign(fr["p0"]) * (fr[f"p{k}"] - fr["p0"])
            out[f"drift{k}{tag}"] = float(d.mean())
        de = np.sign(ev["p0"]) * (ev[f"p{k}"] - ev["p0"])
        # event-minus-placebo drift t: each event against its own placebo mean
        pm = (np.sign(pl["p0"]) * (pl[f"p{k}"] - pl["p0"])).groupby(pl["eid"]).mean()
        diff = (de.to_numpy() - ev["eid"].map(pm).to_numpy())[np.argsort(ev["d_prev"].to_numpy(), kind="mergesort")]
        diff = diff[np.isfinite(diff)]
        out[f"drift{k}_excess_t"] = newey_west_tstat(diff, lags=min(k, 20)) if len(diff) >= 3 else np.nan
        b, bt, bm = fama_macbeth_beta(ev, k)
        pb, pbt, _ = fama_macbeth_beta(pl, k)
        out.update({f"beta{k}": b, f"beta{k}_t": bt, f"beta{k}_months": bm, f"beta{k}_placebo": pb})
        out[f"p_drift{k}"] = two_sided_p(out[f"drift{k}_excess_t"])
    out["moves_price"] = bool(out["n"] >= MOVES_MIN_N and out["abs_p0_ratio"] >= MOVES_RATIO)
    return out


def summarise(ev: pd.DataFrame, pl: pd.DataFrame) -> pd.DataFrame:
    rows = []
    splits = [("all", None), ("size", "size"), ("bucket", "bucket"), ("period", "period"), ("regime", "regime")]
    for etype, g in ev.groupby("etype"):
        gp = pl[pl["eid"].isin(g["eid"])]
        signed_type = bool((g["direction"] != 0).any())
        for split_name, col in splits:
            groups = [("all", g)] if col is None else list(g.groupby(col))
            for level, gg in groups:
                if len(gg) < MIN_CELL:
                    continue
                sg = gg[gg["direction"] != 0] if signed_type else gg
                if len(sg) < MIN_CELL:
                    continue
                gpp = gp[gp["eid"].isin(sg["eid"])]
                row = {"etype": etype, "split": split_name, "level": level}
                row.update(cell_summary(sg, gpp, signed_type))
                rows.append(row)
    out = pd.DataFrame(rows)
    pcols = [c for c in out.columns if c.startswith("p_")]
    if len(out):
        flat = out[pcols].to_numpy().ravel()
        out[[f"q_{c[2:]}" for c in pcols]] = bh_adjust(flat).reshape(len(out), len(pcols))
    return out


def results_quintiles(ev: pd.DataFrame) -> pd.DataFrame:
    r = ev[ev["etype"].eq("results")].copy()
    r["mcap0"] = r["close_prev"] * r["shares_res"]
    r["surprise"] = r["d_pat"] / r["mcap0"]
    r = r.dropna(subset=["surprise"])
    r = r[np.isfinite(r["surprise"])]
    r["qtr"] = r["d_prev"].dt.to_period("Q").astype(str)
    r["quintile"] = r.groupby("qtr")["surprise"].transform(
        lambda s: pd.qcut(s.rank(method="first"), 5, labels=False) + 1 if len(s) >= 25 else np.nan)
    rows = []
    for q, g in r.dropna(subset=["quintile"]).groupby("quintile"):
        row = {"quintile": int(q), "n": len(g), "surprise_median": g["surprise"].median(),
               "runup": g["runup"].mean(), "gap": g["gap"].mean()}
        for k in PATH_K:
            row[f"p{k}"] = g[f"p{k}"].mean()
            row[f"p{k}_t"] = newey_west_tstat(g.sort_values("d_prev")[f"p{k}"], lags=min(max(k, 1), 20))
        rows.append(row)
    table = pd.DataFrame(rows)
    slopes = []
    for k in PATH_K:
        per_q = []
        for _, g in r.dropna(subset=["quintile"]).groupby("qtr"):
            x, y = g["quintile"].to_numpy(dtype=float), g[f"p{k}"].to_numpy(dtype=float)
            ok = np.isfinite(y)
            if ok.sum() >= 25:
                x, y = x[ok], y[ok]
                per_q.append(float(((x - x.mean()) * (y - y.mean())).sum() / ((x - x.mean()) ** 2).sum()))
        if len(per_q) >= 3:
            slopes.append({"quintile": f"slope_p{k}", "n": len(per_q), "surprise_median": np.nan,
                           f"p{k}": float(np.mean(per_q)), f"p{k}_t": newey_west_tstat(per_q, lags=1)})
    return pd.concat([table, pd.DataFrame(slopes)], ignore_index=True, sort=False)


def report_md(summary: pd.DataFrame, quint: pd.DataFrame, counts: pd.DataFrame, meta: dict) -> str:
    lines = [f"# T-259 info speed run {meta['run_at']}", "",
             f"Snapshot `{meta['snapshot']}`; events {meta['events']:,}, placebos {meta['placebos']:,}; "
             f"{meta['seconds']:.0f}s. Definitions: `docs/research/T-259_info_speed.md` section 1.", ""]
    allr = summary[summary["split"].eq("all")].sort_values("abs_p0_ratio", ascending=False)
    lines += ["## Magnitude and speed, all events", "",
              "| type | n | stocks | mean abs day0 | ratio vs placebo | signed day0 minus placebo (t) | signed 60 minus placebo (t) | absorbed d0/d1/d5/d20 "
              "| half-life | gap share | run-up (t) | drift60 vs placebo (t) | beta60 vs placebo |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]

    def f(x, p=3):
        return "-" if x is None or (isinstance(x, float) and not np.isfinite(x)) else f"{x:.{p}f}"

    def pct(x):
        return "-" if x is None or (isinstance(x, float) and not np.isfinite(x)) else f"{x * 100:.2f}%"

    for _, r in allr.iterrows():
        absorb = "/".join(f(r.get(f"absorb_{k}"), 2) for k in ABSORB_K)
        lines.append(
            f"| {r['etype']} | {r['n']:,} | {r['n_stocks']:,} | {f(r['abs_p0'] * 100, 2)}% | {f(r['abs_p0_ratio'], 2)} "
            f"| {pct(r.get('xp0'))} ({f(r.get('xp0_t'), 1)}) | {pct(r.get('xp60'))} ({f(r.get('xp60_t'), 1)}) "
            f"| {absorb} | {f(r.get('half_life'), 0)} | {f(r.get('gap_share'), 2)} "
            f"| {pct(r.get('runup_signed'))} ({f(r.get('runup_t'), 1)}) "
            f"| {f((r['drift60'] - r['drift60_placebo']) * 100, 2)}% ({f(r['drift60_excess_t'], 1)}) "
            f"| {f(r['beta60'], 2)} vs {f(r['beta60_placebo'], 2)} |")
    lines += ["", "## Results by surprise quintile (1 = worst; cut within each calendar quarter)", "",
              "| quintile | n | run-up | gap | day0 | day1 | day5 | day20 | day60 |", "|---|---|---|---|---|---|---|---|---|"]
    qrows = quint[quint["quintile"].astype(str).isin([str(i) for i in range(1, 6)])]
    for _, r in qrows.iterrows():
        lines.append(f"| {r['quintile']} | {int(r['n']):,} | {pct(r.get('runup'))} | {pct(r.get('gap'))} | " + " | ".join(
            f"{pct(r.get(f'p{k}'))} ({f(r.get(f'p{k}_t'), 1)})" for k in (0, 1, 5, 20, 60)) + " |")
    if len(qrows) == 5:
        q1, q5 = qrows.iloc[0], qrows.iloc[-1]
        lines.append("| 5 minus 1 | | " + f"{pct(q5['runup'] - q1['runup'])} | {pct(q5['gap'] - q1['gap'])} | "
                     + " | ".join(pct(q5[f"p{k}"] - q1[f"p{k}"]) for k in (0, 1, 5, 20, 60)) + " |")
    slope = {str(r["quintile"]): r for _, r in quint.iterrows()}
    cells = []
    for k in (0, 1, 5, 20, 60):
        r = slope.get(f"slope_p{k}")
        if r is not None:
            cells.append(f"{pct(r.get(f'p{k}'))} ({f(r.get(f'p{k}_t'), 1)})")
        else:
            cells.append("-")
    lines.append("| slope per quintile (t, per quarter) | | | | " + " | ".join(cells) + " |")
    lines += ["", "## Event counts", "", "| type | events | near results (dropped) |", "|---|---|---|"]
    lines += [f"| {r['etype']} | {int(r['events']):,} | {int(r['near_results']):,} |" for _, r in counts.iterrows()]
    lines.append("")
    return "\n".join(lines)


def run(snapshot: Path, out: Path, memory_limit: str = "6GB", threads: int = 4) -> dict:
    t0 = time.time()
    out.mkdir(parents=True, exist_ok=True)
    log_fh = open(out / "run.log", "a", encoding="utf-8", buffering=1)

    def log(msg: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} {msg}"
        log_fh.write(line + "\n")
        print(line, flush=True)

    con = connect(snapshot, memory_limit=memory_limit, threads=threads)
    cal = build_prices(con)
    log(f"prices ready: {len(cal):,} sessions {time.time() - t0:.0f}s")
    ev = load_events(con, cal, log=log)
    anchors = anchor_events(con, ev)
    ev = ev.merge(anchors[["eid", "j0"]], on="eid", how="inner")
    ev, counts = dedupe_and_clean(ev)
    max_j = con.execute("SELECT entity_id, max(j) AS mj FROM ts_px GROUP BY 1").df().set_index("entity_id")["mj"]
    ev = ev[(ev["j0"] > RUNUP) & (ev["j0"] + 60 <= ev["company"].map(max_j))].reset_index(drop=True)
    pl = draw_placebos(ev[["eid", "company", "j0"]], max_j)
    log(f"events {len(ev):,} (after dedupe, clean, full path); placebos {len(pl):,}")
    anchors_all = pd.concat([ev[["eid", "company", "j0"]].assign(key=lambda d: "e" + d["eid"].astype(str)),
                             pl.assign(key=lambda d: "p" + d.index.astype(str))], ignore_index=True)
    pth = paths(con, anchors_all)
    log(f"paths {len(pth):,} {time.time() - t0:.0f}s")
    pcols = ["runup", "gap", "intraday", *[f"p{k}" for k in PATH_K]]
    pth = winsorise(pth, pcols)
    from reality_engine.research.flow_signals import load_shares
    shares = load_shares(con, cal.assign(i=np.arange(len(cal)))).rename(columns={"shares": "shares_out"})
    bench = con.execute("SELECT date, tri FROM ts_bm").df()
    bench["date"] = pd.to_datetime(bench["date"])
    ev = ev.assign(key="e" + ev["eid"].astype(str)).merge(pth, on="key", how="inner")
    pl = pl.assign(key="p" + pl.index.astype(str)).merge(pth, on="key", how="inner")
    if "shares" in ev.columns:
        ev = ev.rename(columns={"shares": "shares_res"})
    ev = add_splits(ev, bench, shares)
    pl = add_splits(pl, bench, shares)
    log(f"splits done {time.time() - t0:.0f}s")
    summary = summarise(ev, pl)
    quint = results_quintiles(ev)
    meta = {"run_at": time.strftime("%Y-%m-%d %H:%M"), "snapshot": snapshot.name, "events": len(ev),
            "placebos": len(pl), "seconds": time.time() - t0}
    summary.to_csv(out / "summary.csv", index=False)
    quint.to_csv(out / "results_quintiles.csv", index=False)
    counts.to_csv(out / "counts.csv", index=False)
    keep = ["eid", "company", "etype", "known_at_utc", "bucket", "direction", "d_prev", "size", "period", "regime",
            "runup", "gap", "intraday", *[f"p{k}" for k in PATH_K]]
    ev[keep].to_csv(out / "events.csv.gz", index=False, compression="gzip")
    (out / "REPORT.md").write_text(report_md(summary, quint, counts, meta), encoding="utf-8")
    log(f"done {meta['seconds']:.0f}s -> {out / 'REPORT.md'}")
    return meta


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--snapshot", type=Path, default=None)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--memory-limit", default="6GB")
    ap.add_argument("--threads", type=int, default=4)
    args = ap.parse_args(argv)
    snap = args.snapshot or default_snapshot()
    run(snap, args.out, memory_limit=args.memory_limit, threads=args.threads)
    return 0


if __name__ == "__main__":
    sys.exit(main())
