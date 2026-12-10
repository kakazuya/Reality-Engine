"""T-307 (W8 Colab item 1): resumable shuffled-date placebo batch.

Runs N same-date-shuffle placebo replications per book spec and writes one
parquet of null excess CAGRs per book. All placebo maths is factor_loop's:
each replication is one ``factor_loop.compute_placebos(..., draws=1,
seed=...)`` call (fast cost-only path, observed cash scales reused,
``placebo_basis=pre_tax_cost_only``), so a batch p-value from these rows is
exactly the ledger placebo p-value with more draws. Nothing here writes a
ledger row or a post-mortem, and live/2026-touching specs are refused.

Resumable: results are appended after every chunk with an atomic parquet
replace; on restart, replication ids already in the output parquet are
skipped. Parallel: joblib across CPU cores where the platform allows it
(fork start method shares the built EngineData; other platforms fall back
to chunk-pickled loky tasks, then to serial on any parallel failure).

    python -m reality_engine.research.placebo_batch \
        --specs colab/placebo_books.json \
        --frames-dir inputs/frames \
        --panel inputs/forward_panel.parquet \
        --extra-feature inputs/insider_features.parquet \
        --extra-feature inputs/forecaster_scores_13src.parquet \
        --extra-feature inputs/w7_quantity_features.parquet \
        --n 1000 --out-dir outputs/placebo --n-jobs -1

Snapshot mode (laptop, duckdb present) instead of --frames-dir:

    python -m reality_engine.research.placebo_batch \
        --specs colab/placebo_books.json \
        --snapshot D:/.../truth_2026-12-08.duckdb \
        --panel D:/RealityEngine/t260_v5/forward_panel.parquet \
        --n 1000 --out-dir outputs/placebo --n-jobs -1
"""

from __future__ import annotations

import argparse
import json
import math
import os
import time
from pathlib import Path

import numpy as np
import pandas as pd

from reality_engine.research import factor_loop as fl

COLUMNS = ["book_id", "spec_hash", "rep_id", "seed", "null_excess_cagr",
           "observed_excess_cagr_pretax", "placebo_basis"]


