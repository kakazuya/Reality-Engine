"""H03: the two pre-registered flow vetoes on the H01 and H02 long books.

Authority: ``tasks/backtests/H03_flow_veto_preregistration.md`` (T1-T6). Snapshot
read-only; results go to ``--out``; nothing here writes a store or the ledger
(``h03_ledger.py`` appends the ledger afterwards).

    python -m reality_engine.research.flow_signals --snapshot <truth_2026-11-04> \
        --start 2010-01-01 --out <dir>
    python -m reality_engine.harness.run_h03 --snapshot <truth_2026-11-04> \
        --signals <dir>/flow_signal.csv --out <dir>

Readings of the pre-registration, fixed before any H03 outcome was computed:

* ``e`` is the session before the t+1 open (entry index - 1) for both legs.
* A veto fires when the signal's ``date_known`` lies in sessions ``[e-w, e]`` of
  the snapshot's NSE calendar (w = 5 for V1, 20 for V2).
* The contrast is "stock-clustered (``h02_combine.cluster_diff``)", but
  ``cluster_diff`` clusters by entry month. Both are computed; a test passes
  only when it passes under both.
* The declared placebo permutes signal dates within stock-year. That keeps each
  stock-year's date set, so the veto flags cannot change. It is run as declared.
  An EXPLORATORY placebo (each signal redrawn to a random session of the same
  year) is reported beside it and never promotes anything.
* T5/T6 declare no p-value: they enter the six-test BH as p = 1. A sensitivity
  uses the paired filtered-minus-unfiltered daily-return Newey-West p instead.
  Their book condition is a pass requirement for that leg's two vetoes; T5/T6
  carry no pass of their own.
* Market regime = NIFTY 500 TRI at ``e`` above/below its 200-session mean.
* A year counts for the 4-of-5 rule only when it has kept AND vetoed events.
* The V1-only and V2-only books are EXPLORATORY (the pre-registration declares
  books for V12 only); they are logged in the ledger like any other trial.
* Live = 2026 entries only, in a fresh book; lots open at the last session are
  sold at that close with cost and tax.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from datetime import date, datetime, timezone
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from .adapter import ADTV, Panel, Quotes, inspect, load_filings, load_indexes, load_tax
from .benchmark import B5Path
from .book import run_book
from .cards.h02_combine import cluster_diff
from .cards.h02_deals import load_deals, pit_indices, shuffle_dates_within_stock_year
from .run_h01 import Evaluator, clean, progress
from .run_h02 import DealEvaluator
from .stats import bh_fdr, student_p

SEED = 20261205
DRAWS = 199
WINDOWS = {"V1": ("bad_quarter", 5), "V2": ("volume_spike_up", 20)}
VETOES = {"base": (), "V1": ("V1",), "V2": ("V2",), "V12": ("V1", "V2")}
LEGS = {"H01": 180, "H02": 60}
TESTS = (("T1", "H01", "V1"), ("T2", "H01", "V2"), ("T3", "H02", "V1"), ("T4", "H02", "V2"))
MIN_VETOED = 30
OPEN_EXIT = date(9999, 12, 31)


class VetoIndex:
    """Sorted signal session indices per entity, on the NSE calendar."""

    def __init__(self, calendar_days, entities, dates):
        self.days = np.asarray(calendar_days, dtype="datetime64[D]")
        idx = self.index_of(np.asarray(dates, dtype="datetime64[D]"))
        entities = np.asarray(entities).astype(str)
        keep = idx >= 0
        self.by_entity = {}
        for entity, i in zip(entities[keep], idx[keep]):
            self.by_entity.setdefault(entity, []).append(i)
        self.by_entity = {k: np.sort(np.asarray(v)) for k, v in self.by_entity.items()}

    def index_of(self, dates):
        """Exact session index, -1 when the date is not a session."""
        pos = np.searchsorted(self.days, dates)
        safe = np.minimum(pos, len(self.days) - 1)
        return np.where(self.days[safe] == dates, safe, -1)

    def fires(self, entities, decision_dates, width):
        """True where a signal sits in sessions [e-width, e]; never after e."""
        dates = np.asarray(decision_dates, dtype="datetime64[D]")
        e = np.searchsorted(self.days, dates, side="right") - 1
        out = np.zeros(len(dates), dtype=bool)
        for k, (entity, i) in enumerate(zip(np.asarray(entities).astype(str), e)):
            hits = self.by_entity.get(entity)
            if hits is not None and i >= 0:
                p = np.searchsorted(hits, i, side="right") - 1
                out[k] = p >= 0 and hits[p] >= i - width
        return out


def stock_cluster_diff(values, groups, vetoed):
    """kept mean - vetoed mean with a stock-clustered sandwich variance.

    One stock can sit in both legs, so the variance is of the difference's own
    per-stock influence sums (covariance between the legs is retained).
    """
    values = np.asarray(values, dtype=float)
    vetoed = np.asarray(vetoed, dtype=bool)
    n_b, n_a = int(vetoed.sum()), int((~vetoed).sum())
    out = {"n_a": n_a, "n_b": n_b, "diff": None, "t_stat": None, "p": 1.0, "clusters": 0}
    if not n_a or not n_b:
        return out
    mu_a, mu_b = values[~vetoed].mean(), values[vetoed].mean()
    out["diff"] = float(mu_a - mu_b)
    influence = np.where(vetoed, -(values - mu_b) / n_b, (values - mu_a) / n_a)
    _, inverse = np.unique(np.asarray(groups).astype(str), return_inverse=True)
    g = int(inverse.max()) + 1
    out["clusters"] = g
    if g < 2:
        return out
    var = g / (g - 1) * float(np.sum(np.bincount(inverse, weights=influence) ** 2))
    if var > 0:
        out["t_stat"] = out["diff"] / math.sqrt(var)
        out["p"] = student_p(out["t_stat"], g - 1)
    return out


def contrast(events, vetoed, days):
    """T1-T4 primary statistic plus the year and regime splits."""
    values = events["excess"].to_numpy(dtype=float)
    entries = events["entry_index"].to_numpy(dtype=int)
    month = cluster_diff(values[~vetoed], entries[~vetoed], values[vetoed], entries[vetoed],
                         days, student_p=student_p)
    stock = stock_cluster_diff(values, events["entity"], vetoed)

    def split(mask):
        kept, gone = values[mask & ~vetoed], values[mask & vetoed]
        both = len(kept) and len(gone)
        return {"n_kept": int(len(kept)), "n_vetoed": int(len(gone)),
                "mean_kept": float(kept.mean()) if len(kept) else None,
                "mean_vetoed": float(gone.mean()) if len(gone) else None,
                "diff": float(kept.mean() - gone.mean()) if both else None}

    years = days[entries].astype("datetime64[Y]").astype(int) + 1970 if len(entries) else entries
    regime = events["above_200dma"].to_numpy(dtype=bool)
    return {"n_events": int(len(values)), "n_vetoed": int(vetoed.sum()),
            "mean_all": float(values.mean()) if len(values) else None,
            "mean_kept": month["mean_a"], "mean_vetoed": month["mean_b"], "diff": month["diff"],
            "month_t": month["t_stat"], "month_p": month["p"],
            "stock_t": stock["t_stat"], "stock_p": stock["p"],
            "per_year": {str(int(y)): split(years == y) for y in np.unique(years)},
            "regimes": {"above": split(regime), "below": split(~regime)}}


def placebo(events, vetoed, signals, calendar, width, days, observed, *, redraw):
    """Share of draws whose kept-minus-vetoed contrast is >= the observed one."""
    rng = np.random.default_rng(SEED)
    entity = signals["company"].to_numpy().astype(str)
    dates = signals["date_known"].to_numpy(dtype="datetime64[D]")
    cal = np.asarray(calendar, dtype="datetime64[D]")
    years = dates.astype("datetime64[Y]")
    spans = [(np.flatnonzero(years == y), cal[cal.astype("datetime64[Y]") == y])
             for y in np.unique(years)]
    values = events["excess"].to_numpy(dtype=float)
    hits, valid, unchanged = 0, 0, 0
    for _ in range(DRAWS):
        if redraw:
            shuffled = dates.copy()
            for ids, sessions in spans:
                shuffled[ids] = rng.choice(sessions, len(ids))
        else:
            shuffled = shuffle_dates_within_stock_year(dates, entity, rng)
        flags = VetoIndex(cal, entity, shuffled).fires(events["entity"], events["decision_date"], width)
        unchanged += bool(np.array_equal(flags, vetoed))
        if flags.all() or not flags.any() or observed is None:
            continue
        valid += 1
        hits += (values[~flags].mean() - values[flags].mean()) >= observed - 1e-12
    return {"p": float(hits / valid) if valid else 1.0, "valid_draws": valid,
            "draws_with_unchanged_flags": unchanged, "draws": DRAWS, "seed": SEED}


class Leg:
    """Everything one window (prove or live) needs, built from the snapshot."""

    def __init__(self, path, phase):
        self.phase = phase
        con = duckdb.connect(str(path), read_only=True)
        con.execute("SET threads=2")
        con.execute("SET memory_limit='3GB'")
        inspect(con)
        self.rules = load_tax(con)
        if phase == "prove":
            end, cutoff, self.years = "2025-12-31", "2026-01-01", (2021, 2025)
        else:
            end = str(con.execute("SELECT max(date) FROM index_tri WHERE index_name='NIFTY 50'"
                                  ).fetchone()[0])[:10]
            cutoff, self.years = "2027-01-01", (2026, 2026)
        self.records, _ = load_filings(con, cutoff=cutoff)
        self.panel = Panel(con, end=end)
        first = date(self.years[0], 1, 1)
        self.benchmark = B5Path(load_indexes(con, end=end), self.panel.calendar, self.rules,
                                start=first, end=date.fromisoformat(end))
        n500 = con.execute("SELECT cast(date AS DATE) AS date, tri FROM index_tri "
                           "WHERE upper(index_name)='NIFTY 500' AND date<=? ORDER BY 1", [end]).df()
        self.n500_dates = n500["date"].to_numpy(dtype="datetime64[D]")
        tri = n500["tri"].astype(float)
        self.n500_above = (tri >= tri.rolling(200, min_periods=200).mean()).to_numpy()
        con.close()
        self.nav, _ = self.benchmark.book_nav()
        self.path, self.end = path, end

    def above(self, dates):
        pos = np.searchsorted(self.n500_dates, np.asarray(dates, dtype="datetime64[D]"), side="right") - 1
        return self.n500_above[np.maximum(pos, 0)]

    def frame(self, entity, entry, horizon, excess):
        """Common event schema. excess is NaN while the hold is incomplete."""
        days = self.panel.days
        decision = days[entry - 1]
        return pd.DataFrame({
            "entity": np.asarray(entity).astype(str), "entry_index": entry,
            "decision_date": decision, "above_200dma": self.above(decision),
            "entry": [self.panel.calendar.days[i] for i in entry],
            "exit": [self.panel.calendar.days[i + horizon] if i + horizon < len(days) else OPEN_EXIT
                     for i in entry],
            "excess": excess})

    def h01(self):
        """Positive PAT surprise, both known, 180 sessions."""
        horizon, p = LEGS["H01"], self.panel

        class Window(Evaluator):
            DECISION_START = f"{self.years[0]}-01-01"
            DECISION_END = f"{self.years[1] + 1}-01-01"

        ev = Window(self.records, p, self.benchmark, self.rules, horizons=(horizon,))
        meta = ev.timing_meta(ev.original, ev.original + ev.lag, "both_known_next_open")
        ids = np.flatnonzero(meta["qualified"] & (ev.scores[:, 0] > 0))
        entry = meta["entry_indices"][ids]
        excess = np.full(len(ids), np.nan)
        done = entry + horizon < len(p.days)
        excess[done] = ev.returns(entry[done], ev.columns[ids[done]], horizon)["excess"]
        return self.frame([self.records[i]["entity"] for i in ids], entry, horizon, excess)

    def h02(self):
        """M1 net institutional bulk/block buy >= Rs 1 crore, 60 sessions."""
        horizon, p = LEGS["H02"], self.panel
        live = self.phase == "live"
        data = load_deals(self.path, end=self.end) if live else load_deals(self.path)

        class Window(DealEvaluator):
            DATE_START = f"{self.years[0]}-01-01"
            DATE_END = f"{self.years[1]}-12-31"

        ev = Window(data, p, self.benchmark, self.rules)
        cols, dates = ev.cols["M1"], ev.dates["M1"]
        signal, entry = pit_indices(p.days, dates)
        t = len(p.days)
        ok = ((cols >= 0) & (signal >= 0) & (entry < t)
              & (dates >= np.datetime64(Window.DATE_START)) & (dates <= np.datetime64(Window.DATE_END)))
        safe_e, safe_s, safe_c = np.minimum(entry, t - 1), np.maximum(signal, 0), np.maximum(cols, 0)
        op = p.open[safe_e, safe_c]
        ok &= p.u1[safe_s, safe_c] & np.isfinite(op) & (op > 0)
        ids = np.flatnonzero(ok)
        done = ev.evaluate_dates(cols, dates, horizon)
        by_id = dict(zip(done["ids"], done["excess"]))
        excess = np.array([by_id.get(i, np.nan) for i in ids], dtype=float)
        self.deal_audit = {k: data.audit[k] for k in ("raw_rows", "unmatched_rows", "m1_rows")}
        return self.frame(ev.issuers["M1"][ids], entry[ids], horizon, excess)

    def book(self, events):
        live = self.phase == "live"
        rows = events if live else events[events["exit"] != OPEN_EXIT]
        listed = [{"isin": r.entity, "entry": r.entry, "exit": r.exit, "sign": "positive"}
                  for r in rows.itertuples()]
        return run_book(listed, self.panel.calendar, Quotes(self.panel), ADTV(self.panel),
                        self.rules, self.nav, window=self.years, open_ended=live)


def book_row(book, n_admissible, n_vetoed):
    """Summary in the strategy ledger's own column names and statistics."""
    from reality_engine.research.factor_weights import newey_west_tstat
    from reality_engine.research.forward_backtest import _period_return_stats_from_returns

    path = book["nav"]
    s = np.array([r["allocation_nav"] for r in path], dtype=float)
    b = np.array([r["b5_unit_nav"] for r in path], dtype=float)
    excess = (s[1:] / s[:-1] - 1) - (b[1:] / b[:-1] - 1)
    t = newey_west_tstat(excess, lags=10)
    p = 1.0
    if math.isfinite(t):
        two = student_p(t, len(excess) - 1)
        p = 0.5 * two if t > 0 else 1 - 0.5 * two
    kill = book["kill_date"]
    reason = None
    if kill is not None:
        at = next(r for r in path if r["date"] == kill)
        reason = "strategy_dd_gt_8pct" if at["drawdown"] > 0.08 else "portfolio_breach"
    stats = _period_return_stats_from_returns(excess)
    days = [r["date"] for r in path]
    initial = book["initial_allocation_inr"]
    return {
        "status": "ok", "start": str(days[0]), "end": str(days[-1]), "days": len(days),
        "years": (days[-1] - days[0]).days / 365.25, "initial_alloc_inr": initial,
        "final_alloc_inr": book["final_allocation_inr"], "strategy_cagr": book["allocation_cagr"],
        "b5_cagr": book["b5_cagr"], "excess_cagr": book["excess_cagr"],
        "total_return": book["final_allocation_inr"] / initial - 1,
        "b5_total_return": float(b[-1] - 1),
        "portfolio_cagr": book["total_capital_cagr"], "max_strategy_dd": book["max_drawdown"],
        "max_portfolio_dd": book["portfolio_max_drawdown"],
        "strategy_killed_flag": reason == "strategy_dd_gt_8pct",
        "portfolio_breach_flag": reason == "portfolio_breach",
        "kill_date": str(kill) if kill else None, "kill_reason": reason,
        "costs_inr": book["costs_inr"], "taxes_inr": book["taxes_inr"],
        "trades": sum(f["side"] == "buy" for f in book["fills"]),
        "vetoed_count": int(n_vetoed), "n_admissible_events": int(n_admissible),
        "days_invested": sum(r["positions"] > 0 for r in path),
        "unresolved_holdings": len(book["unresolved_holdings"]),
        "sharpe_period": stats["sharpe_period"], "sharpe_ann": stats["sharpe_ann"],
        "skew": stats["skew"], "kurt": stats["kurt"], "n_obs": stats["n_obs"],
        "excess_nw_t": t, "p_value": p,
    }


