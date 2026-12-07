"""Backfill the unlogged T-262 Prove sweeps into the strategy trial ledger (WF-02).

The T-262 worker evaluated many factor-set, weight and drawdown-brake variants in
throwaway scripts and logged none of them (FRAMEWORK s5: every test is logged).
The scripts, their cached inputs and their printed logs survived. This tool:

``replay``  runs those scripts unchanged under a ``sys.monitoring`` hook that
            records every evaluation (parameters and daily NAV). Run it with
            ``PYTHONPATH`` pointing at the code the sweeps used (the parent of
            commit ``731134a5``). The scripts evaluate Prove only.
``append``  turns distinct evaluations into ledger rows and appends them to
            ``trials.csv``. Existing bytes are never rewritten. Dry run unless
            ``--apply`` is given.

A trial is distinct on (normalised parameters, NAV series). A configuration equal
to a book already in the ledger is not counted twice.
"""
from __future__ import annotations

import argparse
import contextlib
import dataclasses
import datetime
import hashlib
import io
import json
import math
import pickle
import runpy
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

BACKFILL_FINGERPRINT = "wf02-t262-sweeps"
BACKFILL_RUN_ID = "20261208-wf02-backfill"
SNAPSHOT = "truth_2026-12-05.duckdb"

# The sweep scripts in the order the worker ran them, with the log of each run.
SCRIPTS = (
    ("diag_prove", "task-56"),
    ("explore_prove", "task-61"),
    ("scan_factors_prove", "task-66"),
    ("test_prove_brakes", "task-71"),
    ("explore_prove_v2", "task-76"),
    ("tune_prove_architecture", "task-81"),
    ("test_quadratic_brake_prove", "task-86"),
    ("test_vol_cppi_prove", "task-91"),
    ("optimize_prove", "task-96"),
    ("inspect_ins_and_search", "task-101"),
    ("test_5_families_prove", "task-106"),
    ("test_diverse_prove_p15", "task-111"),
    ("find_top_books_prove", "task-116"),
    ("polish_prove", "task-121"),
    ("find_book4_prove", "task-126"),
)

_ARG_TO_FIELD = {
    "target_vol": "target_ann_vol",
    "inv_vol_pow": "inv_vol_power",
    "dd_start": "dd_brake_start",
    "dd_full": "dd_brake_full",
    "dd_min_scale": "dd_brake_min_scale",
    "dd_pow": "dd_brake_power",
}
_IGNORED = ("name", "description", "verbose")
_NOOP_EXTRAS = {
    "dd_recover": None, "dd_bull_extra": 0.0, "dd_bull_boost": 0.0, "max_per_sector": None,
    "pe_trap_max": None, "exclude_fwd_pe_trap": False, "min_score_cols_present": 1,
    "trailing_stop_pct": None, "trailing_stop_atr_mult": None, "target_ann_vol": None,
}


