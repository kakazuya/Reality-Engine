"""Count the WF-05 information-speed tests in the strategy ledger (FRAMEWORK s5).

Two sets of event measurements from the WF-05 audit, both on data ending
2025-12-31: the after-day-0 cells and the T-259 re-run without 2026. Shivam
approved counting them on 8 Dec 2026. They are not books and had no
pre-registered direction, so every row is ``status=event_test`` with no
p-value: it raises ``m_total_cumulative`` and counts as p=1 in BH. The measured
t-statistics are kept in the description.

One trial is one row. A row whose every measured value equals an earlier row of
the same event type is dropped, because its filter changed nothing (unlike
``sweep_backfill``, which counts identical results from different parameters).

Dry run unless ``--apply``. Safe to re-run: rows already present are not added
again. ``trials.csv`` keeps its existing bytes.

    python -m reality_engine.research.wf05_ledger --cells <after_day0.csv> \
        --summary <summary.csv> [--ledger-dir DIR] [--apply]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from reality_engine.research import strategy_runner as sr

FINGERPRINT = "wf05-infospeed-truth_2026-12-05.duckdb"
RUN_ID = "20261208-wf05-infospeed"
SNAPSHOT = "truth_2026-12-05.duckdb"
DATA_END = "2025-12-31"
BACKUPS = Path("D:/RealityEngine/backups")
EVIDENCE_DIR = "event_evidence_wf05"
FILES = (sr.TRIALS_FILE, sr.SCOREBOARD_CSV, sr.SCOREBOARD_MD, sr.RUNS_FILE)


def _slug(text):
    text = re.sub(r"\([^)]*\)", "", text).replace(">", " above ").replace("<", " below ")
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def _row(test_set, name, params, description):
    payload = {"audit": "WF-05", "set": test_set, "snapshot": SNAPSHOT, "end": DATA_END, **params}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:12]
    return {"run_id": RUN_ID, "snapshot": SNAPSHOT, "fingerprint": FINGERPRINT,
            "spec_hash": digest, "book_key": f"{name}@{digest}", "book": name,
            "phase": "prove", "status": "event_test", "end": DATA_END,
            "description": description}


def _fmt(value, scale=1.0):
    return "-" if pd.isna(value) else f"{value * scale:.2f}"


def distinct_cells(cells):
    """After-day-0 cells with exact repeats (same measured values) removed."""
    return cells.drop_duplicates([c for c in cells.columns if c != "cell"])


def distinct_summary(summary):
    """Re-run rows with exact repeats within an event type removed.

    ``q_*`` columns are corrections over the whole table, not measurements.
    """
    measured = [c for c in summary.columns
                if c not in ("split", "level") and not c.startswith("q_")]
    return summary.drop_duplicates(measured)


def ledger_rows(cells, summary):
    rows = []
    for r in distinct_cells(cells).to_dict("records"):
        rows.append(_row(
            "after_day0", f"wf05_ad0_{_slug(r['cell'])}", {"cell": r["cell"]},
            f"WF-05 after day 0 to session 60 vs own placebo: {r['cell']}; n={r['n']}, "
            f"mean {_fmt(r['after_d0_to_60_pct'])}%, event t {_fmt(r['t_event_nw'])}, "
            f"month t {_fmt(r['t_month'])}; event test, no p-value"))
    for r in distinct_summary(summary).to_dict("records"):
        params = {k: str(r[k]) for k in ("etype", "split", "level")}
        drift = r["drift60"] - r["drift60_placebo"]
        rows.append(_row(
            "t259_rerun", "wf05_t259_" + _slug(" ".join(params.values())), params,
            f"WF-05 T-259 re-run without 2026: {params['etype']} {params['split']}={params['level']}; "
            f"n={r['n']}, signed 60 minus placebo {_fmt(r.get('xp60'), 100)}% (t {_fmt(r.get('xp60_t'))}), "
            f"drift 60 minus placebo {_fmt(drift, 100)}% (t {_fmt(r['drift60_excess_t'])}); "
            "event test, no p-value"))
    out = pd.DataFrame(rows)
    if out["book_key"].duplicated().any() or out["book"].duplicated().any():
        raise ValueError("two WF-05 tests share a name or key")
    return out


def plan(ledger_dir, new_rows):
    """(existing, full ledger after the append, rows still to add)."""
    existing = sr.read_trials(ledger_dir)
    if existing.empty:
        raise ValueError(f"no ledger at {ledger_dir}")
    missing = [c for c in new_rows.columns if c not in existing.columns]
    if missing:
        raise ValueError(f"ledger lacks columns {missing}")
    keys = set(new_rows["book_key"])
    present = set(existing["book_key"]) & keys
    if present == keys:
        return existing, existing, new_rows.iloc[0:0]
    if present or FINGERPRINT in set(existing["fingerprint"]):
        raise RuntimeError("the ledger holds only part of the WF-05 rows, or different ones; "
                           "restore from the backup or inspect by hand")
    full = sr.merge_trials(existing, new_rows.reindex(columns=existing.columns))
    if len(full) != len(existing) + len(new_rows):
        raise RuntimeError("merge dropped or duplicated ledger rows")
    return existing, full, new_rows


def append(ledger_dir, new_rows, *, inputs=(), backup_dir=BACKUPS, now=None):
    ledger_dir, backup_dir = Path(ledger_dir), Path(backup_dir)
    now = now or datetime.now(timezone.utc)
    path = ledger_dir / sr.TRIALS_FILE
    before = path.read_bytes()
    stamped = new_rows.assign(ran_at_utc=now.strftime("%Y-%m-%dT%H:%M:%S.%fZ"))
    existing, full, todo = plan(ledger_dir, stamped)
    recorded = any(r.get("run_id") == RUN_ID for r in sr.read_runs(ledger_dir))
    result = {"rows_appended": len(todo), "m_before": int(existing["book_key"].nunique()),
              "m_after": int(full["book_key"].nunique())}
    if todo.empty and recorded:
        return result

    backup_dir.mkdir(parents=True, exist_ok=True)
    day = f"{now.astimezone():%Y-%m-%d}"
    for name in FILES:
        target = backup_dir / f"backtest_ledger_{Path(name).stem}_before_wf05_{day}{Path(name).suffix}"
        if (ledger_dir / name).exists() and not target.exists():
            shutil.copy2(ledger_dir / name, target)

    if not todo.empty:
        added = full[full["run_id"] == RUN_ID][list(existing.columns)]
        eol = "\r\n" if before.endswith(b"\r\n") else "\n"
        if not before.endswith(eol.encode()):
            raise ValueError("trials.csv does not end with a newline")
        text = added.to_csv(index=False, header=False, float_format="%.10g", lineterminator=eol)
        if path.read_bytes() != before:
            raise RuntimeError("trials.csv changed while preparing the append; run again")
        tmp = path.with_name(path.name + ".wf05.tmp")
        tmp.write_bytes(before + text.encode("utf-8"))
        os.replace(tmp, path)

    if inputs:
        evidence = ledger_dir / EVIDENCE_DIR
        evidence.mkdir(exist_ok=True)
        for source in inputs:
            shutil.copy2(source, evidence / Path(source).name)

    wf05 = full[full["fingerprint"] == FINGERPRINT]
    meta = {"run_id": RUN_ID, "ran_at_utc": str(wf05["ran_at_utc"].max()), "snapshot": SNAPSHOT,
            "fingerprint": FINGERPRINT, "book_set": "wf05-infospeed-event-tests",
            "kind": "WF-05 audit event tests: after-day-0 cells and T-259 re-run without 2026",
            "n_books_run": int(wf05["book_key"].nunique()), "n_rows": int(len(wf05)),
            "inputs": {Path(p).name: hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in inputs}}
    # Older rows keep the statistics of their own run; the board uses today's.
    board_trials = sr.recompute_global_stats(full)
    board = sr.build_scoreboard(board_trials)
    sr._atomic_write_text(ledger_dir / sr.SCOREBOARD_CSV, board.to_csv(index=False, float_format="%.6g"))
    sr._atomic_write_text(ledger_dir / sr.SCOREBOARD_MD, sr.scoreboard_markdown(board, meta))
    if not recorded:
        sr.append_run(ledger_dir, meta)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cells", required=True, help="wf05_tradable_after_day0_pre2026.csv")
    parser.add_argument("--summary", required=True, help="wf05_summary_pre2026.csv")
    parser.add_argument("--ledger-dir", default=str(sr.DEFAULT_LEDGER_DIR))
    parser.add_argument("--backup-dir", default=str(BACKUPS))
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    cells, summary = pd.read_csv(args.cells), pd.read_csv(args.summary)
    rows = ledger_rows(cells, summary)
    print(f"after-day-0 cells {len(cells)} -> {len(distinct_cells(cells))} distinct; "
          f"re-run rows {len(summary)} -> {len(distinct_summary(summary))} distinct")
    if args.apply:
        out = append(args.ledger_dir, rows, inputs=(args.cells, args.summary), backup_dir=args.backup_dir)
        print(f"appended {out['rows_appended']} rows; m {out['m_before']} -> {out['m_after']}")
    else:
        existing, full, todo = plan(args.ledger_dir, rows.assign(ran_at_utc="9999"))
        print(f"DRY RUN: would append {len(todo)} rows; m {existing['book_key'].nunique()} -> "
              f"{full['book_key'].nunique()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
