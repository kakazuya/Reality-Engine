"""serve_clean: serve-by-construction cleaning of filed result lines (W1 silo B, T-270 round 8).

Why this module exists. Rounds 1-6 kept the cleaned values in side columns
(``*_clean``, ``*_valid_from_utc``) and every consumer had to remember to read
and gate on them; seven independent checks each found a different consumer or
line that did not (the last one ten). The leak class is removed here instead:

* The STANDARD column names (RevenueFromOperations, ProfitLossForPeriod,
  InterestEarned, Expenses, FinanceCosts, ... and the results_facts ``value``)
  hold exactly the SERVED value: the filed value, or NULL when it is
  quarantined (not yet valid, expired, unit-suspect).
* The filed value moves to the parallel ``<column>_raw`` (audit trail; never
  read by a consumer, a lint test enforces it).
* A confirmed genuine level shift is accepted from the confirming filing's
  known_at by an extra REVISION ROW (same entity / period / basis,
  ``revision_reason='value_accepted'``, ``known_at_utc`` = the confirming
  filing's known_at, ``src_row`` = the original filing). The original row keeps
  the line NULL as at its own known_at. The existing bitemporal as-of logic
  (latest filing per period with known_at <= t) then serves the value only from
  that date, with no consumer change.
* Every revision row of a period is judged as its own known_at event, so a
  superseded original is never served raw.

Judging is causal and per line (only data public at the row's known_at):
no rescale ever, quarantine not modify, expiry after SCALE_PENDING_MAX_LATER
later-known values of the line or SCALE_PENDING_MAX_NS, confirmation by a later
agreeing value within SCALE_CONFIRM_TOL_DECADES, genuine persistent shifts
untouched. A filing in which at least SCALE_UNIT_MIN_LINES evidence lines share
one unit factor (10^3 / 10^5 / 10^7 within SCALE_UNIT_TOL_DECADES) is
unit-suspect and ALL its money lines are quarantined forever.

``serve_clean(results_frame) -> (served_frame, quarantine_log)`` is pure
pandas/numpy, unit-testable without a database. ``serve_clean_full`` also
judges the EAV money facts (OCF, equity, borrowings, exceptional items, ...)
passed as a long frame and returns their served form.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

GLITCH_DECADE_TOL = 0.3
SCALE_CONFIRM_TOL_DECADES = 0.5  # agreeing values within this (about 3.2x)
SCALE_CONFIRM_N = 2  # values at the new level needed to confirm it (suspect + confirmer)
SCALE_REF_WINDOW = 3  # median of the last 3 accepted values
SCALE_UNIT_DECADES = (3, 5, 7)  # abs decade factors that are currency-style units
SCALE_UNIT_TOL_DECADES = 0.15
SCALE_UNIT_MIN_LINES = 3  # evidence lines (incl. the judged one) sharing one unit factor
SCALE_PENDING_MAX_LATER = 2  # later-known judged values within which a pending suspect must confirm
SCALE_PENDING_MAX_NS = int(200 * 86400 * 1e9)  # ... or within 200 days of its own known_at
SCOPE_BOUND = 25.0  # exceptional lines: |value| above 25x the filing's own PAT scale is suspect (rev/expense fallback only when PAT absent)
TINY_REF_MIN = 5e5  # B_check_8 D1: refs below a line's min_ref are still judged once ref >= Rs 5 lakh; below that unjudgeable (INE065J tiny base Rs 2.5e5 untouched)
COUPLE_STEP_MIN = 2.0  # B_check_8 D1: same-filing line moving >=2 decades same direction as a suspect evidence line is suspect too
RECURRING_PAT_BOUND = 10.0  # B_check_8 D9: |nonrecurring| above 10x max(|PAT|, Rs 1e6) nulls ProfitLossRecurring

NAT = np.iinfo(np.int64).min  # time unknown
NEVER = np.iinfo(np.int64).max  # never served

QUARANTINE_REASONS = ("scale_suspect_unconfirmed", "scale_suspect_unit_slip", "unconfirmed_expired",
                      "unit_suspect_filing", "abs_bound", "unplaceable")

# name -> spec. cols are the governed results_key columns (all follow the line's verdict).
# ``ytd`` names the year-to-date column judged jointly with the quarter value (quarter equivalent).
_L = lambda cols, min_ref, evidence=False, scoped=False, ytd=None, bound=None: dict(  # noqa: E731
    cols=list(cols), min_ref=min_ref, evidence=evidence, scoped=scoped, ytd=ytd, bound=bound)
RK_LINES: dict[str, dict] = {
    "rev": _L(["RevenueFromOperations", "ytd_RevenueFromOperations"], 1e7, True, ytd="ytd_RevenueFromOperations"),
    "pat": _L(["ProfitLossForPeriod", "ytd_ProfitLossForPeriod"], 1e6, True, ytd="ytd_ProfitLossForPeriod"),
    "patp": _L(["ProfitOrLossAttributableToOwnersOfParent"], 1e6),
    "interest": _L(["InterestEarned"], 1e7, True),
    "expense": _L(["Expenses"], 1e6, True),
    "dep": _L(["DepreciationDepletionAndAmortisationExpense"], 1e5, True),
    "fin_cost": _L(["FinanceCosts"], 1e6, True),
    "exc": _L(["ExceptionalItemsBeforeTax"], 1e6, scoped=True),
    "income": _L(["Income"], 1e7),
    "other_income": _L(["OtherIncome"], 1e6),
    "cogs": _L(["CostOfMaterialsConsumed"], 1e6),
    "emp": _L(["EmployeeBenefitExpense"], 1e6),
    "pbet": _L(["ProfitBeforeExceptionalItemsAndTax"], 1e6),
    "pbt": _L(["ProfitBeforeTax"], 1e6),
    "tax": _L(["TaxExpense"], 1e6),
    "int_exp": _L(["InterestExpended"], 1e6),
    "op_bank": _L(["OperatingProfitBeforeProvisionAndContingencies"], 1e6),
    "prov": _L(["ProvisionsOtherThanTaxAndContingencies"], 1e6),
    "gnpa": _L(["GrossNonPerformingAssets"], 1e6),
    "nnpa": _L(["NetNonPerformingAssets"], 1e6),
    "pu": _L(["PaidUpValueOfEquityShareCapital"], 1e6, bound=lambda v: v <= 0),
    "fv": _L(["FaceValueOfEquityShareCapital"], 0.5, bound=lambda v: (v > 1000) | (v <= 0) | ((v > 0) & (v < 0.5))),
    "eps_b": _L(["BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations"], 1.0,
                bound=lambda v: np.abs(v) > 10000),
    "eps_d": _L(["DilutedEarningsLossPerShareFromContinuingAndDiscontinuedOperations"], 1.0,
                bound=lambda v: np.abs(v) > 10000),
}
# Lines used jointly in one derived figure are served jointly: a quarantined component
# quarantines the whole group of that filing (op profit = revenue - (expense - fin - dep)).
COUPLED_GROUPS = (("expense", "fin_cost", "dep"),)

# Money facts judged from the EAV table (file, concept, context, value). Every context that
# occurs is its own line. (min_ref, evidence, scoped)
FACT_CONCEPTS: dict[str, tuple[float, bool, bool]] = {
    "CashFlowsFromUsedInOperatingActivities": (1e6, True, False),
    "Equity": (1e6, True, False),
    "EquityAttributableToOwnersOfParent": (1e6, True, False),
    "ShareholdersFunds": (1e6, True, False),
    "BorrowingsCurrent": (1e6, True, False),
    "BorrowingsNoncurrent": (1e6, True, False),
    "ShortTermBorrowings": (1e6, True, False),
    "LongTermBorrowings": (1e6, True, False),
    "CashAndCashEquivalents": (1e6, False, False),
    "ProfitLossFromDiscontinuedOperationsAfterTax": (1e6, False, True),
    "ExceptionalItems": (1e6, False, True),
    "ExtraordinaryItems": (1e6, False, True),
    "ExceptionalItemsBeforeTax": (1e6, False, True),
}
FACT_UNITS_OK = ("INR",)  # plus NULL


def fact_line(concept: str, context: str) -> str:
    return f"f|{concept}|{context}"


def _scale_suspect(v_abs: float, ref: float, min_ref: float):
    """(step_decades, round_k, suspect) for one value vs its reference, or None if not judgeable.

    B_check_8 D1 residual: a reference below ``min_ref`` was unjudgeable, so
    x1000 slips on tiny bases (rev refs Rs 1.2e6-6.5e6 < 1e7) served raw.
    Once the reference exists and reaches TINY_REF_MIN (Rs 5e5) the same
    suspect criteria apply (step >=2.5 decades, or >=1.5 decade-aligned);
    this covers decade-aligned unit factors (k in SCALE_UNIT_DECADES within
    SCALE_UNIT_TOL_DECADES are a subset) and volatile steps (e.g. 2.29 /
    3.91 decades in the harness) alike. Below Rs 5e5 the line stays
    unjudgeable -- INE065J's Rs 2.5e5 tiny quarters followed by a genuine
    Rs 2.6e8 jump must stay untouched. Step/k are returned (suspect=False)
    for unjudgeable-but-existent references so same-filing coupling can use
    the direction/magnitude.
    """
    if not np.isfinite(v_abs) or v_abs == 0 or not np.isfinite(ref) or ref <= 0:
        return None
    step = float(np.log10(v_abs / ref))
    k = int(round(step))
    effective_min = min(min_ref, TINY_REF_MIN)
    if ref < effective_min:
        return step, k, False
    suspect = abs(step) >= 2.5 or (abs(step) >= 1.5 and abs(step - k) <= GLITCH_DECADE_TOL)
    return step, k, suspect


def _quarter_equivalent(value: pd.Series, ytd: pd.Series | None, period_end: pd.Series, fy_start: pd.Series | None) -> np.ndarray:
    """Quarter value, else the year-to-date value divided by the quarters it spans."""
    v = pd.to_numeric(value, errors="coerce")
    if ytd is None:
        return v.to_numpy(dtype=float)
    y = pd.to_numeric(ytd, errors="coerce")
    if fy_start is None:
        return v.fillna(y).to_numpy(dtype=float)
    q = ((pd.to_datetime(period_end, errors="coerce") - pd.to_datetime(fy_start, errors="coerce")).dt.days / 91.3).round().clip(lower=1)
    return v.fillna(y / q).to_numpy(dtype=float)


def judge_lines(series: np.ndarray, known_ns: np.ndarray, period_ns: np.ndarray,
                V: dict[str, np.ndarray], min_ref: dict[str, float], evidence: set[str],
                scoped: set[str]) -> dict:
    """Causal per-line judgement. ``series`` is a group code per row (entity|basis).

    Returns dicts keyed by line: served_from (int64 ns; NEVER = quarantined, a time = the
    first instant the raw value may be served), reason, factor; and ``slip`` (unit factor k of
    unit-suspect filings, 0 otherwise). Rows are processed in known_at order per series.
    """
    n = len(series)
    series = np.array([str(s) for s in series], dtype=object)  # lexsort keys must be one type
    names = list(V)
    L = len(names)
    nz = np.zeros((n, L), dtype=bool)
    for a, ln in enumerate(names):
        v = V[ln]
        nz[:, a] = np.isfinite(v) & (v != 0)
    served_from = {ln: np.full(n, NEVER, dtype=np.int64) for ln in names}
    reason = {ln: np.full(n, "", dtype=object) for ln in names}
    factor = {ln: np.full(n, np.nan) for ln in names}
    slip = np.zeros(n, dtype=np.int64)

    def _ref_at(hist, t_ns):
        vals = [a for (kn, vf, a) in hist
                if (kn == NAT or t_ns == NAT or kn <= t_ns) and (vf == NAT or t_ns == NAT or vf <= t_ns)]
        return float(np.median(vals[-SCALE_REF_WINDOW:])) if vals else np.nan

    order = np.lexsort((period_ns, known_ns, series))
    # Known order within each series (never period order); NaT-known rows sort first via NAT=min.
    bounds = np.flatnonzero(np.r_[True, series[order][1:] != series[order][:-1], True])
    for b0, b1 in zip(bounds[:-1], bounds[1:]):
        idxs = order[b0:b1]
        hist = {ln: [] for ln in names}
        pending = {ln: [] for ln in names}

        def _agrees(ln, pend_idx, v_abs):
            last = V[ln][pend_idx]
            return bool(np.isfinite(last) and last != 0 and np.isfinite(v_abs) and v_abs > 0
                        and abs(np.log10(v_abs / abs(last))) < SCALE_CONFIRM_TOL_DECADES)

        def _expire(ln, cl):
            for j in cl["rows"]:
                reason[ln][j] = "unconfirmed_expired"
                served_from[ln][j] = NEVER

        def _too_old(cl, t_ns):
            return t_ns != NAT and cl["first_ns"] != NAT and (t_ns - cl["first_ns"]) > SCALE_PENDING_MAX_NS

        def _miss(ln, cl):
            cl["misses"] += 1
            if cl["misses"] >= SCALE_PENDING_MAX_LATER:
                _expire(ln, cl)
                return False
            return True

        for i in idxs:
            t_ns = int(known_ns[i])
            act = np.flatnonzero(nz[i])
            if t_ns == NAT:
                continue  # unplaceable: the caller quarantines it
            info = {}
            for a in act:
                ln = names[a]
                v = V[ln][i]
                ref = _ref_at(hist[ln], t_ns)
                got = _scale_suspect(abs(v), ref, min_ref[ln])
                info[ln] = (v, ref, 0.0, 0, False) if got is None else (v, ref, got[0], got[1], got[2])
            # Exceptional-type lines: also suspect when out of proportion with the filing's own scale.
            # B_check_8 D9 residual: bound against PAT scale specifically (a
            # x1e5 exceptional slip can hide under a revenue-scale bound:
            # INE732S exc -5.1e9 vs PAT 3.9e7 served under a 25x Rs 1e9 rev
            # bound). Rev/expense scale is only the fallback when no PAT
            # (current or reference) exists on the filing.
            if scoped:
                sc = [abs(V[x][i]) for x in ("pat", "patp") if x in V and np.isfinite(V[x][i])]
                sc += [info[x][1] for x in ("pat",) if x in info and np.isfinite(info[x][1])]
                if not sc:
                    sc = [abs(V[x][i]) for x in ("rev", "expense") if x in V and np.isfinite(V[x][i])]
                    sc += [info[x][1] for x in ("rev", "pat") if x in info and np.isfinite(info[x][1])]
                scale = max(sc) if sc else np.nan
                for ln in list(info):
                    if ln in scoped and np.isfinite(scale) and scale > 0 and abs(info[ln][0]) > SCOPE_BOUND * scale:
                        v, ref, step, k, susp = info[ln]
                        st = float(np.log10(abs(v) / scale))
                        info[ln] = (v, scale, st, int(round(st)), True)
            # B_check_8 D1 residual (same-filing coupling): a PAT slip whose
            # step vs its own reference lands at 2.44-2.47 decades (filed
            # value already off-reference, so x1000 is not decade-aligned)
            # escaped the per-line test while same-filing revenue at step
            # ~3 was quarantined (INE07T2/INE293B/INE343D). When an evidence
            # line on this filing is suspect at >=2.5 decades or at a unit
            # factor, any other line moving >=COUPLE_STEP_MIN decades in the
            # same direction is suspect too (pending confirmation applies
            # as usual; per-line independence for non-coupled lines holds).
            _triggers = [inf[2] for ln2, inf in info.items()
                         if ln2 in evidence and inf[4] and np.isfinite(inf[2])
                         and (abs(inf[2]) >= 2.5
                              or (abs(inf[3]) in SCALE_UNIT_DECADES
                                  and abs(inf[2] - inf[3]) <= SCALE_UNIT_TOL_DECADES))]
            if _triggers:
                for ln2, (v, ref, step, k, susp) in list(info.items()):
                    if susp or not np.isfinite(step) or abs(step) < COUPLE_STEP_MIN:
                        continue
                    if any(step * t > 0 for t in _triggers):
                        info[ln2] = (v, ref, step, k, True)
            slip_k = 0
            for ln, inf in info.items():
                if inf[4] and ln in evidence:
                    k = inf[3]
                    if abs(k) in SCALE_UNIT_DECADES and abs(inf[2] - k) <= SCALE_UNIT_TOL_DECADES:
                        cnt = sum(1 for l2, o in info.items()
                                  if l2 in evidence and o[4] and o[3] == k and abs(o[2] - k) <= SCALE_UNIT_TOL_DECADES)
                        if cnt >= SCALE_UNIT_MIN_LINES:
                            slip_k = k
                            break
            if slip_k:
                slip[i] = slip_k
                for ln, (v, ref, step, k, susp) in info.items():
                    shared = susp and k == slip_k and abs(step - slip_k) <= SCALE_UNIT_TOL_DECADES
                    reason[ln][i] = "scale_suspect_unit_slip" if shared else "unit_suspect_filing"
                    served_from[ln][i] = NEVER
                    if susp and np.isfinite(step):
                        factor[ln][i] = float(10.0 ** step)
                continue  # never in history or pending; confirms and clears nothing
            for ln, (v, ref, step, k, susp) in info.items():
                if susp and np.isfinite(step):
                    factor[ln][i] = float(10.0 ** step)
                if not susp:
                    still = []
                    for cl in pending[ln]:
                        if _too_old(cl, t_ns):
                            _expire(ln, cl)
                        elif _agrees(ln, cl["rows"][-1], abs(v)):
                            for j in cl["rows"]:
                                vf_j = max(int(known_ns[j]), t_ns)
                                served_from[ln][j] = vf_j
                                reason[ln][j] = "confirmed_new_level"
                                hist[ln].append((int(known_ns[j]), vf_j, abs(V[ln][j])))
                        elif _miss(ln, cl):
                            still.append(cl)
                    pending[ln] = still
                    served_from[ln][i] = t_ns
                    reason[ln][i] = "accepted"
                    hist[ln].append((t_ns, t_ns, abs(v)))
                    continue
                live = []
                for cl in pending[ln]:
                    if _too_old(cl, t_ns):
                        _expire(ln, cl)
                    else:
                        live.append(cl)
                pending[ln] = live
                joined = None
                for cl in live:
                    if _agrees(ln, cl["rows"][-1], abs(v)):
                        joined = cl
                        break
                rest = []
                for cl in live:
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
                        served_from[ln][j] = vf_j
                        reason[ln][j] = "confirmed_new_level"
                        hist[ln].append((int(known_ns[j]), vf_j, abs(V[ln][j])))
                else:
                    rest.append(joined)
                pending[ln] = rest
    for a, ln in enumerate(names):
        left = nz[:, a] & (reason[ln] == "")
        reason[ln][left] = "scale_suspect_unconfirmed"
        # NaN / zero values are served as filed (a zero is not a slip): from their own known_at.
        free = ~nz[:, a]
        served_from[ln][free] = known_ns[free]
    return {"served_from": served_from, "reason": reason, "factor": factor, "slip": slip, "names": names}


def _line_value_arrays(d: pd.DataFrame, lines: dict[str, dict]) -> dict[str, np.ndarray]:
    V = {}
    fy = d["fy_start"] if "fy_start" in d else None
    for ln, spec in lines.items():
        cols = [c for c in spec["cols"] if c in d]
        if not cols:
            continue
        main = spec["cols"][0]
        if main not in d:
            continue
        if spec.get("ytd") and spec["ytd"] in d:
            V[ln] = _quarter_equivalent(d[main], d[spec["ytd"]], d["period_end"], fy)
        else:
            V[ln] = pd.to_numeric(d[main], errors="coerce").to_numpy(dtype=float)
    return V


def serve_clean(results: pd.DataFrame, lines: dict[str, dict] | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(served_frame, quarantine_log) for a results frame (see the module docstring)."""
    served, log, _ = serve_clean_full(results, None, lines)
    return served, log


