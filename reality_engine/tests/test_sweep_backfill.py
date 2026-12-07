"""WF-02: the sweep backfill appends to the ledger and never rewrites it."""
from __future__ import annotations

import dataclasses

import pandas as pd
import pytest

from reality_engine.research import forward_backtest as fb
from reality_engine.research import strategy_runner as sr
from reality_engine.research import sweep_backfill as bf


def _row(book: str, p: float, sharpe: float, fingerprint: str = "fp0") -> dict:
    return {
        "run_id": "r0", "ran_at_utc": "2026-12-06T00:00:00.000000Z", "snapshot": "s",
        "fingerprint": fingerprint, "spec_hash": "h", "book_key": f"{book}@h", "book": book,
        "phase": "prove", "p_value": p, "sharpe_period": sharpe, "n_obs": 1239, "skew": 0.0,
        "kurt": 3.0, "excess_cagr": 0.01, "strategy_cagr": 0.13, "b5_cagr": 0.12,
        "max_strategy_dd": 0.05, "max_portfolio_dd": 0.01, "strategy_killed_flag": False,
        "portfolio_breach_flag": False, "kill_reason": None, "description": "d, with comma",
    }


def test_append_keeps_existing_bytes_and_raises_trial_count(tmp_path):
    first = sr.merge_trials(pd.DataFrame(), pd.DataFrame([_row("a", 0.04, 0.08), _row("b", 0.6, -0.01)]))
    sr.write_ledger(tmp_path, first, {"run_id": "r0"})
    before = (tmp_path / sr.TRIALS_FILE).read_bytes()
    new = pd.DataFrame([_row(f"sweep{i}", 0.5, 0.001 * i, bf.BACKFILL_FINGERPRINT) for i in range(5)])

    out = bf.append_to_ledger(tmp_path, new)

    assert out == {"appended": 5, "m_total_cumulative": 7}
    after = (tmp_path / sr.TRIALS_FILE).read_bytes()
    assert after.startswith(before)
    trials = sr.read_trials(tmp_path)
    assert len(trials) == 7
    assert trials["m_total_cumulative"].tolist() == [2, 2, 7, 7, 7, 7, 7]
    assert "**7**" in (tmp_path / sr.SCOREBOARD_MD).read_text(encoding="utf-8")
    # The next runner merge keeps the backfilled trials and recounts every row.
    again = sr.merge_trials(trials, pd.DataFrame())
    assert set(again["m_total_cumulative"]) == {7}
    with pytest.raises(RuntimeError):
        bf.append_to_ledger(tmp_path, new)


def test_normalise_drops_switched_off_controls():
    p = {"name": "x", "regime_gate": False, "regime_bear_scale": 0.7, "dd_brake_start": 0.04,
         "dd_brake_full": 0.03, "dd_brake_power": 2.0, "inv_vol_power": 0.0, "top_n": 20}
    assert bf.normalise_params(p) == {"top_n": 20}
    assert bf.normalise_params(p, no_kill=True)["no_kill"] is True


def test_registered_books_are_not_counted_twice():
    book = sr.T262_BOOKS[0]
    other = dataclasses.replace(book, top_n=book.top_n + 1)
    recs = [
        {"script": "s", "name": b.name, "params": dataclasses.asdict(b), "no_kill": False, "nav": [1.0, 2.0]}
        for b in (book, other, other)
    ]
    found = bf.distinct_trials(recs, bf.registered_params())
    assert found["already_registered_evals"] == 1
    assert [t["repeats"] for t in found["trials"]] == [2]
    assert isinstance(book, fb.BookSpec)