# --------------------------------------------------------------------------- #
# Replay
# --------------------------------------------------------------------------- #
def replay(scratch: Path, out: Path) -> Dict[str, int]:
    """Run every sweep script and pickle one record per strategy evaluation."""
    from reality_engine.processing import trading_limits as tl

    scratch = Path(scratch).resolve()
    records: List[Dict[str, Any]] = []
    current = {"script": "", "stdout": None}
    mon = sys.monitoring
    tool = mon.PROFILER_ID

    def wanted(code: Any) -> Optional[str]:
        if code.co_name == "run_portfolio_book" and code.co_filename.endswith("forward_backtest.py"):
            return "book"
        names = code.co_varnames + code.co_cellvars
        if "strat_nav_series" in names and Path(code.co_filename).parent == scratch:
            return "sim"
        return None

    def on_start(code: Any, offset: int) -> Any:
        if wanted(code):
            mon.set_local_events(tool, code, mon.events.PY_RETURN)
        return mon.DISABLE

    def on_return(code: Any, offset: int, retval: Any) -> None:
        frame = sys._getframe(1)
        loc = frame.f_locals
        rec: Dict[str, Any] = {"script": current["script"], "kind": wanted(code)}
        no_kill = tl.STRATEGY_KILL_DD > 1.0
        if rec["kind"] == "book":
            spec = loc["spec"]
            rec["params"] = dataclasses.asdict(spec)
            rec["name"] = spec.name
            rec["result"] = {k: v for k, v in retval.items() if k not in ("nav_series", "dates")}
            rec["nav"] = list(map(float, retval["nav_series"]))
            rec["no_kill"] = no_kill
        else:
            n_args = code.co_argcount + code.co_kwonlyargcount
            args = {k: loc[k] for k in code.co_varnames[:n_args]}
            params = dataclasses.asdict(loc["spec"])
            for key, val in args.items():
                params[_ARG_TO_FIELD.get(key, key)] = val
            rec["params"] = params
            rec["name"] = args["name"]
            rec["nav"] = list(map(float, loc["strat_nav_series"]))
            rec["dates"] = list(loc["days"])
            rec["b5_net"] = list(map(float, loc["b5_net"]))
            rec["b5_gross"] = list(map(float, loc["b5_gross"]))
            rec["kill_date"] = loc.get("killed_at")
            gross = loc.get("gross_log") or []
            vals = [g[1] if isinstance(g, tuple) else g for g in gross]
            rec["avg_gross_weight"] = float(np.mean(vals)) if vals else float("nan")
            rec["no_kill"] = bool(args.get("no_kill")) or no_kill
        records.append(rec)

    mon.use_tool_id(tool, "sweep_backfill")
    mon.register_callback(tool, mon.events.PY_START, on_start)
    mon.register_callback(tool, mon.events.PY_RETURN, on_return)
    sys.path.insert(0, str(scratch))
    sys.dont_write_bytecode = True
    stdout: Dict[str, str] = {}
    try:
        for script, _log in SCRIPTS:
            current["script"] = script
            for mod in [m for m, _ in SCRIPTS]:
                sys.modules.pop(mod, None)
            buf = io.StringIO()
            mon.set_events(tool, mon.events.PY_START)
            mon.restart_events()
            try:
                with contextlib.redirect_stdout(buf):
                    runpy.run_path(str(scratch / f"{script}.py"), run_name="__main__")
            finally:
                mon.set_events(tool, 0)
            stdout[script] = buf.getvalue()
            print(f"{script}: {sum(r['script'] == script for r in records)} evaluations", flush=True)
    finally:
        mon.free_tool_id(tool)
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    with open(out, "wb") as fh:
        pickle.dump({"records": records, "stdout": stdout}, fh)
    return {"evaluations": len(records), "scripts": len(stdout)}


def verify_against_logs(stdout: Dict[str, str], log_dir: Path) -> Dict[str, Dict[str, int]]:
    """Count result lines of each original log that the replay printed identically."""
    out: Dict[str, Dict[str, int]] = {}
    for script, log in SCRIPTS:
        original = [ln.rstrip() for ln in (Path(log_dir) / f"{log}.log").read_text(
            encoding="utf-8", errors="replace").splitlines() if "cagr=" in ln]
        replayed = [ln.rstrip() for ln in stdout.get(script, "").splitlines() if "cagr=" in ln]
        pool = list(replayed)
        matched = 0
        for line in original:
            if line in pool:
                pool.remove(line)
                matched += 1
        out[script] = {"original": len(original), "replayed": len(replayed), "matched": matched}
    return out


# --------------------------------------------------------------------------- #
# Distinct trials and ledger rows
# --------------------------------------------------------------------------- #
def normalise_params(params: Dict[str, Any], no_kill: bool = False) -> Dict[str, Any]:
    """Effective parameters only: switched-off controls and no-op values removed."""
    p = {k: (list(v) if isinstance(v, tuple) else v) for k, v in params.items() if k not in _IGNORED}
    if not p.get("regime_gate"):
        for k in [k for k in p if k.startswith("regime_")]:
            p.pop(k)
    if not p.get("breadth_gate"):
        for k in [k for k in p if k.startswith("breadth_")]:
            p.pop(k)
    start, full = p.get("dd_brake_start"), p.get("dd_brake_full")
    braked = (start is not None and full is not None and full > start) or "dd_cap" in p
    if not braked:
        for k in [k for k in p if k.startswith("dd_brake_")]:
            p.pop(k)
    if not p.get("inv_vol_power"):
        p.pop("inv_vol_power", None)
    for k, noop in _NOOP_EXTRAS.items():
        if k in p and p[k] == noop:
            p.pop(k)
    p.pop("no_kill", None)
    if no_kill:
        p["no_kill"] = True
    return {k: p[k] for k in sorted(p)}