_REC_PARTS = {  # suffix -> (pat column, disc, excbt, exc, extra) fact lines / rk line
    "q": ("ProfitLossForPeriod", "ProfitLossFromDiscontinuedOperationsAfterTax|OneD", None,
          "ExceptionalItems|OneD", "ExtraordinaryItems|OneD"),
    "ytd": ("ytd_ProfitLossForPeriod", "ProfitLossFromDiscontinuedOperationsAfterTax|FourD",
            "ExceptionalItemsBeforeTax|FourD", "ExceptionalItems|FourD", "ExtraordinaryItems|FourD"),
}
EXCEPTIONAL_TAX_RATE = 0.25


def serve_clean_full(results: pd.DataFrame, facts: pd.DataFrame | None = None,
                     lines: dict[str, dict] | None = None) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame | None]:
    """Judge every money line of every revision row; return (served rows incl. revision rows,
    quarantine/acceptance log, served facts).

    ``results`` needs entity_id, basis (or basis_family), period_end, known_at_utc, file and any of
    the RK_LINES columns (fy_start improves the quarter equivalent). ``facts`` (optional, long:
    file, concept, context, value[, unit]) are the EAV money facts; the returned facts frame has one
    row per judged (file, concept, context) -- ``value`` filed, ``served_own`` whether it is served
    at the row's own known_at -- plus the facts a revision row serves under its own file name.

    Derived served columns (computed from SERVED values only, so they cannot leak):
    ``rev_from_interest`` (bank revenue = InterestEarned where revenue was never filed),
    ``ProfitLossRecurring`` / ``ytd_ProfitLossRecurring`` (PAT less discontinued / exceptional /
    extraordinary items; NULL when any such item that was filed is quarantined).
    """
    lines = lines or RK_LINES
    d = results.copy().reset_index(drop=True)
    if "basis" not in d:
        d["basis"] = d["basis_family"] if "basis_family" in d else "Standalone"
    n = len(d)
    known = pd.to_datetime(d["known_at_utc"], utc=True, errors="coerce")
    pend = pd.to_datetime(d["period_end"], errors="coerce")
    placeable = (d["entity_id"].notna() & pend.notna() & known.notna()).to_numpy()
    known_ns = np.where(placeable, known.to_numpy(dtype="datetime64[ns]").astype("int64"), NAT).astype(np.int64)
    period_ns = np.where(pend.notna().to_numpy(), pend.to_numpy(dtype="datetime64[ns]").astype("int64"), NAT).astype(np.int64)
    # Nullable-string NA survives astype(str) as pd.NA/nan in an object array and
    # breaks lexsort (str < float); fill NA explicitly so every key is a real string.
    _ent = d["entity_id"].astype("string").fillna("<NA>").astype(str)
    _bas = d["basis"].astype("string").fillna("<NA>").astype(str)
    series = (_ent + "|" + _bas).to_numpy(dtype=object)

    V = _line_value_arrays(d, lines)
    present_lines = list(V)
    min_ref = {ln: lines[ln]["min_ref"] for ln in V}
    evidence = {ln for ln in V if lines[ln]["evidence"]}
    scoped = {ln for ln in V if lines[ln]["scoped"]}
    abs_bad = {}
    for ln in present_lines:
        bound = lines[ln].get("bound")
        if bound is not None:
            v = V[ln]
            with np.errstate(invalid="ignore"):
                bad = np.asarray(bound(v), dtype=bool) & np.isfinite(v)
            abs_bad[ln] = bad
            V[ln] = np.where(bad, np.nan, v)  # never enters history or pending
    raw_val = {ln: V[ln].copy() for ln in V}

    fact_index: dict[str, tuple[str, str]] = {}
    fact_rows = None
    if facts is not None and len(facts):
        f = facts
        if "unit" in f:
            f = f[f["unit"].isna() | f["unit"].isin(FACT_UNITS_OK)]
        f = f[f["concept"].isin(FACT_CONCEPTS) & f["value"].notna()]
        fmax = f.groupby(["file", "concept", "context"], as_index=False)["value"].max()
        row_of = pd.Series(np.arange(n), index=d["file"]).groupby(level=0).first()
        fmax["row"] = fmax["file"].map(row_of)
        fact_rows = fmax
        for (concept, context), g in fmax[fmax["row"].notna()].groupby(["concept", "context"]):
            if concept == "ExceptionalItemsBeforeTax" and context == "OneD":
                continue  # the quarter exceptional item is the results_key line: one verdict, never two
            ln = fact_line(concept, context)
            arr = np.full(n, np.nan)
            arr[g["row"].astype(int).to_numpy()] = g["value"].to_numpy(dtype=float)
            V[ln] = arr
            raw_val[ln] = arr.copy()
            mr, ev, sc = FACT_CONCEPTS[concept]
            min_ref[ln] = mr
            if ev:
                evidence.add(ln)
            if sc:
                scoped.add(ln)
            fact_index[ln] = (concept, context)

    res = judge_lines(series, known_ns, period_ns, V, min_ref, evidence, scoped)
    sf, reason, factor, slip = res["served_from"], res["reason"], res["factor"], res["slip"]
    for ln in sf:
        up = ~placeable & np.isfinite(V[ln]) & (V[ln] != 0)
        sf[ln][~placeable] = NEVER
        reason[ln][up] = "unplaceable"
    for ln, bad in abs_bad.items():
        sf[ln][bad] = NEVER
        reason[ln][bad] = "abs_bound"
    # raw values the judge never saw (abs-bound rows) stay visible in the raw columns / log
    # Coupled lines are served jointly: a group member is served only when every filed member is.
    eff = {ln: sf[ln].copy() for ln in sf}
    for grp in COUPLED_GROUPS:
        members = [g for g in grp if g in sf]
        if len(members) < 2:
            continue
        filed = {g: np.isfinite(raw_val[g]) & (raw_val[g] != 0) for g in members}
        stack = np.stack([np.where(filed[g], sf[g], NAT) for g in members])
        joint = stack.max(axis=0)  # NEVER dominates; NAT (line not filed) is the identity
        for g in members:
            eff[g] = np.where(filed[g], np.where(joint == NAT, sf[g], joint), sf[g])
            hit = filed[g] & (sf[g] != NEVER) & (joint == NEVER)
            reason[g][hit & (reason[g] == "accepted")] = "coupled_group_quarantine"

    def ok_at(ln: str, rows: np.ndarray, T: np.ndarray) -> np.ndarray:
        e = eff[ln][rows] if ln in eff else None
        if e is None:
            return np.zeros(len(rows), dtype=bool)
        return (e != NEVER) & (e <= T) & placeable[rows]

    cols_of = {ln: [c for c in lines[ln]["cols"] if c in d] for ln in present_lines if ln in lines}

    def state_frame(rows: np.ndarray, T: np.ndarray) -> pd.DataFrame:
        """Served form of source rows ``rows`` as at times ``T`` (own known_at for the filed rows)."""
        out = d.iloc[rows].copy()
        for ln, cs in cols_of.items():
            ok = ok_at(ln, rows, T)
            for c in cs:
                out[f"{c}_raw"] = d[c].iloc[rows].to_numpy()
                out[c] = np.where(ok, d[c].iloc[rows].to_numpy(dtype=float), np.nan)
        # bank revenue from interest: only where revenue was never filed (raw absent), never a quarantined one
        if "InterestEarned" in out and "RevenueFromOperations" in out:
            rev_raw_absent = (d["RevenueFromOperations"].iloc[rows].isna().to_numpy()
                              & (d["ytd_RevenueFromOperations"].iloc[rows].isna().to_numpy()
                                 if "ytd_RevenueFromOperations" in d else True))
            fill = rev_raw_absent & out["InterestEarned"].notna().to_numpy()
            out["RevenueFromOperations"] = np.where(fill, out["InterestEarned"].to_numpy(dtype=float),
                                                    out["RevenueFromOperations"].to_numpy(dtype=float))
            out["rev_from_interest"] = fill
        else:
            out["rev_from_interest"] = False

        def comp(name: str):
            """(served, unknown) of one non-recurring component at the state; name is 'concept|ctx' or an rk line."""
            ln = fact_line(*name.split("|")) if "|" in name else name
            if ln not in raw_val:
                nan = np.full(len(rows), np.nan)
                return nan, np.zeros(len(rows), dtype=bool)
            raw = raw_val[ln][rows]
            ok = ok_at(ln, rows, T)
            return np.where(ok, raw, np.nan), np.isfinite(raw) & ~ok

        banking = (out["taxonomy"].astype(str).eq("BANKING").to_numpy() if "taxonomy" in out else np.zeros(len(rows), bool))
        keep = 1.0 - EXCEPTIONAL_TAX_RATE
        extra_keep = np.where(banking, 1.0, keep)
        for sfx, (pat_col, disc, excbt, exc, extra) in _REC_PARTS.items():
            if pat_col not in out:
                continue
            pat_s = pd.to_numeric(out[pat_col], errors="coerce").to_numpy(dtype=float)
            dv, du = comp(disc)
            ev, eu = comp(exc)
            xv, xu = comp(extra)
            if excbt is None:  # quarter: the results_key exceptional-item line
                bv, bu = comp("exc")
            else:
                bv, bu = comp(excbt)
            exceptional = np.where(np.isfinite(bv), bv, np.where(np.isfinite(ev), ev, 0.0))
            nonrec = np.nan_to_num(dv) + exceptional * keep + np.nan_to_num(xv) * extra_keep
            unknown = du | bu | eu | xu
            rec = np.where(np.isfinite(pat_s) & ~unknown, pat_s - nonrec, np.nan)
            # B_check_8 D9 residual: an exceptional slip that escapes the
            # scoped judge (e.g. large-PAT filings, or exc:=1e11) must not
            # serve an absurd recurring PAT. Null it whenever the served
            # non-recurring component is out of proportion with PAT itself.
            absurd = ((nonrec != 0) & np.isfinite(pat_s)
                      & (np.abs(nonrec) > RECURRING_PAT_BOUND * np.maximum(np.abs(pat_s), 1e6)))
            rec = np.where(absurd, np.nan, rec)
            out["ProfitLossRecurring" if sfx == "q" else "ytd_ProfitLossRecurring"] = rec
        return out

    all_rows = np.arange(n)
    served = state_frame(all_rows, known_ns)
    served["revision_reason"] = "filed"
    served["src_row"] = d["file"].astype("string").to_numpy()
    served["unit_quarantine"] = slip != 0

    # --- revision rows: a value accepted later is a new row at the confirming filing's known_at -----
    gkey = (_ent + "|" + pend.astype("string").fillna("<NA>").astype(str) + "|" + _bas).to_numpy(dtype=object)
    real_known: dict = {}
    for k_, t_ in zip(gkey[placeable], known_ns[placeable]):
        real_known.setdefault(k_, []).append(int(t_))
    for v_ in real_known.values():
        v_.sort()
    later: dict[int, set] = {}
    for ln in sf:
        if ln in cols_of or ln in fact_index:
            m = placeable & (eff[ln] != NEVER) & (eff[ln] > known_ns)
            for r in np.flatnonzero(m):
                later.setdefault(int(r), set()).add(int(eff[ln][r]))
    rev_src, rev_T, rev_file = [], [], []
    for r in sorted(later):
        k_i = 0
        for T in sorted(later[r]):
            if any(known_ns[r] < k <= T for k in real_known.get(gkey[r], [])):
                continue  # a real revision superseded this filing before the value was confirmed
            k_i += 1
            rev_src.append(r)
            rev_T.append(T)
            rev_file.append(f"{d.at[r, 'file']}#v{k_i}")
    extra = None
    if rev_src:
        rs, Ts = np.array(rev_src), np.array(rev_T, dtype=np.int64)
        extra = state_frame(rs, Ts)
        extra["known_at_utc"] = pd.to_datetime(Ts, utc=True)
        extra["file"] = rev_file
        extra["revision_reason"] = "value_accepted"
        extra["src_row"] = d["file"].astype("string").iloc[rs].to_numpy()
        extra["unit_quarantine"] = False
        served = pd.concat([served, extra], ignore_index=True)

    # --- line state: every judged value that is NOT served at its own known_at -------------------
    # (quarantined: served_from = NEVER; confirmed later: served_from = the confirming known_at).
    # Keyed the way the EAV results_facts table is: (file, concept, context); context '' = any.
    # Everything not listed is served at its own known_at. Facts of revision rows are listed
    # under the revision row's file with the value served at that row's time.
    exc_parts = []
    for ln in sf:
        idx = np.flatnonzero(np.isfinite(raw_val[ln]) & (raw_val[ln] != 0) & (eff[ln] != known_ns))
        if not len(idx):
            continue
        if ln in cols_of:
            concepts = sorted({(c[4:] if c.startswith("ytd_") else c) for c in cols_of[ln]})
            ctx = "OneD" if ln == "exc" else ""
        else:
            concepts = [fact_index[ln][0]]
            ctx = fact_index[ln][1]
        for concept in concepts:
            exc_parts.append(pd.DataFrame({"file": d["file"].to_numpy()[idx], "concept": concept, "context": ctx,
                                           "served_from_ns": eff[ln][idx], "line": ln, "reason": reason[ln][idx]}))
    line_state = (pd.concat(exc_parts, ignore_index=True) if exc_parts else
                  pd.DataFrame(columns=["file", "concept", "context", "served_from_ns", "line", "reason"]))
    served_facts = line_state if facts is not None else None
    # --- log ---------------------------------------------------------------------------------
    cols = ["entity_id", "basis", "period_end", "file", "line", "column", "known_at_utc", "raw_value",
            "valid_from_utc", "served_ever", "reason", "suspect_factor"]
    log_parts = []
    for ln in sf:
        r_ = reason[ln]
        idx = np.flatnonzero((r_ != "") & (r_ != "accepted"))
        if not len(idx):
            continue
        sfv = sf[ln][idx]
        never = sfv == NEVER
        vf = pd.Series(pd.to_datetime(np.where(never, 0, sfv), utc=True)).mask(never)
        col = cols_of[ln][0] if ln in cols_of else fact_index[ln][0]
        log_parts.append(pd.DataFrame({
            "entity_id": d["entity_id"].to_numpy()[idx], "basis": d["basis"].to_numpy()[idx],
            "period_end": pend.to_numpy()[idx], "file": d["file"].to_numpy()[idx], "line": ln, "column": col,
            "known_at_utc": known.to_numpy()[idx], "raw_value": raw_val[ln][idx],
            "valid_from_utc": vf, "served_ever": ~never, "reason": r_[idx], "suspect_factor": factor[ln][idx]}))
    log = pd.concat(log_parts, ignore_index=True) if log_parts else pd.DataFrame(columns=cols)
    return served, log, served_facts
