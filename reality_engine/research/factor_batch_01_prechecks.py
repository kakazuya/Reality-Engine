"""Stage A precondition audits for factor_batch_01 (T-317).

Read-only checks P1/P4/P5/P6 from the Neon blueprint
(D:/RealityEngine/blueprints/factor_batch_01/blueprint.json). Every
DuckDB connection here is opened read-only; this module writes no
store, panel or ledger file. The P7 locked tests import the result
dicts built here so the audit logic lives in one home.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

SNAPSHOT_12_12 = "D:/RealityEngine/rebuild_2026-12/truth_2026-12-12.duckdb"
SNAPSHOT_12_08_CANDIDATES = [
    "D:/RealityEngine/rebuild_2026-12/truth_2026-12-08.duckdb",
    "C:/Users/warri/Downloads/Info_Diffusion_Model/reality_engine/data/snapshots/truth_2026-12-08.duckdb",
]
DEFECT_PREFIXES = [
    "INE861A", "INE655I", "INE292A", "INE213M", "INE744I", "INE533D",
    "INE224E", "INE462D", "INE713D", "INE365S", "INE005D", "INE414B",
    "INE486Y",
]
AUDIT_START = "2014-01-01"
AUDIT_END = "2025-12-31"


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _entity_series(con, prefix: str) -> pd.DataFrame:
    """One row per session for an ISIN prefix.

    Mirrors the engine loaders exactly: ``forward_backtest`` price
    loader and ``plan12_features.load_factor_frame`` both dedupe with
    ``row_number() OVER (PARTITION BY entity_id, date ORDER BY
    (exch = 'NSE') DESC)`` and take ``COALESCE(tr_close, adj_close,
    close)`` as the adjusted price.
    """
    df = con.execute(
        """
        WITH px AS (
          SELECT CAST(date AS DATE) AS d,
                 COALESCE(tr_close, adj_close, close) AS adj,
                 cum_price_factor AS factor,
                 row_number() OVER (
                   PARTITION BY entity_id, date
                   ORDER BY (exch = 'NSE') DESC) AS rn
          FROM px_daily
          WHERE entity_id = ? AND date >= CAST(? AS DATE)
            AND date <= CAST(? AS DATE)
        )
        SELECT d, adj, factor FROM px WHERE rn = 1 ORDER BY d
        """,
        [prefix, AUDIT_START, AUDIT_END],
    ).df()
    return df.reset_index(drop=True) if not df.empty else df


def p1_audit(snapshot: str = SNAPSHOT_12_12) -> dict:
    """Blueprint P1 / locked T2.1: named-defect re-check, read-only."""
    con = duckdb.connect(snapshot, read_only=True)
    try:
        sessions = con.execute(
            "SELECT DISTINCT date AS d FROM px_daily "
            "WHERE date >= CAST(? AS DATE) AND date <= CAST(? AS DATE) ORDER BY d",
            [AUDIT_START, AUDIT_END],
        ).df()["d"]
        sess_idx = {pd.Timestamp(d): i for i, d in enumerate(sessions)}
        per_entity: dict[str, dict] = {}
        for prefix in DEFECT_PREFIXES:
            s = _entity_series(con, prefix)
            row: dict = {"rows": int(len(s))}
            if s.empty:
                row.update(extreme_returns=0, unexplained_factor_steps=0,
                           worst_examples=[])
                per_entity[prefix] = row
                continue
            adj = pd.to_numeric(s["adj"], errors="coerce")
            fac = pd.to_numeric(s["factor"], errors="coerce")
            dates = pd.to_datetime(s["d"])
            mask16 = dates >= pd.Timestamp("2016-01-01")
            prev_adj = adj.shift(1)
            ret = adj / prev_adj - 1.0
            bad_mask = (ret > 9.0) | (ret < -0.90)
            bad = ret[bad_mask]
            row["extreme_returns"] = int(len(bad))
            row["extreme_returns_2016plus"] = int((bad_mask & mask16).sum())
            examples = []
            for i in bad.index[:5]:
                examples.append({
                    "date": str(s.loc[i, "d"])[:10],
                    "ret": float(ret.loc[i]),
                })
            corp = con.execute(
                "SELECT CAST(ex_date AS DATE) AS ex, kind, factor "
                "FROM corp_action WHERE entity_id = ? "
                "AND CAST(ex_date AS DATE) >= CAST(? AS DATE) AND CAST(ex_date AS DATE) <= CAST(? AS DATE)",
                [prefix, AUDIT_START, AUDIT_END],
            ).df()
            sess_list = list(sess_idx)
            ex_sessions = []
            for d in corp["ex"].dropna():
                ts = pd.Timestamp(d)
                pos = sess_list.index(ts) if ts in sess_idx else None
                if pos is None:
                    import bisect as _bisect

                    pos = _bisect.bisect_left(sess_list, ts)
                    pos = min(pos, len(sess_list) - 1)
                ex_sessions.append(pos)
            unexplained_dates = []
            chg = fac[fac.notna() & fac.shift(1).notna()
                      & (fac != fac.shift(1))]
            for i in chg.index:
                ci = sess_idx.get(pd.Timestamp(s.loc[i, "d"]))
                if ci is None:
                    continue
                if not any(abs(ci - e) <= 3 for e in ex_sessions):
                    unexplained_dates.append(pd.Timestamp(s.loc[i, "d"]))
            row["unexplained_factor_steps"] = int(len(unexplained_dates))
            row["unexplained_2016plus"] = int(
                sum(d >= pd.Timestamp("2016-01-01")
                    for d in unexplained_dates))
            row["unexplained_first"] = (
                str(min(unexplained_dates))[:10]
                if unexplained_dates else None)
            row["factor_changes"] = int(len(chg))
            null_fac = corp[
                corp["kind"].isin(["consolidation", "split", "bonus"])
                & corp["factor"].isna()
            ]
            row["null_factor_rows"] = int(len(null_fac))
            row["worst_examples"] = examples
            per_entity[prefix] = row
        ine486 = con.execute(
            "SELECT CAST(ex_date AS DATE) AS ex, kind, factor, params, text "
            "FROM corp_action WHERE entity_id = 'INE486Y' "
            "AND kind = 'bonus' ORDER BY ex"
        ).df()
        s486 = _entity_series(con, "INE486Y")
        step_ratio = None
        if not s486.empty:
            f = pd.to_numeric(s486["factor"], errors="coerce")
            idxs = [i for i in range(len(s486))
                    if str(s486.loc[i, "d"])[:10] >= "2019-08-22"]
            if idxs and idxs[0] > 0:
                f0 = f.loc[idxs[0] - 1]
                f1 = f.loc[idxs[0]]
                if pd.notna(f0) and pd.notna(f1) and f0:
                    step_ratio = float(f1 / f0)
    finally:
        con.close()
    totals = {
        k: sum(v.get(k, 0) for v in per_entity.values())
        for k in ("extreme_returns", "unexplained_factor_steps",
                  "null_factor_rows")
    }
    bonus_factors = [
        None if pd.isna(x) else float(x)
        for x in ine486["factor"].tolist()
    ] if not ine486.empty else []
    ok_bonus = any(
        f is not None and abs(f - 0.4) <= 1e-4 for f in bonus_factors)
    ok = (
        totals["extreme_returns"] == 0
        and totals["unexplained_factor_steps"] == 0
        and totals["null_factor_rows"] == 0
        and ok_bonus
    )
    return {
        "check": "P1_px_daily_defect_recheck",
        "snapshot": snapshot,
        "window": [AUDIT_START, AUDIT_END],
        "pass": bool(ok),
        "totals": totals,
        "ine486y_bonus_factors": bonus_factors,
        "ine486y_cum_factor_step_ratio_2019_08_22": step_ratio,
        "per_entity": per_entity,
    }


INDEX_HISTORY_PATH = "D:/RealityEngine/w3/indices/index_history_2010_2026.parquet"
COVERAGE_START = "2016-07-29"
COVERAGE_END = "2025-12-31"


def p4_check(snapshot: str = SNAPSHOT_12_12) -> dict:
    """Blueprint P4: index_tri coverage, else 0.0-diff parquet overlap."""
    from reality_engine.research.factor_loop import (
        INDEX_HISTORY_NAMES,
        assert_index_history_overlap,
        load_index_history_parquet,
    )
    from reality_engine.research.forward_backtest import (
        load_index_closes_from_duckdb,
    )

    con = duckdb.connect(snapshot, read_only=True)
    try:
        snap_closes = load_index_closes_from_duckdb(
            con, start="2010-01-01", end="2026-12-31")
    finally:
        con.close()
    coverage: dict[str, dict] = {}
    native_ok = True
    for name in INDEX_HISTORY_NAMES:
        ds = sorted(str(d)[:10] for d, _ in snap_closes.get(name, []))
        win = [d for d in ds if COVERAGE_START <= d <= COVERAGE_END]
        gaps = [
            (pd.Timestamp(b) - pd.Timestamp(a)).days
            for a, b in zip(win, win[1:])
        ]
        max_gap = max(gaps) if gaps else None
        ok = bool(win) and win[0] <= "2016-08-31" and max_gap is not None \
            and max_gap <= 31
        native_ok = native_ok and ok
        coverage[name] = {
            "n_in_window": len(win),
            "first_in_window": win[0] if win else None,
            "last_in_window": win[-1] if win else None,
            "max_gap_days": max_gap,
            "native_ok": bool(ok),
        }
    hist_closes, meta = load_index_history_parquet(
        Path(INDEX_HISTORY_PATH))
    overlap_counts: dict[str, int] = {}
    overlap_error = None
    if not native_ok:
        try:
            overlap_counts = assert_index_history_overlap(
                snap_closes, hist_closes)
        except Exception as exc:  # recorded, not swallowed
            overlap_error = f"{type(exc).__name__}: {exc}"
    return {
        "check": "P4_index_history_overlap_check",
        "snapshot": snapshot,
        "index_history": INDEX_HISTORY_PATH,
        "index_history_sha256": meta["sha256"],
        "native_coverage_ok": bool(native_ok),
        "coverage": coverage,
        "overlap_common_dates": overlap_counts,
        "overlap_error": overlap_error,
        "pass": bool(native_ok or (overlap_counts and not overlap_error)),
    }


LEGACY_PANEL_2015_2020 = (
    "D:/RealityEngine/w3/features/minimal_panel_2015_2020.parquet")
PX_CACHE_12_08 = (
    "D:/RealityEngine/w3/cache/px_truth_2026-12-08_2014-01-01.parquet")


def _month_returns(daily: pd.DataFrame, panel_dates: dict) -> pd.DataFrame:
    """Panel month-end adjusted returns from a daily adj-price frame."""
    daily = daily.copy()
    daily["d"] = pd.to_datetime(daily["date"])
    daily = daily.sort_values(["entity_id", "d"])
    out = []
    for eid, grp in daily.groupby("entity_id", sort=False):
        pdates = panel_dates.get(str(eid))
        if pdates is None or len(pdates) < 2:
            continue
        vals = grp["d"].to_numpy()
        pos = vals.searchsorted(
            pd.DatetimeIndex(pdates).to_numpy(), side="right") - 1
        adj = grp["tr_close"].to_numpy(dtype=float)
        picked = np.where(pos >= 0, adj[np.clip(pos, 0, len(adj) - 1)],
                          np.nan)
        picked = np.where(pos >= 0, picked, np.nan)
        prev = np.roll(picked, 1)
        prev[0] = np.nan
        with np.errstate(invalid="ignore", divide="ignore"):
            ret = picked / prev - 1.0
        out.append(pd.DataFrame(
            {"entity_id": str(eid), "date": list(pdates), "ret": ret}))
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame(
        columns=["entity_id", "date", "ret"])


def p5_check(snapshot12: str = SNAPSHOT_12_12) -> dict:
    """Blueprint P5 tripwire, zero trials, read-only.

    The blueprint diff needs truth_2026-12-08.duckdb plus the held
    stock-months of W3-0239/W3-0240. When the snapshot or holdings
    records are absent on this machine the check is BLOCKED (pass
    False, never silently substituted); a supplementary panel-wide
    diff of the 12-08 px cache (the exact loader output those trials
    traded on, per runs.jsonl) against 12-12 is reported separately.
    """
    from reality_engine.research.forward_backtest import (
        load_daily_market_from_duckdb,
    )

    snap08 = next((p for p in SNAPSHOT_12_08_CANDIDATES
                   if Path(p).exists()), None)
    result: dict = {
        "check": "P5_zero_trial_plan11_close_check",
        "snapshot_12_08": snap08,
        "snapshot_12_12": snapshot12,
        "held_stock_months_source": None,
        "supplementary": None,
    }
    if snap08 is None:
        result["pass"] = False
        result["blocked"] = (
            "truth_2026-12-08.duckdb not found on this machine "
            "(searched D:/RealityEngine depth 5); W3-0239/W3-0240 "
            "postmortems/holdings also absent here")
    else:
        result["pass"] = False
        result["blocked"] = (
            "12-08 snapshot present at warri checkout path, but held "
            "stock-months for W3-0239/W3-0240 are not recorded in any "
            "artifact on this machine (postmortems list best/worst "
            "names ever only; runs.jsonl carries no holdings); "
            "parent to supply holdings or authorize a no-ledger "
            "recomputation")
    # Supplementary panel-wide diff (not the blueprint check).
    if Path(PX_CACHE_12_08).exists() and Path(LEGACY_PANEL_2015_2020).exists():
        panel = pd.read_parquet(
            LEGACY_PANEL_2015_2020, columns=["entity_id", "date"])
        panel["date"] = pd.to_datetime(panel["date"])
        panel = panel[(panel["date"] >= "2016-07-29")
                      & (panel["date"] <= "2020-12-31")]
        entities = sorted(panel["entity_id"].astype(str).unique())
        pdates = {eid: sorted(g["date"]) for eid, g in
                  panel.groupby(panel["entity_id"].astype(str))}
        cache = pd.read_parquet(
            PX_CACHE_12_08, columns=["entity_id", "date", "tr_close"],
            filters=[("entity_id", "in", entities)])
        cache = cache[cache["date"] <= "2020-12-31"]
        con = duckdb.connect(snapshot12, read_only=True)
        try:
            daily12 = load_daily_market_from_duckdb(
                con, entities, start="2015-12-01", end="2020-12-31")
        finally:
            con.close()
        r08 = _month_returns(cache, pdates)
        r12 = _month_returns(daily12, pdates)
        m = r08.merge(r12, on=["entity_id", "date"], suffixes=("_08", "_12"))
        both = m.dropna(subset=["ret_08", "ret_12"])
        changed = (both["ret_08"] - both["ret_12"]).abs() > 0.01
        result["supplementary"] = {
            "basis": "panel-wide (not held stock-months); 12-08 px cache "
                     "vs 12-12 loader, month-end tr_close returns",
            "n_entity_months": int(len(both)),
            "n_changed_gt_1pp": int(changed.sum()),
            "frac_changed": float(changed.mean()) if len(both) else None,
        }
    return result


BLUEPRINT_DIR = Path("D:/RealityEngine/blueprints/factor_batch_01")
LEDGER_DIR = Path("D:/RealityEngine/backtest_ledger")
LIVE_LOOKS = Path("D:/RealityEngine/objective/live_looks.jsonl")
LOCKS_DIR = Path("D:/RealityEngine/w3/locks")
HYPOTHESIS_IDS = [
    "H1_high52_prox_gated",
    "H2_high52_prox_ungated_voltarget",
    "H3_neg_vol_252_gated",
    "H4_mom_12_1_gated",
    "H5_deal_net_63_to_adv_gated",
]


def p6_baseline() -> dict:
    """Blueprint P6 / task P6: ledger baseline snapshot, read-only."""
    import csv as _csv
    from datetime import datetime, timezone

    trials_path = LEDGER_DIR / "trials.csv"
    with open(trials_path, newline="") as fh:
        rows = list(_csv.DictReader(fh))
    w3_rows = [r for r in rows if r["trial_id"].startswith("W3-")]
    last = rows[-1] if rows else {}
    live_lines = LIVE_LOOKS.read_bytes().count(b"\n")
    scoreboard = LEDGER_DIR / "scoreboard.csv"
    reg: dict = {
        "registered_at_utc": datetime.now(timezone.utc)
        .strftime("%Y-%m-%dT%H:%M:%SZ"),
        "stage": "A-preconditions (P1-P7); no trials run in Stage A",
        "blueprint_sha256": _sha256(str(BLUEPRINT_DIR / "blueprint.json")),
        "locked_tests_sha256": _sha256(
            str(BLUEPRINT_DIR / "locked_tests.md")),
        "diagnosis_sha256": _sha256(str(BLUEPRINT_DIR / "diagnosis.md")),
        "baseline_rows": len(rows),
        "baseline_w3_count": len(w3_rows),
        "baseline_last_trial_id": last.get("trial_id"),
        "baseline_m_total_cumulative": int(
            float(last.get("m_total_cumulative") or 0)),
        "baseline_distinct_book_keys": len(
            {r["book_key"] for r in rows if r.get("book_key")}),
        "baseline_scoreboard_rows": (
            sum(1 for _ in open(scoreboard)) - 1
            if scoreboard.exists() else None),
        "baseline_live_looks_sha256": _sha256(str(LIVE_LOOKS)),
        "baseline_live_looks_lines": int(live_lines),
        "baseline_lock_files": sorted(
            p.name for p in LOCKS_DIR.iterdir() if p.is_file())
        if LOCKS_DIR.exists() else [],
        "hypotheses": {
            hid: {
                "stage1_spec_path": (
                    f"D:/RealityEngine/w3/specs/factor_batch_01_"
                    f"{hid.lower().split('_')[0]}_holdout.json"),
                "stage1_spec_hash": None,
                "stage2_spec_path": (
                    f"D:/RealityEngine/w3/specs/factor_batch_01_"
                    f"{hid.lower().split('_')[0]}_prove.json"),
                "stage2_spec_hash": None,
            }
            for hid in HYPOTHESIS_IDS
        },
        "spec_hash_note": (
            "Stage A writes no TrialSpec files; hashes are null here "
            "and must be filled (file rewritten once) before Stage B "
            "trial 1, before any factor_loop run."),
        "reconciliation_note": (
            "trials.csv baseline_rows includes all runner families; "
            "baseline_w3_count counts W3-* factor-loop trials; "
            "baseline_m_total_cumulative is the last row value and "
            "must equal baseline_distinct_book_keys."),
    }
    return reg