def _params_blob(p: Dict[str, Any]) -> str:
    return json.dumps(p, sort_keys=True, default=str)


def _nav_hash(nav: List[float]) -> str:
    return hashlib.sha256(",".join(f"{v:.2f}" for v in nav).encode()).hexdigest()[:16]


def registered_params() -> Dict[str, str]:
    """Normalised parameter blob -> name, for every book already in the ledger."""
    from reality_engine.research import strategy_runner as sr

    return {_params_blob(normalise_params(dataclasses.asdict(b))): b.name for b in sr.books_for("all")}


def distinct_trials(records: List[Dict[str, Any]], registered: Dict[str, str]) -> Dict[str, Any]:
    seen: Dict[tuple, Dict[str, Any]] = {}
    known = 0
    for rec in records:
        p = normalise_params(rec["params"], rec["no_kill"])
        blob = _params_blob(p)
        if blob in registered:
            known += 1
            continue
        key = (blob, _nav_hash(rec["nav"]))
        if key not in seen:
            seen[key] = {**rec, "norm": p, "key": key, "repeats": 0}
        seen[key]["repeats"] += 1
    return {"trials": list(seen.values()), "already_registered_evals": known}


def _stats_from_sim(rec: Dict[str, Any]) -> Dict[str, Any]:
    """Ledger metrics for a scratch simulator, computed as ``run_portfolio_book`` does."""
    from reality_engine.harness.stats import student_p
    from reality_engine.processing import trading_limits as tl
    from reality_engine.research import forward_backtest as fb

    nav, days, b5 = rec["nav"], rec["dates"], rec["b5_net"]
    alloc = tl.CAPITAL_INR * tl.STRATEGY_ALLOCATION
    years = max(1e-6, (tl._d(days[-1]) - tl._d(days[0])).days / 365.25)
    port = [tl.CAPITAL_INR - alloc + v for v in nav]
    s, b = np.asarray(nav), np.asarray(b5)
    excess = (s[1:] / s[:-1] - 1.0) - (b[1:] / b[:-1] - 1.0)
    nw_t = fb.newey_west_tstat(excess, lags=10)
    two_p = student_p(nw_t, len(excess) - 1)
    ex = fb._period_return_stats_from_returns(excess)
    kill = rec.get("kill_date")
    strat_kill = False
    if kill:
        upto = nav[: days.index(kill) + 1]
        peak = max(alloc, max(upto))
        strat_kill = (peak - upto[-1]) / peak > tl.STRATEGY_KILL_DD
    cagr = (nav[-1] / alloc) ** (1.0 / years) - 1.0
    b5_cagr = b5[-1] ** (1.0 / years) - 1.0
    return {
        "start": days[0], "end": days[-1], "days": len(days), "years": years,
        "initial_alloc_inr": alloc, "final_alloc_inr": nav[-1], "strategy_cagr": cagr,
        "b5_cagr": b5_cagr, "excess_cagr": cagr - b5_cagr,
        "portfolio_cagr": (port[-1] / tl.CAPITAL_INR) ** (1.0 / years) - 1.0,
        "max_strategy_dd": tl.max_drawdown(nav), "max_portfolio_dd": tl.max_drawdown(port),
        "strategy_killed_flag": bool(kill) and strat_kill,
        "portfolio_breach_flag": bool(kill) and not strat_kill,
        "kill_date": kill,
        "kill_reason": None if not kill else ("strategy_dd_gt_8pct" if strat_kill else "portfolio_breach"),
        "avg_gross_weight": rec.get("avg_gross_weight"),
        "sharpe_period": ex["sharpe_period"], "sharpe_ann": ex["sharpe_ann"],
        "raw_sharpe_ann": fb._period_return_stats(nav)["sharpe_ann"],
        "skew": ex["skew"], "kurt": ex["kurt"], "n_obs": ex["n_obs"], "excess_nw_t": nw_t,
        "p_value": (0.5 * two_p) if nw_t > 0 else (1.0 - 0.5 * two_p),
    }