# --------------------------------------------------------------------------- #
# Book specs and guards
# --------------------------------------------------------------------------- #
def load_books(path) -> list[dict]:
    """Load [{"book_id": ..., "spec": {...}}, ...] (or {"books": [...]})."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    books = raw["books"] if isinstance(raw, dict) else raw
    out = []
    for b in books:
        spec = fl.TrialSpec.from_dict(b["spec"])
        _guard_spec(spec, str(b["book_id"]))
        out.append({"book_id": str(b["book_id"]), "spec": spec,
                    "label": str(b.get("label", ""))})
    return out


def _guard_spec(spec: fl.TrialSpec, book_id: str) -> None:
    if spec.phase == "live":
        raise ValueError(f"{book_id}: phase='live' refused (no 2026 fits/looks)")
    _lo, hi = fl.run_window(spec)
    if str(hi) >= "2026-01-01":
        raise ValueError(f"{book_id}: window end {hi} touches 2026; refused")


# --------------------------------------------------------------------------- #
# EngineData builders (snapshot duckdb, or exported frames for Colab)
# --------------------------------------------------------------------------- #
def build_data_snapshot(snapshot, panel_path, extra_paths, specs, cache_dir) -> fl.EngineData:
    need_atr = any(s.stop_rule and "atr_mult" in s.stop_rule for s in specs)
    market_start, index_start = fl._warmup_starts(list(specs))
    return fl.build_engine_data(
        Path(snapshot), Path(panel_path),
        extra_feature_paths=[Path(p) for p in extra_paths],
        cache_dir=Path(cache_dir), need_atr=need_atr,
        market_start=market_start, index_start=index_start)


def build_data_frames(frames_dir, panel_path, extra_paths) -> fl.EngineData:
    """Same prep as build_engine_data, from exported parquet frames.

    frames_dir holds px_cache.parquet (daily market, the w3 cache file),
    index_closes.parquet (name, date, close) and tax_rules.json (the
    load_tax_rules list). This is the Colab path: no 11 GB snapshot upload.
    """
    frames = Path(frames_dir)
    prep = fl.fb.prepare_forward_panel(pd.read_parquet(panel_path))
    prep = fl._normalize_panel(prep)
    isin_map = fl._isin_entity_map(prep)
    for xp in extra_paths or ():
        prep = fl.pit_join_features(prep, pd.read_parquet(Path(xp)),
                                    isin_to_entity=isin_map,
                                    isin_windows=fl._panel_isin_windows(prep))
        prep = fl._normalize_panel(prep)
    daily = pd.read_parquet(frames / "px_cache.parquet")
    idx_df = pd.read_parquet(frames / "index_closes.parquet")
    index_closes = {str(n): [(str(d)[:10], float(v)) for d, v in
                             zip(g["date"], g["close"])]
                    for n, g in idx_df.groupby("name")}
    tax_rules = json.loads((frames / "tax_rules.json").read_text(encoding="utf-8"))
    return fl.build_engine_data_from_frames(
        prep, daily, index_closes, snapshot_name="frames",
        tax_rules=tax_rules)


def export_frames(snapshot, out_dir, cache_dir) -> Path:
    """Export px cache + index closes + tax rules from a snapshot (read-only)."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    snap = Path(snapshot)
    cache = fl._cache_path(Path(cache_dir), snap, fl.MARKET_START)
    if not cache.exists():
        raise FileNotFoundError(f"px cache not found: {cache} (run a laptop "
                                "trial once so factor_loop builds it)")
    daily = pd.read_parquet(cache)
    daily.to_parquet(out / "px_cache.parquet", index=False)
    con = fl.fb.connect_duckdb_ro(snap)
    try:
        closes = fl.fb.load_index_closes_from_duckdb(
            con, start=fl.INDEX_START[:10], end=fl.DATA_END)
        tax_rules = fl.load_tax_rules(con)
    finally:
        con.close()
    rows = [{"name": n, "date": str(d)[:10], "close": float(v)}
            for n, pairs in closes.items() for d, v in pairs]
    pd.DataFrame(rows).sort_values(["name", "date"]).to_parquet(
        out / "index_closes.parquet", index=False)
    (out / "tax_rules.json").write_text(json.dumps(tax_rules), encoding="utf-8")
    return out


# --------------------------------------------------------------------------- #
# One replication = one factor_loop compute_placebos(draws=1) call
# --------------------------------------------------------------------------- #
def _observed(spec, data):
    ranked, veto, _scores = fl._prepare_signals(spec, data)
    result = fl._run_book(spec, data, ranked, veto)
    verdict = fl.compute_verdict(spec, data, result)
    return ranked, veto, result, float(verdict["strongest_cagr"])


def _reps(ctx: dict, seeds) -> list[float]:
    out = []
    for seed in seeds:
        pb = fl.compute_placebos(ctx["spec"], ctx["data"], ctx["result"],
                                 ctx["ranked"], ctx["veto"], ctx["strongest"],
                                 draws=1, seed=int(seed))
        vals = pb["placebo_excess_cagrs"]
        out.append(float(vals[0]) if vals else float("nan"))
    return out


_WORKER_CTX: dict = {}


def _chunk_worker(seeds):
    """Fork path: ctx inherited via the _WORKER_CTX module global."""
    return _reps(_WORKER_CTX, seeds)


def _chunk_worker_ctx(args):
    """Loky path: ctx pickled with each chunk task."""
    ctx, seeds = args
    return _reps(ctx, seeds)


