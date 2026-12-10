"""Locked post-run gate for factor_batch_01 (T-317), Stage B.

Generated from locked_tests.md (Neon architect) in Stage A; execution
workers may NOT edit this file. Covers T1 (full), T4 (post-run),
T5, T6, T7. Until Stage B appends batch trials to trials.csv every
test skips on the empty new-rows fixture (Stage A state), EXCEPT
T5.3, which always skips per the Stage A parent ruling: the locked
assertion (final m == scoreboard row count) conflicts with the
ledger (m=701 vs scoreboard.csv 1,403 rows at baseline) and awaits
the architect. The locked assertion body is preserved below the
skip. Paths follow the Stage A ruling: BLUEPRINTS/data is canonical
(see docs/research/FACTOR_BATCH_01.md).
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import re
import subprocess
from functools import lru_cache
from pathlib import Path

import pytest

from reality_engine.research.blind_guard import assert_no_outcome_join

BLUEPRINTS = Path("D:/RealityEngine/blueprints/factor_batch_01")
DATA = BLUEPRINTS / "data"
LEDGER = Path("D:/RealityEngine/backtest_ledger")
LIVE_LOOKS = Path("D:/RealityEngine/objective/live_looks.jsonl")
LOCKS = Path("D:/RealityEngine/w3/locks")
INDEX_HISTORY = Path("D:/RealityEngine/w3/indices/index_history_2010_2026.parquet")
REPO = Path(__file__).resolve().parents[3]
HOLDOUT_DD_BAR_DEPTH = 0.431
HYPOTHESIS_IDS = [
    "H1_high52_prox_gated",
    "H2_high52_prox_ungated_voltarget",
    "H3_neg_vol_252_gated",
    "H4_mom_12_1_gated",
    "H5_deal_net_63_to_adv_gated",
]


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@lru_cache(maxsize=1)
def _registration() -> dict:
    return json.loads((BLUEPRINTS / "pre_registration.json").read_text())


@lru_cache(maxsize=1)
def _trial_rows() -> list[dict]:
    with open(LEDGER / "trials.csv", newline="") as fh:
        return list(csv.DictReader(fh))


@lru_cache(maxsize=1)
def _new_rows() -> list[dict]:
    base = _registration()["baseline_last_trial_id"]
    rows = _trial_rows()
    for i, row in enumerate(rows):
        if row["trial_id"] == base:
            return rows[i + 1:]
    raise AssertionError(f"baseline trial {base} not in trials.csv")


@pytest.fixture(scope="module")
def batch_rows() -> list[dict]:
    rows = _new_rows()
    if not rows:
        pytest.skip("Stage A state: no factor_batch_01 trials run yet")
    return rows


def _hyp_hashes() -> dict[str, dict[str, str]]:
    reg = _registration()["hypotheses"]
    return {
        hid: {"stage1": hyp["stage1_spec_hash"],
              "stage2": hyp["stage2_spec_hash"]}
        for hid, hyp in reg.items()
    }


# ---------------------------------------------------------------- T1

def test_t1_live_looks_and_locks_unchanged(batch_rows) -> None:
    reg = _registration()
    assert _sha256(LIVE_LOOKS) == reg["baseline_live_looks_sha256"]
    assert LIVE_LOOKS.read_bytes().count(b"\n") == int(
        reg["baseline_live_looks_lines"])
    assert sorted(p.name for p in LOCKS.iterdir() if p.is_file()) == sorted(
        reg["baseline_lock_files"])


def test_t1_new_trial_windows_blind_free(batch_rows) -> None:
    for row in batch_rows:
        assert_no_outcome_join(
            [row["start"], row["end"]], "2016-01-01", "2025-12-31")
        assert row["phase"] != "live", row["trial_id"]
        assert row["spec_phase"] in {"holdout", "prove"}, row["trial_id"]


# ---------------------------------------------------------------- T4

def test_t4_new_rows_preregistered(batch_rows) -> None:
    reg = _registration()
    allowed = {h for hyp in _hyp_hashes().values() for h in hyp.values()
               if h}
    assert allowed, "no spec hashes registered (Stage B must fill them)"
    for row in batch_rows:
        assert row["spec_hash"] in allowed, (
            f"{row['trial_id']}: spec_hash not pre-registered")
        assert row["ran_at_utc"] > reg["registered_at_utc"], (
            f"{row['trial_id']}: ran_at not after registration")


def test_t4_stage1_kill_enforced(batch_rows) -> None:
    hashes = _hyp_hashes()
    by_hash = {r["spec_hash"]: r for r in batch_rows}
    for hid, hyp in hashes.items():
        s1 = by_hash.get(hyp["stage1"]) if hyp["stage1"] else None
        assert s1 is not None, f"{hid}: Stage-1 holdout row missing"
        killed = (
            int(float(s1["n_beaten"])) < 5
            or -float(s1["max_strategy_dd"]) > HOLDOUT_DD_BAR_DEPTH + 1e-4
            or float(s1["placebo_p"]) > 0.10
        )
        if killed:
            assert hyp["stage2"] not in by_hash, (
                f"{hid}: Stage-2 ran after Stage-1 kill")


# ---------------------------------------------------------------- T5

def test_t5_budget_and_row_integrity(batch_rows) -> None:
    assert 5 <= len(batch_rows) <= 10, (
        f"batch trial count {len(batch_rows)} outside 5..10")
    ih_sha = _sha256(INDEX_HISTORY)
    for row in batch_rows:
        assert row["status"] == "ok", row["trial_id"]
        assert "truth_2026-12-12" in row["snapshot"], row["trial_id"]
        for col in ("strategy_cagr", "sharpe_ann", "max_strategy_dd",
                    "n_beaten", "global_bh_q", "global_deflated_sharpe"):
            val = float(row[col])
            assert math.isfinite(val), f"{row['trial_id']} {col}={val}"
        assert float(row["compute_seconds"]) > 0, row["trial_id"]
        if row["spec_phase"] == "holdout":
            assert row.get("index_history_sha256") == ih_sha, (
                f"{row['trial_id']}: index_history_sha256 mismatch")


def test_t5_m_progression_and_postmortems(batch_rows) -> None:
    reg = _registration()
    ms = [int(float(r["m_total_cumulative"])) for r in batch_rows]
    assert ms == sorted(ms), "m_total_cumulative decreased"
    assert ms[0] > int(reg["baseline_m_total_cumulative"])
    distinct = len({r["book_key"] for r in _trial_rows() if r["book_key"]})
    assert ms[-1] == distinct, (
        f"final m {ms[-1]} != distinct book_keys {distinct}")
    from reality_engine.research.factor_loop import postmortem_complete

    for row in batch_rows:
        assert postmortem_complete(row["trial_id"]), (
            f"{row['trial_id']}: post-mortem missing or contains TODO")


def test_t5_3_m_equals_scoreboard_rows(batch_rows) -> None:
    pytest.skip(
        "spec conflict, awaiting architect: m=701 vs scoreboard rows 1,403")
    # Locked T5.3 second clause (preserved verbatim; unreachable while
    # the skip above stands):
    with open(LEDGER / "scoreboard.csv", newline="") as fh:
        scoreboard_rows = len(list(csv.DictReader(fh)))
    assert int(float(batch_rows[-1]["m_total_cumulative"])) == (
        scoreboard_rows)


# ---------------------------------------------------------------- T6

def test_t6_placebo_minimums(batch_rows) -> None:
    from reality_engine.research.factor_loop import (
        MONTH_SHUFFLE_DRAWS,
        PLACEBO_BASIS,
        PLACEBO_DRAWS,
    )

    assert PLACEBO_DRAWS >= 20 and MONTH_SHUFFLE_DRAWS >= 20
    assert PLACEBO_BASIS == "pre_tax_cost_only"
    lo = 1.0 / (PLACEBO_DRAWS + 1) - 1e-9
    for row in batch_rows:
        assert row["placebo_basis"] == "pre_tax_cost_only", row["trial_id"]
        p = float(row["placebo_p"])
        assert math.isfinite(p) and lo <= p <= 1.0, (
            f"{row['trial_id']} placebo_p {p}")
        sp = float(row["shuffled_month_p"])
        assert math.isfinite(sp) and 0.0 < sp <= 1.0, (
            f"{row['trial_id']} shuffled_month_p {sp}")


def test_t6_draw_counts_recorded(batch_rows) -> None:
    runs = {}
    for line in (LEDGER / "runs.jsonl").read_text().splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        if rec.get("trial_id"):
            runs[rec["trial_id"]] = rec
    pat = re.compile(r"(\d{2,})\s+(?:placebo|shuffle|draw)", re.I)
    for row in batch_rows:
        tid = row["trial_id"]
        rec = runs.get(tid, {})
        draws = [v for k, v in rec.items()
                 if "placebo" in k.lower() and isinstance(v, (int, float))]
        pm = REPO / "tasks" / "backtests" / "postmortems" / f"{tid}.md"
        text = pm.read_text(errors="ignore") if pm.exists() else ""
        text_draws = [int(m.group(1)) for m in pat.finditer(text)]
        assert any(int(v) >= 20 for v in draws) or any(
            v >= 20 for v in text_draws), (
            f"{tid}: no >=20 placebo draws recorded")


# ---------------------------------------------------------------- T7

def _close(a: str, b: float) -> bool:
    try:
        return abs(float(a) - float(b)) <= 1e-6
    except (TypeError, ValueError):
        return False


def test_t7_comparison_table_fidelity(batch_rows) -> None:
    blueprint = json.loads((BLUEPRINTS / "blueprint.json").read_text())
    table_path = BLUEPRINTS / "comparison_table.csv"
    assert table_path.exists(), "comparison_table.csv missing"
    with open(table_path, newline="") as fh:
        reader = csv.DictReader(fh)
        assert reader.fieldnames == blueprint["comparison_table"]["columns"]
        table = {r["hypothesis_id"]: r for r in reader}
    assert set(table) == set(HYPOTHESIS_IDS), (
        f"table rows {sorted(table)} != 5 hypotheses")
    hashes = _hyp_hashes()
    by_hash = {r["spec_hash"]: r for r in batch_rows}
    colmap = [
        ("holdout_2016_20_cagr_net", "strategy_cagr"),
        ("holdout_2016_20_sharpe", "sharpe_ann"),
        ("holdout_2016_20_max_dd", "max_strategy_dd"),
        ("holdout_n_beaten_of_5", "n_beaten"),
        ("holdout_placebo_p", "placebo_p"),
    ]
    for hid, trow in table.items():
        s1 = by_hash.get(hashes[hid]["stage1"])
        assert s1 is not None, f"{hid}: no Stage-1 row for table check"
        for tcol, rcol in colmap:
            assert _close(trow[tcol], float(s1[rcol])), (
                f"{hid} {tcol}: table {trow[tcol]} != ledger {s1[rcol]}")
        s2 = by_hash.get(hashes[hid]["stage2"])
        if s2 is not None:
            for tcol, rcol in (
                    ("prove_2021_25_cagr_net", "strategy_cagr"),
                    ("prove_2021_25_sharpe", "sharpe_ann"),
                    ("prove_2021_25_max_dd", "max_strategy_dd"),
                    ("prove_n_beaten_of_5", "n_beaten"),
                    ("prove_placebo_p", "placebo_p"),
                    ("m_total_cumulative", "m_total_cumulative"),
                    ("global_bh_q", "global_bh_q"),
                    ("global_deflated_sharpe", "global_deflated_sharpe")):
                assert _close(trow[tcol], float(s2[rcol])), (
                    f"{hid} {tcol}: table != ledger prove row")
        if trow["verdict"].strip() == "PASS_V3_CANDIDATE":
            assert s2 is not None, f"{hid}: PASS without Stage-2 row"
            assert int(float(s1["n_beaten"])) == 5
            assert -float(s1["max_strategy_dd"]) <= (
                HOLDOUT_DD_BAR_DEPTH + 1e-4)
            assert float(s1["placebo_p"]) <= 0.05
            assert int(float(s2["n_beaten"])) == 5
            assert float(s2["placebo_p"]) <= 0.05


def test_t7_locked_hashes_unchanged(batch_rows) -> None:
    reg = _registration()
    assert reg["blueprint_sha256"] == _sha256(BLUEPRINTS / "blueprint.json")
    assert reg["locked_tests_sha256"] == _sha256(
        BLUEPRINTS / "locked_tests.md")
    assert reg["diagnosis_sha256"] == _sha256(BLUEPRINTS / "diagnosis.md")
    locked = reg.get("locked_test_sha256") or {}
    here = Path(__file__).parent
    assert locked.get("preconditions") == _sha256(
        here / "test_factor_batch_01_preconditions.py"), (
        "preconditions test file changed after locking")
    assert locked.get("acceptance") == _sha256(
        here / "test_factor_batch_01_acceptance.py"), (
        "acceptance test file changed after locking")


def test_t7_allowed_files_boundary(batch_rows) -> None:
    import fnmatch

    blueprint = json.loads((BLUEPRINTS / "blueprint.json").read_text())
    allowed = blueprint["allowed_files"][
        "execution_workers_may_create_or_modify"]
    forbidden = blueprint["allowed_files"]["explicitly_forbidden"]
    repo_allowed = [a for a in allowed if not a.startswith("D:/")]
    repo_allowed += [
        "reality_engine/tests/factor_batch_01/test_factor_batch_01_"
        "preconditions.py",
        "reality_engine/tests/factor_batch_01/test_factor_batch_01_"
        "acceptance.py",
        "docs/research/FACTOR_BATCH_01.md",
    ]
    out = subprocess.run(
        ["git", "status", "--porcelain"], cwd=REPO,
        capture_output=True, text=True, check=True).stdout
    changed = []
    for line in out.splitlines():
        path = line[3:].strip().strip('"')
        if " -> " in path:
            path = path.split(" -> ")[-1]
        changed.append(path.replace("\\", "/"))
    for path in changed:
        for bad in forbidden:
            if not bad.startswith("D:/"):
                assert not fnmatch.fnmatch(path, bad), (
                    f"forbidden file touched: {path}")
        assert any(fnmatch.fnmatch(path, pat) for pat in repo_allowed), (
            f"changed file outside allowed_files: {path}")