def ledger_rows(trials: List[Dict[str, Any]], ran_at: Dict[str, str]) -> pd.DataFrame:
    rows = []
    for i, t in enumerate(trials, start=1):
        metrics = dict(t["result"]) if t["kind"] == "book" else _stats_from_sim(t)
        if not str(metrics.get("end", "")) <= "2025-12-31":
            raise ValueError(f"trial {t['name']} reaches past the Prove window: {metrics.get('end')}")
        spec_hash = hashlib.sha256("|".join(t["key"]).encode()).hexdigest()[:12]
        book = f"sweep262_{i:03d}_{t['name']}"
        metrics.update({
            "run_id": BACKFILL_RUN_ID, "ran_at_utc": ran_at[t["script"]], "snapshot": SNAPSHOT,
            "fingerprint": BACKFILL_FINGERPRINT, "spec_hash": spec_hash,
            "book_key": f"{book}@{spec_hash}", "book": book, "phase": "prove", "status": "ok",
            "description": f"WF-02 backfill of unlogged T-262 sweep ({t['script']}.py): {_params_blob(t['norm'])}",
        })
        rows.append(metrics)
    return pd.DataFrame(rows)


def append_to_ledger(ledger_dir: Path, new_rows: pd.DataFrame) -> Dict[str, Any]:
    """Append ``new_rows`` to ``trials.csv`` without rewriting a single existing byte.

    The global columns of the new rows and both scoreboards use the statistics
    recomputed over the whole ledger; the next runner run refreshes those derived
    columns on the old rows.
    """
    from reality_engine.research import strategy_runner as sr

    path = Path(ledger_dir) / sr.TRIALS_FILE
    before = path.read_bytes()
    existing = sr.read_trials(ledger_dir)
    if BACKFILL_FINGERPRINT in set(existing["fingerprint"]):
        raise RuntimeError("backfill already present in the ledger")
    missing = [c for c in new_rows.columns if c not in existing.columns and c not in ("nav_series", "dates")]
    if missing:
        raise ValueError(f"columns absent from the ledger header: {missing}")
    full = sr.merge_trials(existing, new_rows.reindex(columns=existing.columns))
    added = full[full["fingerprint"] == BACKFILL_FINGERPRINT]
    added = added.set_index("book_key").loc[new_rows["book_key"]].reset_index()
    text = added.reindex(columns=existing.columns).to_csv(
        index=False, header=False, float_format="%.10g", lineterminator="\n")
    eol = b"\r\r\n" if b"\r\r\n" in before else (b"\r\n" if b"\r\n" in before else b"\n")
    if not before.endswith(eol):
        raise ValueError("trials.csv does not end with a line break")
    with path.open("ab") as fh:
        fh.write(text.encode("utf-8").replace(b"\n", eol))
    if not path.read_bytes().startswith(before):
        raise RuntimeError("existing ledger bytes changed")
    meta = {
        "run_id": BACKFILL_RUN_ID, "fingerprint": BACKFILL_FINGERPRINT, "snapshot": SNAPSHOT,
        "ran_at_utc": sr._utc_now(), "book_set": "wf02-sweep-backfill",
        "n_books_run": int(len(added)), "n_rows": int(len(added)),
        "kind": "backfill of unlogged T-262 Prove sweeps; no Live evaluation",
    }
    board = sr.build_scoreboard(full)
    sr._atomic_write_text(Path(ledger_dir) / sr.SCOREBOARD_CSV, board.to_csv(index=False, float_format="%.6g"))
    sr._atomic_write_text(Path(ledger_dir) / sr.SCOREBOARD_MD, sr.scoreboard_markdown(board, meta))
    sr.append_run(Path(ledger_dir), meta)
    return {"appended": int(len(added)), "m_total_cumulative": int(full["book_key"].nunique())}