def paired_p(filtered, base):
    """Two-sided Newey-West p of the filtered-minus-unfiltered daily return."""
    from reality_engine.research.factor_weights import newey_west_tstat

    a = np.array([r["allocation_nav"] for r in filtered["nav"]], dtype=float)
    b = np.array([r["allocation_nav"] for r in base["nav"]], dtype=float)
    diff = (a[1:] / a[:-1]) - (b[1:] / b[:-1])
    t = newey_west_tstat(diff, lags=10)
    return float(student_p(t, len(diff) - 1)) if math.isfinite(t) else 1.0


def verdicts(contrasts, books, paired):
    """The pre-registered pass bar on the Prove window."""
    tests = {}
    for test, leg, veto in TESTS:
        tests[test] = dict(contrasts[test], leg=leg, veto=veto)
    book_ok = {}
    for leg in LEGS:
        base, filt = books[leg]["base"], books[leg]["V12"]
        book_ok[leg] = not (filt["strategy_cagr"] < base["strategy_cagr"]
                            and filt["max_strategy_dd"] > base["max_strategy_dd"])
    out = {}
    for method in ("month", "stock"):
        ps = [tests[t][f"{method}_p"] if tests[t]["n_vetoed"] >= MIN_VETOED else 1.0
              for t, _, _ in TESTS]
        out[method] = bh_fdr(ps + [1.0, 1.0])
        out[method + "_paired_sensitivity"] = bh_fdr(ps + [paired["H01"], paired["H02"]])
    result = {}
    for k, (test, leg, veto) in enumerate(TESTS):
        row = tests[test]
        years = [y["diff"] for y in row["per_year"].values() if y["diff"] is not None]
        checks = {
            "enough_vetoed_events": row["n_vetoed"] >= MIN_VETOED,
            "bh_q_le_010": max(out["month"][k], out["stock"][k]) <= 0.10,
            "placebo_p_le_010": row["placebo"]["p"] <= 0.10,
            "kept_beats_vetoed_in_4_years": sum(d > 0 for d in years) >= 4,
            "kept_beats_vetoed_both_regimes": all(
                r["diff"] is not None and r["diff"] > 0 for r in row["regimes"].values()),
            "leg_v12_book_not_worse_on_both": book_ok[leg],
        }
        result[test] = {"leg": leg, "veto": veto, "bh_q_month": out["month"][k],
                        "bh_q_stock": out["stock"][k],
                        "bh_q_month_paired_sensitivity": out["month_paired_sensitivity"][k],
                        "bh_q_stock_paired_sensitivity": out["stock_paired_sensitivity"][k],
                        "years_positive": sum(d > 0 for d in years), "years_tested": len(years),
                        "checks": checks, "pass": all(checks.values())}
    for k, (test, leg) in enumerate((("T5", "H01"), ("T6", "H02")), start=4):
        result[test] = {"leg": leg, "veto": "V12", "bh_q": out["month"][k],
                        "paired_p": paired[leg], "not_worse_on_both_cagr_and_drawdown": book_ok[leg]}
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="H03 pre-registered flow-veto comparison")
    parser.add_argument("--snapshot", required=True)
    parser.add_argument("--signals", required=True, help="flow_signal.csv from flow_signals")
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    path, out = Path(args.snapshot), Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    signals = pd.read_csv(args.signals, usecols=["company", "date_known", "signal"],
                          parse_dates=["date_known"])
    con = duckdb.connect(str(path), read_only=True)
    calendar = con.execute("SELECT DISTINCT date FROM px_daily WHERE exch='NSE' ORDER BY 1"
                           ).df()["date"].to_numpy(dtype="datetime64[D]")
    con.close()
    parts = {v: signals[signals["signal"].eq(name)].reset_index(drop=True)
             for v, (name, _) in WINDOWS.items()}
    indexes = {v: VetoIndex(calendar, p["company"], p["date_known"].to_numpy(dtype="datetime64[D]"))
               for v, p in parts.items()}

    result = {"snapshot": path.name, "snapshot_sha_note": "read-only",
              "ran_at_utc": datetime.now(timezone.utc).isoformat(),
              "signals_sha256": hashlib.sha256(Path(args.signals).read_bytes()).hexdigest(),
              "signal_counts": {v: int(len(p)) for v, p in parts.items()},
              "phases": {}}
    event_rows = []
    for phase in ("prove", "live"):
        progress(f"H03 {phase}: loading snapshot")
        leg_data = Leg(path, phase)
        events = {"H01": leg_data.h01()}
        progress(f"H03 {phase}: H02 deals")
        events["H02"] = leg_data.h02()
        block = {"window_end": leg_data.end, "deal_audit": leg_data.deal_audit,
                 "contrasts": {}, "books": {}, "event_means": {}}
        paired = {}
        for leg, frame in events.items():
            flags = {v: indexes[v].fires(frame["entity"], frame["decision_date"], WINDOWS[v][1])
                     for v in WINDOWS}
            for v in WINDOWS:
                frame[v] = flags[v]
            event_rows.append(frame.assign(phase=phase, leg=leg))
            complete = np.isfinite(frame["excess"].to_numpy())
            block["event_means"][leg] = {"admissible": int(len(frame)),
                                         "completed_holds": int(complete.sum())}
            books = {}
            for name, parts_used in VETOES.items():
                drop = np.zeros(len(frame), dtype=bool)
                for v in parts_used:
                    drop |= flags[v]
                progress(f"H03 {phase} {leg} {name}: book")
                books[name] = leg_data.book(frame[~drop])
                block["books"].setdefault(leg, {})[name] = book_row(books[name], len(frame), drop.sum())
                kept = frame.loc[complete & ~drop, "excess"]
                block["event_means"][leg][name] = {
                    "n": int(len(kept)), "mean_excess": float(kept.mean()) if len(kept) else None,
                    "median_excess": float(kept.median()) if len(kept) else None}
            paired[leg] = paired_p(books["V12"], books["base"])
        for test, leg, veto in TESTS:
            frame = events[leg]
            done = frame[np.isfinite(frame["excess"])].reset_index(drop=True)
            flags = done[veto].to_numpy(dtype=bool)
            row = contrast(done, flags, leg_data.panel.days)
            if phase == "prove":
                progress(f"H03 {test}: placebos")
                args_ = (done, flags, parts[veto], calendar, WINDOWS[veto][1],
                         leg_data.panel.days, row["diff"])
                row["placebo"] = placebo(*args_, redraw=False)
                row["placebo_exploratory_redraw"] = placebo(*args_, redraw=True)
            block["contrasts"][test] = row
        block["paired_book_p"] = paired
        if phase == "prove":
            block["verdicts"] = verdicts(block["contrasts"], block["books"], paired)
        result["phases"][phase] = block
        del leg_data

    pd.concat(event_rows, ignore_index=True).to_csv(out / "H03_events.csv.gz", index=False,
                                                    compression="gzip")
    (out / "H03_results.json").write_text(
        json.dumps(clean(result), indent=1, allow_nan=False) + "\n", encoding="utf-8")
    progress(f"H03 done: {out / 'H03_results.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
