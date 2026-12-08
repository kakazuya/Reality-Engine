"""WF-05: the information-speed tests are counted once and change no old row."""
from __future__ import annotations

import pandas as pd
import pytest

from reality_engine.research import strategy_runner as sr
from reality_engine.research import wf05_ledger as wl


def _book(name: str, p: float) -> dict:
    return {
        "run_id": "r0", "ran_at_utc": "2026-12-06T00:00:00.000000Z", "snapshot": "s",
        "fingerprint": "fp0", "spec_hash": "h", "book_key": f"{name}@h", "book": name,
        "phase": "prove", "status": "ok", "end": "2025-12-31", "p_value": p, "sharpe_period": 0.01,
        "n_obs": 1239, "skew": 0.0, "kurt": 3.0, "excess_cagr": 0.01, "strategy_cagr": 0.13,
        "b5_cagr": 0.12, "max_strategy_dd": 0.05, "max_portfolio_dd": 0.01,
        "strategy_killed_flag": False, "portfolio_breach_flag": False, "kill_reason": None,
        "description": "d, with comma",
    }


def _inputs():
    cells = pd.DataFrame(
        {"cell": ["x > q80", "x < q80", "sell (raw, negative = lags) | small"], "n": [10, 11, 12],
         "after_d0_to_60_pct": [1.0, 2.0, 3.0], "t_event_nw": [4.0, 5.0, 6.0], "t_month": [0.1, 0.2, 0.3]})
    row = {"etype": "bulk", "split": "all", "level": "all", "n": 40, "xp60": 0.01, "xp60_t": 2.0,
           "drift60": 0.02, "drift60_placebo": 0.01, "drift60_excess_t": 3.0, "q_xp60": 0.5}
    same = {**row, "split": "bucket", "level": "post_close", "q_xp60": 0.4}
    other = {**row, "split": "size", "level": "small", "n": 20}
    return cells, pd.DataFrame([row, same, other])


def _ledger(tmp_path):
    first = sr.merge_trials(pd.DataFrame(), pd.DataFrame([_book("a", 0.001), _book("b", 0.6)]))
    sr.write_ledger(tmp_path, first, {"run_id": "r0"})


def test_exact_repeat_is_dropped_and_no_row_carries_a_p_value():
    rows = wl.ledger_rows(*_inputs())
    assert rows["book"].tolist() == [
        "wf05_ad0_x_above_q80", "wf05_ad0_x_below_q80", "wf05_ad0_sell_small",
        "wf05_t259_bulk_all_all", "wf05_t259_bulk_size_small"]
    assert "p_value" not in rows.columns
    assert set(rows["status"]) == {"event_test"} and set(rows["end"]) == {"2025-12-31"}


def test_append_keeps_old_bytes_counts_once_and_is_safe_to_rerun(tmp_path):
    ledger, backups = tmp_path / "ledger", tmp_path / "backups"
    _ledger(ledger)
    before = (ledger / sr.TRIALS_FILE).read_bytes()
    rows = wl.ledger_rows(*_inputs())

    out = wl.append(ledger, rows, backup_dir=backups)

    assert out == {"rows_appended": 5, "m_before": 2, "m_after": 7}
    after = (ledger / sr.TRIALS_FILE).read_bytes()
    assert after.startswith(before)
    trials = sr.read_trials(ledger)
    assert len(trials) == 7 and trials["m_total_cumulative"].tolist() == [2, 2, 7, 7, 7, 7, 7]
    added = trials[trials["fingerprint"] == wl.FINGERPRINT]
    assert added["p_value"].isna().all() and not added["global_bh_survive"].astype(bool).any()
    assert "EVENT_TEST" in (ledger / sr.SCOREBOARD_MD).read_text(encoding="utf-8")
    assert len(list(backups.iterdir())) == 3  # no runs.jsonl existed before

    again = wl.append(ledger, rows, backup_dir=backups)
    assert again == {"rows_appended": 0, "m_before": 7, "m_after": 7}
    assert (ledger / sr.TRIALS_FILE).read_bytes() == after
    assert len(sr.read_runs(ledger)) == 1


def test_rerun_finishes_an_interrupted_append(tmp_path):
    _ledger(tmp_path)
    rows = wl.ledger_rows(*_inputs())
    wl.append(tmp_path, rows, backup_dir=tmp_path / "b")
    (tmp_path / sr.RUNS_FILE).unlink()  # stopped before the run record

    out = wl.append(tmp_path, rows, backup_dir=tmp_path / "b")

    assert out["rows_appended"] == 0
    assert [r["run_id"] for r in sr.read_runs(tmp_path)] == [wl.RUN_ID]
    assert len(sr.read_trials(tmp_path)) == 7


def test_partial_rows_are_refused(tmp_path):
    _ledger(tmp_path)
    rows = wl.ledger_rows(*_inputs())
    wl.append(tmp_path, rows.iloc[:2], backup_dir=tmp_path / "b")
    with pytest.raises(RuntimeError):
        wl.append(tmp_path, rows, backup_dir=tmp_path / "b")