def summarise(ledger_dir: Path, new_rows: pd.DataFrame) -> Dict[str, Any]:
    """Multiple-testing numbers before and after the backfill (nothing written)."""
    from reality_engine.processing import trading_limits as tl
    from reality_engine.research import strategy_runner as sr

    existing = sr.read_trials(ledger_dir)
    existing = existing[existing["fingerprint"] != BACKFILL_FINGERPRINT]
    out: Dict[str, Any] = {}
    frames = {
        "before": sr.recompute_global_stats(existing),
        "after": sr.merge_trials(existing, new_rows.reindex(columns=existing.columns)),
    }
    for label, df in frames.items():
        fam = df[(df["is_latest"] == True) & (df["phase"] == "prove")]  # noqa: E712
        m = int(df["book_key"].nunique())
        sr_var = float(fam["global_sr_var"].iloc[0])
        g = 0.5772156649015329
        from statistics import NormalDist

        z = NormalDist().inv_cdf
        floor = math.sqrt(sr_var) * ((1 - g) * z(1 - 1 / m) + g * z(1 - 1 / (m * math.e)))
        books = fam[fam["book"].str.startswith("t262_")]
        out[label] = {
            "m_total_cumulative": m,
            "global_sr_var": sr_var,
            "dsr_floor_sharpe_daily": floor,
            "dsr_floor_sharpe_annual": floor * math.sqrt(252),
            "bh_first_rank_cutoff": tl.BH_Q / m,
            "prove_survivors": int(sum(bool(v) for v in fam["global_bh_survive"])),
            "min_p_value": float(fam["p_value"].min()),
            "t262": {
                r["book"]: {"p": float(r["p_value"]), "q": float(r["global_bh_q"]),
                            "dsr": float(r["global_deflated_sharpe"])}
                for _, r in books.iterrows()
            },
        }
    return out


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    rp = sub.add_parser("replay")
    rp.add_argument("--scratch", type=Path, required=True)
    rp.add_argument("--out", type=Path, required=True)
    ad = sub.add_parser("append")
    ad.add_argument("--replay", type=Path, required=True)
    ad.add_argument("--log-dir", type=Path, required=True)
    ad.add_argument("--ledger-dir", type=Path, required=True)
    ad.add_argument("--report", type=Path, required=True)
    ad.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "replay":
        print(json.dumps(replay(args.scratch, args.out)))
        return 0

    with open(args.replay, "rb") as fh:
        data = pickle.load(fh)
    check = verify_against_logs(data["stdout"], args.log_dir)
    bad = {k: v for k, v in check.items() if not v["original"] == v["replayed"] == v["matched"]}
    ran_at = {
        script: datetime.datetime.fromtimestamp(
            (args.log_dir / f"{log}.log").stat().st_mtime, datetime.timezone.utc
        ).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        for script, log in SCRIPTS
    }
    registered = registered_params()
    found = distinct_trials(data["records"], registered)
    trials = found["trials"]
    rows = ledger_rows(trials, ran_at)
    report = {
        "evaluations": len(data["records"]),
        "evaluations_by_script": pd.Series([r["script"] for r in data["records"]]).value_counts().to_dict(),
        "log_check": check,
        "log_check_mismatches": bad,
        "evaluations_equal_to_registered_books": found["already_registered_evals"],
        "distinct_trials": len(trials),
        "distinct_nav_series": len({t["key"][1] for t in trials}),
        "distinct_parameter_sets": len({t["key"][0] for t in trials}),
        "no_kill_trials": sum(bool(t["no_kill"]) for t in trials),
        "stats": summarise(args.ledger_dir, rows),
    }
    if args.apply:
        if bad:
            raise RuntimeError(f"replay does not reproduce the original logs: {bad}")
        report["applied"] = append_to_ledger(args.ledger_dir, rows)
        evidence = args.ledger_dir / "sweep_evidence_t262"
        evidence.mkdir(exist_ok=True)
        for script, log in SCRIPTS:
            shutil.copy2(args.log_dir / f"{log}.log", evidence / f"{script}.{log}.log")
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k not in ("log_check", "stats")}, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
