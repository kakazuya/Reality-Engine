"""Pure rules of the H03 runner (no snapshot, no store)."""
from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from reality_engine.harness import h03_ledger
from reality_engine.harness.book import run_book
from reality_engine.harness.cards.h02_deals import shuffle_dates_within_stock_year
from reality_engine.harness.costs_tax import TaxRules
from reality_engine.harness.data import Calendar
from reality_engine.harness.run_h03 import OPEN_EXIT, VetoIndex, stock_cluster_diff
from reality_engine.research import strategy_runner as sr

DAYS = np.arange("2024-01-01", "2024-03-01", dtype="datetime64[D]")


def test_veto_window_is_inclusive_and_never_reads_the_future():
    index = VetoIndex(DAYS, ["A"], DAYS[[10]])
    fires = index.fires(["A"] * 4, DAYS[[9, 10, 15, 16]], 5)
    assert fires.tolist() == [False, True, True, False]
    assert not index.fires(["B"], DAYS[[10]], 5)[0]


def test_declared_placebo_cannot_change_the_veto_flags():
    entity = np.array(["A"] * 6 + ["B"] * 4)
    dates = DAYS[[1, 7, 13, 22, 30, 41, 2, 9, 33, 50]]
    shuffled = shuffle_dates_within_stock_year(dates, entity, np.random.default_rng(1))
    probe_e, probe_d = np.repeat(["A", "B"], len(DAYS)), np.tile(DAYS, 2)
    before = VetoIndex(DAYS, entity, dates).fires(probe_e, probe_d, 5)
    after = VetoIndex(DAYS, entity, shuffled).fires(probe_e, probe_d, 5)
    assert np.array_equal(before, after)


def test_stock_cluster_diff_sign_and_empty_leg():
    values = np.array([0.2, 0.1, 0.3, -0.1, -0.2, -0.3])
    vetoed = np.array([False, False, False, True, True, True])
    out = stock_cluster_diff(values, ["a", "b", "c", "d", "e", "f"], vetoed)
    assert abs(out["diff"] - 0.4) < 1e-12 and out["t_stat"] > 0 and out["p"] < 0.05
    assert stock_cluster_diff(values, list("abcdef"), np.zeros(6, bool))["p"] == 1.0


def _book(**kwargs):
    days = [date(2026, 1, 1) + timedelta(days=i) for i in range(10)]
    rules = TaxRules([{"rule": r, "value": v, "start": date(2000, 1, 1), "end": None}
                      for r, v in (("stcg_rate", .2), ("ltcg_rate", .125), ("ltcg_exempt", 0))])
    quotes = {("A", d): {"open": 100.0, "close": 100.0} for d in days}
    adtv = {("A", d): 1e9 for d in days}
    return run_book([{"isin": "A", "entry": days[1], "exit": OPEN_EXIT}], Calendar(days),
                    quotes, adtv, rules, {d: 1.0 for d in days}, **kwargs)


def test_open_ended_live_book_sells_open_lots_at_window_end():
    book = _book(window=(2026, 2026), open_ended=True)
    assert [f["reason"] for f in book["fills"]] == ["signal", "window_end"]
    assert not book["unresolved_holdings"] and book["nav"][-1]["positions"] == 0
    assert book["costs_inr"] > 0


def test_closed_book_still_refuses_an_exit_beyond_the_window():
    assert _book(window=(2026, 2026))["fills"] == []


def test_ledger_append_keeps_every_earlier_byte(tmp_path):
    ledger = tmp_path / "ledger"
    ledger.mkdir()
    columns = ["run_id", "ran_at_utc", "snapshot", "fingerprint", "spec_hash", "book_key", "book",
               "description", "phase", "status", "excess_cagr", "max_strategy_dd", "sharpe_period",
               "n_obs", "skew", "kurt", "p_value", "vetoed_count", *sr._GLOBAL_COLS]
    old = pd.DataFrame([{c: None for c in columns} | {
        "run_id": "r0", "ran_at_utc": "2026-12-01T00:00:00Z", "fingerprint": "f0",
        "book_key": "old@1", "book": "old", "phase": "prove", "status": "ok", "p_value": 0.5,
        "m_total_cumulative": 1}])
    old.to_csv(ledger / "trials.csv", index=False)
    before = (ledger / "trials.csv").read_bytes()
    book = {"status": "ok", "excess_cagr": -0.1, "max_strategy_dd": 0.09, "p_value": 0.9}
    contrast = {"n_events": 40, "n_vetoed": 31, "month_t": -1.0, "month_p": 0.4,
                "stock_t": 2.0, "stock_p": 0.05}
    result = {"snapshot": "s.duckdb", "phases": {"prove": {
        "books": {"H01": {"base": book}}, "contrasts": {"T1": contrast}}}}
    out = h03_ledger.append(ledger, result, backup_dir=tmp_path / "backup")
    assert (out["m_before"], out["m_after"], out["rows_appended"]) == (1, 3, 2)
    assert (ledger / "trials.csv").read_bytes().startswith(before)
    assert list((tmp_path / "backup").glob("backtest_ledger_trials_before_wf04_*.csv"))
    board = pd.read_csv(ledger / "scoreboard.csv")
    assert set(board.loc[board["book"].str.contains("T1"), "prove_status"]) == {"EVENT_TEST"}
    # the expected sign is kept > vetoed, so the wrong-signed month t dominates
    assert h03_ledger.one_sided(contrast) == 0.8
    with pytest.raises(ValueError):
        h03_ledger.append(ledger, result, backup_dir=tmp_path / "backup")
