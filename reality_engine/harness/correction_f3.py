"""Third family's correction kernel. No automatic ledger opens or writes.

The future freeze must supply the checked family-two ledger path and digest.
Only earlier p-values are taken from sealed corrections, never earlier outcomes.
"""
import json
import math

from . import gates, inference, multiple, step5
from .data import file_sha256
from .score_family3 import GRID, PERIODS, variant_id
from .splits import FIT, TUNE, DEV
from .stats import bh_fdr

SECOND_FREEZE = "9a513f91-220c-4ef9-8b4d-2db0ce7e03eb"
SECOND_IDS = [vid for card in step5.CARD_IDS_F2 for vid, _ in step5.variants(card)]


def _inventory(october, first):
    ids = october["row_ids"] + first["variant_ids"] + SECOND_IDS
    if len(ids) != 316 or len(set(ids)) != 316 or set(ids).intersection(GRID):
        raise ValueError("expected 316 distinct earlier ids")
    return set(ids)


def _validate(history, ids):
    if set(history) != ids:
        raise ValueError("history must contain all 316 earlier ids exactly")
    if any(type(p) not in (int, float) or not 0 <= p <= 1 for p in history.values()):
        raise ValueError("invalid earlier p")


def earlier(october_path, first_path, second_path, second_sha256):
    """Read three explicitly supplied, digest-pinned histories by registered id."""
    import duckdb

    ids = _inventory(multiple.october_list(october_path), multiple.step5_list(first_path))
    if file_sha256(second_path) != second_sha256:
        raise ValueError("family two ledger digest mismatch")
    with duckdb.connect(str(second_path), read_only=True) as db:
        found = db.execute("SELECT freeze_id, results FROM step5_correction").fetchall()
    if len(found) != 1 or found[0][0] != SECOND_FREEZE:
        raise ValueError("wrong family two freeze")
    record = json.loads(found[0][1])
    if (record.get("freeze_id") != SECOND_FREEZE or record.get("family_size") != 316
            or set(record["variants"]) != set(SECOND_IDS)):
        raise ValueError("wrong family two correction inventory")
    history = {**multiple.october_pvalues(october_path), **multiple.step5_pvalues(first_path),
               **{v: record["variants"][v]["p"] for v in SECOND_IDS}}
    _validate(history, ids)
    return history


def _checked(vid, grid):
    """Recompute used p and size from all three monthly series before correction."""
    if set(grid) != set(PERIODS):
        raise ValueError("incomplete split grid")
    enough = True
    for split, spec in PERIODS.items():
        row = grid[split]
        months = row["monthly"]
        if row["variant_id"] != vid or sorted(months) != inference.months_between(spec.start, spec.end):
            raise ValueError("wrong variant or month grid")
        if any(not math.isfinite(x) or type(n) is not int or not 0 <= n <= 31 or (n == 0 and x != 0)
               for x, n in months.values()):
            raise ValueError("invalid monthly series")
        n = row["n_events"]
        if type(n) is not int or n < 0 or bool(n) != any(days for _, days in months.values()):
            raise ValueError("invalid event count")
        derived = inference.derive(split, months, n, wild_block=1)
        enough &= derived["state"] == "ok"
        if split == DEV and not enough:
            derived.update(state="insufficient", p=1.)
        if any(row[k] != v for k, v in derived.items()):
            raise ValueError("inconsistent derived statistics")
    return gates.development_gates(grid[DEV], grid[FIT], grid[TUNE], avoid=False)


def correct(grids, history):
    """Pure calculation for a future single transaction. No ledger mutation."""
    _validate(history, _inventory(multiple.october_list(), multiple.step5_list()))
    if set(grids) != set(GRID):
        raise ValueError("need all ten third-family variants")
    checks = {v: _checked(v, grids[v]) for v in GRID}
    dev = {v: grids[v][DEV] for v in GRID}
    used = {v: row["p"] for v, row in dev.items()}
    q = bh_fdr([*used.values(), *history.values()])
    reality = inference.reality_check({v: row["monthly"] for v, row in dev.items()}, used_p=used)
    out = {}
    for i, (vid, row) in enumerate(dev.items()):
        ok = row["state"] == "ok" and q[i] <= .10 and reality[vid] <= .05
        out[vid] = dict(p=used[vid], bh_q=q[i], reality_check_p=reality[vid],
                        gates=checks[vid], passes=bool(ok and gates.all_pass(checks[vid])))
    # Keep the entire testing family and all p-values. A bias check can
    # corroborate only its own covered card, never another card's pass.
    for vid, (card, universe) in GRID.items():
        if universe == "all":
            covered = out[variant_id(card, "covered")]["passes"]
            out[vid]["gates"]["covered_pass"] = gates.PASS if covered else gates.FAIL
            out[vid]["passes"] &= covered
    return dict(family_size=len(q), reality_check_covers=len(dev), variants=out)
