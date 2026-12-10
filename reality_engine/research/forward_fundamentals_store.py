"""T-260 / T-261: point-in-time (PIT) 1-year forward fundamentals store (v4, 7 Dec 2026).

Month-end panel (T-118 universe) with trailing facts as public that day, the
realised TTM one year ahead (ground truth, stamped with the session it became
public) and deterministic 1-year estimates trained only on targets already public.

v2 over v1: split/bonus-invariant share counts, quarantine of unit-scale glitches
(100x / 1e5 filings, share counts off by the face value), recurring PAT (exceptional
and discontinued items stripped), annual-report equity where XBRL has none,
`is_financial`, and a robust (Huber) estimator anchored to each company's own
margin range. v1 column names are unchanged; new columns are appended.

v3 over v2 (estimators only; same 63 columns): revenue growth = the market's trailing
growth on the date plus a cross-sectional excess fitted on date-demeaned targets with
no date-level feature; PAT change scaled by the company's own PAT
(max(|recurring PAT|, 2% of revenue)) with the implied margin held within +-10 points.

v4 over v3 (T-261; the 63 v3 columns keep their names, 13 columns are appended): est_pat_1y is
recurring TTM PAT plus half the v3 model's predicted change (equal-weight combination of the
model and no-change), same margin clips. A forward-valuation guard blanks the fwd_* columns on
rows with |fwd_ey_1y| > 1.5 or a market-cap step the total return does not explain (share count
out of line with the price, e.g. a split not yet in the filed count). New columns: recurring
earnings yield, PAT acceleration, net debt and EV from the half-year balance sheet, forward
P/S, EV/EBITDA and EBITDA/EV, implied PAT margin, a sector-neutral winsorised fwd_ey z-score,
an equal-weight forward value rank and a value + momentum confirmation rank.

Reads the dated DuckDB snapshot read-only and writes two files under --out:
forward_panel.parquet and store_summary.json. Method: docs/research/T-260_forward_store.md.

    python -m reality_engine.research.forward_fundamentals_store --out D:/RealityEngine/t260_v4 \
        --v1-dir D:/RealityEngine/t260 --v2-dir D:/RealityEngine/t260_v2 --v3-dir D:/RealityEngine/t260_v3 \
        --workers 6
"""

from __future__ import annotations

import argparse
import json
import os
import re
import time
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import psutil

from reality_engine.research import factor_weights as fw

VERSION = "v4"
SNAPSHOT_NAME = "truth_2026-12-11.duckdb"
PANEL_START = "2019-01-01"  # earliest XBRL known_at in the snapshot is 2019-01-11
PANEL_END = "2026-11-30"  # last complete month-end in the snapshot
EST_START = "2021-01-01"

OCF_CONCEPT = "CashFlowsFromUsedInOperatingActivities"
EQUITY_CONCEPTS = ("Equity", "EquityAttributableToOwnersOfParent", "ShareholdersFunds")  # priority
FY_QUARTERS = ("Yearly", "Fourth quarter")  # results_filings.reporting_quarter of a full-year cash flow
H1_QUARTERS = ("Half yearly", "Second quarter")
H1_DAYS = (170, 195)  # period_end - fy_start
FY_DAYS = (350, 380)
MATCH_TOLERANCE_DAYS = 7  # prior FY / prior H1 period_end match
FWD_GAP_DAYS = (330, 400)
MAX_QUARTER_AGE_DAYS = 270  # an older TTM is stale: not served
MAX_HALF_YEAR_AGE_DAYS = 300  # OCF and equity are filed half-yearly
MAX_AR_EQUITY_AGE_DAYS = 420  # F07: annual-report equity bridges the Mar-to-Mar gap (XBRL equity stays 300d)

MIN_TRAIN_ROWS = 500
RIDGE_ALPHA = 10.0  # v1 reference estimator only
TARGET_CLIP = (0.02, 0.98)  # quantiles of the training targets only
MIN_SCALE_REV = 1e7  # Rs 1 crore: below this a growth / margin ratio is noise
OP_MARGIN_BOUNDS = (-5.0, 1.0)  # F19: operating margin outside -500%..100% is a glitch, blanked
MAX_PLAUSIBLE_MCAP = 3e13  # Rs 30 lakh crore; above it the filed capital / face value is wrong

# v2 settings, fixed before any v2 result was seen (pre-registered, 6 Dec 2026)
FINANCIAL_SECTORS = ("Financial Services",)
FINANCIAL_TAXONOMIES = ("BANKING", "NBFC")
SPLIT_KINDS = ("split", "bonus", "consolidation")
EXCEPTIONAL_TAX_RATE = 0.25  # pre-tax exceptional items are stripped net of a flat 25% tax
EXCEPTIONAL_HEAVY_SHARE = 0.25  # |reported - recurring| above 25% of recurring (or 1% of revenue)
GLITCH_MIN_DECADES = 1.5  # a step of >= ~32x against the company's own recent history ...
GLITCH_DECADE_TOL = 0.3  # ... that sits within 0.3 decades of a whole power of ten (50-200x, 500-2000x, ...)
GLITCH_MIN_REF = 1e7  # only checked once the company's recent level is >= Rs 1 crore
GLITCH_WINDOW = 4  # reference = median of the last 4 accepted values
GLITCH_CONFIRM = 2  # a new level is accepted when 2 consecutive flagged values agree
SHARE_STEP = (1 / 1.5, 3.0)  # filed share count vs the last accepted one, after splits / bonuses
SHARE_AGREE = (0.8, 1.25)
MAX_SHARE_FALLBACK_DAYS = 400  # B_check defect 5: last-verified share-count fallback serves at most
# 400 days past its basis date (about 4 missing quarters); older serves NaN, never a years-stale count
MAX_OCF_TO_YTD_REV = 10.0  # non-financial: |year-to-date OCF| above 10x year-to-date revenue is a unit error
MAX_REV_TO_MCAP = 300.0  # row guards against the market cap of the same day
MAX_ABS_PAT_TO_MCAP = 10.0
MAX_ABS_OCF_TO_MCAP = 30.0
MAX_EQUITY_TO_MCAP = 50.0
HUBER_EPSILON = 1.35
HUBER_ALPHA = 1e-3
HUBER_MAX_ITER = 300
REV_GROWTH_CLIP = (-0.5, 1.0)  # predicted 1-year revenue growth
MARGIN_HISTORY_MONTHS = 60
MARGIN_HISTORY_MIN = 6
MARGIN_PAD_FLOOR = {"pat": 0.005, "ocf": 0.02}
# v3 settings, fixed by the T-260 v3 brief before any v3 result was seen (pre-registered, 6 Dec 2026)
PAT_DENOM_FLOOR = 0.02  # PAT change scaled by max(|recurring TTM PAT|, 2% of TTM revenue)
MAX_MARGIN_CHANGE = 0.10  # implied net margin within +-10 points of the trailing recurring margin
LIVE_FROM = "2026-01-01"  # rows from here on: the live preview (reported only, never used to choose)
PROVE_FROM = "2021-01-01"  # Prove phase: PROVE_FROM <= date < LIVE_FROM (as trading_limits.phase_of)
# v4 settings, fixed by the T-261 brief before the v4 build (pre-registered, 7 Dec 2026)
PAT_MODEL_WEIGHT = 0.5  # est_pat_1y = recurring PAT + 0.5 x model change (equal weight with no-change)
FWD_EY_MAX = 1.5  # |forward earnings yield| above 150%: pathological (unit or share-count trap), blanked
TRAILING_OCF_YIELD_MAX = 3.0  # |trailing OCF yield| above 300%: same trap on the trailing side (F03)
MCAP_STEP_MAX = 3.0  # month-on-month mcap step over total-return step outside 1/3x..3x: share count suspect
MCAP_STEP_MAX_GAP_DAYS = 40  # compared only with the previous month-end
SECTOR_MIN_NAMES = 5  # the sector z-score needs 5 names on the date, else the date z-score is used
VALUE_MIN_PARTS = 2  # the forward value rank needs at least 2 of its yields
PAT_ACCEL_CLIP = (-5.0, 5.0)
MAX_ABS_NET_DEBT_TO_MCAP = 50.0
BORROWING_CONCEPTS = ("BorrowingsCurrent", "BorrowingsNoncurrent", "ShortTermBorrowings", "LongTermBorrowings")
CASH_CONCEPT = "CashAndCashEquivalents"
AR_EQUITY_ITEMS = (
    "total equity", "net worth", "networth", "total net worth", "shareholders funds",
    "shareholders' funds", "total shareholders' funds", "total equity attributable to owners",
    "equity attributable to owners of the parent", "equity attributable to equity holders of the parent",
)
AR_AGREE = 0.02  # AR values for one company-year must agree within 2%
AR_REF_RATIO = (1 / 3, 3.0)  # against the last equity public before the AR
AR_PAIDUP_RATIO = (0.2, 5000.0)  # with no earlier equity: positive equity vs filed paid-up capital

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
    # v2 additions
    "ttm_pat_recurring", "is_exceptional_heavy", "is_financial", "split_between_filing_and_date",
    "share_adj_factor", "equity_from_ar",
    # v4 additions (T-261)
    "earnings_yield_recurring", "pat_accel", "net_debt", "ev", "est_ebitda_1y", "fwd_p_sales_1y",
    "fwd_ev_ebitda_1y", "fwd_ebitda_ev_1y", "pat_margin_est", "fwd_ey_1y_secz", "fwd_value_rank",
    "value_mom_rank", "fwd_valuation_guard",
]
DATE_COLUMNS = ["date", "known_6m", "known_12m", "known_24m", "fwd_1y_known_date"]
STRING_COLUMNS = ["entity_id", "isin", "sector"]
BOOL_COLUMNS = ["is_exceptional_heavy", "is_financial", "split_between_filing_and_date", "equity_from_ar",
                "fwd_valuation_guard"]
FWD_VALUATION_COLS = ["fwd_pe_1y", "fwd_ey_1y", "fwd_ocf_yield_1y", "implied_pat_growth", "fwd_vs_ttm_ey_spread",
                      "fwd_p_sales_1y", "fwd_ev_ebitda_1y", "fwd_ebitda_ev_1y"]
# F03: trailing price-scaled ratios blanked on a guarded row too (folded in from the
# t260_v7 panel patch, which blanked them in its parquet but never in this code).
TRAILING_VALUATION_COLS = ["earnings_yield", "earnings_yield_recurring", "ocf_yield", "pe_ratio", "ps_ratio"]
QUARTER_VALUE_COLS = ["rev", "pat", "pat_rec", "interest", "expense", "fin_cost", "dep",
                      "ytd_rev", "ytd_pat", "ytd_pat_rec"]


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
# Unit-scale glitches and share counts
# --------------------------------------------------------------------------- #
def decade_glitch_flags(
    entity: pd.Series,
    values: pd.Series,
    min_ref: float = GLITCH_MIN_REF,
    window: int = GLITCH_WINDOW,
    confirm: int = GLITCH_CONFIRM,
) -> np.ndarray:
    """Flag values off by a whole power of ten against the company's own recent level.

    Rows must be in time order within each entity. Each value is compared with the
    median |value| of the last `window` accepted values of the same entity (only
    earlier rows, so the decision is point in time). A step of >= GLITCH_MIN_DECADES
    decades that sits within GLITCH_DECADE_TOL of a whole number of decades is a
    unit slip (rupees vs lakh, crore vs lakh). When `confirm` consecutive flagged
    values agree with each other (within half a decade) the new level is accepted:
    the history, not the filing, was off.
    """
    ent = entity.to_numpy()
    val = np.abs(pd.to_numeric(values, errors="coerce").to_numpy(dtype=float))
    flags = np.zeros(len(val), dtype=bool)
    accepted: list[float] = []
    pending: list[float] = []
    previous = object()
    for i in range(len(val)):
        if ent[i] != previous:
            accepted, pending, previous = [], [], ent[i]
        v = val[i]
        if not np.isfinite(v) or v == 0:
            continue
        ref = float(np.median(accepted[-window:])) if accepted else np.nan
        if not np.isfinite(ref) or ref < min_ref:
            accepted.append(v)
            pending = []
            continue
        step = np.log10(v / ref)
        if abs(step) >= GLITCH_MIN_DECADES and abs(step - round(step)) <= GLITCH_DECADE_TOL:
            pending.append(v)
            if len(pending) >= confirm and np.ptp(np.log10(pending[-confirm:])) < 0.5:
                accepted, pending = pending[-confirm:], []
                continue
            flags[i] = True
            continue
        accepted.append(v)
        pending = []
    return flags


# Causal (point-in-time) scale cleaning (F09 round 5, B_check_5 defects 1-3).
# A rebuilt value must be either right or empty: this cleaner NEVER invents a
# number. There is no rescale path. A suspected unit slip is quarantined
# (clean NULL, original kept in the raw column, suspect_reason and
# suspect_factor = the decade ratio of the value to its reference recorded);
# the legacy *_scale_fix column is kept for readers but is always NULL.
# Values are processed in KNOWN_AT order per (entity, basis), never period
# order, and judged only against values already public at their own known_at.
# A quarantined value is confirmed (accepted as filed) ONLY by a later-known
# value of the same entity and basis that agrees with it within 0.5 decades;
# its valid_from is then max(its own known_at, the confirming filing's
# known_at), so valid_from >= own known_at always. An accepted value never
# clears pending suspects it does not agree with.
SCALE_MIN_REF = {"rev": GLITCH_MIN_REF, "pat": 1e6, "expense": 1e6, "dep": 1e5, "fin_cost": 1e6}
SCALE_CONFIRM_TOL_DECADES = 0.5  # agreeing values within this (about 3.2x)
SCALE_CONFIRM_N = 2  # values at the new level needed to confirm it (suspect + confirmer)
SCALE_REF_WINDOW = 3  # median of the last 3 accepted values (odd window: no between-levels median)
SCALE_UNIT_DECADES = (3, 5, 7)  # abs decade factors that are currency-style units (1e3/1e5/1e7)
SCALE_UNIT_TOL_DECADES = 0.15  # step must sit within this of the unit factor
SCALE_UNIT_MIN_LINES = 3  # money lines (incl. the judged line) sharing one unit factor
SCALE_PENDING_MAX_LATER = 2  # later-known judged values within which a pending suspect must confirm
SCALE_PENDING_MAX_NS = int(200 * 86400 * 1e9)  # ...or within 200 days of its own known_at (B_check_5 defect 3)
QUARANTINE_REASONS = ("scale_suspect_unconfirmed", "scale_suspect_unit_slip", "unconfirmed_expired")


def _scale_suspect(v_abs: float, ref: float, min_ref: float):
    """(step_decades, round_k, suspect) for one value vs its reference, or None if not judgeable."""
    if not np.isfinite(v_abs) or v_abs == 0 or not np.isfinite(ref) or ref < min_ref:
        return None
    step = float(np.log10(v_abs / ref))
    k = int(round(step))
    suspect = abs(step) >= 2.5 or (abs(step) >= 1.5 and abs(step - k) <= GLITCH_DECADE_TOL)
    return step, k, suspect


