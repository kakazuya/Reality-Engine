"""Append every H03 variant to the cumulative strategy ledger (FRAMEWORK s5).

Eight books (H01/H02 x base, V1, V2, V12) and the four event contrasts T1-T4,
each in Prove and Live. Backs the ledger files up first. ``trials.csv`` is
appended to byte for byte (earlier rows are never rewritten, so their stored
global columns stay as their own run left them); both scoreboards are rebuilt
from the statistics recomputed over the whole ledger, as the WF-02 backfill did.

    python -m reality_engine.harness.h03_ledger --results D:/RealityEngine/h03/H03_results.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from reality_engine.research import strategy_runner as sr

BACKUPS = Path("D:/RealityEngine/backups")
FILES = (sr.TRIALS_FILE, sr.SCOREBOARD_CSV, sr.SCOREBOARD_MD, sr.RUNS_FILE)
EXPLORATORY = ("V1", "V2")


def _hash(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:12]


def one_sided(row):
    """Expected sign kept > vetoed; the more conservative of the two clusterings."""
    ps = []
    for method in ("month", "stock"):
        t, two = row.get(f"{method}_t"), row.get(f"{method}_p")
        ps.append(1.0 if t is None or two is None else (two / 2 if t > 0 else 1 - two / 2))
    return max(ps)


def rows_from(result, *, run_id, ran_at):
    """Ledger rows for one H03 result document."""
    snapshot = result["snapshot"]
    common = {"run_id": run_id, "ran_at_utc": ran_at, "snapshot": snapshot,
              "fingerprint": f"wf04-h03-{snapshot}"}

    def keyed(name, spec):
        digest = _hash({"prereg": "H03", "snapshot": snapshot, **spec})
        return {**common, "spec_hash": digest, "book_key": f"{name}@{digest}", "book": name}

    out = []
    for phase, block in result["phases"].items():
        for leg, books in block["books"].items():
            for veto, book in books.items():
                label = "EXPLORATORY " if veto in EXPLORATORY else ""
                out.append({**book, **keyed(f"h03_{leg.lower()}_{veto.lower()}",
                                            {"leg": leg, "veto": veto}),
                            "phase": phase,
                            "description": f"{label}H03 {leg} book, veto {veto} (WF-04)"})
        for test, row in block["contrasts"].items():
            leg, veto = {"T1": ("H01", "V1"), "T2": ("H01", "V2"),
                         "T3": ("H02", "V1"), "T4": ("H02", "V2")}[test]
            out.append({**keyed(f"h03_{test}_{leg.lower()}_{veto.lower()}_contrast",
                                {"test": test, "leg": leg, "veto": veto}),
                        "phase": phase, "status": "event_test",
                        "description": f"H03 {test}: event contrast kept-vetoed, {leg} {veto}; "
                                       f"n={row['n_events']}, vetoed={row['n_vetoed']} (WF-04)",
                        "vetoed_count": row["n_vetoed"], "p_value": one_sided(row)})
    return pd.DataFrame(out)


def append(ledger_dir, result, *, backup_dir=BACKUPS, now=None):
    ledger_dir, backup_dir = Path(ledger_dir), Path(backup_dir)
    now = now or datetime.now(timezone.utc)
    old = sr.read_trials(ledger_dir)
    if old.empty:
        raise ValueError(f"no ledger at {ledger_dir}")
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = f"{now.astimezone():%Y-%m-%d}"
    for name in FILES:
        target = backup_dir / f"backtest_ledger_{Path(name).stem}_before_wf04_{stamp}{Path(name).suffix}"
        if (ledger_dir / name).exists() and not target.exists():
            shutil.copy2(ledger_dir / name, target)
    run_id = f"{now:%Y%m%d}-wf04-h03"
    ran_at = now.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    new = rows_from(result, run_id=run_id, ran_at=ran_at)
    new = new[[c for c in new.columns if c in old.columns]]
    if set(new["book_key"]) & set(old["book_key"]):
        raise ValueError("H03 rows are already in the ledger")
    full = sr.merge_trials(old, new.reindex(columns=old.columns))
    added = full[full["run_id"] == run_id][list(old.columns)]
    if len(added) != len(new) or len(full) != len(old) + len(new):
        raise AssertionError("merge dropped or duplicated ledger rows")
    meta = {"run_id": run_id, "ran_at_utc": ran_at, "snapshot": result["snapshot"],
            "fingerprint": f"wf04-h03-{result['snapshot']}", "book_set": "wf04-h03-flow-vetoes",
            "kind": "pre-registered H03 flow-veto comparison: 8 books + 4 event contrasts",
            "n_books_run": int(new["book_key"].nunique()), "n_rows": int(len(new))}
    path = ledger_dir / sr.TRIALS_FILE
    before = path.read_bytes()
    newline = "\r\n" if b"\r\n" in before else "\n"
    text = added.to_csv(index=False, header=False, float_format="%.10g", lineterminator=newline)
    with path.open("ab") as handle:
        if not before.endswith(b"\n"):
            handle.write(newline.encode())
        handle.write(text.encode("utf-8"))
    if not path.read_bytes().startswith(before) or len(sr.read_trials(ledger_dir)) != len(full):
        raise AssertionError("trials.csv append check failed; restore from the backup")
    board = sr.build_scoreboard(full)
    sr._atomic_write_text(ledger_dir / sr.SCOREBOARD_CSV, board.to_csv(index=False, float_format="%.6g"))
    sr._atomic_write_text(ledger_dir / sr.SCOREBOARD_MD, sr.scoreboard_markdown(board, meta))
    sr.append_run(ledger_dir, meta)
    return {"rows_appended": len(new), "m_before": int(old["book_key"].nunique()),
            "m_after": int(full["book_key"].nunique()),
            "board": board[board["book"].str.startswith("h03_")]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--results", required=True)
    parser.add_argument("--ledger-dir", default=str(sr.DEFAULT_LEDGER_DIR))
    parser.add_argument("--backup-dir", default=str(BACKUPS))
    args = parser.parse_args(argv)
    result = json.loads(Path(args.results).read_text(encoding="utf-8"))
    out = append(args.ledger_dir, result, backup_dir=args.backup_dir)
    print(f"appended {out['rows_appended']} rows; m {out['m_before']} -> {out['m_after']}")
    print(out["board"][["book", "prove_status", "prove_excess_cagr", "prove_max_dd",
                        "prove_global_bh_q", "prove_global_dsr", "live_status"]].to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