def _run_chunks(ctx, chunks, n_jobs) -> list[list[float]]:
    if int(n_jobs) == 1 or len(chunks) <= 1:
        return [_reps(ctx, c) for c in chunks]
    from joblib import Parallel, delayed

    # Fork (Linux/Colab): workers inherit the built EngineData, no repickle.
    try:
        import multiprocessing as mp

        if "fork" in mp.get_all_start_methods():
            _WORKER_CTX.clear()
            _WORKER_CTX.update(ctx)
            return Parallel(backend="multiprocessing", n_jobs=n_jobs)(
                delayed(_chunk_worker)(c) for c in chunks)
    except Exception as exc:  # fall through to loky, then serial
        print(f"[placebo] fork parallel failed ({exc}); trying loky", flush=True)
    try:
        return Parallel(prefer="processes", n_jobs=n_jobs)(
            delayed(_chunk_worker_ctx)((ctx, c)) for c in chunks)
    except Exception as exc:
        print(f"[placebo] joblib parallel failed ({exc}); running serial", flush=True)
        return [_reps(ctx, c) for c in chunks]


# --------------------------------------------------------------------------- #
# Resumable per-book batch
# --------------------------------------------------------------------------- #
def _write_atomic(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp.parquet")
    frame.to_parquet(tmp, index=False)
    os.replace(tmp, path)


def run_book_placebos(book_id: str, spec: fl.TrialSpec, data: fl.EngineData,
                      out_path, n: int = 1000, n_jobs: int = 1,
                      chunk_size: int = 25, seed_base: int = 20261210) -> dict:
    _guard_spec(spec, book_id)
    out_path = Path(out_path)
    spec_hash = spec.spec_hash()
    frame = pd.DataFrame(columns=COLUMNS)
    if out_path.exists():
        frame = pd.read_parquet(out_path)
        if len(frame) and (str(frame["spec_hash"].iloc[0]) != spec_hash
                           or str(frame["book_id"].iloc[0]) != book_id):
            raise ValueError(f"{out_path}: existing rows for a different book/spec; "
                             "move the file aside to restart this book")
        frame = frame[frame["rep_id"] < int(n)].copy()
    base_frame = frame.copy()
    done = set(int(r) for r in frame["rep_id"]) if len(frame) else set()
    todo = [r for r in range(int(n)) if r not in done]
    t0 = time.perf_counter()
    if todo:
        ranked, veto, result, strongest = _observed(spec, data)
        pb0 = fl.compute_placebos(spec, data, result, ranked, veto, strongest,
                                  draws=0, seed=int(seed_base))
        observed = float(pb0["observed_excess_cagr_pretax"])
        ctx = {"spec": spec, "data": data, "result": result, "ranked": ranked,
               "veto": veto, "strongest": strongest}
        new_rows = []
        # Wave at a time: a wave is split into per-core sub-chunks for joblib,
        # then written to disk, so an interruption loses at most one wave.
        jobs = int(n_jobs) if int(n_jobs) > 0 else (os.cpu_count() or 1)
        wave_size = max(int(chunk_size), int(chunk_size) * max(1, jobs)) \
            if int(n_jobs) != 1 else int(chunk_size)
        waves = [todo[i:i + wave_size] for i in range(0, len(todo), wave_size)]
        for wave in waves:
            seeds_wave = [int(seed_base) + r for r in wave]
            if int(n_jobs) == 1:
                vals = _reps(ctx, seeds_wave)
            else:
                subs = [seeds_wave[i::jobs] for i in range(jobs) if seeds_wave[i::jobs]]
                parts = _run_chunks(ctx, subs, n_jobs)
                vals = [float("nan")] * len(seeds_wave)
                for sub, part in zip(subs, parts):
                    for seed, val in zip(sub, part):
                        vals[seed - int(seed_base) - wave[0]] = float(val)
            for seed, val in zip(seeds_wave, vals):
                new_rows.append({
                    "book_id": book_id, "spec_hash": spec_hash,
                    "rep_id": int(seed) - int(seed_base), "seed": int(seed),
                    "null_excess_cagr": float(val),
                    "observed_excess_cagr_pretax": observed,
                    "placebo_basis": fl.PLACEBO_BASIS,
                })
            joined = pd.concat([base_frame, pd.DataFrame(new_rows)],
                               ignore_index=True) if len(base_frame) \
                else pd.DataFrame(new_rows, columns=COLUMNS)
            _write_atomic(joined.sort_values("rep_id").reset_index(drop=True), out_path)
            frame = joined
            print(f"[placebo] {book_id}: {len(frame)}/{n} reps "
                  f"({time.perf_counter() - t0:.1f}s)", flush=True)
    nulls = frame["null_excess_cagr"].dropna().to_numpy(dtype=float) if len(frame) else np.array([])
    observed = float(frame["observed_excess_cagr_pretax"].iloc[0]) if len(frame) else float("nan")
    p_value = fl.tl.placebo_p(observed, [float(v) for v in nulls]) \
        if len(nulls) and math.isfinite(observed) else float("nan")
    return {
        "book_id": book_id, "spec_hash": spec_hash, "n_done": int(len(frame)),
        "n_target": int(n), "observed_excess_cagr_pretax": observed,
        "placebo_p": float(p_value),
        "placebo_mean": float(np.mean(nulls)) if len(nulls) else float("nan"),
        "placebo_basis": fl.PLACEBO_BASIS,
        "seed_base": int(seed_base),
        "seconds": round(time.perf_counter() - t0, 1),
    }


def run_placebo_batch(books, data, out_dir, n: int = 1000, n_jobs: int = -1,
                      chunk_size: int = 25, seed_base: int = 20261210) -> list[dict]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    summaries = []
    for b in books:
        summaries.append(run_book_placebos(
            b["book_id"], b["spec"], data, out / f"{b['book_id']}_placebo.parquet",
            n=n, n_jobs=n_jobs, chunk_size=chunk_size, seed_base=seed_base))
    summary_path = out / "placebo_summary.json"
    prev = {}
    if summary_path.exists():
        prev = {s["book_id"]: s for s in json.loads(summary_path.read_text(encoding="utf-8"))}
    prev.update({s["book_id"]: s for s in summaries})
    tmp = summary_path.with_name("placebo_summary.tmp.json")
    tmp.write_text(json.dumps(list(prev.values()), indent=2), encoding="utf-8")
    os.replace(tmp, summary_path)
    return summaries


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="W8 shuffled-date placebo batch (T-307)")
    ap.add_argument("--specs", required=True, help="books json (colab/placebo_books.json)")
    ap.add_argument("--panel", required=True, help="forward panel parquet")
    ap.add_argument("--snapshot", default=None, help="truth snapshot duckdb (laptop mode)")
    ap.add_argument("--frames-dir", default=None,
                    help="exported frames dir (px_cache/index_closes/tax_rules); "
                         "Colab mode, no snapshot needed")
    ap.add_argument("--extra-feature", action="append", default=[],
                    help="extra feature parquet (repeatable)")
    ap.add_argument("--cache-dir", default="D:/RealityEngine/w3/cache")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--n", type=int, default=1000)
    ap.add_argument("--n-jobs", type=int, default=-1)
    ap.add_argument("--chunk-size", type=int, default=25)
    ap.add_argument("--seed-base", type=int, default=20261210)
    ap.add_argument("--books", default=None, help="comma list to run a subset")
    args = ap.parse_args(argv)
    if bool(args.snapshot) == bool(args.frames_dir):
        ap.error("give exactly one of --snapshot or --frames-dir")
        return 2
    books = load_books(args.specs)
    if args.books:
        want = {b.strip() for b in args.books.split(",") if b.strip()}
        books = [b for b in books if b["book_id"] in want]
        if not books:
            ap.error(f"--books matched nothing: {args.books}")
            return 2
    t0 = time.perf_counter()
    if args.snapshot:
        data = build_data_snapshot(args.snapshot, args.panel, args.extra_feature,
                                   [b["spec"] for b in books], args.cache_dir)
    else:
        data = build_data_frames(args.frames_dir, args.panel, args.extra_feature)
    summaries = run_placebo_batch(
        books, data, args.out_dir, n=args.n, n_jobs=args.n_jobs,
        chunk_size=args.chunk_size, seed_base=args.seed_base)
    for s in summaries:
        print(s)
    print(f"placebo batch done in {time.perf_counter() - t0:.1f}s "
          f"(~{(time.perf_counter() - t0) / 3600 * 12:.2f} Colab units at "
          "12 units/hour on a GPU runtime; CPU runtime rates differ)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