def causal_scale_clean(d: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """Point-in-time power-of-ten cleaning of a latest-filing-per-period frame (F09 round 5).

    No value is ever rescaled (orchestrator rule: a rebuilt value is right or
    empty; era-flip rescaling falsely flipped genuine eras, B_check_4 defect
    1). `d` rows (entity_id, basis, period_end, known_at_utc, rev, pat,
    ytd_rev, ytd_pat, expense, fin_cost, dep, optionally pat_rec) are
    processed in known_at order per (entity, basis) -- never period order --
    so a filing is judged only with data public at its own known_at, and a
    confirmation can only come from a filing public at/after its own
    known_at. Each line is judged against the median of the last
    SCALE_REF_WINDOW accepted values of earlier-known filings of the same
    series whose known_at and valid_from are both <= t:

    - not suspect: accepted as-is from its own known_at. It confirms (and
      clears) only those pending suspects it agrees with within
      SCALE_CONFIRM_TOL_DECADES; other pending suspects stay pending
      (B_check_4 defect 3: an accepted value must not silently clear an
      earlier suspect it does not agree with);
    - suspect with same-filing unit-slip evidence (at least
      SCALE_UNIT_MIN_LINES money lines, PAT only when pat_big, sharing one
      decade factor whose abs is in SCALE_UNIT_DECADES and whose step sits
      within SCALE_UNIT_TOL_DECADES of that factor, judged against the
      entity's earlier values): the slip is confirmed AS A SLIP, so the
      value stays quarantined forever (reason
      'scale_suspect_unit_slip') -- a unit slip is not a real value, and no
      later agreeing filing at the slipped unit confirms it as genuine;
    - suspect without unit-slip evidence: quarantined pending confirmation.
      A later-known value of the same series agreeing within
      SCALE_CONFIRM_TOL_DECADES confirms it as a genuine new level: every
      value in the agreeing cluster is accepted as filed with
      valid_from = max(its own known_at, the confirming filing's
      known_at) -- valid_from is never earlier than its own known_at
      (B_check_4 defect 2, out-of-order arrivals), so no as-of read can
      serve it before confirmation existed;
    - never confirmed (isolated spike, end-of-series jump, disagreement):
      stays quarantined (clean NULL, reason 'scale_suspect_unconfirmed').

    suspect_factor records, for every suspect value (confirmed, unit-slip
    or unconfirmed), the decade ratio |value| / reference (10**step);
    accepted values carry NaN. Revenue/PAT are judged on quarter-equivalents
    (YTD-derived where the quarter line is absent); PAT is judged only when
    it also exceeds twice the revenue level (pat_big, as before). Zero/NaN
    values are left as-is and never enter a reference. Returns the patched
    frame (sorted by series, period) with rev/pat_scale_fix (Int64, always
    NULL -- kept only so existing readers keep working), rev/pat_suspect_factor
    (float, NaN unless suspect), rev/pat_valid_from_utc and
    rev/pat_suspect_reason columns, and counts. YTD / recurring-PAT lines
    are blanked where the quarter value is quarantined.

    Round 5 (B_check_5): each line's clean value depends ONLY on that line's
    own judgement -- a pending/quarantined revenue no longer blanks the same
    filing's PAT (whole-filing blanking broke per-line truncation
    equivalence; the filing-level OCF/equity drop still happens at serve
    time via bad_files in quarantine_scale_glitches/silo facts). And pending
    suspects EXPIRE: a quarantined value not confirmed within
    SCALE_PENDING_MAX_LATER later-known judged values of the same line or
    SCALE_PENDING_MAX_NS (200 days) after its own known_at is REJECTED
    (reason 'unconfirmed_expired', clean NULL forever, never confirmable by
    a value months later -- the 365-443d confirmations behind most of the
    round-4 trial slips). A genuine shift confirms within 1-2 filings, so
    expiry does not touch it.
    """
    out = d.copy()
    series_key = (out["entity_id"].astype(str) + "|" + out["basis"].astype(str)
                  if "basis" in out else out["entity_id"].astype(str))
    out["_series"] = series_key
    out["period_end"] = pd.to_datetime(out["period_end"], errors="coerce")
    if "known_at_utc" in out:
        known_ts = pd.to_datetime(out["known_at_utc"], utc=True, errors="coerce")
    else:
        known_ts = pd.Series(pd.NaT, index=out.index, dtype="datetime64[ns, UTC]")
    out["_known_ts"] = known_ts
    out = out.sort_values(["_series", "period_end", "_known_ts"], kind="mergesort").reset_index(drop=True)
    known_ns = out["_known_ts"].to_numpy(dtype="datetime64[ns]").astype("int64")
    i_nat = np.iinfo(np.int64).min

    def _col(name):
        if name in out:
            return pd.to_numeric(out[name], errors="coerce").to_numpy(dtype=float)
        return np.full(len(out), np.nan)

    qrev = _quarter_equivalent(out, "rev", "ytd_rev").to_numpy(dtype=float)
    qpat = _quarter_equivalent(out, "pat", "ytd_pat").to_numpy(dtype=float)
    lines = {  # line name -> (raw judged values, min reference)
        "rev": (qrev, SCALE_MIN_REF["rev"]),
        "pat": (qpat, SCALE_MIN_REF["pat"]),
        "expense": (_col("expense"), SCALE_MIN_REF["expense"]),
        "dep": (_col("dep"), SCALE_MIN_REF["dep"]),
        "fin_cost": (_col("fin_cost"), SCALE_MIN_REF["fin_cost"]),
    }
    clean = {ln: vals.copy() for ln, (vals, _) in lines.items()}
    vfrom_ns = {ln: np.full(len(out), i_nat, dtype=np.int64) for ln in lines}
    reason = {ln: np.full(len(out), "", dtype=object) for ln in lines}
    factor = {ln: np.full(len(out), np.nan) for ln in lines}

    def _ref_at(hist, t_ns):
        vals = [a for (kn, vf, a) in hist
                if (kn == i_nat or t_ns == i_nat or kn <= t_ns) and (vf == i_nat or t_ns == i_nat or vf <= t_ns)]
        return float(np.median(vals[-SCALE_REF_WINDOW:])) if vals else np.nan

    def _agrees(vals, pend_idx, v_abs):
        last = vals[pend_idx]
        return bool(np.isfinite(last) and last != 0 and np.isfinite(v_abs) and v_abs > 0
                    and abs(np.log10(v_abs / abs(last))) < SCALE_CONFIRM_TOL_DECADES)

    def _expire(ln, cl):
        # Rejected forever (round 5): clean NULL, reason recorded, never confirmable later.
        for j in cl["rows"]:
            reason[ln][j] = "unconfirmed_expired"
            clean[ln][j] = np.nan

    def _too_old(cl, t_ns):
        return t_ns != i_nat and cl["first_ns"] != i_nat and (t_ns - cl["first_ns"]) > SCALE_PENDING_MAX_NS

    def _miss(ln, cl):
        """Count one later-known judged value that did not confirm cl; expire at the limit."""
        cl["misses"] += 1
        if cl["misses"] >= SCALE_PENDING_MAX_LATER:
            _expire(ln, cl)
            return False
        return True

    for _, grp in out.groupby("_series", sort=False):
        # Known order, never period order (defect 2): a later period filed
        # earlier is judged and confirmed before a late-filed earlier period,
        # and no confirmation can predate the confirmed row's own known_at.
        idxs = grp.sort_values(["_known_ts", "period_end"], kind="mergesort").index.to_numpy()
        hist = {ln: [] for ln in lines}     # (known_ns, valid_from_ns, abs accepted value), known order
        pending = {ln: [] for ln in lines}  # clusters (lists of row positions) suspected at a new level
        for i in idxs:
            t_ns = int(known_ns[i])
            info = {}
            for ln, (vals, min_ref) in lines.items():
                v = vals[i]
                if not np.isfinite(v) or v == 0:
                    info[ln] = None
                    continue
                ref = _ref_at(hist[ln], t_ns)
                got = _scale_suspect(abs(v), ref, min_ref)
                info[ln] = (v, ref, 0.0, 0, False) if got is None else (v, ref, got[0], got[1], got[2])
            ref_rev = info["rev"][1] if info.get("rev") else np.nan
            pat_big = bool(np.isfinite(qpat[i])
                           and abs(qpat[i]) > 2.0 * np.fmax(abs(qrev[i]) if np.isfinite(qrev[i]) else 0.0,
                                                             ref_rev if np.isfinite(ref_rev) else 0.0))

            def _judged(ln):
                inf = info.get(ln)
                if not inf or not inf[4]:
                    return None
                if ln == "pat" and not pat_big:
                    return None
                return inf

            # Same-filing unit-slip evidence (confirmed slip -> stays quarantined).
            unit_slip = {}
            slip_ks = set()
            for target in ("rev", "pat"):
                inf = _judged(target)
                if not inf:
                    continue
                k_t, step_t = inf[3], inf[2]
                if abs(k_t) not in SCALE_UNIT_DECADES or abs(step_t - k_t) > SCALE_UNIT_TOL_DECADES:
                    continue
                n_lines = 0
                for ln in lines:
                    o = _judged(ln)
                    if o and o[3] == k_t and abs(o[2] - k_t) <= SCALE_UNIT_TOL_DECADES:
                        n_lines += 1
                if n_lines >= SCALE_UNIT_MIN_LINES:
                    unit_slip[target] = k_t
                    slip_ks.add(k_t)
            # Every line sharing the confirmed unit factor is part of the slip:
            # none of them enters history or pending, so corroborating lines
            # cannot confirm each other at the slipped level and erase the
            # evidence for later quarters of the same era.
            slip_lines = {ln for ln in lines
                          if (o := _judged(ln)) and o[3] in slip_ks
                          and abs(o[2] - o[3]) <= SCALE_UNIT_TOL_DECADES}
            slip_lines |= {ln for ln in lines
                           if (o := info.get(ln)) and o[4] and o[3] in slip_ks
                           and abs(o[2] - o[3]) <= SCALE_UNIT_TOL_DECADES}
            unit_slip.update({ln: info[ln][3] for ln in slip_lines})
            for ln, (vals, _) in lines.items():
                inf = info.get(ln)
                if inf is None:
                    continue  # zero/NaN: as-is, no history, pending unchanged
                v, _ref, step, k, susp = inf
                if ln == "pat" and susp and not pat_big:
                    susp = False
                if susp and np.isfinite(step):
                    factor[ln][i] = float(10.0 ** step)
                if ln in unit_slip:
                    # Confirmed unit slip: quarantined, never pending, never in
                    # history, and it neither confirms nor clears other pending.
                    reason[ln][i] = "scale_suspect_unit_slip"
                    clean[ln][i] = np.nan
                    continue
                if not susp:
                    # Accepted as-is. Confirms only the pending clusters it
                    # actually agrees with (defect 3); the rest stay pending
                    # but accrue a miss, and expire on the 2nd miss or >200d.
                    still = []
                    for cl in pending[ln]:
                        if _too_old(cl, t_ns):
                            _expire(ln, cl)
                        elif _agrees(vals, cl["rows"][-1], abs(v)):
                            for j in cl["rows"]:
                                vf_j = max(int(known_ns[j]), t_ns)
                                vfrom_ns[ln][j] = vf_j
                                reason[ln][j] = "confirmed_new_level"
                                hist[ln].append((int(known_ns[j]), vf_j, abs(vals[j])))
                        elif _miss(ln, cl):
                            still.append(cl)
                    pending[ln] = still
                    vfrom_ns[ln][i] = t_ns
                    reason[ln][i] = "accepted"
                    hist[ln].append((t_ns, t_ns, abs(v)))
                    continue
                # Suspect: join an agreeing pending cluster, else start one.
                # Clusters too old (>200d) expire first and cannot be confirmed
                # by this row; other non-agreeing clusters accrue a miss.
                live = []
                for cl in pending[ln]:
                    if _too_old(cl, t_ns):
                        _expire(ln, cl)
                    else:
                        live.append(cl)
                pending[ln] = live
                joined = None
                for cl in pending[ln]:
                    if _agrees(vals, cl["rows"][-1], abs(v)):
                        joined = cl
                        break
                rest = []
                for cl in pending[ln]:
                    if cl is joined:
                        continue
                    if _miss(ln, cl):
                        rest.append(cl)
                if joined is None:
                    pending[ln] = rest + [{"rows": [i], "first_ns": t_ns, "misses": 0}]
                    continue
                joined["rows"].append(i)
                if len(joined["rows"]) >= SCALE_CONFIRM_N:
                    for j in joined["rows"]:
                        vf_j = max(int(known_ns[j]), t_ns)
                        vfrom_ns[ln][j] = vf_j
                        reason[ln][j] = "confirmed_new_level"
                        hist[ln].append((int(known_ns[j]), vf_j, abs(vals[j])))
                else:
                    rest.append(joined)
                pending[ln] = rest

    # Quantify per line; unconfirmed and unit-slip-suspect values are quarantined (NULL clean).
    meta = {}
    quar = {}
    for ln in ("rev", "pat"):
        vals = lines[ln][0]
        q = np.isfinite(vals) & (vals != 0) & (reason[ln] == "")
        quar[ln] = q | np.isin(reason[ln], ("scale_suspect_unit_slip", "unconfirmed_expired"))
        clean[ln][quar[ln]] = np.nan
        reason[ln][q] = "scale_suspect_unconfirmed"
        meta[f"{ln}_rescaled"] = 0  # no-rescale design: nothing is ever rescaled
        meta[f"{ln}_quarantined"] = int(quar[ln].sum())
        meta[f"{ln}_unit_slip"] = int((reason[ln] == "scale_suspect_unit_slip").sum())
        meta[f"{ln}_expired"] = int((reason[ln] == "unconfirmed_expired").sum())
        meta[f"{ln}_unconfirmed"] = int(q.sum())
        meta[f"{ln}_confirmed"] = int((reason[ln] == "confirmed_new_level").sum())
    for ln in ("expense", "dep", "fin_cost"):
        vals = lines[ln][0]
        q = np.isfinite(vals) & (vals != 0) & (reason[ln] == "")
        clean[ln][q | np.isin(reason[ln], ("scale_suspect_unit_slip", "unconfirmed_expired"))] = np.nan

    rev_present = pd.to_numeric(out["rev"], errors="coerce").notna().to_numpy() if "rev" in out else np.zeros(len(out), bool)
    pat_present = pd.to_numeric(out["pat"], errors="coerce").notna().to_numpy() if "pat" in out else np.zeros(len(out), bool)
    out["rev"] = np.where(rev_present, clean["rev"], out["rev"] if "rev" in out else clean["rev"])
    out["pat"] = np.where(pat_present, clean["pat"], out["pat"] if "pat" in out else clean["pat"])
    for ln, col in (("expense", "expense"), ("dep", "dep"), ("fin_cost", "fin_cost")):
        if col in out:
            out[col] = clean[ln]
    # YTD / recurring lines: blank where the quarter line is quarantined.
    if "ytd_rev" in out:
        out.loc[quar["rev"], "ytd_rev"] = np.nan
    if "ytd_pat" in out:
        out.loc[quar["pat"], "ytd_pat"] = np.nan
    if "pat_rec" in out:
        out.loc[quar["pat"], "pat_rec"] = np.nan
    if "ytd_pat_rec" in out:
        out.loc[quar["pat"], "ytd_pat_rec"] = np.nan
    # Round 5: NO whole-filing blanking of clean values (B_check_5 defect 1).
    # Each line's clean value depends only on its own judgement, so a pending
    # revenue cannot blank a good PAT and per-line truncation holds. The
    # filing-level exclusion of OCF/equity/pu/fv facts for revenue-quarantined
    # filings still happens at serve time via bad_files (quarantine_scale_glitches
    # caller / silo results_facts), gated by valid_from at read time.
    for ln in ("rev", "pat"):
        vals = lines[ln][0]
        # Legacy column: kept so existing readers keep working; always NULL
        # under the no-rescale design (decade ratio lives in *_suspect_factor).
        fix_col = np.full(len(out), np.nan)
        out[f"{ln}_scale_fix"] = pd.array(fix_col, dtype="Int64")
        out[f"{ln}_suspect_factor"] = factor[ln]
        out[f"{ln}_valid_from_utc"] = pd.to_datetime(vfrom_ns[ln], utc=True)
        out[f"{ln}_suspect_reason"] = reason[ln]
    out = out.drop(columns=["_series", "_known_ts"], errors="ignore")
    return out, meta


def _quarter_equivalent(rows: pd.DataFrame, value: str, ytd: str) -> pd.Series:
    """Quarter value, else the year-to-date value divided by the quarters it spans."""
    quarters = ((pd.to_datetime(rows["period_end"]) - pd.to_datetime(rows["fy_start"], errors="coerce")).dt.days
                / 91.3).round().clip(lower=1)
    return rows[value].fillna(rows[ytd] / quarters)


def quarantine_scale_glitches(last: pd.DataFrame) -> tuple[pd.DataFrame, set, dict]:
    """Blank whole filings whose revenue (or PAT) is a power-of-ten unit slip (F09 round 4).

    `last`: one filing per (entity_id, period_end, basis). Cleaning is causal
    and never rescales (see causal_scale_clean): a suspected slip is
    quarantined (clean NULL, original kept raw, suspect_reason +
    suspect_factor recorded); a suspected genuine level shift is accepted
    as filed only when a later-known agreeing value confirms it, served
    from max(own known_at, confirming known_at) (rev/pat_valid_from_utc).
    Returns the cleaned filings, the set of files with quarantined revenue
    (their cash-flow, equity and paid-up/face facts are dropped by callers
    too; a PAT-only quarantine keeps the filing with PAT clean NULL) and
    counts. Face-value / paid-up defects blank only pu/fv
    (clean_share_counts then falls back).
    """
    d, meta = causal_scale_clean(last)
    # Bad files = revenue-quarantined filings (whole filing unusable). A
    # PAT-only quarantine keeps the filing; its PAT clean column stays NULL.
    unacc = d["rev_suspect_reason"].isin(QUARANTINE_REASONS).to_numpy()
    # F09: swapped/invalid face values (a share count pasted into FaceValue, or <=0)
    # blank only pu/fv; clean_share_counts then falls back to the last verified count.
    fv = pd.to_numeric(d["fv"], errors="coerce") if "fv" in d else pd.Series(np.nan, index=d.index)
    fv_bad = (fv > 1000) | (fv <= 0) | ((fv > 0) & (fv < 0.5))
    pu_bad = pd.to_numeric(d["pu"], errors="coerce").le(0) if "pu" in d else pd.Series(False, index=d.index)
    if "pu" in d and "fv" in d:
        d.loc[fv_bad | pu_bad.fillna(False) | unacc, ["pu", "fv"]] = np.nan
    meta.update({"filings_checked": int(len(d)),
                 "revenue_unit_slips": int(d["rev_suspect_reason"].isin(QUARANTINE_REASONS).sum()),
                 "pat_unit_slips": int((d["pat_suspect_reason"].isin(QUARANTINE_REASONS)
                                        & ~d["rev_suspect_reason"].isin(QUARANTINE_REASONS)).sum()),
                 "filings_quarantined": int(unacc.sum()),
                 "face_value_quarantined": int(fv_bad.sum()),
                 "paidup_nonpos_quarantined": int(pu_bad.fillna(False).sum())})
    bad_files = set(d.loc[unacc, "file"]) if "file" in d else set()
    return d, bad_files, meta

def _event_table(events: pd.DataFrame) -> dict:
    """entity_id -> (ex_dates ns, cumulative log share multiplier after each event)."""
    out = {}
    e = events.dropna(subset=["entity_id", "ex_date", "price_factor"])
    e = e[(e["price_factor"] > 0) & e["kind"].isin(SPLIT_KINDS)].sort_values(["entity_id", "ex_date"])
    for entity, g in e.groupby("entity_id", sort=False):
        dates = pd.to_datetime(g["ex_date"]).dt.normalize().to_numpy(dtype="datetime64[ns]")
        out[entity] = (dates, np.cumsum(-np.log(g["price_factor"].to_numpy(dtype=float))))
    return out


def share_factor(table: dict, entity, after, upto) -> float:
    """Share multiplier of the split / bonus / consolidation events with after < ex_date <= upto."""
    if entity not in table or pd.isna(after) or pd.isna(upto):
        return 1.0
    dates, cum = table[entity]
    lo = np.searchsorted(dates, np.datetime64(pd.Timestamp(after), "ns"), side="right")
    hi = np.searchsorted(dates, np.datetime64(pd.Timestamp(upto), "ns"), side="right")
    if hi <= lo:
        return 1.0
    return float(np.exp(cum[hi - 1] - (cum[lo - 1] if lo > 0 else 0.0)))


def _as_us_naive(values: pd.Series) -> pd.Series:
    """Timestamps as tz-naive datetime64[us] (merge_asof needs matching dtypes)."""
    s = pd.to_datetime(values, errors="coerce")
    if getattr(s.dtype, "tz", None) is not None:
        s = s.dt.tz_convert("UTC").dt.tz_localize(None)
    return s.astype("datetime64[us]")


def sanitise_filed_shares(filed: pd.DataFrame, px_daily: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """Blank (or EPS-verified power-of-ten fix) implausible filed share counts (F19).

    `filed`: entity_id, known, shares, optionally pat / eps_basic (same filing).
    `px_daily`: entity_id, date, close. The PIT close is the last close on or
    before `known` (backward merge_asof within 30 days). A row whose
    shares x close is above MAX_PLAUSIBLE_MCAP or below Rs 1e6 is implausible:
    when the same filing's PAT and Basic EPS imply the share count
    (pat / eps_basic) and the filed count is that count times a whole power of
    ten, the filed count is divided back; otherwise shares is blanked so an
    unverified count cannot enter clean_share_counts and be confirmed by
    GLITCH_CONFIRM. Plausible rows and rows with no PIT close are unchanged.
    """
    out = filed.copy()
    counts = {"fixed_pow10_by_eps": 0, "blanked_implausible": 0}
    for col in ("pat", "eps_basic"):
        if col not in out:
            out[col] = np.nan
    if out.empty or "shares" not in out or px_daily is None or px_daily.empty \
            or not {"entity_id", "date", "close"} <= set(px_daily.columns):
        return out, counts
    px = px_daily.copy()
    px["_ent"] = px["entity_id"].astype(str)
    px["_px_date"] = _as_us_naive(px["date"])
    px["close"] = pd.to_numeric(px["close"], errors="coerce")
    px = px[(px["close"] > 0) & px["_px_date"].notna()].sort_values("_px_date", kind="mergesort")
    if px.empty:
        return out, counts
    work = out.copy()
    work["_ent"] = work["entity_id"].astype(str)
    work["_known_ts"] = _as_us_naive(work["known"]) if "known" in work else pd.Series(
        pd.NaT, index=work.index, dtype="datetime64[us]")
    work["_pos"] = np.arange(len(work))
    merged = pd.merge_asof(
        work.sort_values("_known_ts", kind="mergesort"),
        px[["_ent", "_px_date", "close"]].rename(columns={"close": "_px_close"}),
        left_on="_known_ts", right_on="_px_date", by="_ent",
        direction="backward", tolerance=pd.Timedelta("30D"),
    ).sort_values("_pos", kind="mergesort")
    shares = pd.to_numeric(merged["shares"], errors="coerce").to_numpy(dtype=float, copy=True)
    pat = pd.to_numeric(merged["pat"], errors="coerce").to_numpy(dtype=float)
    eps = pd.to_numeric(merged["eps_basic"], errors="coerce").to_numpy(dtype=float)
    close = pd.to_numeric(merged["_px_close"], errors="coerce").to_numpy(dtype=float)
    for i in range(len(merged)):
        s, c = shares[i], close[i]
        if not np.isfinite(c) or c <= 0 or not np.isfinite(s):
            continue
        if not (s * c > MAX_PLAUSIBLE_MCAP or s * c < 1e6):
            continue
        fixed = False
        p, e = pat[i], eps[i]
        if np.isfinite(p) and np.isfinite(e) and abs(p) >= 1e7 and abs(e) >= 0.5 and s > 0:
            eps_s = p / e
            if eps_s > 0 and np.isfinite(eps_s):
                k = int(round(float(np.log10(s / eps_s))))
                corrected = s / (10.0 ** k) if abs(k) <= 7 else np.nan
                if k != 0 and abs(k) <= 7 and 0.90 <= corrected / eps_s <= 1.10 \
                        and 1e6 <= corrected * c <= MAX_PLAUSIBLE_MCAP:
                    shares[i] = corrected
                    counts["fixed_pow10_by_eps"] += 1
                    fixed = True
        if not fixed:
            shares[i] = np.nan
            counts["blanked_implausible"] += 1
    merged["shares"] = shares
    return merged.drop(columns=["_ent", "_known_ts", "_pos", "_px_date", "_px_close"],
                       errors="ignore"), counts


def clean_share_counts(filings: pd.DataFrame, events: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """Filed share count per (entity, period_end) with the date its count is as of.

    `filings`: entity_id, period_end, known (session date), shares (paid-up / face value).
    Compared with the last accepted count after the splits / bonuses between them:
    - a step within SHARE_STEP is accepted, as of period_end;
    - a count that already includes an event after period_end (filed post ex-date) is
      accepted as of the filing date;
    - a count that still predates an event before period_end is accepted as of the last
      accepted count's date (the stale face value case);
    - anything else is a glitch: the last accepted count is served instead, until
      GLITCH_CONFIRM consecutive flagged counts agree (a real new level).
    Fallback rows (missing or glitch share count) serve the last verified count
    adjusted by the splits / bonuses between its basis date and this period_end,
    and only within MAX_SHARE_FALLBACK_DAYS of that basis date; beyond the bound
    the served count is NaN (B_check defect 5: the fallback was age-unbounded and
    unadjusted, so a stale pre-split count could serve for years).
    Point in time: each decision uses only earlier filings and the corporate action
    calendar up to that filing.
    """
    table = _event_table(events)
    d = filings.sort_values(["entity_id", "period_end"]).reset_index(drop=True)
    ent = d["entity_id"].to_numpy()
    pe = pd.to_datetime(d["period_end"]).to_numpy(dtype="datetime64[ns]")
    known = pd.to_datetime(d["known"]).to_numpy(dtype="datetime64[ns]")
    raw = pd.to_numeric(d["shares"], errors="coerce").to_numpy(dtype=float)
    out = np.full(len(d), np.nan)
    basis = np.full(len(d), np.datetime64("NaT", "ns"), dtype="datetime64[ns]")
    counts = {"accepted": 0, "post_event_count": 0, "pre_event_count": 0, "glitch_replaced": 0, "new_level": 0,
              "last_verified_fallback": 0, "fallback_expired": 0}
    prev_s, prev_b, pending, previous = np.nan, None, [], object()

    def serve_fallback(i, ps, pb) -> bool:
        """Serve the last verified count, CA-adjusted to this period_end, within the age bound."""
        age_days = (pe[i] - pb) / np.timedelta64(1, "D")
        if age_days > MAX_SHARE_FALLBACK_DAYS:
            counts["fallback_expired"] += 1
            return False
        out[i] = ps * share_factor(table, ent[i], pb, pe[i])
        basis[i] = pe[i]
        return True

    for i in range(len(d)):
        if ent[i] != previous:
            prev_s, prev_b, pending, previous = np.nan, None, [], ent[i]
        s = raw[i]
        if not np.isfinite(s) or s <= 0:
            # F19: pu/fv failed (missing or quarantined): serve the last verified count
            # (shp_index carries no share-count column to fall back to), bounded and
            # corporate-action adjusted (B_check defect 5).
            if prev_b is not None and serve_fallback(i, prev_s, prev_b):
                counts["last_verified_fallback"] += 1
            continue
        if prev_b is None:
            prev_s, prev_b = s, pe[i]
            out[i], basis[i] = s, pe[i]
            counts["accepted"] += 1
            continue
        f_need = share_factor(table, ent[i], prev_b, pe[i])
        f_late = share_factor(table, ent[i], pe[i], known[i])
        r = s / (prev_s * f_need)
        if SHARE_AGREE[0] <= r <= SHARE_AGREE[1]:
            kind, b = "accepted", pe[i]
        elif f_late != 1.0 and SHARE_AGREE[0] <= r / f_late <= SHARE_AGREE[1]:
            kind, b = "post_event_count", known[i]
        elif f_need != 1.0 and SHARE_AGREE[0] <= s / prev_s <= SHARE_AGREE[1]:
            kind, b = "pre_event_count", prev_b
        elif SHARE_STEP[0] <= r <= SHARE_STEP[1]:
            kind, b = "accepted", pe[i]
        else:
            pending.append((s, pe[i]))
            recent = pending[-GLITCH_CONFIRM:]
            agree = len(recent) == GLITCH_CONFIRM and all(
                SHARE_AGREE[0] <= recent[k + 1][0] / (recent[k][0] * share_factor(table, ent[i], recent[k][1],
                                                                                  recent[k + 1][1])) <= SHARE_AGREE[1]
                for k in range(GLITCH_CONFIRM - 1)
            )
            if agree:
                kind, b = "new_level", pe[i]
            elif serve_fallback(i, prev_s, prev_b):
                counts["glitch_replaced"] += 1
                continue
            else:
                continue
        prev_s, prev_b, pending = s, b, []
        out[i], basis[i] = s, b
        counts[kind] += 1
    d["shares_clean"] = out
    d["shares_basis"] = basis
    return d[["entity_id", "period_end", "shares_clean", "shares_basis"]], counts


def adjust_shares_to_date(panel: pd.DataFrame, events: pd.DataFrame) -> pd.DataFrame:
    """Scale the as-of share count by splits / bonuses between its basis date and the row date.

    Adds share_adj_factor and split_between_filing_and_date (v1 audit flag: an event in
    (period_end, date], whether or not the count needed it).
    """
    out = panel.copy()
    e = events[events["kind"].isin(SPLIT_KINDS) & (events["price_factor"] > 0)].copy()
    e["ex_date"] = pd.to_datetime(e["ex_date"]).dt.normalize().astype("datetime64[ns]")
    e["log_mult"] = -np.log(e["price_factor"].astype(float))
    rows = out[["entity_id", "date", "period_end", "shares_basis"]].reset_index().rename(columns={"index": "_i"})
    pairs = rows.merge(e[["entity_id", "ex_date", "log_mult"]], on="entity_id", how="inner")
    date = pd.to_datetime(pairs["date"])
    in_basis = (pairs["ex_date"] > pd.to_datetime(pairs["shares_basis"])) & (pairs["ex_date"] <= date)
    in_period = (pairs["ex_date"] > pd.to_datetime(pairs["period_end"])) & (pairs["ex_date"] <= date)
    factor = np.exp(pairs.loc[in_basis].groupby("_i")["log_mult"].sum())
    flagged = pairs.loc[in_period, "_i"].unique()
    out["share_adj_factor"] = factor.reindex(out.index).fillna(1.0).where(out["shares"].notna())
    out["split_between_filing_and_date"] = out.index.isin(flagged) & out["period_end"].notna()
    out["shares"] = out["shares"] * out["share_adj_factor"]
    return out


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


def cash_flow_span(rows: pd.DataFrame) -> pd.Series:
    """'FY', 'H1' or NaN per year-to-date cash flow row.

    From results_filings.reporting_quarter when present (Yearly / Fourth quarter = FY,
    Half yearly / Second quarter = H1: the context dates of Q4-stamped FourD rows are
    not the span), else from period_end - fy_start.
    """
    days = (pd.to_datetime(rows["period_end"]) - pd.to_datetime(rows["fy_start"])).dt.days
    by_days = pd.Series(np.where(days.between(*FY_DAYS), "FY", np.where(days.between(*H1_DAYS), "H1", None)),
                        index=rows.index, dtype="object")
    if "reporting_quarter" not in rows:
        return by_days
    rq = rows["reporting_quarter"]
    by_rq = pd.Series(np.where(rq.isin(FY_QUARTERS), "FY", np.where(rq.isin(H1_QUARTERS), "H1", None)),
                      index=rows.index, dtype="object")
    return by_rq.where(rq.notna(), by_days)


def ttm_ocf_series(rows: pd.DataFrame) -> pd.DataFrame:
    """Bitemporal TTM OCF per half-year end from cumulative (year-to-date) rows (F08).

    `rows`: entity_id, period_end, fy_start, ocf, known (the PIT session date); may
    hold several revisions per period; optional reporting_quarter. FY rows are the
    TTM; H1 rows give H1_t + FY_{t-1} - H1_{t-1}. Every filing emits a state for its
    own period and a refresh of the newest period public then, using the latest
    revision per period known by then; avail_date is the trigger's known date.
    """
    d = rows.dropna(subset=["entity_id", "period_end", "fy_start", "ocf", "known"]).copy()
    for col in ("period_end", "fy_start", "known"):
        d[col] = pd.to_datetime(d[col]).astype("datetime64[ns]")
    d["span"] = cash_flow_span(d)
    d = d.sort_values(["entity_id", "known", "period_end"], kind="mergesort").reset_index(drop=True)
    out = []

    def near(norm: dict, target):
        best = None
        for pe in norm:
            if abs((pe - target).days) <= MATCH_TOLERANCE_DAYS and (best is None or abs((pe - target).days) < abs((best - target).days)):
                best = pe
        return best

    for entity, g in d.groupby("entity_id", sort=False):
        norm: dict = {}   # period_end -> (ocf, known) latest revision public so far
        spans: dict = {}
        fys: dict = {}
        for row in g.itertuples(index=False):
            pe, known = row.period_end, row.known
            norm[pe] = (row.ocf, known)
            spans[pe] = row.span
            fys[pe] = row.fy_start
            targets = {pe, max(norm)}
            for target in sorted(targets):
                if spans.get(target) == "FY":
                    val, kn = norm[target]
                    out.append((entity, target, val, known if target == pe else kn))
                elif spans.get(target) == "H1":
                    fy_pe = near({p: 1 for p in norm if spans.get(p) == "FY"}, fys[target] - pd.Timedelta(days=1))
                    h1p_pe = near({p: 1 for p in norm if spans.get(p) == "H1"}, target - pd.DateOffset(years=1))
                    if fy_pe is not None and h1p_pe is not None:
                        cur, fyv, h1pv = norm[target], norm[fy_pe], norm[h1p_pe]
                        avail = known if target == pe else max(cur[1], fyv[1], h1pv[1])
                        out.append((entity, target, cur[0] + fyv[0] - h1pv[0], avail))
    res = pd.DataFrame(out, columns=["entity_id", "period_end", "ttm_ocf", "avail_date"])
    if res.empty:
        return res
    return (res.drop_duplicates(["entity_id", "period_end", "avail_date"])
            .sort_values(["entity_id", "avail_date", "period_end"], kind="mergesort").reset_index(drop=True))


def coalesce_equity(wide: pd.DataFrame) -> pd.Series:
    """First non-zero of Equity, EquityAttributableToOwnersOfParent, ShareholdersFunds."""
    out = pd.Series(np.nan, index=wide.index)
    for concept in EQUITY_CONCEPTS:
        if concept in wide:
            out = out.fillna(pd.to_numeric(wide[concept], errors="coerce").replace(0.0, np.nan))
    return out


# --------------------------------------------------------------------------- #
# Annual-report equity (fills company-years XBRL does not hold)
# --------------------------------------------------------------------------- #
def ar_unit_multiplier(unit) -> float:
    """Rupees per stated unit; NaN when the unit is missing, foreign or ambiguous."""
    s = str(unit or "").strip().lower()
    if not s or re.search(r"usd|dollar|\$|%|eur|gbp", s):
        return np.nan
    if re.search(r"lakh|lac", s):
        return 1e5
    if re.search(r"crore|\bcrs?\b", s):
        return 1e7
    if re.search(r"million|\bmn\b|\bmln\b|\bmio\b|\bmm\b", s):
        return 1e6
    if re.search(r"billion|\bbn\b", s):
        return 1e9
    if re.search(r"thousand|'000|\b000s?\b", s):
        return 1e3
    if re.fullmatch(r"[\s`(),.₹]*(rs|inr|rupees?|indian rupees)?[\s`(),.₹]*", s) and re.search(r"[a-z`₹]", s):
        return 1.0
    return np.nan


def ar_period_year(period) -> float:
    """Calendar year in which the stated period ends (March fiscal years); NaN if unclear."""
    s = str(period or "").strip().lower()
    m = re.search(r"(20\d{2})\s*[-–/]\s*(\d{2,4})", s)
    if m:
        start, end = int(m.group(1)), m.group(2)
        end_year = int(end) if len(end) == 4 else (start // 100) * 100 + int(end)
        return float(end_year) if end_year == start + 1 else np.nan
    m = re.search(r"fy\s*'?\s*(\d{4}|\d{2})\b", s)
    if m:
        year = int(m.group(1))
        return float(year if year > 1000 else 2000 + year)
    if re.search(r"march|\b31[./-]0?3[./-]", s):
        years = re.findall(r"(20\d{2})", s)
        if len(set(years)) == 1:
            return float(years[0])
    return np.nan


def ar_equity_points(
    ar: pd.DataFrame, basis: pd.Series, reference: pd.DataFrame, paid_up: pd.DataFrame
) -> tuple[pd.DataFrame, dict]:
    """Annual-report equity per (entity, March FY end), gated for unit, period, basis and magnitude.

    `ar`: entity_id, fiscal_year, item, value, unit, period, basis, value_check, avail_date.
    `basis`: either entity_id -> 'Consolidated' / 'Standalone' (static, legacy) or a causal
    timeline DataFrame (entity_id, avail_date, basis) giving the basis public at each date
    (B_check defect 5: the last basis over the full history decided past AR rows). With a
    timeline, each AR row's wanted basis is the last one with avail_date <= the row's own
    avail_date; rows before any timeline entry default to Standalone.
    `reference`: XBRL equity points (entity_id, equity, avail_date); `paid_up`: entity_id,
    pu, avail_date. The magnitude gate compares with the last equity (XBRL or an AR point
    already accepted) public before the AR, else with the filed paid-up capital.
    """
    meta = {"ar_rows": int(len(ar))}
    d = ar.copy()
    d["fy_end"] = pd.to_datetime(d["fiscal_year"], errors="coerce")
    d = d[d["item"].str.strip().str.lower().isin(AR_EQUITY_ITEMS) & d["fy_end"].dt.month.eq(3)]
    d = d[d["value_check"].isin(["page", "piece", "ocr"])]
    d["mult"] = d["unit"].map(ar_unit_multiplier)
    d["year"] = d["period"].map(ar_period_year)
    meta["rows_equity_item_march_fy"] = int(len(d))
    d = d[d["mult"].notna() & d["year"].eq(d["fy_end"].dt.year)]
    meta["rows_unit_and_current_period_parsed"] = int(len(d))
    if isinstance(basis, pd.DataFrame):
        tl = (basis.assign(avail_date=pd.to_datetime(basis["avail_date"]),
                           basis=basis["basis"].astype("string").str.lower())
              .dropna(subset=["entity_id", "avail_date", "basis"])
              .sort_values("avail_date", kind="mergesort"))
        timelines = {str(k): (g["avail_date"].to_numpy(dtype="datetime64[ns]"), g["basis"].to_numpy())
                     for k, g in tl.groupby("entity_id", sort=False)}
        avail_ns = pd.to_datetime(d["avail_date"]).to_numpy(dtype="datetime64[ns]")

        def _causal_want(entity, avail) -> str:
            dates_vals = timelines.get(str(entity))
            if dates_vals is None:
                return "standalone"
            dates, vals = dates_vals
            k = int(np.searchsorted(dates, avail, side="right"))
            return str(vals[k - 1]) if k > 0 else "standalone"

        want = pd.Series([_causal_want(e, a) for e, a in zip(d["entity_id"], avail_ns)], index=d.index)
    else:
        want = d["entity_id"].map(basis).fillna("Standalone").str.lower()

    def _stated(s):
        s = str(s or "-").strip().lower()
        if s.startswith("consolida"):
            return "consolidated"
        if s.startswith("standalone") or s in ("-", ""):
            return "standalone"
        return s

    stated = d["basis"].map(_stated)
    # F07: a standalone AR's equity is the parent company's equity for either XBRL
    # basis (the magnitude gate below still applies); consolidated ARs only count for
    # Consolidated-basis entities. Truncated 'standalone|consolida...' labels map by prefix.
    d = d[stated.eq(want) | stated.eq("standalone")]
    meta["rows_basis_matched"] = int(len(d))
    d["value_inr"] = d["value"] * d["mult"]
    d = d.dropna(subset=["value_inr", "avail_date"])
    g = d.groupby(["entity_id", "fy_end"])
    spread = (g["value_inr"].transform("max") - g["value_inr"].transform("min")).abs()
    d = d[spread <= AR_AGREE * d.groupby(["entity_id", "fy_end"])["value_inr"].transform(lambda s: s.abs().median())]
    pts = d.groupby(["entity_id", "fy_end"], as_index=False).agg(
        equity=("value_inr", "median"), avail_date=("avail_date", "min"))
    meta["company_years_consistent"] = int(len(pts))

    empty_ref = pd.DataFrame({"avail_date": pd.Series(dtype="datetime64[ns]"), "equity": pd.Series(dtype=float)})
    empty_pu = pd.DataFrame({"avail_date": pd.Series(dtype="datetime64[ns]"), "pu": pd.Series(dtype=float)})
    ref = reference.assign(avail_date=pd.to_datetime(reference["avail_date"])).sort_values("avail_date")
    ref_by = {k: g for k, g in ref.groupby("entity_id", sort=False)}
    pu = paid_up.dropna(subset=["pu", "avail_date"]).sort_values("avail_date")
    pu_by = {k: g for k, g in pu.groupby("entity_id", sort=False)}
    accepted, rejected = [], 0
    for entity, g in pts.sort_values(["entity_id", "avail_date"]).groupby("entity_id", sort=False):
        own = ref_by.get(entity, empty_ref)
        own_pu = pu_by.get(entity, empty_pu)
        prior_ar: list[tuple] = []
        for row in g.itertuples(index=False):
            earlier = own[own["avail_date"] < row.avail_date]
            last = (earlier["avail_date"].iloc[-1], earlier["equity"].iloc[-1]) if len(earlier) else None
            if prior_ar and (last is None or prior_ar[-1][0] > last[0]):
                last = prior_ar[-1]
            if last is not None and last[1] > 0 and row.equity > 0:
                ok = AR_REF_RATIO[0] <= row.equity / last[1] <= AR_REF_RATIO[1]
            else:
                cap = own_pu[(own_pu["avail_date"] < row.avail_date) & (own_pu["pu"] > 0)]["pu"]
                ok = bool(len(cap)) and row.equity > 0 and (
                    AR_PAIDUP_RATIO[0] <= row.equity / cap.iloc[-1] <= AR_PAIDUP_RATIO[1])
            if ok:
                accepted.append(row)
                prior_ar.append((row.avail_date, row.equity))
            else:
                rejected += 1
    out = pd.DataFrame(accepted, columns=["entity_id", "fy_end", "equity", "avail_date"])
    meta["company_years_failed_magnitude_gate"] = rejected
    meta["company_years_accepted"] = int(len(out))
    return out.rename(columns={"fy_end": "period_end"}), meta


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


def _col(panel: pd.DataFrame, name: str, fallback: str | None = None) -> pd.Series:
    if name in panel:
        out = panel[name]
        return out.fillna(panel[fallback]) if fallback and fallback in panel else out
    if fallback and fallback in panel:
        return panel[fallback]
    return pd.Series(np.nan, index=panel.index)


def pat_base(panel: pd.DataFrame) -> pd.Series:
    """Recurring TTM PAT where known, else reported."""
    return _col(panel, "ttm_pat_recurring", "ttm_pat")


def build_features(panel: pd.DataFrame, pat_col: str = "ttm_pat", prev_col: str = "ttm_pat_prev",
                   date_level: bool = True) -> np.ndarray:
    """v1 design matrix from facts public on each row's date.

    Company facts are ranked within the date (centred, missing = 0). Sector and
    market medians of trailing growth and margin carry the reversion level.
    date_level=False (v3 revenue): no column that is constant within a date; the
    sector medians enter only relative to the market median of the same date.
    """
    scale = panel["ttm_rev"].where(panel["ttm_rev"] >= MIN_SCALE_REV)
    pat, prev = _col(panel, pat_col, "ttm_pat"), _col(panel, prev_col, "ttm_pat_prev")
    margin = _ratio(pat, scale).clip(-1.0, 1.0)
    rev_yoy = _col(panel, "ttm_rev_yoy").clip(-1.0, 3.0)
    sector = _col(panel, "sector").fillna("<none>")
    sector_growth = rev_yoy.groupby([panel["date"], sector]).transform("median")
    sector_margin = margin.groupby([panel["date"], sector]).transform("median")
    company = {
        "rev_yoy": rev_yoy,
        "pat_chg": _ratio(pat - prev, scale),
        "q_pat_yoy": _col(panel, "q_pat_yoy"),
        "margin": margin,
        "margin_vs_sector": margin - sector_margin,
        "op_margin_pctile": _col(panel, "op_margin_pctile"),
        "pat_pctile": _col(panel, "pat_pctile"),
        "size": _col(panel, "size"),
        "roe": _col(panel, "roe"),
        "ocf_to_pat": _col(panel, "ocf_to_pat"),
        "ocf_margin": _ratio(_col(panel, "ttm_ocf"), scale),
        "accrual": _ratio(_col(panel, "ttm_ocf") - pat, scale),
    }
    cols = []
    for values in company.values():
        values = values.replace([np.inf, -np.inf], np.nan)
        cols.append((values.groupby(panel["date"]).rank(pct=True) - 0.5).fillna(0.0).to_numpy())
        cols.append(values.isna().to_numpy(dtype=float))
    market_growth = rev_yoy.groupby(panel["date"]).transform("median")
    if date_level:
        level = (sector_growth, sector_margin, market_growth)
    else:
        market_margin = margin.groupby(panel["date"]).transform("median")
        level = (sector_growth - market_growth, sector_margin - market_margin)
    for values in level:
        cols.append(values.fillna(0.0).to_numpy())
    return np.column_stack(cols).astype(float)


def _v2_raw_features(panel: pd.DataFrame) -> dict[str, pd.Series]:
    scale = panel["ttm_rev"].where(panel["ttm_rev"] >= MIN_SCALE_REV)
    base = pat_base(panel)
    return {
        "rev_yoy_raw": _col(panel, "ttm_rev_yoy").clip(*REV_GROWTH_CLIP),
        "margin_raw": _ratio(base, scale).clip(-0.5, 0.5),
        "exceptional_share": _ratio(_col(panel, "ttm_pat") - base, scale).clip(-0.5, 0.5),
    }


def build_features_v2(panel: pd.DataFrame) -> np.ndarray:
    """v1 ranks on recurring PAT, plus raw trailing growth, raw margin and the exceptional share."""
    raw = _v2_raw_features(panel)
    extra = [v.replace([np.inf, -np.inf], np.nan).fillna(0.0).to_numpy() for v in raw.values()]
    ranks = build_features(panel, "ttm_pat_recurring", "ttm_pat_recurring_prev")
    return np.column_stack([ranks, *extra]).astype(float)


def build_features_v3_rev(panel: pd.DataFrame) -> np.ndarray:
    """v3 revenue design: every column is cross-sectional (no date-level level).

    v2 design without the market / sector median columns (sector enters relative to
    the market on the same date), and raw growth and margin demeaned by their date median.
    """
    raw = _v2_raw_features(panel)
    extra = []
    for name, values in raw.items():
        values = values.replace([np.inf, -np.inf], np.nan)
        if name != "exceptional_share":
            values = values - values.groupby(panel["date"]).transform("median")
        extra.append(values.fillna(0.0).to_numpy())
    ranks = build_features(panel, "ttm_pat_recurring", "ttm_pat_recurring_prev", date_level=False)
    return np.column_stack([ranks, *extra]).astype(float)


def revenue_anchor(panel: pd.DataFrame) -> pd.Series:
    """Per row, the market's trailing revenue growth on that date (public then).

    Median of the clipped trailing growth over rows with revenue >= MIN_SCALE_REV on the same
    date. v3 predicts revenue growth as this anchor plus the company's predicted excess.
    """
    ok = panel["ttm_rev"] >= MIN_SCALE_REV
    growth = _col(panel, "ttm_rev_yoy").clip(*REV_GROWTH_CLIP).where(ok)
    return growth.groupby(panel["date"]).transform("median")


def pat_denominator(panel: pd.DataFrame) -> pd.Series:
    """v3 PAT scale: max(|recurring TTM PAT|, PAT_DENOM_FLOOR x TTM revenue); revenue >= Rs 1 crore only."""
    scale = panel["ttm_rev"].where(panel["ttm_rev"] >= MIN_SCALE_REV)
    return np.fmax(pat_base(panel).abs(), PAT_DENOM_FLOOR * scale).where(scale.notna() & pat_base(panel).notna())


def ridge_fit(x: np.ndarray, y: np.ndarray, alpha: float = RIDGE_ALPHA) -> tuple[float, np.ndarray]:
    """Ridge with an unpenalised intercept (closed form). v1 estimator, kept as the reference."""
    mx, my = x.mean(axis=0), float(y.mean())
    xc = x - mx
    beta = np.linalg.solve(xc.T @ xc + alpha * np.eye(x.shape[1]), xc.T @ (y - my))
    return my - float(mx @ beta), beta


def huber_fit_predict(x: np.ndarray, y: np.ndarray, x_new: np.ndarray) -> np.ndarray:
    """sklearn HuberRegressor on standardised features; deterministic (L-BFGS from zero)."""
    from sklearn.linear_model import HuberRegressor

    mu, sd = x.mean(axis=0), x.std(axis=0)
    keep = sd > 1e-12
    if not keep.any():
        return np.full(len(x_new), float(np.median(y)))
    z, z_new = (x[:, keep] - mu[keep]) / sd[keep], (x_new[:, keep] - mu[keep]) / sd[keep]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # lbfgs iteration-limit notices
        model = HuberRegressor(epsilon=HUBER_EPSILON, alpha=HUBER_ALPHA, max_iter=HUBER_MAX_ITER).fit(z, y)
    return model.predict(z_new)


def model_targets(panel: pd.DataFrame, pat_col: str = "ttm_pat") -> dict[str, tuple[pd.Series, pd.Series]]:
    """name -> (scaled realised change, rows that have the base needed to predict).

    pat_col "ttm_pat" (v1) or "recurring" (v2): PAT change over revenue. "own" (v3): the
    recurring PAT change over pat_denominator (the company's own PAT scale).
    """
    scale = panel["ttm_rev"].where(panel["ttm_rev"] >= MIN_SCALE_REV)
    base = panel["ttm_pat"] if pat_col == "ttm_pat" else pat_base(panel)
    pat_scale = pat_denominator(panel) if pat_col == "own" else scale
    return {
        "rev": ((panel["fwd_1y_rev"] - panel["ttm_rev"]) / scale, scale.notna()),
        "pat": ((panel["fwd_1y_pat"] - base) / pat_scale, pat_scale.notna() & base.notna()),
        "ocf": ((panel["fwd_1y_ocf"] - panel["ttm_ocf"]) / scale, scale.notna() & panel["ttm_ocf"].notna()),
    }


def _demean_by_date(y: np.ndarray, codes: np.ndarray) -> np.ndarray:
    """y minus the median of y over the rows with the same date code (the rows given only)."""
    return y - pd.Series(y).groupby(codes).transform("median").to_numpy()


def own_margin_bounds(panel: pd.DataFrame, margin: pd.Series, floor: float) -> tuple[pd.Series, pd.Series]:
    """Per row, the company's own trailing margin range (60 month-ends, point in time), padded.

    lo/hi = min/max of the margins on this and earlier rows, widened by half the range
    (at least `floor`). With fewer than MARGIN_HISTORY_MIN rows: current margin +- max(|m|/2, 4 x floor).
    """
    order = panel.sort_values(["entity_id", "date"]).index
    m = margin.loc[order]
    grp = m.groupby(panel.loc[order, "entity_id"], sort=False)
    roll = dict(window=MARGIN_HISTORY_MONTHS, min_periods=MARGIN_HISTORY_MIN)
    lo = grp.transform(lambda s: s.rolling(**roll).min()).reindex(panel.index)
    hi = grp.transform(lambda s: s.rolling(**roll).max()).reindex(panel.index)
    pad = np.fmax(0.5 * (hi - lo), floor)
    wide = np.fmax(margin.abs() / 2.0, 4.0 * floor)
    low = (np.fmin(lo, margin) - pad).where(lo.notna()).fillna(margin - wide)
    high = (np.fmax(hi, margin) + pad).where(hi.notna()).fillna(margin + wide)
    return low, high


_EST: dict = {}  # per-process fit context: set once by _init_est_worker (or in-process for workers=1)
_BLAS_THREAD_VARS = ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS")


def _init_est_worker(ctx: dict) -> None:
    """ProcessPoolExecutor initializer: one BLAS thread per worker, fit context stored once per process."""
    for var in _BLAS_THREAD_VARS:
        os.environ[var] = "1"
    try:  # numpy is already loaded in a spawned child; the env vars alone would be too late
        from threadpoolctl import threadpool_limits

        threadpool_limits(limits=1)
    except ImportError:  # pragma: no cover - sklearn depends on threadpoolctl
        pass
    _EST.clear()
    _EST.update(ctx)


def _fit_one(ctx: dict, t, name: str):
    """One (month-end, target) fit: None when skipped, else (t, name, predict_idx, preds, n_train, max_known)."""
    known = ctx["known"]
    kind, design, y, base_ok, demean = ctx["fits"][name]
    train = (known <= t) & np.isfinite(y)  # NaT compares False
    n = int(train.sum())
    if n < ctx["min_train"]:
        return None
    yt = _demean_by_date(y[train], ctx["date_codes"][train]) if demean else y[train]
    low, high = np.quantile(yt, TARGET_CLIP)
    yc = np.clip(yt, low, high)
    predict = (ctx["dates"] == t) & base_ok
    if not predict.any():
        return None
    if kind == "ridge":
        intercept, beta = ridge_fit(design[train], yc)
        preds = intercept + design[predict] @ beta
    else:
        preds = huber_fit_predict(design[train], yc, design[predict])
    return t, name, np.flatnonzero(predict), preds, n, known[train].max()


def _fit_task(task: tuple):
    return _fit_one(_EST, *task)


def _run_fits(ctx: dict, tasks: list[tuple], workers: int) -> list:
    """Results in task order. workers<=1 runs in-process (no spawn); else a spawn pool, context sent once per worker."""
    if workers <= 1 or len(tasks) < 2:
        return [_fit_one(ctx, *task) for task in tasks]
    from concurrent.futures import ProcessPoolExecutor

    saved = {var: os.environ.get(var) for var in _BLAS_THREAD_VARS}
    for var in _BLAS_THREAD_VARS:  # inherited by the children before they import numpy
        os.environ[var] = "1"
    try:
        with ProcessPoolExecutor(max_workers=workers, initializer=_init_est_worker, initargs=(ctx,)) as pool:
            return list(pool.map(_fit_task, tasks, chunksize=max(1, len(tasks) // (workers * 8))))
    finally:
        for var, value in saved.items():
            if value is None:
                os.environ.pop(var, None)
            else:
                os.environ[var] = value


def expanding_estimates(
    panel: pd.DataFrame, start: str = EST_START, min_train: int = MIN_TRAIN_ROWS, variants: bool = False,
    workers: int = 1,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """est_*_1y per month-end, each fitted only on rows with fwd_1y_known_date <= that date.

    v3 revenue: Huber on a design with no date-level column (build_features_v3_rev), the
    training growth demeaned by the median growth of the training rows of its own date
    (public rows only), so a crash year shifts no later prediction; the estimate is the
    market's trailing growth on the row's date (revenue_anchor) plus the predicted excess,
    clipped to REV_GROWTH_CLIP.
    v3 PAT: Huber on the v2 design, target = recurring PAT change over pat_denominator;
    the implied margin is clipped to the company's own trailing range (v2) and to
    +-MAX_MARGIN_CHANGE of its trailing recurring margin before the PAT is formed.
    v4 PAT (T-261): the same fit, but est_pat_1y = recurring PAT + PAT_MODEL_WEIGHT x the
    predicted change (equal-weight combination with recurring no-change), then the same clips;
    with variants=True the v3 estimate (full change, same clips) is kept as _est_pat_v3.
    OCF: v2 unchanged (Huber, change over revenue, own OCF margin range).
    With variants=True also fills, for the summary only: _est_rev_v2 / _est_pat_v2 (the v2
    estimators), _est_rev_anchor (anchor, zero excess), _est_*_ridge (v1), _est_pat_rawbase
    (Huber from reported PAT) and _est_pat_noclip (v3 PAT before the margin clips).
    Returns the panel with the estimate columns and a log of training sizes and the
    newest target date each fit saw.
    workers>1 fits the (month-end, target) tasks in a ProcessPoolExecutor (T-260): each fit is
    independent (it reads only rows known by its date, writes only its own date's rows), results
    come back in the serial order, so estimates and log match workers=1 to float rounding.
    """
    out = panel.reset_index(drop=True).copy()
    x2 = build_features_v2(out)
    v2_targets = model_targets(out, "recurring")
    fits = {"rev": ("huber", build_features_v3_rev(out), v2_targets["rev"], True),
            "pat": ("huber", x2, model_targets(out, "own")["pat"], False),
            "ocf": ("huber", x2, v2_targets["ocf"], False)}
    if variants:
        fits["rev_v2"] = ("huber", x2, v2_targets["rev"], False)
        fits["pat_v2"] = ("huber", x2, v2_targets["pat"], False)
        x1 = build_features(out)
        raw_targets = model_targets(out, "ttm_pat")
        for name, tgt in raw_targets.items():
            fits[f"{name}_ridge"] = ("ridge", x1, tgt, False)
        fits["pat_rawbase"] = ("huber", x1, raw_targets["pat"], False)
    dates = out["date"].to_numpy(dtype="datetime64[ns]")
    date_codes = np.unique(dates, return_inverse=True)[1]
    known = out["fwd_1y_known_date"].to_numpy(dtype="datetime64[ns]")
    estimates = {name: np.full(len(out), np.nan) for name in fits}
    ctx = {"fits": {name: (kind, design, y_all.to_numpy(dtype=float), base_ok.to_numpy(), demean)
                    for name, (kind, design, (y_all, base_ok), demean) in fits.items()},
           "dates": dates, "date_codes": date_codes, "known": known, "min_train": min_train}
    tasks = [(t, name) for t in np.unique(dates[dates >= np.datetime64(start, "ns")]) for name in fits]
    log = []
    for result in _run_fits(ctx, tasks, workers):
        if result is None:
            continue
        t, name, idx, preds, n, max_known = result
        estimates[name][idx] = preds
        log.append({"date": t, "target": name, "n_train": n, "max_known": max_known})

    rev = out["ttm_rev"].to_numpy(dtype=float)
    anchor = revenue_anchor(out).to_numpy(dtype=float)
    out["est_rev_1y"] = np.maximum(rev * (1.0 + np.clip(anchor + estimates["rev"], *REV_GROWTH_CLIP)), 0.0)
    rev_basis = out["est_rev_1y"].fillna(out["ttm_rev"])
    scale = out["ttm_rev"].where(out["ttm_rev"] >= MIN_SCALE_REV)
    base = pat_base(out)
    margin0 = _ratio(base, scale)
    own_lo, own_hi = own_margin_bounds(out, margin0, MARGIN_PAD_FLOOR["pat"])
    pat_change = estimates["pat"] * pat_denominator(out).to_numpy(dtype=float)
    pat_raw = base.to_numpy(dtype=float) + pat_change  # v3: the full model change
    pat_v4 = base.to_numpy(dtype=float) + PAT_MODEL_WEIGHT * pat_change  # v4: half model, half no-change
    lo = np.fmax(own_lo, margin0 - MAX_MARGIN_CHANGE)
    hi = np.fmin(own_hi, margin0 + MAX_MARGIN_CHANGE)
    out["est_pat_1y"] = (pd.Series(pat_v4) / rev_basis).clip(lo, hi) * rev_basis
    ocf_raw = out["ttm_ocf"].to_numpy(dtype=float) + estimates["ocf"] * rev
    lo, hi = own_margin_bounds(out, _ratio(out["ttm_ocf"], scale), MARGIN_PAD_FLOOR["ocf"])
    out["est_ocf_1y"] = (pd.Series(ocf_raw) / rev_basis).clip(lo, hi) * rev_basis
    if variants:
        out["_est_rev_v2"] = np.maximum(rev * (1.0 + np.clip(estimates["rev_v2"], *REV_GROWTH_CLIP)), 0.0)
        out["_est_rev_anchor"] = np.maximum(rev * (1.0 + np.clip(anchor, *REV_GROWTH_CLIP)), 0.0)
        out.loc[np.isnan(estimates["rev"]), "_est_rev_anchor"] = np.nan  # same rows as the model
        basis_v2 = out["_est_rev_v2"].fillna(out["ttm_rev"])
        pat_v2 = pd.Series(base.to_numpy(dtype=float) + estimates["pat_v2"] * rev)
        out["_est_pat_v2"] = (pat_v2 / basis_v2).clip(own_lo, own_hi) * basis_v2
        out["_est_rev_ridge"] = np.maximum(rev * (1.0 + estimates["rev_ridge"]), 0.0)
        out["_est_pat_ridge"] = out["ttm_pat"].to_numpy(dtype=float) + estimates["pat_ridge"] * rev
        out["_est_ocf_ridge"] = out["ttm_ocf"].to_numpy(dtype=float) + estimates["ocf_ridge"] * rev
        out["_est_pat_rawbase"] = out["ttm_pat"].to_numpy(dtype=float) + estimates["pat_rawbase"] * rev
        out["_est_pat_noclip"] = pat_raw
        out["_est_pat_v3"] = (pd.Series(pat_raw) / rev_basis).clip(lo, hi) * rev_basis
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


QUARTER_ROW_COLS = ["ttm_rev", "ttm_rev_prev", "ttm_rev_yoy", "ttm_pat", "ttm_pat_prev", "ttm_pat_yoy",
                    "q_pat_yoy", "ttm_op", "ttm_op_prev", "ttm_pat_recurring", "ttm_pat_recurring_prev",
                    "pat_accel"]


def guard_vs_mcap(panel: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """Blank trailing facts implausible against the same day's market cap (unit slips the
    filing-level checks missed: no history to compare with)."""
    out = panel.copy()
    mcap = out["mcap"].where(out["mcap"] > 0)
    fin = (out["is_financial"].fillna(False).astype(bool) if "is_financial" in out
           else pd.Series(False, index=out.index))
    rules = {
        "revenue": (out["ttm_rev"] > MAX_REV_TO_MCAP * mcap) | (out["ttm_pat"].abs() > MAX_ABS_PAT_TO_MCAP * mcap),
        "ocf": (out["ttm_ocf"].abs() > MAX_ABS_OCF_TO_MCAP * mcap) & ~fin,
        "equity": out["equity"] > MAX_EQUITY_TO_MCAP * mcap,
    }
    blank = {"revenue": [c for c in QUARTER_ROW_COLS if c in out], "ocf": ["ttm_ocf", "ocf_to_pat"],
             "equity": ["equity"]}
    if "net_debt" in out:  # v4
        rules["net_debt"] = out["net_debt"].abs() > MAX_ABS_NET_DEBT_TO_MCAP * mcap
        blank["net_debt"] = ["net_debt"]
    counts = {}
    for name, bad in rules.items():
        bad = bad.fillna(False)
        counts[name] = int(bad.sum())
        out.loc[bad, blank[name]] = np.nan
    if "equity_from_ar" in out:
        out["equity_from_ar"] = out["equity_from_ar"] & out["equity"].notna()
    return out, counts


def op_margin_series(panel: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
    """(op_margin, op_margin_chg); both blank unless revenue >= MIN_SCALE_REV (F19).

    A near-zero (or negative, unit-slip) TTM revenue otherwise prints margins like
    -364 on rows that carry no economic meaning. Margins outside OP_MARGIN_BOUNDS
    (below -500% or above 100%) are blanked too, as is the change when either
    the current or previous margin is blank.
    """
    rev = panel["ttm_rev"].where(panel["ttm_rev"] >= MIN_SCALE_REV)
    prev = panel["ttm_rev_prev"].where(panel["ttm_rev_prev"] >= MIN_SCALE_REV)
    margin = panel["ttm_op"] / rev
    prev_margin = panel["ttm_op_prev"] / prev
    lo, hi = OP_MARGIN_BOUNDS
    margin = margin.where(margin.between(lo, hi))
    prev_margin = prev_margin.where(prev_margin.between(lo, hi))
    chg = margin - prev_margin
    return margin, chg.where(margin.notna() & prev_margin.notna())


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


def mcap_step_suspect(panel: pd.DataFrame) -> pd.Series:
    """Rows whose market cap moved against the previous month-end far more than the total return.

    mcap = filed shares x close; tr_close is split / bonus adjusted, so a genuine split changes
    both shares and close and leaves mcap / tr_close steady. A step outside 1/MCAP_STEP_MAX ..
    MCAP_STEP_MAX means the share count is out of line with the price (a split or bonus not yet in
    the count, a unit slip the filing checks missed). Uses this and the previous row only (PIT).
    False where the previous month-end is missing or more than MCAP_STEP_MAX_GAP_DAYS earlier.
    """
    need = {"entity_id", "date", "mcap", "tr_close"}
    if not need <= set(panel.columns):
        return pd.Series(False, index=panel.index)
    d = panel[list(need)].sort_values(["entity_id", "date"])
    grp = d.groupby("entity_id", sort=False)
    gap = (d["date"] - grp["date"].shift(1)).dt.days
    mcap = d["mcap"].where(d["mcap"] > 0)
    tr = d["tr_close"].where(d["tr_close"] > 0)
    step = (mcap / grp["mcap"].shift(1).where(lambda s: s > 0)) / (tr / grp["tr_close"].shift(1).where(lambda s: s > 0))
    bad = (step > MCAP_STEP_MAX) | (step < 1.0 / MCAP_STEP_MAX)
    return (bad & (gap <= MCAP_STEP_MAX_GAP_DAYS)).fillna(False).reindex(panel.index).astype(bool)


def derive_forward_valuation(panel: pd.DataFrame) -> pd.DataFrame:
    """Forward valuation from est_*_1y and the same day's market cap, then the v4 guard.

    fwd_valuation_guard (v4): |fwd_ey_1y| > FWD_EY_MAX, an extreme trailing
    earnings/OCF yield (F03: |earnings_yield| or |earnings_yield_recurring| > FWD_EY_MAX,
    |ocf_yield| > TRAILING_OCF_YIELD_MAX), or a market-cap step the total return
    does not explain (mcap_step_suspect). On a guarded row every FWD_VALUATION_COLS value is blanked
    and, since F03, the trailing price-scaled ratios (TRAILING_VALUATION_COLS) are blanked too:
    the same bad share count / market cap feeds both (t260_v7 did this in its parquet only).
    """
    out = panel.copy()
    mcap = out["mcap"].where(out["mcap"] > 0)
    est = out["est_pat_1y"]
    out["fwd_pe_1y"] = np.log(mcap / est.where(est > 0))
    out["fwd_ey_1y"] = est / mcap
    out["fwd_ocf_yield_1y"] = out["est_ocf_1y"] / mcap
    out["implied_pat_growth"] = est / out["ttm_pat"].where(out["ttm_pat"] > 0) - 1.0
    out["fwd_vs_ttm_ey_spread"] = out["fwd_ey_1y"] - out["earnings_yield"]
    out = derive_v4_valuation(out)
    guard = ((out["fwd_ey_1y"].abs() > FWD_EY_MAX).fillna(False)
             | (_col(out, "earnings_yield").abs() > FWD_EY_MAX).fillna(False)
             | (_col(out, "earnings_yield_recurring").abs() > FWD_EY_MAX).fillna(False)
             | (_col(out, "ocf_yield").abs() > TRAILING_OCF_YIELD_MAX).fillna(False)
             | mcap_step_suspect(out))
    out["fwd_valuation_guard"] = guard.astype(bool)
    out.loc[guard, [c for c in FWD_VALUATION_COLS if c in out]] = np.nan
    out.loc[guard, [c for c in TRAILING_VALUATION_COLS if c in out]] = np.nan  # F03
    return derive_v4_ranks(out)


def derive_v4_valuation(panel: pd.DataFrame) -> pd.DataFrame:
    """v4 price ratios (before the guard). NaN wherever a sign or denominator makes one meaningless.

    earnings_yield_recurring = recurring TTM PAT / mcap. est_ebitda_1y = ttm_op (revenue less
    operating expense before finance cost and depreciation) x est_rev_1y / ttm_rev: the trailing
    EBITDA margin on the forecast revenue; non-financials with revenue >= MIN_SCALE_REV only.
    ev = mcap + net_debt (non-financials; NaN when net debt is not on file or ev <= 0).
    fwd_p_sales_1y = log(mcap / est_rev_1y); fwd_ev_ebitda_1y = log(ev / est_ebitda_1y), both > 0;
    fwd_ebitda_ev_1y keeps the EBITDA sign. pat_margin_est = est_pat_1y / est_rev_1y.
    """
    out = panel.copy()
    mcap = out["mcap"].where(out["mcap"] > 0)
    fin = _col(out, "is_financial").fillna(False).astype(bool)
    ttm_rev = _col(out, "ttm_rev")
    rev = ttm_rev.where(ttm_rev >= MIN_SCALE_REV)
    est_rev = _col(out, "est_rev_1y")
    est_rev_ok = est_rev.where(est_rev >= MIN_SCALE_REV)
    out["earnings_yield_recurring"] = pat_base(out) / mcap
    out["est_ebitda_1y"] = (_col(out, "ttm_op") * est_rev / rev).where(~fin)
    out["net_debt"] = _col(out, "net_debt").where(~fin)
    ev = mcap + out["net_debt"]
    out["ev"] = ev.where(ev > 0)
    ebitda = out["est_ebitda_1y"]
    out["fwd_p_sales_1y"] = np.log(mcap / est_rev.where(est_rev > 0))
    out["fwd_ev_ebitda_1y"] = np.log(out["ev"] / ebitda.where(ebitda > 0))
    out["fwd_ebitda_ev_1y"] = ebitda / out["ev"]
    out["pat_margin_est"] = out["est_pat_1y"] / est_rev_ok
    if "pat_accel" in out:
        out["pat_accel"] = out["pat_accel"].clip(*PAT_ACCEL_CLIP)
    else:
        out["pat_accel"] = np.nan
    for c in ("earnings_yield_recurring", "fwd_p_sales_1y", "fwd_ev_ebitda_1y", "fwd_ebitda_ev_1y", "pat_margin_est"):
        out[c] = out[c].replace([np.inf, -np.inf], np.nan)
    return out


def sector_neutral_z(panel: pd.DataFrame, col: str) -> pd.Series:
    """Winsorise `col` at the date's 1/99% quantiles, then z-score within (date, sector).

    A sector with fewer than SECTOR_MIN_NAMES values on the date (or no spread) takes the
    z-score against the whole date instead. Uses only the same date's rows (PIT).
    """
    x = panel[col].replace([np.inf, -np.inf], np.nan)
    date = _dates(panel)
    x = x.clip(x.groupby(date).transform(lambda s: s.quantile(0.01)),
               x.groupby(date).transform(lambda s: s.quantile(0.99)))
    sector = _col(panel, "sector").fillna("<none>").astype(str)
    keys = [date, sector]
    n = x.groupby(keys).transform("count")
    mean_s, sd_s = x.groupby(keys).transform("mean"), x.groupby(keys).transform("std")
    mean_d, sd_d = x.groupby(date).transform("mean"), x.groupby(date).transform("std")
    use_sector = (n >= SECTOR_MIN_NAMES) & (sd_s > 0)
    z = ((x - mean_s) / sd_s).where(use_sector, (x - mean_d) / sd_d.where(sd_d > 0))
    return z.where(x.notna())


def _dates(panel: pd.DataFrame) -> pd.Series:
    """The row date; one shared date when the frame has none (a single cross-section)."""
    return panel["date"] if "date" in panel else pd.Series(pd.Timestamp(0), index=panel.index)


def _date_rank(panel: pd.DataFrame, values: pd.Series) -> pd.Series:
    return values.replace([np.inf, -np.inf], np.nan).groupby(_dates(panel)).rank(pct=True)


def derive_v4_ranks(panel: pd.DataFrame) -> pd.DataFrame:
    """Cross-sectional v4 scores, each from the same date's rows only (after the guard).

    fwd_ey_1y_secz: sector_neutral_z of fwd_ey_1y.
    fwd_value_rank: equal-weight mean of the date percentile ranks of earnings_yield_recurring,
    fwd_ey_1y, fwd_ebitda_ev_1y, fwd_ocf_yield_1y (non-financials only) and -fwd_p_sales_1y
    (cheap = high), needing VALUE_MIN_PARTS of them.
    value_mom_rank: mean of the date ranks of fwd_value_rank and mom_12_1 (both needed): cheap
    names the price trend confirms.
    """
    out = panel.copy()
    out["fwd_ey_1y_secz"] = sector_neutral_z(out, "fwd_ey_1y")
    fin = _col(out, "is_financial").fillna(False).astype(bool)
    parts = pd.concat([
        _date_rank(out, out["earnings_yield_recurring"]),
        _date_rank(out, out["fwd_ey_1y"]),
        _date_rank(out, out["fwd_ebitda_ev_1y"]),
        _date_rank(out, out["fwd_ocf_yield_1y"].where(~fin)),
        _date_rank(out, -out["fwd_p_sales_1y"]),
    ], axis=1)
    out["fwd_value_rank"] = parts.mean(axis=1).where(parts.notna().sum(axis=1) >= VALUE_MIN_PARTS)
    both = pd.concat([_date_rank(out, out["fwd_value_rank"]), _date_rank(out, _col(out, "mom_12_1"))], axis=1)
    out["value_mom_rank"] = both.mean(axis=1).where(both.notna().all(axis=1))
    return out


def exceptional_flags(panel: pd.DataFrame) -> pd.Series:
    """Reported TTM PAT differs from recurring by > 25% of recurring (or of 1% of revenue)."""
    rec, pat = panel["ttm_pat_recurring"], panel["ttm_pat"]
    size = np.fmax(rec.abs(), 0.01 * panel["ttm_rev"].abs().fillna(0))
    return ((pat - rec).abs() > EXCEPTIONAL_HEAVY_SHARE * size).where(rec.notna() & pat.notna(), False)


# --------------------------------------------------------------------------- #
# Loading from the snapshot
# --------------------------------------------------------------------------- #
def default_snapshot() -> Path:
    candidates = []
    if os.environ.get("REALITY_DATA_ROOT"):
        candidates.append(Path(os.environ["REALITY_DATA_ROOT"]) / "snapshots" / SNAPSHOT_NAME)
    candidates.append(Path("D:/RealityEngine/rebuild_2026-12") / SNAPSHOT_NAME)
    candidates.append(
        Path("C:/Users/warri/Downloads/Info_Diffusion_Model/reality_engine/data/snapshots") / SNAPSHOT_NAME
    )
    for path in candidates:
        if path.exists():
            return path
    raise FileNotFoundError(f"{SNAPSHOT_NAME} not found in {[str(c) for c in candidates]}")


NONRECURRING_CONCEPTS = ("ProfitLossFromDiscontinuedOperationsAfterTax", "ExceptionalItemsBeforeTax",
                         "ExceptionalItems", "ExtraordinaryItems")


def recurring_pat(raw: pd.DataFrame) -> pd.DataFrame:
    """pat_rec / ytd_pat_rec: reported PAT less discontinued operations (after tax),
    exceptional items (pre-tax, net of EXCEPTIONAL_TAX_RATE) and extraordinary items
    (after tax for BANKING, pre-tax otherwise). A missing item counts as zero.

    Columns per context suffix (_q = OneD quarter, _ytd = FourD year to date):
    disc, excbt, exc, extra.
    """
    out = raw.copy()
    keep = 1.0 - EXCEPTIONAL_TAX_RATE
    extra_keep = np.where(out.get("taxonomy", pd.Series("", index=out.index)).eq("BANKING"), 1.0, keep)
    for sfx, pat in (("q", "pat"), ("ytd", "ytd_pat")):
        def get(name):
            col = f"{name}_{sfx}"
            return out[col] if col in out else pd.Series(np.nan, index=out.index)
        exceptional = get("excbt").fillna(get("exc")).fillna(0.0)
        nonrec = get("disc").fillna(0.0) + exceptional * keep + get("extra").fillna(0.0) * extra_keep
        out[f"{pat}_rec" if sfx == "q" else "ytd_pat_rec"] = out[pat] - nonrec
    return out


def clean_expr(col: str, alias: str, have: set) -> str:
    """SQL fragment for one concept: the silo ``<Concept>_clean`` column, when present, is
    authoritative -- a quarantined (NULL clean) value stays NULL and never falls back to the
    as-filed raw value (B_check defect 1: coalesce(clean, raw) restored the unit slip)."""
    return f"{col}_clean AS {alias}" if f"{col}_clean" in have else f"{col} AS {alias}"


def _silo_bad_files(chosen: pd.DataFrame, con=None) -> set:
    """Files whose cash-flow / equity / debt facts must stay excluded (round 7, defects 5+8).

    Derived from the silo's own quarantine verdicts, never by re-running a
    cleaner: a file is bad when the silo marked it ``unit_quarantine``, when
    its revenue was filed but is served NULL (``<rev>_raw`` present, served
    rev NULL -- pending, expired or unit-suspect), or when the silo's
    ``results_facts.file_quarantined`` flags it. An accepted-value revision
    row (``<file>#v1``) is a different file with the confirmed known_at, so a
    confirmed filing's facts serve from that row while the original file's
    stay excluded until then.
    """
    bad: set = set()
    if "file" not in chosen:
        return bad
    if "unit_quarantine" in chosen:
        bad |= set(chosen.loc[chosen["unit_quarantine"].fillna(False).astype(bool), "file"].dropna())
    if "rev_raw" in chosen and "rev" in chosen:
        bad |= set(chosen.loc[chosen["rev_raw"].notna() & chosen["rev"].isna(), "file"].dropna())
    if con is not None:
        try:
            fcols = {r[0] for r in con.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name='results_facts'").fetchall()}
            if "file_quarantined" in fcols:
                bad |= {r[0] for r in con.execute(
                    "SELECT DISTINCT file FROM results_facts WHERE coalesce(file_quarantined, false)").fetchall()
                    if r[0] is not None}
        except Exception:
            pass  # old snapshots without the column: results_key verdicts above still apply
    return bad


def load_filings(con, sessions: pd.DatetimeIndex) -> tuple[pd.DataFrame, dict]:
    """All result filings annotated with the causal basis at known_at (F01/F09).

    Round 7 (serve-by-construction): when ``results_key`` carries the served
    columns (``ProfitLossRecurring`` present), the standard columns ARE the
    served values -- read them directly, never ``*_clean``, never
    ``*_valid_from_utc``, never re-fill InterestEarned (bank revenue is
    already in ``RevenueFromOperations`` with ``rev_from_interest`` set) and
    never recompute recurring PAT (``ProfitLossRecurring`` is served).
    Old snapshots without ``ProfitLossRecurring`` keep the round-5/6
    ``*_clean`` behaviour unchanged. Both bases are kept; quarter_facts
    serves parallel causal series from them.
    """
    have = {r[0] for r in con.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name='results_key'").fetchall()}
    served = "ProfitLossRecurring" in have
    gnpa = ", PercentageOfGrossNpa AS gnpa_pct" if "PercentageOfGrossNpa" in have else ""
    # F19: Basic EPS lets sanitise_filed_shares verify a power-of-ten share-count slip
    # against the same filing's PAT; absent on old snapshots -> NULL column.
    eps_basic = ("BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations AS eps_basic"
                 if "BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations" in have
                 else "CAST(NULL AS DOUBLE) AS eps_basic")
    if served:
        extra = ""
        for col, alias in (("RevenueFromOperations_raw", "rev_raw"),
                           ("ProfitLossRecurring", "pat_rec"),
                           ("ytd_ProfitLossRecurring", "ytd_pat_rec"),
                           ("rev_from_interest", "rev_from_interest"),
                           ("unit_quarantine", "unit_quarantine"),
                           ("revision_reason", "revision_reason")):
            if col in have:
                extra += f", {col} AS {alias}"
        raw = con.execute(
            f"""SELECT file, trading_isin, taxonomy, consolidated, period_end, fy_start, known_at_utc, known_at_precision{extra},
                      RevenueFromOperations AS rev, ProfitLossForPeriod AS pat,
                      InterestEarned AS interest,
                      Expenses AS expense, FinanceCosts AS fin_cost,
                      DepreciationDepletionAndAmortisationExpense AS dep,
                      ExceptionalItemsBeforeTax AS excbt_q,
                      ytd_RevenueFromOperations AS ytd_rev, ytd_ProfitLossForPeriod AS ytd_pat,
                      PaidUpValueOfEquityShareCapital AS pu,
                      FaceValueOfEquityShareCapital AS fv, {eps_basic}{gnpa}
               FROM results_key WHERE period_end >= '2016-01-01'"""
        ).df()
    else:
        clean = lambda col, alias: clean_expr(col, alias, have)  # noqa: E731
        vf_cols = "".join(f", {c} AS {c}" for c in ("rev_valid_from_utc", "pat_valid_from_utc") if c in have)
        extra_cols = ""
        if "RevenueFromOperations_clean" in have:
            extra_cols += ", RevenueFromOperations AS rev_raw"
            for c in ("rev_suspect_reason", "unit_quarantine"):
                if c in have:
                    extra_cols += f", {c} AS {c}"
        raw = con.execute(
            f"""SELECT file, trading_isin, taxonomy, consolidated, period_end, fy_start, known_at_utc, known_at_precision{vf_cols}{extra_cols},
                      {clean('RevenueFromOperations', 'rev')}, {clean('ProfitLossForPeriod', 'pat')},
                      InterestEarned AS interest,
                      {clean('Expenses', 'expense')}, {clean('FinanceCosts', 'fin_cost')},
                      {clean('DepreciationDepletionAndAmortisationExpense', 'dep')},
                      ExceptionalItemsBeforeTax AS excbt_q,
                      {clean('ytd_RevenueFromOperations', 'ytd_rev')}, {clean('ytd_ProfitLossForPeriod', 'ytd_pat')},
                      {clean('PaidUpValueOfEquityShareCapital', 'pu')},
                      {clean('FaceValueOfEquityShareCapital', 'fv')}, {eps_basic}{gnpa}
               FROM results_key WHERE period_end >= '2016-01-01'"""
        ).df()
    meta = {"filings": len(raw), "known_at_precision": raw["known_at_precision"].value_counts().to_dict()}
    marks = ",".join("?" * len(NONRECURRING_CONCEPTS))
    facts = con.execute(
        f"""SELECT file, concept, context, max(value) AS value FROM results_facts
            WHERE concept IN ({marks}) AND context IN ('OneD', 'FourD') AND value IS NOT NULL
            GROUP BY ALL""",
        list(NONRECURRING_CONCEPTS),
    ).df()
    short = {"ProfitLossFromDiscontinuedOperationsAfterTax": "disc", "ExceptionalItemsBeforeTax": "excbt",
             "ExceptionalItems": "exc", "ExtraordinaryItems": "extra"}
    facts["col"] = facts["concept"].map(short) + np.where(facts["context"].eq("OneD"), "_q", "_ytd")
    wide = facts.pivot_table(index="file", columns="col", values="value", aggfunc="max").reset_index()
    wide = wide.drop(columns=[c for c in ("excbt_q",) if c in wide])  # results_key already carries it
    raw = raw.merge(wide, on="file", how="left")
    raw = fw._attach_entity(raw, con, isin_col="trading_isin", date_col="known_at_utc", how="left")
    meta["unmapped_isin"] = int(raw["entity_id"].isna().sum())
    raw = raw.dropna(subset=["entity_id", "period_end", "known_at_utc"])
    meta["served_by_construction"] = bool(served)
    if served:
        # Round 7: standard columns are served. No InterestEarned fill (the silo
        # already filled bank revenue where revenue was never filed, judged as
        # its own line) and no recurring-PAT recompute (ProfitLossRecurring is
        # served NULL whenever a filed non-recurring component is quarantined,
        # defect 9). Only fill structural defaults for absent optional columns.
        if "rev_from_interest" not in raw:
            raw["rev_from_interest"] = False
        if "ytd_pat_rec" not in raw:
            raw["ytd_pat_rec"] = np.nan
        raw["period_end"] = pd.to_datetime(raw["period_end"], errors="coerce")
        meta["filings_with_nonrecurring_items"] = int((raw["pat"] - raw["pat_rec"]).abs().gt(0).sum())
        chosen = fw.annotate_causal_basis(raw.dropna(subset=["period_end"]))
        meta["chosen_basis_rows"] = int(chosen["served_basis"].sum())
        chosen["session_utc"] = session_known(chosen["known_at_utc"], sessions)
        return chosen, meta
    if "rev_raw" in raw:
        # InterestEarned fills revenue ONLY where raw revenue was originally
        # absent and not quarantined (B_check_6 defect 1) -- a quarantined
        # cleaned revenue stays NULL here (assemble re-cleans regardless).
        _quar = raw["rev_suspect_reason"].isin(QUARANTINE_REASONS).fillna(False) if "rev_suspect_reason" in raw else pd.Series(False, index=raw.index)
        if "unit_quarantine" in raw:
            _quar |= raw["unit_quarantine"].fillna(False).astype(bool) & raw["rev_raw"].notna()
        _fill = raw["rev_raw"].isna() & ~_quar
        raw["rev_from_interest"] = _fill & raw["interest"].notna()  # F17: financials by concept
        raw.loc[_fill, "rev"] = raw.loc[_fill, "interest"]
    else:
        raw["rev_from_interest"] = raw["rev"].isna() & raw["interest"].notna()
        raw["rev"] = raw["rev"].fillna(raw["interest"])  # a bank reports interest earned, not revenue
    raw["period_end"] = pd.to_datetime(raw["period_end"], errors="coerce")
    raw = recurring_pat(raw)
    meta["filings_with_nonrecurring_items"] = int((raw["pat"] - raw["pat_rec"]).abs().gt(0).sum())
    chosen = fw.annotate_causal_basis(raw.dropna(subset=["period_end"]))
    meta["chosen_basis_rows"] = int(chosen["served_basis"].sum())
    chosen["session_utc"] = session_known(chosen["known_at_utc"], sessions)
    return chosen, meta


def quarter_series(last: pd.DataFrame, shares: pd.DataFrame,
                   sessions: pd.DatetimeIndex | None = None) -> pd.DataFrame:
    """Reported and recurring bitemporal TTM series (parallel causal bases), with clean share counts.

    Round 7: on a serve-by-construction frame (``revision_reason`` present)
    there is no valid_from gating at all -- a confirmed value is its own
    revision row at the confirming known_at. The vf-max below is the old
    snapshot fallback only (frames without ``revision_reason``): max(filing
    known, rev/pat valid_from), session-shifted.
    """
    last = last.copy()
    eff = pd.to_datetime(last["known_at_utc"], utc=True, errors="coerce") \
        if "known_at_utc" in last else pd.to_datetime(last["session_utc"], utc=True, errors="coerce")
    if "revision_reason" not in last:
        for col in ("rev_valid_from_utc", "pat_valid_from_utc"):
            if col in last:
                vf = pd.to_datetime(last[col], utc=True, errors="coerce")
                eff = pd.concat([eff, vf], axis=1).max(axis=1, skipna=True)
    if sessions is not None:
        served_known = session_known(eff, sessions)
    elif "session_utc" in last:
        served_known = pd.concat([pd.to_datetime(last["session_utc"], utc=True, errors="coerce"), eff],
                                 axis=1).max(axis=1, skipna=True)
    else:
        served_known = eff
    last = last.assign(known_at_utc=served_known, fy_start=last["fy_start"].astype("string"))
    reported = fw.quarter_facts(last)
    recurring = fw.quarter_facts(last.assign(pat=last["pat_rec"], ytd_pat=last["ytd_pat_rec"]))
    keys = ["entity_id", "period_end", "avail_date"] + (["basis"] if "basis" in recurring else [])
    recurring = recurring[keys + ["ttm_pat", "ttm_pat_prev"]].rename(
        columns={"ttm_pat": "ttm_pat_recurring", "ttm_pat_prev": "ttm_pat_recurring_prev"})
    out = reported.merge(recurring, on=keys, how="left")
    out = out.merge(shares.assign(period_end=pd.to_datetime(shares["period_end"])),
                    on=["entity_id", "period_end"], how="left")
    out["shares"] = out["shares_clean"]
    return out.drop(columns=["shares_clean"])


def half_year_series(
    con, chosen: pd.DataFrame, bad_files: set, financial: set
) -> tuple[pd.DataFrame, pd.DataFrame, dict, pd.DataFrame]:
    """(TTM OCF series, XBRL equity series, counts, net debt series) from results_facts on the chosen basis."""
    concepts = [OCF_CONCEPT, *EQUITY_CONCEPTS, *BORROWING_CONCEPTS, CASH_CONCEPT]
    marks = ",".join("?" * len(concepts))
    facts = con.execute(
        f"""SELECT file, concept, max(value) AS value FROM results_facts
            WHERE concept IN ({marks}) AND (unit IS NULL OR unit = 'INR') AND value IS NOT NULL
            GROUP BY file, concept""",
        concepts,
    ).df()
    quarter = con.execute("SELECT file, any_value(reporting_quarter) AS reporting_quarter "
                          "FROM results_filings GROUP BY file").df()
    wide = facts.pivot(index="file", columns="concept", values="value").reset_index()
    served = chosen[chosen["served_basis"]] if "served_basis" in chosen else chosen  # F01 served stream
    rows = served[["file", "entity_id", "period_end", "fy_start", "known_at_utc", "session_utc",
                   "rev", "ytd_rev"]].merge(wide, on="file", how="inner")
    rows = rows.merge(quarter, on="file", how="left")
    meta = {"files_dropped_as_unit_slips": int(rows["file"].isin(bad_files).sum())}
    rows = rows[~rows["file"].isin(bad_files)]
    rows["known"] = rows["session_utc"].dt.tz_localize(None).dt.normalize()
    rows["fy_start"] = pd.to_datetime(rows["fy_start"], errors="coerce")
    rows["ocf"] = rows[OCF_CONCEPT].replace(0.0, np.nan) if OCF_CONCEPT in rows else np.nan
    ytd_rev = rows["ytd_rev"].fillna(rows["rev"]).abs()
    slip = (rows["ocf"].abs() > MAX_OCF_TO_YTD_REV * ytd_rev) & (ytd_rev >= MIN_SCALE_REV) & \
        ~rows["entity_id"].isin(financial)
    meta["ocf_rows_over_10x_ytd_revenue"] = int(slip.sum())
    rows.loc[slip, "ocf"] = np.nan
    span = cash_flow_span(rows.dropna(subset=["ocf"]))
    meta["ocf_fy_rows"] = int(span.eq("FY").sum())
    meta["ocf_h1_rows"] = int(span.eq("H1").sum())
    days = (pd.to_datetime(rows["period_end"]) - rows["fy_start"]).dt.days
    meta["ocf_fy_rows_by_v1_duration_rule"] = int((rows["ocf"].notna() & days.between(*FY_DAYS)).sum())
    rows["equity"] = coalesce_equity(rows)
    if "Equity" in rows:
        alt = rows["Equity"].replace(0.0, np.nan).isna() & rows["equity"].notna()
        meta["equity_rows_from_parent_or_shareholders_funds"] = int(alt.sum())

    keys = ["entity_id", "period_end"]
    ocf = ttm_ocf_series(rows.dropna(subset=["ocf", "known"]))  # F08: revisions kept, bitemporal
    eq = rows.dropna(subset=["equity", "known"]).sort_values([*keys, "known"]).reset_index(drop=True)
    flags = decade_glitch_flags(eq["entity_id"], eq["equity"])
    meta["equity_unit_slips"] = int(flags.sum())
    eq = eq[~flags]
    eq = eq[["entity_id", "period_end", "equity"]].assign(avail_date=eq["known"])
    rows["net_debt"] = net_debt_from_balance_sheet(rows)
    debt_rows = rows[~rows["entity_id"].isin(financial)].dropna(subset=["net_debt", "known"])
    debt = debt_rows.sort_values([*keys, "known"]).reset_index(drop=True)
    debt = debt[["entity_id", "period_end", "net_debt"]].assign(avail_date=debt["known"])
    meta["net_debt_points"] = int(len(debt))
    return ocf, eq.reset_index(drop=True), meta, debt.reset_index(drop=True)


def net_debt_from_balance_sheet(rows: pd.DataFrame) -> pd.Series:
    """Borrowings (current + non-current, else short + long term) less cash and cash equivalents.

    Only for a filing that carries a balance sheet (equity on file) and at least one borrowing or
    cash item: a debt-free company files no borrowing line, so a missing part counts as zero there.
    NaN otherwise.
    """
    def get(name):
        return rows[name] if name in rows else pd.Series(np.nan, index=rows.index)

    ind_as = get("BorrowingsCurrent").fillna(0.0) + get("BorrowingsNoncurrent").fillna(0.0)
    old = get("ShortTermBorrowings").fillna(0.0) + get("LongTermBorrowings").fillna(0.0)
    has_ind_as = get("BorrowingsCurrent").notna() | get("BorrowingsNoncurrent").notna()
    borrowings = ind_as.where(has_ind_as, old)
    cash = get(CASH_CONCEPT)
    any_item = has_ind_as | get("ShortTermBorrowings").notna() | get("LongTermBorrowings").notna() | cash.notna()
    equity = rows["equity"] if "equity" in rows else coalesce_equity(rows)
    return (borrowings - cash.fillna(0.0)).where(any_item & equity.notna())


def load_ar_equity(con, sessions: pd.DatetimeIndex, chosen: pd.DataFrame, xbrl_equity: pd.DataFrame
                   ) -> tuple[pd.DataFrame, dict]:
    """Gated annual-report equity points for company-years with no XBRL equity."""
    items = ",".join("?" * len(AR_EQUITY_ITEMS))
    ar = con.execute(
        f"""SELECT isin, fiscal_year, item, value, unit, period, basis, value_check, known_at_utc
            FROM ar_facts WHERE lower(trim(item)) IN ({items}) AND value IS NOT NULL
              AND known_at_utc IS NOT NULL""",
        list(AR_EQUITY_ITEMS),
    ).df()
    ar = fw._attach_entity(ar, con, isin_col="isin", date_col="known_at_utc", how="inner")
    ar["avail_date"] = fw.pit_sessions(ar["known_at_utc"], sessions)
    # B_check defect 5: causal basis timeline -- the basis public at each session
    # (causal_basis_at_known at the filing's session), never the last basis over
    # the full history deciding earlier AR rows.
    if "causal_basis_at_known" in chosen and "basis" in chosen and "session_utc" in chosen:
        basis = (chosen.dropna(subset=["entity_id", "causal_basis_at_known"])
                 .assign(avail_date=lambda f: pd.to_datetime(f["session_utc"]).dt.tz_localize(None).dt.normalize(),
                         basis=lambda f: f["causal_basis_at_known"].astype("string"))
                 [["entity_id", "avail_date", "basis"]]
                 .sort_values(["entity_id", "avail_date"], kind="mergesort")
                 .drop_duplicates(["entity_id", "avail_date"], keep="last"))
    elif "basis" in chosen:
        basis = (chosen.sort_values("known_at_utc", kind="mergesort")
                 .groupby("entity_id", sort=False)["basis"].last())
    else:
        basis = chosen.groupby("entity_id")["consolidated"].first()
    paid_up = chosen.assign(avail_date=chosen["session_utc"].dt.tz_localize(None).dt.normalize())[
        ["entity_id", "pu", "avail_date"]]
    points, meta = ar_equity_points(ar, basis, xbrl_equity, paid_up)
    have = xbrl_equity[["entity_id", "period_end"]].assign(_x=1)
    points = points.merge(have, on=["entity_id", "period_end"], how="left")
    meta["company_years_also_in_xbrl"] = int(points["_x"].notna().sum())
    check = points[points["_x"].notna()].merge(xbrl_equity, on=["entity_id", "period_end"], suffixes=("", "_x"))
    if len(check):
        meta["share_within_2pct_of_xbrl_where_both"] = round(
            float(((check["equity"] / check["equity_x"] - 1).abs() <= 0.02).mean()), 4)
    points = points[points["_x"].isna()].drop(columns=["_x"])
    meta["company_years_filled"] = int(len(points))
    return points, meta


def load_promoter(con, sessions: pd.DatetimeIndex) -> pd.DataFrame:
    tables = {r[0] for r in con.execute("SELECT table_name FROM information_schema.tables").fetchall()}
    if "shp_index_clean" in tables:
        shp = con.execute(
            "SELECT isin, entity_id, quarter_end, promoter_pct, known_at_utc FROM shp_index_clean"
        ).df()
        # Prefer the Silo C entity_id; fill NULLs from the time-aware ISIN map (a reused
        # ISIN fills the segment whose window holds the filing date, never both).
        shp = fw._attach_entity(shp, con, isin_col="isin", date_col="known_at_utc",
                                how="left", out_col="mapped_entity_id")
        if "entity_id" not in shp.columns:
            shp["entity_id"] = shp["mapped_entity_id"]
        else:
            shp["entity_id"] = shp["entity_id"].fillna(shp["mapped_entity_id"])
        shp = shp.drop(columns=["mapped_entity_id"], errors="ignore")
        shp = shp.dropna(subset=["entity_id", "quarter_end", "known_at_utc"])
    else:
        shp = con.execute("SELECT isin, quarter_end, promoter_pct, known_at_utc FROM shp_index").df()
        shp = fw._attach_entity(shp, con, isin_col="isin", date_col="known_at_utc", how="inner").dropna(subset=["quarter_end", "known_at_utc"])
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

    W1 F05/F06/F10 (T-271): NSE overwrites ``symbol`` with the current ticker on renames,
    so resolution is by issuer (``silo_holdings.resolve_insider_entities``: single-entity
    symbols ignore the window, reused symbols stay windowed). Rows whose intimation_date
    is NULL/'-' fall back to known_at_utc (cutoff on the coalesced date). Dedup includes
    person and side. Open-market values outside 0.2x..5x of qty x same-day close are
    replaced by qty x close (``silo_holdings.validate_insider_values``); the canonical
    table keeps the quarantined raw rows flagged. When the Silo C canonical
    ``insider_trades_v2`` table is present it is read directly instead
    (``securities_value_clean``, superseded rows excluded); the legacy
    ``nse_insider`` path below runs only on snapshots without it.
    """
    from reality_engine.research.silo_holdings import resolve_insider_entities, validate_insider_values

    tables = {r[0] for r in con.execute("SELECT table_name FROM information_schema.tables").fetchall()}
    if "insider_trades_v2" in tables:
        cols = {r[0] for r in con.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'insider_trades_v2'").fetchall()}
        sup = " AND NOT is_superseded" if "is_superseded" in cols else ""
        # audit_02 HIGH: side matching is case-insensitive — BSE v2 rows held
        # 'BUY'/'SELL' (now normalised to Buy/Sell by silo_holdings, but rows
        # built before that normalisation must still serve uniformly).
        ins = con.execute(f"""SELECT entity_id, known_at_utc, transaction_type,
                                     securities_value_clean AS securities_value
                               FROM insider_trades_v2
                               WHERE known_at_utc IS NOT NULL AND securities_value_clean > 0
                                 AND upper(transaction_type) IN ('BUY', 'SELL'){sup}""").df()
        ins["avail_date"] = fw.pit_sessions(ins["known_at_utc"], sessions)
        ins["net_value"] = np.where(
            ins["transaction_type"].astype(str).str.upper().eq("BUY"),
            ins["securities_value"], -ins["securities_value"])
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

    ins = con.execute(
        """SELECT symbol, acquirer_name, securities_qty, acquisition_mode, known_at_utc,
                  transaction_type, securities_value FROM nse_insider
           WHERE known_at_utc IS NOT NULL AND securities_value > 0
             AND transaction_type IN ('Buy', 'Sell')
             AND coalesce(TRY_CAST(intimation_date AS DATE),
                          CAST(known_at_utc + INTERVAL 330 MINUTE AS DATE)) >= DATE '2018-10-01'"""
    ).df()
    columns = "symbol, isin, TRY_CAST(first_date AS DATE) AS first_date, TRY_CAST(last_date AS DATE) AS last_date"
    windows = symbol_windows(
        con.execute(f"SELECT {columns} FROM nse_symbol_isin").df(),
        con.execute(f"SELECT {columns} FROM symbol_isin_history WHERE exchange = 'NSE'").df(),
    )
    ins = resolve_insider_entities(ins, windows).dropna(subset=["isin_resolved"]).drop(columns=["entity_id"], errors="ignore")
    ins["asin"] = ins["isin_resolved"]
    ins = ins.rename(columns={"asin": "isin"})
    ins["person_norm"] = ins["acquirer_name"].astype(str).str.upper().str.replace(r"\s+", " ", regex=True).str.strip()
    ins = ins.sort_values(["known_at_utc"], kind="mergesort").drop_duplicates(
        ["isin", "known_at_utc", "securities_value", "transaction_type", "person_norm"], keep="first")
    ins = fw._attach_entity(ins, con, isin_col="isin", date_col="known_at_utc", how="inner")
    # F06 value validation against same-day NSE close.
    ins["_day"] = fw.ist_date(ins["known_at_utc"])
    keys = ins[["entity_id", "_day"]].drop_duplicates()
    con.register("_t260_ins_keys", keys)
    try:
        px = con.execute("""SELECT k.entity_id, k._day AS day, any_value(p.close) AS close
                            FROM _t260_ins_keys k JOIN px_daily p
                              ON p.entity_id = k.entity_id AND p.date = k._day AND p.exch = 'NSE'
                            GROUP BY 1, 2""").df()
    finally:
        con.unregister("_t260_ins_keys")
    ins = ins.merge(px, left_on=["entity_id", "_day"], right_on=["entity_id", "day"], how="left")
    ins = validate_insider_values(ins)
    ins["securities_value"] = ins["securities_value_clean"]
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


def _px_close_query() -> str:
    """Daily closes keyed by px_daily's own entity_id (segment-aware since F40).

    Never substr(isin,1,7): the issuer prefix collapses a relisted segment (e.g. Piramal
    Finance, listed 2025) onto the delisted predecessor entity (DHFL), mixing two
    companies' prices into one share-sanitise lookup. The panel entity list itself comes
    from px_daily DISTINCT entity_id (load_price_panel), and fundamentals map through the
    snapshot isin_entity table time-aware (fw._attach_entity: the segment whose window
    holds the filing date), which assembly builds the same segment-aware way.
    """
    return ("SELECT entity_id, CAST(date AS TIMESTAMP) AS date, close "
            "FROM px_daily WHERE close > 0")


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


def financial_entities(chosen: pd.DataFrame, sectors: pd.DataFrame) -> set:
    """Banks, NBFCs and other financials: sector label, XBRL taxonomy, or filing concepts (F17).

    NSE's INTEGRATED taxonomy does not distinguish BANKING/NBFC, so an INTEGRATED
    filer whose revenue is InterestEarned (rev_from_interest) or which reports a
    gross-NPA percentage is a financial even with no sector label.
    """
    by_sector = set(sectors.loc[sectors["sector"].isin(FINANCIAL_SECTORS), "entity_id"])
    by_taxonomy = set(chosen.loc[chosen["taxonomy"].isin(FINANCIAL_TAXONOMIES), "entity_id"])
    by_concept = set()
    if "rev_from_interest" in chosen:
        by_concept |= set(chosen.loc[chosen["rev_from_interest"].fillna(False), "entity_id"])
    if "gnpa_pct" in chosen:
        by_concept |= set(chosen.loc[chosen["gnpa_pct"].notna(), "entity_id"])
    return by_sector | by_taxonomy | by_concept


# --------------------------------------------------------------------------- #
# Assembly
# --------------------------------------------------------------------------- #
def attach_facts(
    price: pd.DataFrame, quarters: pd.DataFrame, ocf: pd.DataFrame, equity: pd.DataFrame,
    debt: pd.DataFrame | None = None,
) -> tuple[pd.DataFrame, dict]:
    """As-of join of quarterly TTM, TTM OCF, equity and (v4) net debt, with staleness limits."""
    q_cols = ["period_end", "ttm_rev", "ttm_rev_prev", "ttm_rev_yoy", "ttm_pat", "ttm_pat_prev",
              "ttm_pat_yoy", "q_pat_yoy", "ttm_op", "ttm_op_prev", "shares"]
    q_cols += [c for c in ("ttm_pat_recurring", "ttm_pat_recurring_prev", "pat_accel", "shares_basis")
               if c in quarters]
    panel = fw.attach_asof(price, monotone_periods(quarters), q_cols)

    # OCF / PAT compares the two on the same TTM window, once both are public.
    same = quarters[["entity_id", "period_end", "ttm_pat", "avail_date"]].rename(
        columns={"ttm_pat": "pat_at_ocf", "avail_date": "pat_avail"}
    )
    ocf = ocf.astype({"period_end": "datetime64[ns]"}).merge(
        same.astype({"period_end": "datetime64[ns]"}), on=["entity_id", "period_end"], how="left"
    )
    eq_cols = ["equity", *(["equity_from_ar"] if "equity_from_ar" in equity else [])]
    sources = [(ocf, ["ttm_ocf", "pat_at_ocf", "pat_avail"], "ocf_period_end"),
               (equity, eq_cols, "equity_period_end")]
    limits = [("period_end", q_cols[1:], MAX_QUARTER_AGE_DAYS),
              ("ocf_period_end", ["ttm_ocf", "pat_at_ocf"], MAX_HALF_YEAR_AGE_DAYS),
              ("equity_period_end", eq_cols, MAX_HALF_YEAR_AGE_DAYS)]
    if debt is not None:
        sources.append((debt, ["net_debt"], "debt_period_end"))
        limits.append(("debt_period_end", ["net_debt"], MAX_HALF_YEAR_AGE_DAYS))
    for frame, cols, period in sources:
        facts = monotone_periods(frame)
        facts[period] = facts["period_end"]
        panel = fw.attach_asof(panel, facts, [*cols, period])

    stale = {}
    for period, cols, limit in limits:
        days_old = (panel["date"] - pd.to_datetime(panel[period])).dt.days
        if period == "equity_period_end" and "equity_from_ar" in panel:
            # F07: AR-sourced equity may be served to 420d; XBRL equity only to 300d.
            from_ar = panel["equity_from_ar"].fillna(False).astype(bool)
            old = (days_old > limit) & ~from_ar | (days_old > MAX_AR_EQUITY_AGE_DAYS)
        else:
            old = days_old > limit
        stale[period] = int(old.fillna(False).sum())
        panel.loc[old.fillna(False), cols] = np.nan
        panel.loc[old.fillna(False), period] = pd.NaT
    if "equity_from_ar" in panel:
        panel["equity_from_ar"] = panel["equity_from_ar"].fillna(False).astype(bool)
    known = pd.to_datetime(panel.pop("pat_avail")) <= panel["date"]
    pat = panel.pop("pat_at_ocf")
    panel["ocf_to_pat"] = (panel["ttm_ocf"] / pat.where(pat > 0)).where(known)
    return panel, stale


def apply_truncated_returns(panel: pd.DataFrame, con, sessions: pd.DatetimeIndex) -> tuple[pd.DataFrame, dict]:
    """F11 (W1 silo A): horizon returns for entities that stop trading before the horizon date.

    ``fw._price_panel_for_entities`` inner-joins the exact horizon session, so an entity that
    exits (delisted, merged, long suspension) weeks before its 6m/12m date gets NULL even
    though its exit return is fully known. Here those rows get the excess return to the
    entity's last traded session instead: tr_close(last)/tr_close(panel date) minus the
    benchmark TRI over the same span, and known_<h> = that last session. A delisting_events
    terminal_tr_close (F40: realised value, 0 for extinguished equity) replaces the last
    traded tr_close as the exit value when present. Rows still trading
    at the horizon (return missing for another reason) and rows whose last trade is the
    panel date itself stay NULL. Returns (panel, {label: rows filled}).
    """
    filled: dict[str, int] = {}
    if panel.empty or not {"tr_close", "entity_id", "date"} <= set(panel.columns):
        return panel, filled
    last = con.execute(
        "SELECT entity_id, max(date) last_date, arg_max(tr_close, date) last_tr "
        "FROM px_daily WHERE tr_close > 0 GROUP BY 1"
    ).df()
    # F40 (T-307): a delisting_events terminal_tr_close (realised value per share in tr terms,
    # 0 where the equity was extinguished for nil, e.g. DHFL) replaces the last traded tr_close
    # as the exit value; NULL terminals keep the F11 last-trade behaviour.
    if con.execute("SELECT 1 FROM information_schema.tables WHERE table_name = 'delisting_events'").fetchone():
        _term = con.execute(
            "SELECT entity_id, terminal_tr_close FROM delisting_events "
            "WHERE terminal_tr_close IS NOT NULL"
        ).df()
        if not _term.empty:
            _term["entity_id"] = _term["entity_id"].astype(str)
            _m = last["entity_id"].astype(str).isin(set(_term["entity_id"]))
            _tmap = dict(zip(_term["entity_id"], _term["terminal_tr_close"]))
            last.loc[_m, "last_tr"] = [float(_tmap[str(e)]) for e in last.loc[_m, "entity_id"]]
    last["last_date"] = pd.to_datetime(last["last_date"])
    tri = con.execute(
        f"SELECT CAST(date AS DATE) date, tri FROM index_tri WHERE index_name = '{fw.BENCHMARK}' "
        "AND tri IS NOT NULL ORDER BY 1"
    ).df()
    if last.empty or tri.empty:
        return panel, filled
    tri = tri.assign(date=pd.to_datetime(tri["date"])).set_index("date")["tri"].sort_index()
    tri = tri[~tri.index.duplicated(keep="last")]
    panel = panel.merge(last, on="entity_id", how="left")
    position = pd.Series(np.arange(len(sessions)), index=sessions)
    at = position.reindex(panel["date"]).to_numpy(dtype=float)
    tri_at = tri.reindex(panel["date"]).ffill().to_numpy(dtype=float)
    tri_last = tri.reindex(panel["last_date"]).ffill().to_numpy(dtype=float)
    have_exit = (panel["last_date"] > panel["date"]).to_numpy() & np.isfinite(last_tr := panel["last_tr"].to_numpy(dtype=float)) \
        & (last_tr >= 0) & np.isfinite(tri_at) & np.isfinite(tri_last) & (tri_at > 0) & (tri_last > 0)
    stock_ret = last_tr / panel["tr_close"].to_numpy(dtype=float) - 1.0
    bm_ret = tri_last / tri_at - 1.0
    truncated = stock_ret - bm_ret
    for label, h in fw.HORIZONS.items():
        col = f"ret_ex_{label}"
        if col not in panel.columns:
            continue
        horizon_date = sessions[np.minimum(np.nan_to_num(at, nan=len(sessions) - 1).astype(int) + h, len(sessions) - 1)].to_numpy()
        # Only when the horizon session exists in the calendar and the entity's last trade is
        # strictly before it: a horizon past the snapshot end stays NULL (unknown, not
        # truncated), and an entity alive at the horizon but missing that session stays NULL.
        take = (have_exit & panel[col].isna().to_numpy() & (at + h < len(sessions))
                & (panel["last_date"].to_numpy() < horizon_date))
        if take.any():
            panel.loc[take, col] = truncated[take]
            known_col = f"known_{label}"
            if known_col in panel.columns:
                panel.loc[take, known_col] = panel.loc[take, "last_date"]
        filled[label] = int(take.sum())
    return panel.drop(columns=["last_date", "last_tr"]), filled


def fill_unknown_sector(panel: pd.DataFrame) -> pd.DataFrame:
    """F25: null/blank/whitespace sectors become "unknown" (never a blank label)."""
    out = panel.copy()
    if "sector" not in out:
        out["sector"] = "unknown"
        return out
    s = out["sector"].astype("string").str.strip()
    out["sector"] = s.where(s.ne("")).fillna("unknown").astype(str)
    return out


def assemble(con, start: str, end: str, workers: int = 1) -> tuple[pd.DataFrame, dict]:
    cal = fw._init_price_tables(con, start, end)
    sessions = pd.DatetimeIndex(cal["date"])
    chosen, meta = load_filings(con, sessions)
    sectors = fw.build_sectors(con)
    financial = financial_entities(chosen, sectors)
    events = con.execute("SELECT entity_id, ex_date, kind, price_factor FROM adj_factor").df()

    # Round 7 (defects 5+8): on a serve-by-construction silo every revision row
    # is served causally -- latest_filing before quarter_series would erase an
    # original emission when a later restatement exists (truncation failure),
    # and re-running quarantine_scale_glitches cannot see the silo quarantine
    # (rev already NULL), so quarantined filings would leak their OCF/equity
    # into half_year_series. bad_files comes from the silo verdicts instead.
    # Old snapshots (no revision_reason / not served) keep the legacy path.
    round7 = bool(meta.get("served_by_construction")) or "revision_reason" in chosen
    if round7:
        last = chosen
        bad_files = _silo_bad_files(chosen, con)
        meta["unit_slip_quarantine"] = {"filings_checked": int(len(chosen)),
                                        "filings_quarantined": int(len(bad_files)),
                                        "served_by_construction": True}
    else:
        last = latest_filing(chosen, ["entity_id", "period_end", "basis"] if "basis" in chosen
                             else ["entity_id", "period_end"])
        last, bad_files, meta["unit_slip_quarantine"] = quarantine_scale_glitches(last)
    filed_all = last.assign(known=last["session_utc"].dt.tz_localize(None).dt.normalize(),
                            shares=last["pu"] / last["fv"].where(last["fv"] > 0))
    # One share-count row per period: prefer a valid pu/fv (either basis), else latest.
    filed = (filed_all.assign(_valid=filed_all["shares"].notna())
             .sort_values(["entity_id", "period_end", "_valid", "known"], kind="mergesort")
             .drop_duplicates(["entity_id", "period_end"], keep="last"))
    # F19: an implausible filed count (shares x PIT close outside the plausible
    # mcap band) is fixed only by same-filing PAT/BasicEPS evidence, else blanked
    # here -- before clean_share_counts can confirm it via GLITCH_CONFIRM.
    px_daily = con.execute(_px_close_query()).df()
    filed, meta["share_sanitise"] = sanitise_filed_shares(filed, px_daily)
    shares, meta["share_counts"] = clean_share_counts(filed[["entity_id", "period_end", "known", "shares"]], events)
    quarters = quarter_series(last, shares, sessions)
    ocf, xbrl_equity, meta["half_year"], debt = half_year_series(con, chosen, bad_files, financial)
    ar_points, meta["ar_equity"] = load_ar_equity(con, sessions, chosen, xbrl_equity)
    equity = pd.concat([xbrl_equity.assign(equity_from_ar=False), ar_points.assign(equity_from_ar=True)],
                       ignore_index=True)
    promoter = load_promoter(con, sessions)
    insider = load_insider(con, sessions)
    price = load_price_panel(con, start, end)

    panel, meta["stale_rows_blanked"] = attach_facts(price, quarters, ocf, equity, debt)
    panel = fw.attach_asof(panel, promoter, ["promoter_chg_1q", "promoter_chg_4q"])
    panel = panel.merge(insider, on=["date", "entity_id"], how="left")
    panel = panel.merge(sectors, on="entity_id", how="left")
    panel = fill_unknown_sector(panel)  # F25: null/blank sector -> "unknown"
    panel["is_financial"] = panel["entity_id"].isin(financial)
    neg_rev = int((panel["ttm_rev"] < 0).sum())  # F19: negative TTM revenue is a unit artefact, never served
    panel.loc[panel["ttm_rev"] < 0, "ttm_rev"] = np.nan
    panel.loc[panel["ttm_rev_prev"] < 0, "ttm_rev_prev"] = np.nan
    meta["negative_ttm_rev_blanked"] = neg_rev

    position = pd.Series(np.arange(len(sessions)), index=sessions)
    at = position.reindex(panel["date"]).to_numpy(dtype=int)
    days = sessions.to_numpy(dtype="datetime64[ns]")
    for label, h in fw.HORIZONS.items():
        panel[f"ret_ex_{label}"] = panel[f"excess_{h}"]
        known = pd.Series(days[np.minimum(at + h, len(days) - 1)], index=panel.index)
        panel[f"known_{label}"] = known.where((at + h < len(days)) & panel[f"excess_{h}"].notna())
    # F11: entities that exited before their horizon date keep the return to exit, not NULL.
    panel, meta["truncated_returns"] = apply_truncated_returns(panel, con, sessions)

    panel = adjust_shares_to_date(panel, events)
    meta["split_bonus_between_period_and_date_rows"] = int(panel["split_between_filing_and_date"].sum())
    meta["rows_share_count_adjusted"] = int((panel["share_adj_factor"].fillna(1.0) != 1.0).sum())
    panel, meta["implausible_mcap_rows_blanked"] = guard_mcap(panel)
    panel, meta["implausible_vs_mcap_blanked"] = guard_vs_mcap(panel)
    panel["insider_net_to_mcap"] = panel["insider_net_3m"] / panel["mcap"]
    panel["op_margin"], panel["op_margin_chg"] = op_margin_series(panel)  # F19: MIN_SCALE_REV gate
    panel.loc[panel["is_financial"], ["op_margin", "op_margin_chg"]] = np.nan  # a bank's expenses are not COGS
    panel["is_exceptional_heavy"] = exceptional_flags(panel)
    panel = derive_ratios(panel)
    panel = fw._entity_pctiles(panel)

    panel = attach_forward(panel, quarters, ocf)
    panel = naive_estimates(panel)
    panel, train_log = expanding_estimates(panel, variants=True, workers=workers)
    panel = derive_forward_valuation(panel)
    meta["fwd_valuation_guard"] = {
        "rows": int(panel["fwd_valuation_guard"].sum()),
        "fwd_ey_over_max": int((panel["est_pat_1y"] / panel["mcap"].where(panel["mcap"] > 0)).abs()
                               .gt(FWD_EY_MAX).sum()),
        "mcap_step_suspect": int(mcap_step_suspect(panel).sum()),
        "split_rows_guarded": int((panel["fwd_valuation_guard"] & panel["split_between_filing_and_date"]
                                   .fillna(False).astype(bool)).sum()),
    }

    meta["ocf_ttm_points"] = len(ocf)
    meta["equity_points"] = {"xbrl": len(xbrl_equity), "annual_report": len(ar_points)}
    meta["training"] = training_summary(train_log)
    meta["accuracy"] = accuracy(panel)
    meta["rev_growth_by_year"] = growth_by_year(panel)
    meta["live_preview_mdape"] = live_preview(panel)
    meta["thin_margin_check"] = thin_margin_check(panel)
    meta["examples"] = examples(panel)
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


ACCURACY_SETS = {
    "rev": {"model": "est_rev_1y", "v2_huber": "_est_rev_v2", "anchor_only": "_est_rev_anchor",
            "v1_ridge": "_est_rev_ridge", "naive": "est_rev_naive"},
    "pat": {"model": "est_pat_1y", "v2_huber": "_est_pat_v2", "v1_ridge": "_est_pat_ridge",
            "huber_reported_base": "_est_pat_rawbase", "v3_no_margin_clip": "_est_pat_noclip",
            "v3_full_model": "_est_pat_v3",
            "naive": "est_pat_naive", "naive_recurring": "_naive_recurring", "trend": "est_pat_trend"},
    "ocf": {"model": "est_ocf_1y", "v1_ridge": "_est_ocf_ridge", "naive": "est_ocf_naive"},
}


def accuracy(panel: pd.DataFrame, until: str = LIVE_FROM) -> dict:
    """Out-of-sample error of each estimate against the realised TTM, same rows for all.

    v4: rows dated before `until` only (the Prove phase; 2026 rows are in live_preview).
    """
    panel = panel[panel["date"] < pd.Timestamp(until)]
    scale = panel["ttm_rev"].where(panel["ttm_rev"] >= MIN_SCALE_REV)
    work = panel.assign(_scale=scale, _naive_recurring=pat_base(panel))
    out = {}
    for name, sets in ACCURACY_SETS.items():
        cols = {label: col for label, col in sets.items() if col in work}
        d = work.dropna(subset=[f"fwd_1y_{name}", "_scale", *cols.values()])
        if d.empty:
            continue
        stats = {"rows": len(d)}
        actual = (d[f"fwd_1y_{name}"] - d[f"ttm_{name}"]) / d["_scale"]
        for label, col in cols.items():
            err = ((d[col] - d[f"fwd_1y_{name}"]) / d["_scale"]).abs()
            stats[label] = {"median_abs_err_over_rev": round(float(err.median()), 4),
                            "mean_abs_err_over_rev_capped_1": round(float(err.clip(upper=1).mean()), 4),
                            "p99_abs_err_over_rev": round(float(err.quantile(0.99)), 4),
                            "median_ape": _median_ape(d[col], d[f"fwd_1y_{name}"])}
            if not label.startswith("naive"):
                predicted = (d[col] - d[f"ttm_{name}"]) / d["_scale"]
                ic = fw.monthly_ic(d.assign(p=predicted, a=actual), "p", "a")
                stats[label]["mean_monthly_rank_ic_of_change"] = round(float(ic.mean()), 4)
        out[name] = stats
    return out


def _median_ape(est: pd.Series, actual: pd.Series) -> float | None:
    """Median |est - actual| / |actual| (forward_backtest stage-1 MdAPE); actual 0 is skipped."""
    ape = ((est - actual).abs() / actual.abs().where(actual.abs() > 1e-6)).dropna()
    return round(float(ape.median()), 4) if len(ape) else None


def growth_by_year(panel: pd.DataFrame) -> dict:
    """Median predicted vs realised 1-year revenue growth per year (the 2020 -> 2021 check)."""
    d = panel.dropna(subset=["fwd_1y_rev", "est_rev_1y", "ttm_rev"])
    d = d[d["ttm_rev"] >= MIN_SCALE_REV]
    out = {}
    for year, g in d.groupby(d["date"].dt.year):
        row = {"rows": int(len(g)), "realised": round(float((g["fwd_1y_rev"] / g["ttm_rev"] - 1).median()), 4),
               "model": round(float((g["est_rev_1y"] / g["ttm_rev"] - 1).median()), 4)}
        for label, col in (("v2_huber", "_est_rev_v2"), ("anchor_only", "_est_rev_anchor"),
                           ("v1_ridge", "_est_rev_ridge")):
            if col in g:
                row[label] = round(float((g[col] / g["ttm_rev"] - 1).median()), 4)
        out[str(year)] = row
    return out


LIVE_SETS = {"rev": ("est_rev_1y", "_est_rev_v2", "_est_rev_ridge", "est_rev_naive"),
             "pat": ("est_pat_1y", "_est_pat_v2", "_est_pat_ridge", "est_pat_naive", "_naive_recurring"),
             "ocf": ("est_ocf_1y", "_est_ocf_ridge", "est_ocf_naive")}


def live_preview(panel: pd.DataFrame, since: str = LIVE_FROM) -> dict:
    """Rows dated from `since` whose target is already realised: median |est - actual| / |actual|.

    Reported only (a preview: few 2026 rows have a realised target); never used to set anything.
    """
    work = panel[panel["date"] >= pd.Timestamp(since)].assign(_naive_recurring=pat_base(panel))
    out = {}
    for name, cols in LIVE_SETS.items():
        cols = [c for c in cols if c in work]
        actual = work[f"fwd_1y_{name}"]
        d = work[actual.abs() > 0].dropna(subset=[f"fwd_1y_{name}", *cols])
        out[name] = {"rows": int(len(d))}
        for col in cols:
            ape = ((d[col] - d[f"fwd_1y_{name}"]) / d[f"fwd_1y_{name}"].abs()).abs()
            out[name][col.lstrip("_")] = round(float(ape.median()), 4) if len(d) else None
    return out


EXAMPLE_ENTITIES = {"RAJESHEXPO": "INE343B", "GEEKAYWIRE": "INE669X", "IRCTC": "INE335Y",
                    "DHARAN": "INE278R", "NDL": "INE875G", "STEELXIND": "INE503B"}
THIN_MARGIN_CHECK = ("INE343B", "2023-10-31")  # RAJESHEXPO: v2 est_pat_1y / realised = 130x (diagnostic only)


def thin_margin_check(panel: pd.DataFrame, entity: str = THIN_MARGIN_CHECK[0],
                      date: str = THIN_MARGIN_CHECK[1]) -> dict:
    """One company-date: trailing and realised PAT against each PAT estimate (no estimator reads this)."""
    g = panel[panel["entity_id"].eq(entity) & panel["date"].eq(pd.Timestamp(date))]
    if g.empty:
        return {"found": False}
    row = g.iloc[0]
    cols = ["ttm_rev", "ttm_pat", "ttm_pat_recurring", "fwd_1y_pat", "est_rev_1y", "est_pat_1y",
            "_est_pat_v2", "_est_pat_noclip", "_est_pat_ridge"]
    out = {"entity_id": entity, "date": date,
           **{c.lstrip("_"): float(f"{row[c]:.4g}") for c in cols if c in row and pd.notna(row[c])}}
    actual = row["fwd_1y_pat"]
    if pd.notna(actual) and actual != 0:
        out["est_over_actual"] = {c.lstrip("_"): round(float(row[c] / actual), 2)
                                  for c in ("est_pat_1y", "_est_pat_v2", "est_pat_naive", "ttm_pat_recurring")
                                  if c in row and pd.notna(row[c])}
    return out


def examples(panel: pd.DataFrame) -> dict:
    cols = ["shares", "mcap", "ttm_rev", "ttm_pat", "ttm_pat_recurring", "equity", "est_pat_1y", "fwd_pe_1y"]
    out = {}
    for symbol, entity in EXAMPLE_ENTITIES.items():
        g = panel[panel["entity_id"].eq(entity)]
        if g.empty:
            continue
        out[symbol] = {
            "rows": int(len(g)),
            "max_ttm_rev_to_mcap": float(f"{(g['ttm_rev'] / g['mcap']).max():.4g}"),
            "max_est_pat_over_ttm_pat": float(f"{(g['est_pat_1y'] / g['ttm_pat'].where(g['ttm_pat'] > 0)).max():.4g}"),
            "share_count_values": int(g["shares"].round(-3).nunique()),
            "last": {c: (float(f"{g[c].iloc[-1]:.4g}") if pd.notna(g[c].iloc[-1]) else None) for c in cols},
        }
    return out


def column_stats(panel: pd.DataFrame) -> dict:
    out = {}
    for col in ("ttm_ocf", "equity", "roe", "ocf_to_pat", "ocf_yield", "fwd_pe_1y", "implied_pat_growth",
                "earnings_yield"):
        values = panel[col].replace([np.inf, -np.inf], np.nan).dropna()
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
        "coverage": {c: round(float(panel[c].notna().mean()), 4) for c in COLUMNS if c not in BOOL_COLUMNS},
        "flag_share": {c: round(float(panel[c].fillna(False).astype(bool).mean()), 4) for c in BOOL_COLUMNS},
        "coverage_by_year": {
            str(y): {"rows": int(len(g)), **{c: round(float(g[c].notna().mean()), 3) for c in key_cols}}
            for y, g in panel.groupby(year)
        },
        "stats": column_stats(panel),
    }


def _shares_consistency(panel: pd.DataFrame, rows: pd.Series) -> dict:
    """For flagged rows: implied shares (mcap / close) vs the company's next unflagged month-end."""
    d = panel.sort_values(["entity_id", "date"])
    implied = (d["mcap"] / d["close"]).where(~d["split_between_filing_and_date"].astype(bool))
    nxt = implied.groupby(d["entity_id"], sort=False).transform(lambda s: s.bfill(limit=6))
    sel = rows.reindex(d.index).fillna(False).astype(bool)
    ratio = (d["mcap"] / d["close"] / nxt)[sel].dropna()
    return {"rows_with_reference": int(len(ratio)),
            "within_25pct_of_next_clean_count": round(float(((ratio > 0.8) & (ratio < 1.25)).mean()), 4)
            if len(ratio) else None}


def compare_v1(panel: pd.DataFrame, v1_dir: Path) -> dict:
    """v1 -> current table: coverage, roe, ttm_ocf, split rows and estimate accuracy (v1 read-only)."""
    v1_path, v1_summary = v1_dir / "forward_panel.parquet", v1_dir / "store_summary.json"
    if not v1_path.exists():
        return {"v1": "not found"}
    v1 = pd.read_parquet(v1_path)
    s1 = json.loads(v1_summary.read_text(encoding="utf-8")) if v1_summary.exists() else {}
    cols = ["ttm_rev", "ttm_pat", "ttm_ocf", "equity", "roe", "mcap", "earnings_yield", "ocf_yield",
            "est_rev_1y", "est_pat_1y", "est_ocf_1y", "fwd_pe_1y", "fwd_ey_1y"]
    out = {"rows": {"v1": len(v1), VERSION: len(panel)},
           "coverage": {c: {"v1": round(float(v1[c].notna().mean()), 4),
                            VERSION: round(float(panel[c].notna().mean()), 4)} for c in cols}}
    for c in ("roe", "ttm_ocf", "earnings_yield", "fwd_pe_1y", "implied_pat_growth"):
        q1, q2 = v1[c].replace([np.inf, -np.inf], np.nan).dropna(), panel[c].replace([np.inf, -np.inf], np.nan).dropna()
        out[c] = {v: {"rows": int(len(q)), **{f"p{int(k * 100):02d}": float(f"{x:.4g}")
                                              for k, x in q.quantile([0.01, 0.5, 0.99]).items()}}
                  for v, q in (("v1", q1), (VERSION, q2))}
    keys = ["entity_id", "date"]
    both = v1[[*keys, "mcap", "close"]].merge(
        panel[[*keys, "mcap", "close", "split_between_filing_and_date"]], on=keys, suffixes=("_v1", "_v2"))
    flagged = both[both["split_between_filing_and_date"].astype(bool)]
    out["split_rows"] = {
        "flagged_rows_current": int(panel["split_between_filing_and_date"].sum()),
        "flagged_rows_v1": s1.get("build", {}).get("split_bonus_between_period_and_date_rows"),
        "flagged_rows_whose_mcap_changed": int(((flagged["mcap_v2"] / flagged["mcap_v1"] - 1).abs() > 0.01).sum()),
        "current_consistency": _shares_consistency(panel, panel["split_between_filing_and_date"].astype(bool)),
    }
    v1_flag = panel[keys].merge(v1[keys].assign(_v1=1), on=keys, how="left")["_v1"].notna()
    v1_like = panel.assign(mcap=panel[keys].merge(v1[[*keys, "mcap"]], on=keys, how="left")["mcap"].to_numpy())
    out["split_rows"]["v1_consistency_same_rows"] = _shares_consistency(
        v1_like.assign(split_between_filing_and_date=panel["split_between_filing_and_date"]),
        panel["split_between_filing_and_date"].astype(bool) & v1_flag.to_numpy())
    out["accuracy_v1_build"] = s1.get("build", {}).get("accuracy")
    return out


def compare_builds(panel: pd.DataFrame, prior: dict[str, Path]) -> dict:
    """Stored est_*_1y of earlier builds (read only) against this build's on the same rows.

    Rows: this build's realised targets and revenue scale, where every build has an estimate.
    Per target, on Prove rows (dated before LIVE_FROM; v4): median |error| / trailing revenue,
    capped mean, MdAPE against the realised value, monthly rank IC of the predicted change; for
    revenue also the median predicted vs realised growth per year; plus the live-preview MdAPE
    (rows from LIVE_FROM, reported only) and the thin-margin check row.
    """
    keys = ["entity_id", "date"]
    est_cols = ["est_rev_1y", "est_pat_1y", "est_ocf_1y"]
    work = panel.copy()
    labels = [VERSION]
    for label, folder in prior.items():
        path = Path(folder) / "forward_panel.parquet"
        if not path.exists():
            continue
        old = pd.read_parquet(path, columns=[*keys, *est_cols])
        old["entity_id"] = old["entity_id"].astype(str)
        old = old.rename(columns={c: f"{c}__{label}" for c in est_cols})
        work = work.merge(old, on=keys, how="left")
        labels.insert(len(labels) - 1, label)
    for c in est_cols:
        work[f"{c}__{VERSION}"] = work[c]
    scale = work["ttm_rev"].where(work["ttm_rev"] >= MIN_SCALE_REV)
    out = {"builds": labels}
    for name in ("rev", "pat", "ocf"):
        cols = {label: f"est_{name}_1y__{label}" for label in labels}
        every = work.assign(_scale=scale).dropna(subset=[f"fwd_1y_{name}", f"ttm_{name}", "_scale", *cols.values()])
        d = every[every["date"] < pd.Timestamp(LIVE_FROM)]
        stats = {"rows": int(len(d)), "phase": "prove"}
        actual = (d[f"fwd_1y_{name}"] - d[f"ttm_{name}"]) / d["_scale"]
        for label, col in cols.items():
            err = ((d[col] - d[f"fwd_1y_{name}"]) / d["_scale"]).abs()
            ic = fw.monthly_ic(d.assign(p=(d[col] - d[f"ttm_{name}"]) / d["_scale"], a=actual), "p", "a")
            stats[label] = {"median_abs_err_over_rev": round(float(err.median()), 4),
                            "mean_abs_err_over_rev_capped_1": round(float(err.clip(upper=1).mean()), 4),
                            "median_ape": _median_ape(d[col], d[f"fwd_1y_{name}"]),
                            "mean_monthly_rank_ic_of_change": round(float(ic.mean()), 4)}
        naive = d[f"ttm_{name}"] if name != "pat" else pat_base(d)
        stats["naive" if name != "pat" else "naive_recurring"] = {
            "median_abs_err_over_rev": round(float(((naive - d[f"fwd_1y_{name}"]) / d["_scale"]).abs().median()), 4),
            "median_ape": _median_ape(naive, d[f"fwd_1y_{name}"])}
        live = every[every["date"] >= pd.Timestamp(LIVE_FROM)]
        live = live[live[f"fwd_1y_{name}"].abs() > 0]
        stats["live_mdape"] = {"rows": int(len(live)), **{
            label: (round(float(((live[col] - live[f"fwd_1y_{name}"]) / live[f"fwd_1y_{name}"].abs()).abs().median()), 4)
                    if len(live) else None) for label, col in cols.items()}}
        if name == "rev":
            years = {}
            for year in (2021, 2022, 2023, 2024, 2025):
                g = d[d["date"].dt.year == year]
                if len(g):
                    years[str(year)] = {"rows": int(len(g)),
                                        "realised": round(float((g["fwd_1y_rev"] / g["ttm_rev"] - 1).median()), 4),
                                        **{label: round(float((g[col] / g["ttm_rev"] - 1).median()), 4)
                                           for label, col in cols.items()}}
            stats["median_growth_by_year"] = years
        out[name] = stats
    entity, date = THIN_MARGIN_CHECK
    row = work[work["entity_id"].eq(entity) & work["date"].eq(pd.Timestamp(date))]
    if len(row) and pd.notna(row["fwd_1y_pat"].iloc[0]) and row["fwd_1y_pat"].iloc[0] != 0:
        actual = row["fwd_1y_pat"].iloc[0]
        out["thin_margin_check"] = {"entity_id": entity, "date": date, "fwd_1y_pat": float(f"{actual:.4g}"), **{
            label: {"est_pat_1y": float(f"{row[f'est_pat_1y__{label}'].iloc[0]:.4g}"),
                    "est_over_actual": round(float(row[f"est_pat_1y__{label}"].iloc[0] / actual), 2)}
            for label in labels if pd.notna(row[f"est_pat_1y__{label}"].iloc[0])}}
    return out


IC_TARGETS = {"ret_ex_6m": 5, "ret_ex_12m": 11}  # target -> Newey-West lags (monthly rows, overlapping returns)
IC_FACTORS = ("fwd_pe_1y", "fwd_ey_1y", "fwd_ocf_yield_1y", "implied_pat_growth", "earnings_yield",
              "earnings_yield_recurring", "fwd_p_sales_1y", "fwd_ev_ebitda_1y", "fwd_ebitda_ev_1y", "pat_margin_est",
              "pat_accel", "fwd_ey_1y_secz", "fwd_value_rank", "value_mom_rank", "mom_12_1")
IC_PRIOR_FACTORS = ("fwd_pe_1y", "fwd_ey_1y", "fwd_ocf_yield_1y", "implied_pat_growth")
IC_MIN_NAMES = 20


def newey_west_t(series: pd.Series, lags: int) -> float | None:
    """t-statistic of the mean with a Bartlett-kernel Newey-West variance."""
    x = series.dropna().to_numpy(dtype=float)
    n = len(x)
    if n < 3:
        return None
    e = x - x.mean()
    var = float(e @ e) / n
    for lag in range(1, min(lags, n - 1) + 1):
        var += 2.0 * (1.0 - lag / (lags + 1.0)) * float(e[lag:] @ e[:-lag]) / n
    return round(float(x.mean() / np.sqrt(var / n)), 3) if var > 0 else None


def _ic_stats(frame: pd.DataFrame, factor: str, target: str) -> dict:
    d = frame[["date", factor, target]].replace([np.inf, -np.inf], np.nan).dropna()
    counts = d.groupby("date")[factor].transform("size")
    ic = fw.monthly_ic(d[counts >= IC_MIN_NAMES], factor, target).dropna()
    return {"months": int(len(ic)), "mean_names": round(float(counts.groupby(d["date"]).first().mean()), 1)
            if len(d) else 0, "mean_ic": round(float(ic.mean()), 4) if len(ic) else None,
            "nw_t": newey_west_t(ic, IC_TARGETS[target])}


def prove_return_ic(panel: pd.DataFrame, prior: dict[str, Path] | None = None) -> dict:
    """Monthly Spearman IC of each valuation factor against the forward excess return, Prove only.

    Rows dated PROVE_FROM <= date < LIVE_FROM; a month needs IC_MIN_NAMES names. Slices: all rows
    and non-financials. Earlier builds' stored fwd_* columns (read only) are scored against this
    build's returns, on their own rows and on the rows both builds hold ("common rows").
    Signs: a P/E or EV/EBITDA IC is expected to be negative (cheap = high return).
    """
    keys = ["entity_id", "date"]
    prove = (panel["date"] >= pd.Timestamp(PROVE_FROM)) & (panel["date"] < pd.Timestamp(LIVE_FROM))
    work = panel.loc[prove, [*keys, "is_financial", *IC_TARGETS, *[f for f in IC_FACTORS if f in panel]]].copy()
    labels = {f: f for f in IC_FACTORS if f in work}
    for label, folder in (prior or {}).items():
        path = Path(folder) / "forward_panel.parquet"
        if not path.exists():
            continue
        old = pd.read_parquet(path, columns=[*keys, *IC_PRIOR_FACTORS])
        old["entity_id"] = old["entity_id"].astype(str)
        old = old.rename(columns={f: f"{label}:{f}" for f in IC_PRIOR_FACTORS})
        work = work.merge(old, on=keys, how="left")
        labels.update({f"{label}:{f}": f"{label}:{f}" for f in IC_PRIOR_FACTORS})
    fin = work["is_financial"].fillna(False).astype(bool)
    out: dict = {"phase": "prove", "from": PROVE_FROM, "before": LIVE_FROM, "rows": int(len(work))}
    for slice_name, frame in (("all", work), ("non_financial", work[~fin])):
        out[slice_name] = {target: {name: _ic_stats(frame, col, target) for name, col in labels.items()}
                           for target in IC_TARGETS}
    common = {}
    for label in (prior or {}):
        for f in ("fwd_pe_1y", "fwd_ey_1y"):
            old_col = f"{label}:{f}"
            if old_col not in work:
                continue
            both = work.dropna(subset=[f, old_col])
            common[f"{label}_vs_{VERSION}:{f}"] = {
                target: {"rows": int(len(both)), label: _ic_stats(both, old_col, target)["mean_ic"],
                         VERSION: _ic_stats(both, f, target)["mean_ic"]} for target in IC_TARGETS}
    out["common_rows"] = common
    return out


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
        elif col in BOOL_COLUMNS:
            out[col] = out[col].fillna(False).astype(bool)
            fields.append(pa.field(col, pa.bool_()))
        else:
            out[col] = pd.to_numeric(out[col], errors="coerce").replace([np.inf, -np.inf], np.nan).astype("float64")
            fields.append(pa.field(col, pa.float64()))
    table = pa.Table.from_pandas(out, schema=pa.schema(fields), preserve_index=False)
    tmp = path.with_suffix(".parquet.tmp")
    pq.write_table(table, tmp)
    os.replace(tmp, path)


def build(snapshot: Path, out_dir: Path, start: str = PANEL_START, end: str = PANEL_END,
          v1_dir: Path | None = None, v2_dir: Path | None = None, workers: int = 1,
          v3_dir: Path | None = None) -> dict:
    began = time.time()
    process = psutil.Process()
    written_before = process.io_counters().write_bytes
    out_dir.mkdir(parents=True, exist_ok=True)
    con = fw.connect(snapshot, memory_limit="2GB", threads=2)
    try:
        spill = (out_dir / "tmp").as_posix()
        con.execute(f"SET temp_directory='{spill}'")  # never spill next to the snapshot
        panel, meta = assemble(con, start, end, workers)
    finally:
        con.close()
    parquet = out_dir / "forward_panel.parquet"
    write_panel(panel, parquet)
    summary = {"snapshot": snapshot.name, "version": VERSION, "build": meta, **summarise(panel)}
    if v1_dir is not None:
        summary[f"v1_vs_{VERSION}"] = compare_v1(panel, v1_dir)
    prior = {label: folder for label, folder in (("v1", v1_dir), ("v2", v2_dir), ("v3", v3_dir))
             if folder is not None}
    if prior:
        summary["estimator_builds"] = compare_builds(panel, prior)
    summary["prove_return_ic"] = prove_return_ic(panel, prior)
    memory = process.memory_info()
    summary["run"] = {
        "seconds": round(time.time() - began, 1),
        "workers": workers,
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
    parser.add_argument("--v1-dir", type=Path, help="v1 output folder for the comparison (read only)")
    parser.add_argument("--v2-dir", type=Path, help="v2 output folder for the estimator comparison (read only)")
    parser.add_argument("--v3-dir", type=Path, help="v3 output folder for the estimator and IC comparison (read only)")
    parser.add_argument("--workers", type=int, default=1,
                        help="processes for the expanding-window fits (default 1 = in-process; results identical)")
    args = parser.parse_args(argv)
    if args.workers < 1:
        parser.error("--workers must be >= 1")
    for label, folder in (("v1", args.v1_dir), ("v2", args.v2_dir), ("v3", args.v3_dir)):
        if folder is not None and folder.resolve() == args.out.resolve():
            parser.error(f"--out must not be the {label} folder")
    summary = build(args.snapshot or default_snapshot(), args.out, args.start, args.end, args.v1_dir, args.v2_dir,
                    args.workers, args.v3_dir)
    brief = {k: summary[k] for k in ("rows", "entities", "month_ends", "first_date", "last_date", "stats", "run")}
    print(json.dumps({**brief, "build": summary["build"]}, indent=1, default=str))


if __name__ == "__main__":
    main()
