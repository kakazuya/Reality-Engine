"""T-275 acceptance tests for the fast factor-loop trial engine.

Synthetic frames only (no live store writes); the index-numbers test reads
the dated snapshot read-only when present and skips otherwise.
Run with an empty REALITY_DATA_ROOT: PYTHONPATH=. python -m pytest -q \
    reality_engine/tests/test_factor_loop.py
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
import pandas as pd
import pytest

from reality_engine.processing import trading_limits as tl
from reality_engine.research import factor_loop as fl
from reality_engine.research import forward_backtest as fb
from reality_engine.research import strategy_runner as sr

ENTS = [f"E{i:02d}" for i in range(20)]


def _synthetic_frames():
    days = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2020-12-01", "2021-03-31")]
    mkt: List[Dict[str, Any]] = []
    for d in days:
        for ent in ENTS:
            px = 200.0 if (ent == "E00" and d >= "2021-01-15") else 100.0
            mkt.append({
                "entity_id": ent, "date": d, "raw_close": px, "tr_open": px, "tr_close": px,
                "adj_high": px * 1.01, "adj_low": px * 0.99, "adj_close": px,
                "value_inr": 100_000_000.0,
            })
    sig: List[Dict[str, Any]] = []
    for k, ent in enumerate(ENTS):
        sig.append({
            "date": "2020-12-31", "entity_id": ent, "isin": f"ISIN{ent}",
            "sig": 100.0 - k, "sig2": float(k), "sector": "TestSec",
            "size": float(20 - k),
        })
    idx: Dict[str, List[Any]] = {}
    for name in tl.BENCHMARK_CANDIDATES:
        idx[name] = [(d, 100.0) for d in days]
    idx[fb.BENCHMARK] = [(d, 100.0 * (1.0005 ** i)) for i, d in enumerate(days)]
    return pd.DataFrame(sig), pd.DataFrame(mkt), idx


@pytest.fixture(scope="module")
def synth_data():
    panel, mkt, idx = _synthetic_frames()
    return fl.build_engine_data_from_frames(panel, mkt, idx)


def _spec(**kw) -> fl.TrialSpec:
    base: Dict[str, Any] = dict(
        hypothesis="top sig wins", expected="known NAV",
        score=(("sig", 1, 1.0),), n_stocks=15, weighting="equal", phase="prove",
    )
    base.update(kw)
    return fl.TrialSpec(**base)


# --------------------------------------------------------------------------- #
# Synthetic panel with a known best stock -> known NAV (cost + tax included)
# --------------------------------------------------------------------------- #
def test_synthetic_best_stock_known_nav(synth_data):
    out = fl.run_trial(_spec(), synth_data, write_ledger=False, write_postmortem=False)
    assert out["status"] == "ok", out["error"]
    res = out["result"]
    # Equal top-15: buy scale 1/(1+half) makes total buys exactly Rs 1 cr.
    p = 1e7 / (15 * 1.0015)  # principal per name
    expected_after = p * (16 * 0.9985 - 0.15)  # E00 doubles, STCG 15% on its gain p
    expected_pre = p * (16 * 0.9985)
    assert res["nav_after_tax"][-1] == pytest.approx(expected_after, rel=1e-6)
    assert res["nav_pre_tax"][-1] == pytest.approx(expected_pre, rel=1e-6)
    assert res["taxes_inr"] == pytest.approx(0.15 * p, rel=1e-6)
    assert res["costs_inr"] == pytest.approx(p * 0.0465, rel=1e-6)
    assert res["entity_pnl"]["E00"] == pytest.approx(2 * p * 0.9985 - 0.15 * p - p, rel=1e-6)
    assert out["verdict"]["n_beaten"] == 0  # flat synthetic indices: Sharpe ties lose


def test_engine_adv_requires_15_sessions_shared_helper_stays_5():
    assert tl.ADV_MIN_SESSIONS == 5  # shared helper unchanged for other callers
    assert fl.ENGINE_ADV_MIN_SESSIONS == 15
    panel, mkt, idx = _synthetic_frames()
    # E00: only the sessions up to 2020-12-10 plus the signal date itself,
    # so its ADV (mean of >=5 values) exists but backs <15 sessions.
    keep = ~((mkt["entity_id"] == "E00") & (mkt["date"] > "2020-12-10") & (mkt["date"] != "2020-12-31"))
    data = fl.build_engine_data_from_frames(panel, mkt[keep].reset_index(drop=True), idx)
    assert fl._adv_sessions_at(data, "E00", "2020-12-31") < 15
    assert fl._adv_at(data, "E00", "2020-12-31") is None  # refused by the engine universe test
    assert fl._adv_sessions_at(data, "E01", "2020-12-31") >= 15
    assert fl._adv_at(data, "E01", "2020-12-31") is not None


def test_cost_tax_fy_netting_handcomputed():
    tax = fl.FiscalYearTax(None)
    # ST gain Rs 2,00,000 in FY21 at 15% = Rs 30,000.
    assert tax.charge("2021-03-31", 200_000.0, 0.0) == pytest.approx(30_000.0)
    # Later ST loss Rs 50,000 same FY refunds to a 1,50,000 net: -7,500.
    assert tax.charge("2021-03-29", -50_000.0, 0.0) == pytest.approx(-7_500.0)
    # LT gain Rs 3,00,000 same FY: exempt 1,00,000, tax 10% of 2,00,000.
    assert tax.charge("2021-03-30", 0.0, 300_000.0) == pytest.approx(20_000.0)
    # Post-2024-07-23 STCG is 20%.
    assert fl.tax_rates_for("2024-08-01", None) == (0.20, 0.125, 125_000.0)
    assert fl.tax_rates_for("2021-03-31", None) == (0.15, 0.10, 100_000.0)


def test_tax_rate_change_is_not_retroactive():
    # Hand-computed across 2024-07-23 (FY25): each gain keeps its own
    # sale-date rate. The pre-change Rs 2,00,000 ST gain is taxed at 15%
    # (Rs 30,000) and must NOT be re-taxed at 20% when the later gain
    # arrives; the post-change Rs 2,00,000 is taxed at 20% (Rs 40,000).
    tax = fl.FiscalYearTax(None)
    assert tax.charge("2024-06-10", 200_000.0, 0.0) == pytest.approx(30_000.0)
    assert tax.charge("2024-08-10", 200_000.0, 0.0) == pytest.approx(40_000.0)
    # A later FY25 ST loss of Rs 3,00,000 offsets the latest (post-change)
    # gain first: refund 2,00,000*20% + 1,00,000*15% = Rs 55,000, leaving
    # the first Rs 1,00,000 taxed at 15%.
    assert tax.charge("2024-09-10", -300_000.0, 0.0) == pytest.approx(-55_000.0)


def test_tax_lt_spanning_rate_change_with_tax_rules():
    # Snapshot-shaped tax_rules rows: STCG 15%->20% and LTCG 10%->12.5% on
    # 2024-07-23, LT exemption Rs 1,25,000 from 2024-04-01. The cess row
    # is present and must be ignored (no 4% uplift anywhere below).
    rules = [
        {"rule": "stcg_rate", "value": 0.15, "from": "1900-01-01", "to": "2024-07-22"},
        {"rule": "stcg_rate", "value": 0.20, "from": "2024-07-23", "to": "9999-12-31"},
        {"rule": "ltcg_rate", "value": 0.10, "from": "1900-01-01", "to": "2024-07-22"},
        {"rule": "ltcg_rate", "value": 0.125, "from": "2024-07-23", "to": "9999-12-31"},
        {"rule": "ltcg_exemption_inr", "value": 125_000.0, "from": "2024-04-01", "to": "9999-12-31"},
        {"rule": "cess_rate", "value": 0.04, "from": "2024-04-01", "to": "9999-12-31"},
    ]
    assert fl.tax_rates_for("2024-06-10", rules) == (0.15, 0.10, 125_000.0)
    tax = fl.FiscalYearTax(rules)
    # LT Rs 2,25,000 before the change: exempt 1,25,000, tax 10% of 1,00,000.
    assert tax.charge("2024-06-10", 0.0, 225_000.0) == pytest.approx(10_000.0)
    # LT Rs 2,00,000 after the change: exemption exhausted, tax 12.5%.
    assert tax.charge("2024-08-10", 0.0, 200_000.0) == pytest.approx(25_000.0)


def test_tax_cross_bucket_setoff():
    # ST loss offsets LT gain in the same FY (Indian law): LT Rs 3,00,000
    # in FY22 (exempt 1,00,000, tax 20,000), then an ST loss of Rs 1,00,000
    # leaves LT net Rs 2,00,000, tax Rs 10,000 (increment -10,000).
    tax = fl.FiscalYearTax(None)
    assert tax.charge("2021-06-01", 0.0, 300_000.0) == pytest.approx(20_000.0)
    assert tax.charge("2021-07-01", -100_000.0, 0.0) == pytest.approx(-10_000.0)
    # LT loss never offsets ST gain: fresh FY, ST Rs 2,00,000 taxed 30,000,
    # an LT loss of Rs 1,00,000 then changes nothing.
    tax2 = fl.FiscalYearTax(None)
    assert tax2.charge("2021-06-01", 200_000.0, 0.0) == pytest.approx(30_000.0)
    assert tax2.charge("2021-07-01", 0.0, -100_000.0) == pytest.approx(0.0)


def test_spec_roundtrip_hash_and_validation():
    s = _spec(rank_buffer=30, cash_rule="regime", stop_rule={"pct": 0.12})
    rt = fl.TrialSpec.from_dict(json.loads(json.dumps(s.to_dict())))
    assert rt.spec_hash() == s.spec_hash()
    assert rt.to_dict() == s.to_dict()
    assert fl.TrialSpec.from_dict(s.to_dict()).with_trial_id("W3-0007").spec_hash() == s.spec_hash()
    with pytest.raises(ValueError):
        _spec(n_stocks=14)
    with pytest.raises(ValueError):
        _spec(n_stocks=31)
    with pytest.raises(ValueError):
        _spec(score=(("sig", 0, 1.0),))
    with pytest.raises(ValueError):
        _spec(phase="live")  # needs lock_id at construction


# --------------------------------------------------------------------------- #
# Future-outcome columns are refused as scores/filters/vetoes/extra features
# --------------------------------------------------------------------------- #
_FORBIDDEN = [
    "ret_ex_6m", "ret_ex_12m", "ret_ex_24m", "ret_ex_anything",
    "known_6m", "known_12m", "known_24m", "known_anything",
    "fwd_1y_rev", "fwd_1y_pat", "fwd_1y_ocf", "fwd_1y_known_date", "fwd_1y_anything",
    "fwd_ret_1y",
    "realised_rev_1y", "realised_pat_1y", "realised_ocf_1y",
    "realised_rev_growth_1y", "realised_pat_growth_1y", "realised_ocf_growth_1y",
    "realised_ocf_pat_1y",
    "excess_126", "excess_252",
    # Engine v4 (T-292): W2 forecaster realised-future target columns.
    "target_rev_2q", "target_rev_4q", "target_rev_8q",
    "target_pat_2q", "target_pat_4q", "target_pat_8q", "target_rev_anything",
]
_LEGITIMATE_ESTIMATES = [
    "fwd_ey_1y", "fwd_ey_1y_secz", "fwd_pe_1y", "fwd_ocf_yield_1y",
    "fwd_p_sales_1y", "fwd_ev_ebitda_1y", "fwd_ebitda_ev_1y",
    "fwd_value_rank", "fwd_vs_ttm_ey_spread", "fwd_valuation_guard",
    "est_rev_1y", "est_pat_1y", "est_ocf_1y", "est_ebitda_1y",
    "earnings_yield_recurring",
    # Engine v4 (T-292): point-in-time forecaster outputs stay allowed.
    "score_rev_2q", "score_rev_4q", "score_rev_8q",
    "score_pat_2q", "score_pat_4q", "score_pat_8q",
    "pred_rev_2q", "pred_rev_4q", "pred_rev_8q",
    "pred_pat_2q", "pred_pat_4q", "pred_pat_8q",
    "naive_rev_2q", "naive_rev_4q", "naive_rev_8q",
    "naive_pat_2q", "naive_pat_4q", "naive_pat_8q",
]


def test_future_outcome_columns_refused_as_score_filter_veto():
    for col in _FORBIDDEN:
        assert fl.is_future_outcome_column(col), col
        with pytest.raises(ValueError, match="future-outcome"):
            _spec(score=((col, 1, 1.0),))
        with pytest.raises(ValueError, match="future-outcome"):
            _spec(filters=({"column": col, "op": ">=", "value": 0.0},))
        with pytest.raises(ValueError, match="future-outcome"):
            _spec(vetoes=({"column": col, "op": ">=", "value": 0.0},))
    for col in _LEGITIMATE_ESTIMATES:
        assert not fl.is_future_outcome_column(col), col
        _spec(score=((col, 1, 1.0),))
        _spec(filters=({"column": col, "op": ">=", "value": 0.0},))
        _spec(vetoes=({"column": col, "op": ">=", "value": 0.0},))


def test_future_outcome_refused_in_prepare_signals_and_extra_join(synth_data):
    spec = _spec()
    object.__setattr__(spec, "score", (("ret_ex_12m", 1, 1.0),))  # bypass __post_init__
    with pytest.raises(ValueError, match="future-outcome"):
        fl._prepare_signals(spec, synth_data)
    panel = pd.DataFrame([
        {"date": "2021-01-29", "entity_id": "E00", "isin": "ISINE00"},
    ])
    bad_extra = pd.DataFrame([
        {"entity_id": "E00", "date": "2021-01-15", "known_at": "2021-01-15", "ret_ex_12m": 1.0},
    ])
    with pytest.raises(ValueError, match="future-outcome"):
        fl.pit_join_features(panel, bad_extra)
    bad_extra2 = pd.DataFrame([
        {"entity_id": "E00", "date": "2021-01-15", "known_at": "2021-01-15", "realised_pat_1y": 1.0},
    ])
    with pytest.raises(ValueError, match="future-outcome"):
        fl.pit_join_features(panel, bad_extra2)
    good_extra = pd.DataFrame([
        {"entity_id": "E00", "date": "2021-01-15", "known_at": "2021-01-15", "fwd_ey_1y": 0.1},
    ])
    joined = fl.pit_join_features(panel, good_extra)
    assert float(joined.iloc[0]["fwd_ey_1y"]) == pytest.approx(0.1)


# --------------------------------------------------------------------------- #
# Point-in-time extra features: known_at after the signal date is not used
# --------------------------------------------------------------------------- #
def test_pit_join_known_at_after_signal_not_used():
    panel = pd.DataFrame([
        {"date": "2021-01-29", "entity_id": "E00", "isin": "ISINE00"},
        {"date": "2021-02-26", "entity_id": "E00", "isin": "ISINE00"},
    ])
    extra = pd.DataFrame([
        {"entity_id": "E00", "date": "2021-01-15", "known_at": "2021-01-15", "feat": 1.0},
        {"entity_id": "E00", "date": "2021-02-01", "known_at": "2021-02-10", "feat": 99.0},
    ])
    joined = fl.pit_join_features(panel, extra)
    by_date = {str(r.date): float(r.feat) for r in joined.itertuples(index=False)}
    assert by_date["2021-01-29"] == 1.0  # 99.0 known 2021-02-10 must not leak back
    assert by_date["2021-02-26"] == 99.0
    # isin-keyed extras map through the panel isin->entity map.
    extra_isin = extra.rename(columns={"entity_id": "ISIN_E00"}).drop(columns=["ISIN_E00"])
    extra_isin = pd.DataFrame([
        {"isin": "ISINE00", "date": "2021-01-15", "known_at": "2021-01-15", "feat2": 5.0},
        {"isin": "ISINE00", "date": "2021-02-01", "known_at": "2021-02-10", "feat2": 77.0},
    ])
    joined2 = fl.pit_join_features(panel, extra_isin, {"ISINE00": "E00"})
    by2 = {str(r.date): float(r.feat2) for r in joined2.itertuples(index=False)}
    assert by2["2021-01-29"] == 5.0
    assert by2["2021-02-26"] == 77.0


# --------------------------------------------------------------------------- #
# 2026 guard, ledger append counted by the global stats, post-mortems
# --------------------------------------------------------------------------- #
def test_live_guard_refuses_without_lock(synth_data, tmp_path):
    spec = _spec(phase="live", lock_id="L-TEST-1")
    locks = tmp_path / "locks"
    locks.mkdir()
    with pytest.raises(fl.LiveGuardError):
        fl.check_live_guard(spec, locks)
    with pytest.raises(fl.LiveGuardError):
        fl.run_trial(spec, synth_data, ledger_dir=tmp_path / "led",
                     postmortem_dir=tmp_path / "pm", locks_dir=locks)
    assert not (tmp_path / "led" / "trials.csv").exists()  # refused: no trial row
    # a record without an engine signature never authorises a run
    (locks / "L-TEST-1.json").write_text('{"lock_id": "L-TEST-1"}\n', encoding="utf-8")
    with pytest.raises(fl.LiveGuardError, match="engine_signature"):
        fl.check_live_guard(spec, locks, tmp_path / "looks.jsonl")
    # a record whose signature differs from the live spec is refused
    (locks / "L-TEST-1.json").write_text(
        json.dumps({"lock_id": "L-TEST-1", "engine_signature": "deadbeefdeadbeef"}), encoding="utf-8")
    with pytest.raises(fl.LiveGuardError, match="differs from the locked strategy"):
        fl.check_live_guard(spec, locks, tmp_path / "looks.jsonl")
    # matching signature (text, phase, lock id, trial id do not matter) passes once
    sig = fl.locked_signature(spec)
    assert sig == fl.locked_signature(_spec(hypothesis="other words", expected="x", phase="prove"))
    (locks / "L-TEST-1.json").write_text(
        json.dumps({"lock_id": "L-TEST-1", "engine_signature": sig}), encoding="utf-8")
    looks = tmp_path / "looks.jsonl"
    fl.check_live_guard(spec, locks, looks)
    # a different economic field changes the signature
    assert fl.locked_signature(_spec(n_stocks=25)) != sig
    # one look per lock: after a logged look the guard refuses a second run
    fl.log_live_look(spec, looks)
    with pytest.raises(fl.LiveGuardError, match="already had its one 2026 look"):
        fl.check_live_guard(spec, locks, looks)


def test_live_guard_binds_index_history_file(tmp_path):
    # D1: a lock made with --index-history refuses a live run with no
    # file, an absent file, or a different file; a same-hash copy at
    # another path passes. A lock made without the override refuses a
    # run that passes one; no-override lock + run is unchanged.
    spec = _spec(phase="live", lock_id="L-IH-1")
    sig = fl.locked_signature(spec)
    locks = tmp_path / "locks"
    locks.mkdir()
    looks = tmp_path / "looks.jsonl"
    ih = tmp_path / "ih.parquet"
    ih.write_bytes(b"index-history-bytes")
    (locks / "L-IH-1.json").write_text(json.dumps({
        "lock_id": "L-IH-1", "engine_signature": sig,
        "index_history": {"path": str(ih), "name": ih.name,
                          "size_bytes": ih.stat().st_size,
                          "sha256": fl._sha256_file(ih)}}), encoding="utf-8")
    with pytest.raises(fl.LiveGuardError, match="was made with --index-history"):
        fl.check_live_guard(spec, locks, looks)
    with pytest.raises(fl.LiveGuardError, match="does not exist"):
        fl.check_live_guard(spec, locks, looks,
                            index_history_path=tmp_path / "missing.parquet")
    other = tmp_path / "other.parquet"
    other.write_bytes(b"different-bytes")
    with pytest.raises(fl.LiveGuardError, match="does not match"):
        fl.check_live_guard(spec, locks, looks, index_history_path=other)
    copy = tmp_path / "copy.parquet"
    copy.write_bytes(ih.read_bytes())
    fl.check_live_guard(spec, locks, looks, index_history_path=copy)  # same hash, other path
    fl.check_live_guard(spec, locks, looks, index_history_path=ih)  # the locked file itself
    (locks / "L-IH-1.json").write_text(json.dumps(
        {"lock_id": "L-IH-1", "engine_signature": sig}), encoding="utf-8")
    with pytest.raises(fl.LiveGuardError, match="was made without --index-history"):
        fl.check_live_guard(spec, locks, looks, index_history_path=ih)
    fl.check_live_guard(spec, locks, looks)  # no-override lock + run: unchanged
    # Merge-review fixes: an index_history entry without a sha256 is a
    # broken seal (refused even with no file); a directory is refused as a
    # guard error, not a PermissionError traceback.
    (locks / "L-IH-1.json").write_text(json.dumps({
        "lock_id": "L-IH-1", "engine_signature": sig,
        "index_history": {"path": str(ih)}}), encoding="utf-8")
    with pytest.raises(fl.LiveGuardError, match="without a sha256"):
        fl.check_live_guard(spec, locks, looks)
    (locks / "L-IH-1.json").write_text(json.dumps({
        "lock_id": "L-IH-1", "engine_signature": sig,
        "index_history": {"path": str(ih), "sha256": fl._sha256_file(ih)}}),
        encoding="utf-8")
    with pytest.raises(fl.LiveGuardError, match="not a file"):
        fl.check_live_guard(spec, locks, looks, index_history_path=tmp_path)


def test_ledger_append_atomic_and_counted(synth_data, tmp_path):
    led = tmp_path / "ledger"
    pm = tmp_path / "postmortems"
    r1 = fl.run_trial(_spec(), synth_data, ledger_dir=led, postmortem_dir=pm,
                     placebo_draws=2)
    r2 = fl.run_trial(_spec(score=(("sig2", 1, 1.0),), hypothesis="reverse sig"),
                      synth_data, ledger_dir=led, postmortem_dir=pm, placebo_draws=2)
    assert (r1["trial_id"], r2["trial_id"]) == ("W3-0001", "W3-0002")
    trials = sr.read_trials(led)
    assert len(trials) == 2
    assert set(trials["book"]) == {"W3-0001", "W3-0002"}
    assert set(trials["placebo_basis"].astype(str)) == {"pre_tax_cost_only"}
    pm_text = (pm / "W3-0001.md").read_text(encoding="utf-8")
    assert "placebo_basis=pre_tax_cost_only" in pm_text
    assert "anti-conservative when after-tax excess is small" in pm_text
    recomp = sr.recompute_global_stats(trials.copy())
    assert int(recomp["m_total_cumulative"].iloc[0]) == 2
    assert recomp["book_key"].nunique() == 2
    assert not (led / ".lock").exists()
    assert not list(led.glob("*.tmp"))
    # A re-run of the same spec is a new trial row, never a free retry.
    r3 = fl.run_trial(_spec(), synth_data, ledger_dir=led, postmortem_dir=pm, placebo_draws=2)
    assert r3["trial_id"] == "W3-0003"
    assert int(sr.read_trials(led)["m_total_cumulative"].iloc[0]) == 3
    assert (pm / "W3-0001.md").exists()
    assert fl.postmortem_complete("W3-0001", pm) is False  # TODO sections remain
    text = (pm / "W3-0001.md").read_text(encoding="utf-8")
    text = text.replace("TODO", "Filled by the researcher.")
    (pm / "W3-0001.md").write_text(text, encoding="utf-8")
    assert fl.postmortem_complete("W3-0001", pm) is True


def test_error_trial_still_gets_ledger_row(synth_data, tmp_path):
    led, pm = tmp_path / "led", tmp_path / "pm"
    out = fl.run_trial(_spec(score=(("no_such_col", 1, 1.0),)), synth_data,
                       ledger_dir=led, postmortem_dir=pm, placebo_draws=2)
    assert out["status"] == "error"
    assert "no_such_col" in out["error"]
    trials = sr.read_trials(led)
    assert len(trials) == 1 and str(trials.iloc[0]["status"]) == "error"
    assert (pm / f"{out['trial_id']}.md").exists()


def test_run_trials_batch(synth_data, tmp_path):
    led, pm = tmp_path / "led", tmp_path / "pm"
    outs = fl.run_trials(
        [_spec(), _spec(score=(("sig2", 1, 1.0),), hypothesis="batch two")],
        workers=2, data=synth_data, ledger_dir=led, postmortem_dir=pm, placebo_draws=2,
    )
    assert [o["status"] for o in outs] == ["ok", "ok"]
    assert {o["trial_id"] for o in outs} == {"W3-0001", "W3-0002"}


# --------------------------------------------------------------------------- #
# Brief index numbers on index_tri (Prove 2021-2025, pre-tax TRI)
# --------------------------------------------------------------------------- #
_BRIEF: Dict[str, Any] = {
    "NIFTY SMALLCAP 250": (0.230, 1.25, -0.266),
    "BSE 250 SMALLCAP": (0.220, 1.22, -0.264),
    "NIFTY MIDCAP 150": (0.238, 1.39, -0.211),
    "BSE SENSEX": (0.132, 0.97, -0.164),
    "BSE IPO": (0.150, 0.80, -0.450),
}


def _find_snapshot() -> Path | None:
    env = os.environ.get("T275_SNAPSHOT")
    cands = [Path(env)] if env else []
    cands += [
        Path("C:/Users/warri/Downloads/Info_Diffusion_Model/reality_engine/data/snapshots/truth_2026-12-08.duckdb"),
        Path(__file__).resolve().parents[1] / "data" / "snapshots" / "truth_2026-12-08.duckdb",
        Path("D:/RealityEngine/data/snapshots/truth_2026-12-08.duckdb"),
    ]
    for c in cands:
        if c is not None and Path(c).exists():
            return Path(c)
    return None


def test_index_numbers_match_brief():
    snap = _find_snapshot()
    if snap is None:
        pytest.skip("truth_2026-12-08 snapshot not present on this machine")
    con = fb.connect_duckdb_ro(snap)
    try:
        closes = fb.load_index_closes_from_duckdb(con, start="2019-01-01", end="2026-12-31")
        rules = fl.load_tax_rules(con)
    finally:
        con.close()
    empty_panel = pd.DataFrame(columns=["date", "entity_id", "isin", "sector", "size"])
    data = fl.build_engine_data_from_frames(
        empty_panel, pd.DataFrame(columns=["entity_id", "date", "raw_close", "tr_open",
                                           "tr_close", "value_inr"]),
        closes, snapshot_name=snap.name, tax_rules=rules,
    )
    for name, (cagr, sharpe, maxdd) in _BRIEF.items():
        st = fl._index_window_stats(data, name, "prove")
        assert st["cagr"] == pytest.approx(cagr, abs=0.002), name
        assert st["sharpe_ann"] == pytest.approx(sharpe, abs=0.02), name
        assert st["max_dd"] == pytest.approx(maxdd, abs=0.003), name
        assert st["after_tax_cagr"] < st["cagr"]  # Rs 1 cr buy-hold tax bites



def test_future_outcome_blocklist_is_case_insensitive():
    from reality_engine.research.factor_loop import is_future_outcome_column
    assert is_future_outcome_column("RET_EX_12M")
    assert is_future_outcome_column(" Fwd_1y_pat ")
    assert not is_future_outcome_column("FWD_EY_1Y")


# --------------------------------------------------------------------------- #
# Engine v2 daily risk rules (T-289)
# --------------------------------------------------------------------------- #
def _v2_data(*, end="2021-03-31", price_fn=None, index_fn=None, sectors=None,
             extra_signals=(), start="2020-12-01", value_fn=None,
             index_series=None, index_history_meta=None, index_proxies=None):
    days = [d.strftime("%Y-%m-%d") for d in pd.bdate_range(start, end)]
    mkt: List[Dict[str, Any]] = []
    for i, d in enumerate(days):
        for ent in ENTS:
            if price_fn is not None:
                px = float(price_fn(ent, d, i))
            else:
                px = 200.0 if (ent == "E00" and d >= "2021-01-15") else 100.0
            mkt.append({
                "entity_id": ent, "date": d, "raw_close": px, "tr_open": px,
                "tr_close": px, "adj_high": px * 1.01, "adj_low": px * 0.99,
                "adj_close": px,
                "value_inr": float(value_fn(ent, d, i)) if value_fn else 100_000_000.0,
            })

    def _sec(ent):
        return (sectors or {}).get(ent, "TestSec")

    sig: List[Dict[str, Any]] = [
        {"date": "2020-12-31", "entity_id": ent, "isin": f"ISIN{ent}",
         "sig": 100.0 - k, "sig2": float(k), "sector": _sec(ent), "size": float(20 - k)}
        for k, ent in enumerate(ENTS)
    ]
    for s_date, fn in extra_signals:
        for k, ent in enumerate(ENTS):
            sig.append({"date": s_date, "entity_id": ent, "isin": f"ISIN{ent}",
                        "sig": float(fn(ent, k)), "sig2": float(k),
                        "sector": _sec(ent), "size": float(20 - k)})
    idx: Dict[str, List[Any]] = {
        name: [(d, 100.0) for d in days] for name in tl.BENCHMARK_CANDIDATES
    }
    idx["NIFTY 500"] = [(d, float(index_fn(d, i)) if index_fn else 100.0)
                        for i, d in enumerate(days)]
    for _name, _series in (index_series or {}).items():
        idx[str(_name)] = [(str(d)[:10], float(v)) for d, v in _series]
    return fl.build_engine_data_from_frames(
        pd.DataFrame(sig), pd.DataFrame(mkt), idx,
        index_history_meta=index_history_meta, index_proxies=index_proxies)


def _gate_spec(**kw):
    return _spec(index_gate={"index": "NIFTY 500", "sma_days": 5,
                             "mode": "all_cash", "confirm_days": 1}, **kw)


def test_v2_spec_normalisation_and_validation():
    s = _spec(index_gate={"index": "bse sensex", "sma_days": 100}, sector_cap=3,
              vol_target=0.15, tax_aware_hold=True)
    assert s.index_gate["index"] == "BSE Sensex" and s.index_gate["mode"] == "all_cash"
    assert s.sector_cap == {"max_per_sector": 3}
    assert s.vol_target == {"target_vol": 0.15, "lookback": 20}
    assert s.tax_aware_hold == {"days": 30}
    rt = fl.TrialSpec.from_dict(json.loads(json.dumps(s.to_dict())))
    assert rt.spec_hash() == s.spec_hash() and rt.to_dict() == s.to_dict()
    assert _spec().spec_hash() != s.spec_hash()  # unset v2 fields dropped from hash
    with pytest.raises(ValueError):
        _spec(index_gate={"index": "NOPE", "sma_days": 5})
    with pytest.raises(ValueError):
        _spec(breadth_gate={"sma_days": 50, "off_below": 0.5, "on_above": 0.4})
    with pytest.raises(ValueError):
        _spec(dd_brake_daily={"start": 0.12, "full": 0.04})
    with pytest.raises(ValueError):
        _spec(sector_cap=0)


def test_index_gate_sells_next_open_hand_nav():
    import datetime as _dt

    def idx_fn(d, i):
        dd = _dt.date.fromisoformat(d)
        base = _dt.date(2021, 1, 8)
        return 100.0 if dd < base else 90.0 - (dd - base).days  # keeps falling: stays below SMA
    data = _v2_data(price_fn=lambda e, d, i: 100.0, index_fn=idx_fn)
    out = fl.run_trial(_gate_spec(), data, write_ledger=False, write_postmortem=False)
    assert out["status"] == "ok", out["error"]
    res = out["result"]
    p_total = 1e7 / 1.0015
    # Book still invested at the Jan 8 close (gate acts at NEXT open).
    nav_by_day = dict(zip(res["dates"], res["nav_after_tax"]))
    assert nav_by_day["2021-01-08"] == pytest.approx(p_total, rel=1e-6)
    # Sold Jan 11 open at 100: proceeds p*15, half cost again, no tax (no gain).
    assert res["nav_after_tax"][-1] == pytest.approx(1e7 * 0.9985 / 1.0015, rel=1e-6)
    log = {(e["date"], tuple(e["changed"])) for e in res["v2"]["trade_log"]}
    assert ("2021-01-11", ("index_gate",)) in log
    assert res["v2"]["index_gate"]["trades"] == 15
    assert res["v2"]["days_in_cash"] > 40


def test_index_gate_reentry_hand_nav():
    import datetime as _dt

    def idx_fn(d, i):
        dd = _dt.date.fromisoformat(d)
        base = _dt.date(2021, 1, 8)
        if dd < base:
            return 100.0
        if dd >= _dt.date(2021, 2, 1):
            return 100.0
        return 90.0 - (dd - base).days  # declining: below its SMA until Feb 1 jump
    data = _v2_data(index_fn=idx_fn)  # default prices: E00 doubles Jan 15
    out = fl.run_trial(_gate_spec(), data, write_ledger=False, write_postmortem=False)
    assert out["status"] == "ok", out["error"]
    res = out["result"]
    p = 1e7 / (15 * 1.0015)
    # Jan 11 sale at 100, Feb 2 re-buy: E00 already at 200 then, so every
    # name simply returns its re-buy principal (no gain anywhere).
    p2 = p * 0.9985 / 1.0015
    expected_after = 15 * p2 * 0.9985
    assert res["nav_after_tax"][-1] == pytest.approx(expected_after, rel=1e-6)
    dates = [e["date"] for e in res["v2"]["trade_log"]]
    assert "2021-01-11" in dates and "2021-02-02" in dates


def test_v2_no_lookahead_from_later_closes():
    def idx_a(d, i):
        return 90.0 if d >= "2021-01-08" else 100.0

    def idx_b(d, i):
        return 90.0 if d == "2021-01-08" else (10.0 if d > "2021-01-08" else 100.0)
    data_a = _v2_data(price_fn=lambda e, d, i: 100.0, index_fn=idx_a)
    data_b = _v2_data(price_fn=lambda e, d, i: 50.0 if d > "2021-01-08" else 100.0,
                      index_fn=idx_b)
    outs = []
    for data in (data_a, data_b):
        out = fl.run_trial(_gate_spec(), data, write_ledger=False, write_postmortem=False)
        assert out["status"] == "ok", out["error"]
        outs.append(out["result"])
    pa = {d: v for d, v in zip(outs[0]["dates"], outs[0]["nav_after_tax"]) if d <= "2021-01-08"}
    pb = {d: v for d, v in zip(outs[1]["dates"], outs[1]["nav_after_tax"]) if d <= "2021-01-08"}
    assert pa.keys() == pb.keys()
    for d in pa:
        assert pa[d] == pytest.approx(pb[d], rel=1e-9), d
    # The Jan 8 close decision (scale for Jan 11) is identical in both runs.
    assert outs[0]["v2"]["daily_scale"]["2021-01-08"] == 0.0
    assert outs[1]["v2"]["daily_scale"]["2021-01-08"] == 0.0


def test_gate_hysteresis_and_confirm_units():
    shares = [0.9, 0.3, 0.5, 0.7, 0.5, 0.2]
    assert fl._breadth_gate_states(shares, 0.4, 0.6) == [True, False, False, True, True, False]
    vals = [100.0] * 10 + [90.0] * 3 + [100.0] * 3
    states = fl._index_gate_states(vals, 5, 2)
    assert states[10] is True and states[11] is False   # 2nd close below SMA5 turns off
    assert states[13] is False and states[14] is True  # 2nd close back above turns on


def test_index_gate_reentry_200_50_exact_day():
    # 200 closes at 100, 20 at 80 (below SMA200 -> off at the 2nd), then 95:
    # still below SMA200 but above SMA50, so a 50d re-entry turns the gate
    # back on at index 221 while the plain SMA200 gate stays off until 223.
    vals = [100.0] * 200 + [80.0] * 20 + [95.0] * 2 + [110.0] * 10
    old = fl._index_gate_states(vals, 200, 2)
    new = fl._index_gate_states(vals, 200, 2, reentry_sma_days=50)
    assert old[200] is True and old[201] is False and new[201] is False
    assert new[220] is False and new[221] is True
    sma200_221 = sum(vals[22:222]) / 200
    sma50_221 = sum(vals[172:222]) / 50
    assert sma200_221 == pytest.approx(97.95) and vals[221] < sma200_221
    assert sma50_221 == pytest.approx(91.8) and vals[221] >= sma50_221
    assert old[221] is False and old[222] is False and old[223] is True
    assert all(new[221:])


def _reentry_index_fn(d, i):
    import datetime as _dt
    dd = _dt.date.fromisoformat(d)
    if dd < _dt.date(2021, 1, 8):
        return 100.0
    if dd < _dt.date(2021, 1, 13):
        return 80.0
    rises = {_dt.date(2021, 1, 13): 84.0, _dt.date(2021, 1, 14): 88.0,
             _dt.date(2021, 1, 15): 92.0, _dt.date(2021, 1, 18): 96.0,
             _dt.date(2021, 1, 19): 100.0, _dt.date(2021, 1, 20): 104.0,
             _dt.date(2021, 1, 21): 108.0, _dt.date(2021, 1, 22): 112.0}
    return rises.get(dd, 112.0)


def test_index_gate_reentry_turns_on_before_long_sma_clears():
    # Scaled analogue of the 200/50 unit case on trading days: SMA20 gate
    # (confirm 2) goes off at the Jan 11 close; the Jan 15 close (92) is the
    # 2nd close at/above SMA5 (84.8) while still below SMA20 (95.2), so the
    # re-entry spec buys at the Jan 18 open, the plain spec only at Jan 20.
    data = _v2_data(price_fn=lambda e, d, i: 100.0, index_fn=_reentry_index_fn)
    base = {"index": "NIFTY 500", "sma_days": 20, "mode": "all_cash", "confirm_days": 2}
    outs = {}
    for label, gate in (("old", dict(base)),
                        ("new", dict(base, reentry_sma_days=5))):
        out = fl.run_trial(_spec(index_gate=gate), data,
                           write_ledger=False, write_postmortem=False)
        assert out["status"] == "ok", out["error"]
        outs[label] = out["result"]
    expected_nav = 1e7 * (0.9985 ** 2) / (1.0015 ** 2)  # constant prices: 1 sell + 1 re-buy
    for res in outs.values():
        assert res["nav_after_tax"][-1] == pytest.approx(expected_nav, rel=1e-9)
        assert res["v2"]["index_gate"]["trades"] == 30
    new_dates = sorted({e["date"] for e in outs["new"]["v2"]["trade_log"]})
    old_dates = sorted({e["date"] for e in outs["old"]["v2"]["trade_log"]})
    assert new_dates == ["2021-01-12", "2021-01-18"]
    assert old_dates == ["2021-01-12", "2021-01-20"]
    assert outs["new"]["v2"]["daily_scale"]["2021-01-15"] == 1.0
    assert outs["old"]["v2"]["daily_scale"]["2021-01-15"] == 0.0
    assert outs["new"]["v2"]["days_in_cash"] == 4
    assert outs["old"]["v2"]["days_in_cash"] == 6


def test_index_gate_reentry_no_lookahead_from_later_closes():
    def idx_b(d, i):
        return 10.0 if d > "2021-01-15" else _reentry_index_fn(d, i)
    data_a = _v2_data(price_fn=lambda e, d, i: 100.0, index_fn=_reentry_index_fn)
    data_b = _v2_data(price_fn=lambda e, d, i: 50.0 if d > "2021-01-15" else 100.0,
                      index_fn=idx_b)
    gate = {"index": "NIFTY 500", "sma_days": 20, "mode": "all_cash",
            "confirm_days": 2, "reentry_sma_days": 5}
    outs = []
    for data in (data_a, data_b):
        out = fl.run_trial(_spec(index_gate=gate), data,
                           write_ledger=False, write_postmortem=False)
        assert out["status"] == "ok", out["error"]
        outs.append(out["result"])
    pa = {d: v for d, v in zip(outs[0]["dates"], outs[0]["nav_after_tax"]) if d <= "2021-01-15"}
    pb = {d: v for d, v in zip(outs[1]["dates"], outs[1]["nav_after_tax"]) if d <= "2021-01-15"}
    assert pa.keys() == pb.keys()
    for d in pa:
        assert pa[d] == pb[d], d
    # The Jan 15 close decision (re-entry on) cannot use later closes.
    assert outs[0]["v2"]["daily_scale"]["2021-01-15"] == 1.0
    assert outs[1]["v2"]["daily_scale"]["2021-01-15"] == 1.0
    assert outs[0]["v2"]["daily_scale"]["2021-01-14"] == 0.0
    assert outs[1]["v2"]["daily_scale"]["2021-01-14"] == 0.0
    # Unit prefix: changing closes after index 221 changes no earlier state.
    vals_a = [100.0] * 200 + [80.0] * 20 + [95.0] * 2 + [110.0] * 10
    vals_b = list(vals_a)
    vals_b[222:] = [1.0] * (len(vals_b) - 222)
    sa = fl._index_gate_states(vals_a, 200, 2, reentry_sma_days=50)
    sb = fl._index_gate_states(vals_b, 200, 2, reentry_sma_days=50)
    assert sa[:222] == sb[:222] and sa[221] is True and sb[221] is True
    assert sa[222:] != sb[222:]  # the later change does bite, later only


def test_reentry_sma_days_validation_and_serialisation():
    gate = {"index": "NIFTY 500", "sma_days": 200, "mode": "all_cash", "confirm_days": 1}
    plain = _spec(index_gate=dict(gate))
    assert "reentry_sma_days" not in plain.index_gate
    assert "reentry_sma_days" not in plain.to_dict()["index_gate"]
    none_gate = _spec(index_gate=dict(gate, reentry_sma_days=None))
    assert none_gate.index_gate == plain.index_gate
    assert none_gate.spec_hash() == plain.spec_hash()
    assert fl.locked_signature(none_gate) == fl.locked_signature(plain)
    with_re = _spec(index_gate=dict(gate, reentry_sma_days=50))
    assert with_re.index_gate["reentry_sma_days"] == 50
    assert with_re.to_dict()["index_gate"]["reentry_sma_days"] == 50
    rt = fl.TrialSpec.from_dict(json.loads(json.dumps(with_re.to_dict())))
    assert rt.index_gate == with_re.index_gate and rt.spec_hash() == with_re.spec_hash()
    assert fl.locked_signature(rt) == fl.locked_signature(with_re)
    assert with_re.spec_hash() != plain.spec_hash()
    assert fl.locked_signature(with_re) != fl.locked_signature(plain)
    for bad in (200, 250, 0, -5, True, 50.5, "50"):
        with pytest.raises(ValueError, match="reentry_sma_days"):
            _spec(index_gate=dict(gate, reentry_sma_days=bad))
    with pytest.raises(ValueError, match="reentry_sma_days"):
        fl._index_gate_states([100.0] * 10, 5, 1, reentry_sma_days=5)


def test_reentry_absent_keeps_v1_hashes_and_identical_nav():
    # In-code reconstruction of the v1 locked economics (locked_signature
    # excludes hypothesis/expected/phase, so text need not match here).
    body = dict(
        hypothesis="v1 body", expected="v1 body",
        score=(("buy_to_prior_holding_3m", 1, 1.0),), n_stocks=20,
        weighting="equal", phase="prove", cash_rule="none",
        index_gate={"index": "NIFTY 500", "sma_days": 200, "mode": "all_cash",
                    "confirm_days": 1},
        execution={"participation": 0.02, "max_sessions": 10},
    )
    assert fl.locked_signature(fl.TrialSpec(**body)) == "e451befc97e3ff85"
    v1_path = Path("D:/RealityEngine/w3/specs/v1_final_20261211_single.json")
    if v1_path.exists():
        raw = json.loads(v1_path.read_text(encoding="utf-8"))
        item = raw[0] if isinstance(raw, list) else (
            raw["specs"][0] if isinstance(raw, dict) and "specs" in raw else raw)
        spec = fl.TrialSpec.from_dict(dict(item))
        assert "reentry_sma_days" not in spec.index_gate
        assert spec.spec_hash() == "a4f7ee96ceb7"
        assert fl.locked_signature(spec) == "e451befc97e3ff85"
        from reality_engine.research import strategy_check as sc
        assert sc.spec_sha256(sc.parse_spec(item)) == (
            "bf2d6a91c77da1d0800904316124497bed6ea5cfe6cb7b5e2ff82280ccd91759")
        spec_none = fl.TrialSpec.from_dict(
            dict(item, index_gate=dict(item["index_gate"], reentry_sma_days=None)))
        assert spec_none.spec_hash() == spec.spec_hash()
        assert fl.locked_signature(spec_none) == fl.locked_signature(spec)
    # Absent key -> byte-identical NAV path on the synthetic book.
    data = _v2_data(price_fn=lambda e, d, i: 100.0, index_fn=_reentry_index_fn)
    gate = {"index": "NIFTY 500", "sma_days": 20, "mode": "all_cash", "confirm_days": 2}
    navs = []
    for g in (dict(gate), dict(gate, reentry_sma_days=None)):
        out = fl.run_trial(_spec(index_gate=g), data,
                           write_ledger=False, write_postmortem=False)
        assert out["status"] == "ok", out["error"]
        navs.append(out["result"]["nav_after_tax"])
    assert navs[0] == navs[1]


def _composite_member_pair():
    """16-session members: SMALL drops at s5 and recovers at s10, MID drops
    at s7 and recovers at s12 (levels 100 outside the drop)."""
    days = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2020-12-01", "2021-03-31")]
    pos = days.index("2021-01-08")  # session s5 in the abstract sequence
    small = [(d, 70.0 if pos <= i < pos + 5 else 100.0) for i, d in enumerate(days)]
    mid = [(d, 85.0 if pos + 2 <= i < pos + 7 else 100.0) for i, d in enumerate(days)]
    return days, pos, small, mid


def test_composite_series_exact_values_and_gate_turn_days():
    # Abstract 16 sessions, sma5/confirm2. Hand composite: s5 avg(-30%,0%)
    # -> 0.85; s7 avg(0,-15%) -> 0.78625; s10 avg(+3/7,0) -> x17/14;
    # s12 avg(0,+3/17) -> x37/34. Gate turns off at s6, on at s11.
    small_v = [100.0] * 5 + [70.0] * 5 + [100.0] * 6
    mid_v = [100.0] * 7 + [85.0] * 5 + [100.0] * 4
    dates = [f"2021-01-{i + 1:02d}" for i in range(16)]
    small = list(zip(dates, small_v))
    mid = list(zip(dates, mid_v))
    comp = fl._composite_index_series([small, mid])
    lvl10 = 0.78625 * 17 / 14
    lvl12 = lvl10 * 37 / 34
    expected = [1.0] * 5 + [0.85, 0.85, 0.78625, 0.78625, 0.78625,
                            lvl10, lvl10, lvl12, lvl12, lvl12, lvl12]
    assert [d for d, _ in comp] == dates
    assert [v for _, v in comp] == pytest.approx(expected, rel=1e-12)
    states = fl._index_gate_states([v for _, v in comp], 5, 2)
    assert states[5] is True and states[6] is False   # off at s6
    assert states[10] is False and states[11] is True  # on at s11
    # Each single member turns on different days: SMALL at s10, MID off at s8/on s13.
    assert fl._index_gate_states(small_v, 5, 2)[10] is True
    assert fl._index_gate_states(mid_v, 5, 2)[6] is True
    assert fl._index_gate_states(mid_v, 5, 2)[8] is False


def test_composite_gate_integration_exact_trade_days():
    days, pos, small, mid = _composite_member_pair()
    data = _v2_data(price_fn=lambda e, d, i: 100.0,
                    index_series={"NIFTY SMALLCAP 250": small,
                                  "NIFTY MIDCAP 150": mid})
    gate = {"index": ["NIFTY SMALLCAP 250", "NIFTY MIDCAP 150"],
            "sma_days": 5, "mode": "all_cash", "confirm_days": 2}
    vals = fl._index_gate_values(data, gate["index"], data.ctx.all_days)
    assert vals[pos] == pytest.approx(0.85, rel=1e-12)          # 2021-01-08
    assert vals[pos + 2] == pytest.approx(0.78625, rel=1e-12)   # 2021-01-13
    assert vals[pos + 5] == pytest.approx(0.78625 * 17 / 14, rel=1e-12)
    out = fl.run_trial(_spec(index_gate=gate), data,
                       write_ledger=False, write_postmortem=False)
    assert out["status"] == "ok", out["error"]
    res = out["result"]
    # Constant prices: one sell + one re-buy, as in the re-entry hand case.
    assert res["nav_after_tax"][-1] == pytest.approx(
        1e7 * (0.9985 ** 2) / (1.0015 ** 2), rel=1e-9)
    assert res["v2"]["index_gate"]["trades"] == 30
    assert sorted({e["date"] for e in res["v2"]["trade_log"]}) == [
        "2021-01-12", "2021-01-19"]
    scale = res["v2"]["daily_scale"]
    assert scale["2021-01-08"] == 1.0   # first close below SMA5: still on
    assert scale["2021-01-11"] == 0.0   # second below: off (sells Jan 12)
    assert scale["2021-01-15"] == 0.0   # first close back above: still off
    assert scale["2021-01-18"] == 1.0   # second above: on (buys Jan 19)


def test_composite_missing_date_dropped_and_gap_return():
    d = ["2021-01-01", "2021-01-02", "2021-01-03", "2021-01-04"]
    a = [(d[0], 100.0), (d[1], 100.0), (d[2], 200.0), (d[3], 200.0)]
    b = [(d[0], 100.0), (d[1], 150.0), (d[3], 150.0)]  # missing d[2]
    comp = fl._composite_index_series([a, b])
    # d[2] dropped entirely; d[3] return spans d[1]->d[3] for BOTH members:
    # avg(A +100%, B 0%) = +50% on 1.25 -> 1.875 (never an A-only average).
    assert comp == [(d[0], 1.0), (d[1], 1.25), (d[3], 1.875)]
    # First kept date starts at 1.0 even when a member starts later.
    a2 = [(d[1], 100.0), (d[3], 200.0)]
    assert fl._composite_index_series([a2, b]) == [(d[1], 1.0), (d[3], 1.5)]
    # No common date / no members -> empty composite (gate stays on via NaNs).
    assert fl._composite_index_series([a, []]) == []
    assert fl._composite_index_series([]) == []
    # Aligned onto trading days, a dropped date carries the last composite
    # level (the single-index alignment), and the composite has no such date.
    days, _pos, small, mid = _composite_member_pair()
    data = _v2_data(price_fn=lambda e, d2, i: 100.0,
                    index_series={"NIFTY SMALLCAP 250": small,
                                  "NIFTY MIDCAP 150": mid})
    data.index_closes["NIFTY MIDCAP 150"] = [
        (dd, v) for dd, v in mid if dd != "2021-01-13"]
    comp_dates = [dd for dd, _ in fl._composite_index_series(
        [small, [(dd, v) for dd, v in mid if dd != "2021-01-13"]])]
    assert "2021-01-13" not in comp_dates
    vals = fl._index_gate_values(
        data, ["NIFTY SMALLCAP 250", "NIFTY MIDCAP 150"], data.ctx.all_days)
    j = list(data.ctx.all_days).index("2021-01-13")
    assert vals[j] == vals[j - 1]


def test_composite_no_lookahead_from_later_member_closes():
    days, pos, small, mid = _composite_member_pair()
    # Unit prefix: crashing MID after 2021-01-15 changes no earlier level.
    mid_b = [(dd, 1.0 if dd > "2021-01-15" else v) for dd, v in mid]
    ca = fl._composite_index_series([small, mid])
    cb = fl._composite_index_series([small, mid_b])
    ka = [i for i, (dd, _) in enumerate(ca) if dd <= "2021-01-15"]
    assert [ca[i] for i in ka] == [cb[i] for i in ka]
    sa = fl._index_gate_states([v for _, v in ca], 5, 2)
    sb = fl._index_gate_states([v for _, v in cb], 5, 2)
    assert sa[:ka[-1] + 1] == sb[:ka[-1] + 1]
    # Integration: SMALL crashes instead of recovering after Jan 15; every
    # NAV and daily scale up to Jan 15 is identical, the Jan 11 off stands.
    small_b = [(dd, 1.0 if i >= pos + 5 else v)
               for i, (dd, v) in enumerate(small)]
    gate = {"index": ["NIFTY SMALLCAP 250", "NIFTY MIDCAP 150"],
            "sma_days": 5, "mode": "all_cash", "confirm_days": 2}
    outs = []
    for sm in (small, small_b):
        data = _v2_data(price_fn=lambda e, dd, i: 100.0,
                        index_series={"NIFTY SMALLCAP 250": sm,
                                      "NIFTY MIDCAP 150": mid})
        out = fl.run_trial(_spec(index_gate=gate), data,
                           write_ledger=False, write_postmortem=False)
        assert out["status"] == "ok", out["error"]
        outs.append(out["result"])
    pa = {dd: v for dd, v in zip(outs[0]["dates"], outs[0]["nav_after_tax"])
          if dd <= "2021-01-15"}
    pb = {dd: v for dd, v in zip(outs[1]["dates"], outs[1]["nav_after_tax"])
          if dd <= "2021-01-15"}
    assert pa == pb
    for dd in pa:
        assert outs[0]["v2"]["daily_scale"][dd] == outs[1]["v2"]["daily_scale"][dd]
    assert outs[0]["v2"]["daily_scale"]["2021-01-11"] == 0.0
    assert outs[1]["v2"]["daily_scale"]["2021-01-11"] == 0.0
    # The later crash bites later only: re-entry moves Jan 19 -> Jan 25.
    assert sorted({e["date"] for e in outs[0]["v2"]["trade_log"]}) == [
        "2021-01-12", "2021-01-19"]
    assert sorted({e["date"] for e in outs[1]["v2"]["trade_log"]}) == [
        "2021-01-12", "2021-01-25"]
    assert outs[0]["v2"]["daily_scale"]["2021-01-18"] == 1.0
    assert outs[1]["v2"]["daily_scale"]["2021-01-18"] == 0.0


def test_composite_string_index_keeps_v1_hashes_and_nav():
    v1_path = Path("D:/RealityEngine/w3/specs/v1_final_20261211_single.json")
    if v1_path.exists():
        raw = json.loads(v1_path.read_text(encoding="utf-8"))
        item = raw[0] if isinstance(raw, list) else (
            raw["specs"][0] if isinstance(raw, dict) and "specs" in raw else raw)
        spec = fl.TrialSpec.from_dict(dict(item))
        assert isinstance(spec.index_gate["index"], str)
        assert spec.index_gate["index"] == "NIFTY 500"
        assert spec.spec_hash() == "a4f7ee96ceb7"
        assert fl.locked_signature(spec) == "e451befc97e3ff85"
        from reality_engine.research import strategy_check as sc
        assert sc.spec_sha256(sc.parse_spec(item)) == (
            "bf2d6a91c77da1d0800904316124497bed6ea5cfe6cb7b5e2ff82280ccd91759")
    # String path values are exactly the pre-composite alignment.
    data = _v2_data(price_fn=lambda e, dd, i: 100.0, index_fn=_reentry_index_fn)
    days = list(data.ctx.all_days)
    got = fl._index_gate_values(data, "NIFTY 500", days)
    want = fl.align_index_to_days(fl._index_series_for(data, "NIFTY 500"), days)
    assert list(got) == list(want)
    # Hand NAV for the plain string gate (the pre-change expected values).
    gate = {"index": "NIFTY 500", "sma_days": 20, "mode": "all_cash",
            "confirm_days": 2}
    out = fl.run_trial(_spec(index_gate=gate), data,
                       write_ledger=False, write_postmortem=False)
    assert out["status"] == "ok", out["error"]
    res = out["result"]
    assert res["nav_after_tax"][-1] == pytest.approx(
        1e7 * (0.9985 ** 2) / (1.0015 ** 2), rel=1e-9)
    assert sorted({e["date"] for e in res["v2"]["trade_log"]}) == [
        "2021-01-12", "2021-01-20"]
    assert res["v2"]["daily_scale"]["2021-01-15"] == 0.0
    # The checker mirrors the list form without touching the string form.
    from reality_engine.research import strategy_check as sc
    cs = sc.parse_spec({"score": [["sig", 1, 1.0]], "index_gate": {
        "index": ["nifty smallcap 250", "NIFTY MIDCAP 150"]}})
    assert cs.index_gate["index"] == ["NIFTY SMALLCAP 250", "NIFTY MIDCAP 150"]
    assert sc.spec_sha256(cs) == sc.spec_sha256(
        sc.parse_spec(json.loads(json.dumps(cs.to_dict()))))
    with pytest.raises(ValueError, match="distinct"):
        sc.parse_spec({"score": [["sig", 1, 1.0]], "index_gate": {
            "index": ["NIFTY 500", "nifty 500"]}})


def test_composite_index_validation_and_serialisation():
    gate5 = {"index": "NIFTY 500", "sma_days": 200, "mode": "all_cash",
             "confirm_days": 1}
    fwd = _spec(index_gate=dict(gate5, index=["nifty smallcap 250",
                                              "NIFTY MIDCAP 150"]))
    assert fwd.index_gate["index"] == ["NIFTY SMALLCAP 250", "NIFTY MIDCAP 150"]
    assert fwd.to_dict()["index_gate"]["index"] == [
        "NIFTY SMALLCAP 250", "NIFTY MIDCAP 150"]
    # Tuple input is stored as a list, order as given (never sorted).
    tup = _spec(index_gate=dict(gate5, index=("NIFTY MIDCAP 150",
                                              "nifty smallcap 250")))
    assert tup.index_gate["index"] == ["NIFTY MIDCAP 150", "NIFTY SMALLCAP 250"]
    assert tup.spec_hash() != fwd.spec_hash()  # order is part of the spec
    assert fl.locked_signature(tup) != fl.locked_signature(fwd)
    assert fwd.spec_hash() != _spec(index_gate=dict(gate5)).spec_hash()
    five = _spec(index_gate=dict(gate5, index=[
        "NIFTY 500", "NIFTY SMALLCAP 250", "NIFTY MIDCAP 150",
        "BSE Sensex", "BSE IPO"]))
    assert len(five.index_gate["index"]) == 5
    for s in (fwd, tup, five):
        rt = fl.TrialSpec.from_dict(json.loads(json.dumps(s.to_dict())))
        assert rt.index_gate == s.index_gate
        assert rt.spec_hash() == s.spec_hash()
        assert fl.locked_signature(rt) == fl.locked_signature(s)
    bad_cases = [
        ([], "2..5"),
        (["NIFTY 500"], "2..5"),
        (["NIFTY 500", "NIFTY SMALLCAP 250", "NIFTY MIDCAP 150",
          "BSE Sensex", "BSE 250 SmallCap", "BSE IPO"], "2..5"),
        (["NIFTY 500", "NIFTY 500"], "distinct"),
        (["NIFTY 500", " nifty 500 "], "distinct"),
        (["NIFTY 500", ""], "non-empty"),
        (["NIFTY 500", "  "], "non-empty"),
        (["NIFTY 500", 123], "non-empty strings"),
        (["NIFTY 500", None], "non-empty strings"),
        (["NIFTY 500", "NOPE"], "unknown index"),
        (123, "must be a string or a list"),
        (None, "must be a string or a list"),
        ({"x": 1}, "must be a string or a list"),
    ]
    for bad_index, pattern in bad_cases:
        with pytest.raises(ValueError, match=pattern):
            _spec(index_gate=dict(gate5, index=bad_index))


def test_breadth_gate_turns_off_after_fall():
    def px(ent, d, i):
        if d < "2021-03-01":
            return 100.0 + 0.05 * i
        return 100.0 + 0.05 * 60 - 1.0 * (i - 60)
    data = _v2_data(price_fn=px, end="2021-03-31")
    spec = _spec(breadth_gate={"sma_days": 10, "off_below": 0.35, "on_above": 0.45})
    out = fl.run_trial(spec, data, write_ledger=False, write_postmortem=False)
    assert out["status"] == "ok", out["error"]
    res = out["result"]
    assert res["v2"]["breadth_gate"]["off_days"] > 0
    assert any("breadth_gate" in e["changed"] for e in res["v2"]["trade_log"])


def test_dd_brake_daily_sells_next_open_hand_nav():
    data = _v2_data(price_fn=lambda e, d, i: 80.0 if d >= "2021-01-08" else 100.0)
    spec = _spec(dd_brake_daily={"start": 0.04, "full": 0.12, "min_scale": 0.0,
                                 "power": 1.5, "recover_frac": 0.5, "cooldown_days": 20})
    out = fl.run_trial(spec, data, write_ledger=False, write_postmortem=False)
    assert out["status"] == "ok", out["error"]
    res = out["result"]
    # Jan 8 close: NAV 0.8 * principal, DD ~20% > full 12% -> all sold Jan 11 at 80.
    expected = (1e7 / 1.0015) * 0.8 * 0.9985
    assert res["nav_after_tax"][-1] == pytest.approx(expected, rel=1e-6)
    assert any(e["date"] == "2021-01-11" and "dd_brake_daily" in e["changed"]
               for e in res["v2"]["trade_log"])


def test_daily_brake_latch_recovery_and_cooldown():
    cfg = {"start": 0.04, "full": 0.12, "min_scale": 0.0, "power": 1.5,
           "recover_frac": 0.5, "cooldown_days": None}
    brake = fl._DailyBrake(cfg)
    out = [brake.update(dd, i) for i, dd in enumerate([0.0, 0.05, 0.13, 0.10, 0.05, 0.02])]
    assert out[2] == 0.0 and out[3] == 0.0          # latched at full brake
    assert out[4] == pytest.approx(1.0 - (0.125 ** 1.5))  # recovered: convex scale back
    cfg2 = dict(cfg, cooldown_days=2)
    brake2 = fl._DailyBrake(cfg2)
    out2 = [brake2.update(dd, i) for i, dd in enumerate([0.13, 0.10, 0.10])]
    assert out2[1] == 0.0                            # still latched next session
    assert out2[2] == pytest.approx(1.0 - (0.75 ** 1.5))  # cooldown elapsed: convex scale


def test_vol_target_trims_volatile_book():
    def px(ent, d, i):
        return 110.0 if i % 2 else 100.0
    data = _v2_data(price_fn=px)
    spec = _spec(vol_target=0.15)
    out = fl.run_trial(spec, data, write_ledger=False, write_postmortem=False)
    assert out["status"] == "ok", out["error"]
    res = out["result"]
    assert res["v2"]["vol_target"]["trades"] > 0
    assert min(res["v2"]["daily_scale"].values()) < 0.5


def test_sector_cap_limits_names_per_sector():
    sectors = {e: ("A" if k < 10 else "B") for k, e in enumerate(ENTS)}
    data = _v2_data(sectors=sectors)
    out = fl.run_trial(_spec(sector_cap=3), data, write_ledger=False, write_postmortem=False)
    assert out["status"] == "ok", out["error"]
    res = out["result"]
    held = set(res["entity_pnl"].keys())
    assert sum(1 for e in held if sectors[e] == "A") <= 3
    assert sum(1 for e in held if sectors[e] == "B") <= 3
    assert res["v2"]["sector_cap_capped"] > 0


def test_tax_aware_hold_defers_sale_near_long_term():
    data = _v2_data(end="2022-03-31",
                    extra_signals=[("2021-12-20", lambda e, k: float(k))])
    aware = fl.run_trial(_spec(tax_aware_hold={"days": 30}), data,
                         write_ledger=False, write_postmortem=False)
    plain = fl.run_trial(_spec(), data, write_ledger=False, write_postmortem=False)
    assert aware["status"] == "ok" and plain["status"] == "ok", (aware["error"], plain["error"])
    assert aware["result"]["v2"]["tax_aware_deferred_sells"] == 1  # only E00 (gain > 0)
    assert plain["result"]["v2"]["tax_aware_deferred_sells"] == 0
    assert aware["result"]["nav_after_tax"][-1] > plain["result"]["nav_after_tax"][-1]
    assert aware["result"]["taxes_inr"] < plain["result"]["taxes_inr"]


def test_default_off_v2_reporting_and_run_grid():
    data = _v2_data()
    out = fl.run_trial(_spec(), data, write_ledger=False, write_postmortem=False)
    assert out["status"] == "ok", out["error"]
    assert out["result"]["v2"]["daily_trades"] == 0
    assert out["result"]["v2"]["trade_log"] == []
    outs = fl.run_grid(_spec(), [
        {"index_gate": {"index": "NIFTY 500", "sma_days": 5}},
        {"vol_target": 0.15},
    ], data=data, write_ledger=False, write_postmortem=False, placebo_draws=0)
    assert [o["status"] for o in outs] == ["ok", "ok"]
    assert outs[0]["result"]["v2"]["index_gate"]["trades"] >= 0
    assert outs[1]["result"]["v2"]["vol_target"]["trades"] >= 0


def test_extra_feature_join_accepts_mixed_datetime_precision():
    import pandas as pd
    from reality_engine.research import factor_loop as fl
    panel = pd.DataFrame({"entity_id": ["A", "A"], "date": ["2021-01-29", "2021-02-26"],
                          "isin": ["I1", "I1"]})
    ex = pd.DataFrame({"entity_id": ["A"], "known_at": pd.to_datetime(["2021-02-01"]).astype("datetime64[us]"),
                       "feat": [2.0]})
    fn = getattr(fl, "pit_join_features")
    out = fn(panel, ex)
    out = out.sort_values("date")
    assert out["feat"].isna().iloc[0] and out["feat"].iloc[1] == 2.0


def test_extra_feature_join_many_entities_unsorted_input():
    import pandas as pd
    from reality_engine.research import factor_loop as fl
    panel = pd.DataFrame({
        "entity_id": ["B", "A", "B", "A"],
        "date": ["2021-02-26", "2021-02-26", "2021-01-29", "2021-01-29"],
        "isin": ["I2", "I1", "I2", "I1"]})
    ex = pd.DataFrame({
        "entity_id": ["B", "A", "A"],
        "known_at": pd.to_datetime(["2021-02-10", "2021-02-05", "2021-01-10"]),
        "feat": [5.0, 2.0, 1.0]})
    out = fl.pit_join_features(panel, ex)
    got = {(r.entity_id, r.date): r.feat for r in out.itertuples()}
    assert got[("A", "2021-01-29")] == 1.0 and got[("A", "2021-02-26")] == 2.0
    assert got[("B", "2021-02-26")] == 5.0 and pd.isna(got[("B", "2021-01-29")])


# --------------------------------------------------------------------------- #
# Engine v3 (T-291): staged execution, stress window, rolling starts, grids
# --------------------------------------------------------------------------- #
def test_v3_spec_normalisation_hash_and_validation():
    base = _spec()
    staged = _spec(execution={"participation": 0.02, "max_sessions": 10})
    assert staged.execution == {"participation": 0.02, "max_sessions": 10}
    assert staged.spec_hash() != base.spec_hash()
    assert _spec(execution=None).spec_hash() == base.spec_hash()  # default off dropped
    assert _spec(extended_warmup=False).spec_hash() == base.spec_hash()
    assert _spec(extended_warmup=True).spec_hash() != base.spec_hash()
    rt = fl.TrialSpec.from_dict(json.loads(json.dumps(staged.to_dict())))
    assert rt.spec_hash() == staged.spec_hash() and rt.execution == staged.execution
    assert _spec(execution={"participation": 0.05}).execution["max_sessions"] == 10
    with pytest.raises(ValueError):
        _spec(execution={"participation": 0.0})
    with pytest.raises(ValueError):
        _spec(execution={"participation": 1.5})
    with pytest.raises(ValueError):
        _spec(execution={"participation": 0.02, "max_sessions": 0})
    with pytest.raises(ValueError):
        _spec(execution={"participation": 0.02, "bogus": 1})


def test_staged_execution_hand_computed_sessions_nav_cost_tax():
    # Daily traded value Rs 50 lakh/name: ADV20 = 50,00,000 so the position
    # cap 0.10*ADV = Rs 5,00,000 and the 2% slice cap = Rs 1,00,000/session.
    # Each top-15 name therefore builds Rs 5 lakh over exactly 5 sessions
    # (all before E00 doubles on 2021-01-15). Prices then stay put, so the
    # staged NAV equals the unstaged NAV; slices only change timing/fees
    # count. Hand NAV: cash after buys 1cr - 75L principal - 75*150 fees;
    # final sale: E00 5000 sh x 200 = 10L (fee 1500, ST tax 15% of 5L gain),
    # others 5L each (fee 750). Total below.
    data = _v2_data(value_fn=lambda e, d, i: 5_000_000.0)
    spec = _spec(execution={"participation": 0.02, "max_sessions": 10})
    out = fl.run_trial(spec, data, write_ledger=False, write_postmortem=False)
    assert out["status"] == "ok", out["error"]
    res = out["result"]
    v3 = res["v3"]
    assert v3["buy_orders"] == 15 and v3["orders"] == 15
    assert v3["avg_sessions"] == pytest.approx(5.0)
    assert v3["max_sessions_observed"] == 5
    assert v3["multi_session_share"] == pytest.approx(1.0)
    assert v3["dropped_buy_orders"] == 0 and v3["forced_sell_orders"] == 0
    assert all(r["sessions"] == 5 for r in v3["records"])
    assert res["nav_after_tax"][-1] == pytest.approx(10_401_750.0, rel=1e-9)
    assert res["nav_pre_tax"][-1] == pytest.approx(10_476_750.0, rel=1e-9)
    assert res["costs_inr"] == pytest.approx(23_250.0, rel=1e-9)
    assert res["taxes_inr"] == pytest.approx(75_000.0, rel=1e-9)
    assert res["trades"] == 90  # 75 buy slices + 15 final-liquidation sells
    assert res["entity_pnl"]["E00"] == pytest.approx(423_500.0, rel=1e-9)
    plain = fl.run_trial(_spec(), data, write_ledger=False, write_postmortem=False)
    assert plain["status"] == "ok", plain["error"]
    assert plain["result"]["nav_after_tax"][-1] == pytest.approx(res["nav_after_tax"][-1], rel=1e-9)


def test_staged_unfilled_buy_remainder_dropped():
    # Same Rs 5 lakh orders at Rs 1 lakh/session, but max_sessions=2: each
    # name fills Rs 2 lakh, Rs 3 lakh is dropped (15 names -> Rs 45 lakh
    # cash drag). E00 then holds 2000 sh (bought at 100, sold at 200).
    data = _v2_data(value_fn=lambda e, d, i: 5_000_000.0)
    spec = _spec(execution={"participation": 0.02, "max_sessions": 2})
    out = fl.run_trial(spec, data, write_ledger=False, write_postmortem=False)
    assert out["status"] == "ok", out["error"]
    res, v3 = out["result"], out["result"]["v3"]
    assert v3["dropped_buy_orders"] == 15
    assert v3["dropped_buy_value_inr"] == pytest.approx(4_500_000.0)
    assert v3["cash_drag_inr"] == pytest.approx(4_500_000.0)
    assert v3["avg_sessions"] == pytest.approx(2.0)
    assert res["nav_after_tax"][-1] == pytest.approx(10_160_700.0, rel=1e-9)
    assert res["costs_inr"] == pytest.approx(9_300.0, rel=1e-9)
    assert res["taxes_inr"] == pytest.approx(30_000.0, rel=1e-9)


def test_staged_sell_force_sold_after_max_sessions():
    # Buys fill in one session at Rs 10 cr/day value. Value drops to
    # Rs 50 lakh from 2021-01-08, so the 2021-01-11 gate exit slices at
    # Rs 1 lakh/day; with max_sessions=2 the remainder is force-sold at
    # the second session's open. Price is constant, so final NAV matches
    # the unstaged gate hand value (costs are linear in value).
    import datetime as _dt

    def idx_fn(d, i):
        dd = _dt.date.fromisoformat(d)
        base = _dt.date(2021, 1, 8)
        return 100.0 if dd < base else 90.0 - (dd - base).days
    data = _v2_data(price_fn=lambda e, d, i: 100.0, index_fn=idx_fn,
                    value_fn=lambda e, d, i: 100_000_000.0 if d < "2021-01-08" else 5_000_000.0)
    spec = _gate_spec(execution={"participation": 0.02, "max_sessions": 2})
    out = fl.run_trial(spec, data, write_ledger=False, write_postmortem=False)
    assert out["status"] == "ok", out["error"]
    res, v3 = out["result"], out["result"]["v3"]
    assert res["nav_after_tax"][-1] == pytest.approx(1e7 * 0.9985 / 1.0015, rel=1e-6)
    assert v3["forced_sell_orders"] == 15
    sells = [r for r in v3["records"] if r["side"] == "sell"]
    assert len(sells) == 15 and all(r["sessions"] == 2 for r in sells)
    assert res["v2"]["days_in_cash"] > 40


def test_gate_decision_during_build_applies_to_unfilled():
    # Rs 5 lakh targets at Rs 1 lakh/session (5 sessions from 2021-01-01).
    # The index gate turns off at the 2021-01-05 close, so at the Jan 6 open
    # the unfilled Rs 2 lakh/name is cancelled and the invested Rs 3 lakh
    # (Jan 1, 4, 5 slices) is sold over Jan 6-8. Final = 1cr - buy fees
    # 15*3*150 - sell fees 15*3*150 = Rs 99,86,500 (price constant 100).
    import datetime as _dt

    def _idx(d, i):
        dd = _dt.date.fromisoformat(d)
        base = _dt.date(2021, 1, 5)
        return 100.0 if dd < base else 90.0 - (dd - base).days  # declining: stays below SMA5

    data = _v2_data(price_fn=lambda e, d, i: 100.0, index_fn=_idx,
                    value_fn=lambda e, d, i: 5_000_000.0)
    spec = _gate_spec(execution={"participation": 0.02, "max_sessions": 10})
    out = fl.run_trial(spec, data, write_ledger=False, write_postmortem=False)
    assert out["status"] == "ok", out["error"]
    res, v3 = out["result"], out["result"]["v3"]
    assert res["nav_after_tax"][-1] == pytest.approx(9_986_500.0, rel=1e-9)
    assert res["costs_inr"] == pytest.approx(13_500.0, rel=1e-9)
    assert v3["cancelled_orders"] >= 15  # pending buys cancelled by the gate
    assert v3["dropped_buy_orders"] == 0 and v3["forced_sell_orders"] == 0
    sells = [r for r in v3["records"] if r["side"] == "sell" and r["origin"] == "daily"]
    assert len(sells) == 15 and all(r["sessions"] == 3 for r in sells)


def test_staged_stop_sells_position():
    data = _v2_data(price_fn=lambda e, d, i: 80.0 if d >= "2021-01-08" else 100.0)
    spec = _spec(stop_rule={"pct": 0.12},
                 execution={"participation": 0.02, "max_sessions": 10})
    out = fl.run_trial(spec, data, write_ledger=False, write_postmortem=False)
    assert out["status"] == "ok", out["error"]
    res, v3 = out["result"], out["result"]["v3"]
    expected = (1e7 / 1.0015) * 0.8 * 0.9985
    assert res["nav_after_tax"][-1] == pytest.approx(expected, rel=1e-6)
    assert res["stopped_out_count"] == 15
    stops = [r for r in v3["records"] if r["origin"] == "stop"]
    assert len(stops) == 15


def test_stress_window_dates_and_verdict():
    data = _v2_data(start="2018-12-03", end="2021-03-31",
                    price_fn=lambda e, d, i: 100.0,
                    extra_signals=[("2019-07-31", lambda e, k: 100.0 - k)])
    spec = _spec(phase="stress")
    assert fl.run_window(spec) == ("2019-07-31", "2020-12-31")
    out = fl.run_trial(spec, data, write_ledger=False, write_postmortem=False)
    assert out["status"] == "ok", out["error"]
    res = out["result"]
    assert res["dates"][0] >= "2019-07-31" and res["dates"][0] <= "2019-08-02"
    assert res["dates"][-1] <= "2020-12-31"
    assert out["verdict"]["windows"] == ["stress"]
    assert "stress" in out["verdict"]["strategy"]
    # Legacy-built data (starts after the stress window) is refused loudly.
    try:
        fl._run_book(spec, _v2_data(), *fl._prepare_signals(spec, _v2_data())[:2])
        raised = None
    except ValueError as exc:
        raised = str(exc)
    assert raised is not None and "EARLY_MARKET_START" in raised


def test_holdout_window_dates_and_verdict():
    # T-304 + multi-regime coverage rule: holdout window
    # 2016-07-29..2020-12-31. This synthetic data spans the whole window
    # for all five indices (from 2015-06-01), so all five count; with
    # legacy snapshot coverage (NIFTY from 2019) only BSE SENSEX / BSE IPO
    # count — see test_holdout_fallback_two_indices_when_coverage_incomplete.
    data = _v2_data(start="2015-06-01", end="2021-03-31",
                    price_fn=lambda e, d, i: 100.0,
                    extra_signals=[("2016-06-30", lambda e, k: 100.0 - k),
                                   ("2016-07-29", lambda e, k: 100.0 - k)])
    spec = _spec(phase="holdout")
    assert fl.run_window(spec) == ("2016-07-29", "2020-12-31")
    assert fl.spec_needs_extended_warmup(spec)
    assert fl._warmup_starts([spec]) == (fl.HOLDOUT_MARKET_START, fl.HOLDOUT_INDEX_START)
    out = fl.run_trial(spec, data, write_ledger=False, write_postmortem=False)
    assert out["status"] == "ok", out["error"]
    res = out["result"]
    assert res["dates"][0] >= "2016-07-29" and res["dates"][0] <= "2016-08-02"
    assert res["dates"][-1] <= "2020-12-31"
    verdict = out["verdict"]
    assert verdict["windows"] == ["holdout"]
    assert set(verdict["indices"]) == set(fl.INDEX_NAMES)
    assert verdict["n_indices"] == 5
    assert verdict["holdout_all_five"] is True
    assert "BSE 250 SMALLCAP" not in verdict["info_indices"]
    assert verdict["passes_all_five"] is False  # flat prices tie every index
    # Legacy-built data (starts after the holdout window) is refused loudly.
    try:
        fl._run_book(spec, _v2_data(), *fl._prepare_signals(spec, _v2_data())[:2])
        raised = None
    except ValueError as exc:
        raised = str(exc)
    assert raised is not None and "HOLDOUT_MARKET_START" in raised


def _index_history_frame(extra_bad_name=None):
    days = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2016-07-01", "2021-01-31")]
    names = ["NIFTY 500", "NIFTY MIDCAP 150", "NIFTY SMALLCAP 250",
             "BSE Sensex", "BSE 250 SmallCap", "BSE IPO"]
    rows = []
    for j, nm in enumerate(names):
        for i, d in enumerate(days):
            proxy = ("NIFTY SMALLCAP 250"
                     if nm == "BSE 250 SmallCap" and d < "2017-12-01" else None)
            rows.append({"index_name": nm, "date": d, "value": 100.0 + j + i * 0.01,
                         "kind": "tri", "source": "test", "proxy": proxy})
    if extra_bad_name:
        rows.append({"index_name": extra_bad_name, "date": days[0], "value": 1.0,
                     "kind": "tri", "source": "test", "proxy": None})
    return pd.DataFrame(rows)


def test_index_history_parquet_loader_and_proxies(tmp_path):
    import hashlib
    path = tmp_path / "index_history.parquet"
    _index_history_frame().to_parquet(path, index=False)
    closes, meta = fl.load_index_history_parquet(path)
    assert set(closes) == set(fl.INDEX_HISTORY_NAMES)
    assert closes["NIFTY 500"][0][0] == "2016-07-01"
    assert closes["BSE SENSEX"][0][0] == "2016-07-01"
    assert closes["BSE 250 SMALLCAP"][-1][0] == "2021-01-29"  # last business day
    assert meta["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert meta["size_bytes"] == path.stat().st_size
    assert meta["series"]["NIFTY 500"]["first_date"] == "2016-07-01"
    prox = meta["proxies"]["BSE 250 SMALLCAP"]
    assert prox["proxy"] == "NIFTY SMALLCAP 250"
    assert prox["last_date"] < "2017-12-01" and prox["n_rows"] > 0
    assert set(meta["proxies"]) == {"BSE 250 SMALLCAP"}
    bad = tmp_path / "bad.parquet"
    _index_history_frame(extra_bad_name="NOPE 999").to_parquet(bad, index=False)
    with pytest.raises(ValueError, match="unknown index"):
        fl.load_index_history_parquet(bad)


def test_index_history_overlap_assertion_exact_and_loud():
    days = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2019-01-01", "2020-12-31")]
    snap = {nm: [(d, 100.0 + i * 0.01) for i, d in enumerate(days)]
            for nm in fl.INDEX_HISTORY_NAMES}
    hist = {nm: list(s) for nm, s in snap.items()}
    # Extra parquet-only date before the overlap window is fine.
    hist["NIFTY 500"] = [("2018-12-31", 99.0)] + hist["NIFTY 500"]
    counts = fl.assert_index_history_overlap(snap, hist)
    assert counts["NIFTY 500"] == len(days)
    bad_day = days[len(days) // 2]
    hist["BSE IPO"] = [(d, v + 1.0 if d == bad_day else v) for d, v in hist["BSE IPO"]]
    with pytest.raises(ValueError, match="does not match snapshot index_tri") as ei:
        fl.assert_index_history_overlap(snap, hist)
    assert "BSE IPO" in str(ei.value) and bad_day in str(ei.value)


def test_holdout_fallback_two_indices_when_coverage_incomplete():
    def _series(lo):
        return [(d.strftime("%Y-%m-%d"), 100.0)
                for d in pd.bdate_range(lo, "2021-03-31")]
    data = _v2_data(start="2015-06-01", end="2021-03-31",
                    price_fn=lambda e, d, i: 100.0,
                    extra_signals=[("2016-07-29", lambda e, k: 100.0 - k)],
                    index_series={
                        "NIFTY SMALLCAP 250": _series("2019-01-01"),
                        "NIFTY MIDCAP 150": _series("2019-01-01"),
                        "BSE 250 SMALLCAP": _series("2017-12-01"),
                    })
    out = fl.run_trial(_spec(phase="holdout"), data,
                       write_ledger=False, write_postmortem=False)
    assert out["status"] == "ok", out["error"]
    verdict = out["verdict"]
    assert set(verdict["indices"]) == {"BSE SENSEX", "BSE IPO"}
    assert verdict["n_indices"] == 2
    assert verdict["holdout_all_five"] is False
    assert "BSE 250 SMALLCAP" in verdict["info_indices"]
    assert verdict["passes_all_five"] is False
    assert set(verdict["sub_periods"]) == {
        "2018-01-01..2019-08-31", "2020-01-01..2020-12-31"}


def test_holdout_five_indices_proxies_and_subperiods(tmp_path):
    import math
    meta = {"path": "synthetic.parquet", "sha256": "abc123", "size_bytes": 3}
    proxies = {"BSE 250 SMALLCAP": {
        "proxy": "NIFTY SMALLCAP 250", "first_date": "2015-06-01",
        "last_date": "2017-11-30", "n_rows": 630}}
    data = _v2_data(start="2015-06-01", end="2021-03-31",
                    price_fn=lambda e, d, i: 100.0,
                    extra_signals=[("2016-07-29", lambda e, k: 100.0 - k)],
                    index_history_meta=meta, index_proxies=proxies)
    spec = _spec(phase="holdout", trial_id="W3-9997")
    out = fl.run_trial(spec, data, write_ledger=False, write_postmortem=True,
                       postmortem_dir=tmp_path)
    assert out["status"] == "ok", out["error"]
    verdict = out["verdict"]
    assert verdict["n_indices"] == 5
    assert verdict["holdout_all_five"] is True
    assert set(verdict["indices"]) == set(fl.INDEX_NAMES)
    assert verdict["index_proxies"] == proxies
    assert verdict["index_history_sha256"] == "abc123"
    assert out["index_history_sha256"] == "abc123"
    subs = verdict["sub_periods"]
    assert list(subs) == ["2018-01-01..2019-08-31", "2020-01-01..2020-12-31"]
    for cell in subs.values():
        assert math.isfinite(cell["strategy"]["return"])
        assert cell["strategy"]["worst_fall"] == cell["strategy"]["max_dd"]
        assert set(cell["indices"]) == set(fl.INDEX_NAMES)
        for icell in cell["indices"].values():
            assert icell["return"] == pytest.approx(0.0)  # flat synthetic index
            assert icell["worst_fall"] == pytest.approx(0.0)
    text = Path(out["postmortem"]).read_text(encoding="utf-8")
    assert "Holdout sub-periods (information only, not pass bars)" in text
    assert "2018-01-01..2019-08-31" in text and "2020-01-01..2020-12-31" in text
    assert "BSE 250 SMALLCAP: NIFTY SMALLCAP 250 proxy rows" in text
    assert "sha256 `abc123`" in text
    row = fl._ledger_row(spec, data, out["result"], verdict, out["placebos"],
                         fingerprint="fp", run_id="r",
                         ran_at="2026-01-01T00:00:00Z", seconds=0.1)
    assert row["index_history_sha256"] == "abc123"
    assert row["index_history_path"] == "synthetic.parquet"
    assert data.fingerprint_parts["index_history_sha256"] == "abc123"


def test_index_history_default_off_hashes_and_ledger_schema(synth_data):
    # Byte-identical default: v1 economics keep their locked hashes and a
    # default run carries no index-history columns anywhere.
    body = dict(
        hypothesis="v1 body", expected="v1 body",
        score=(("buy_to_prior_holding_3m", 1, 1.0),), n_stocks=20,
        weighting="equal", phase="prove", cash_rule="none",
        index_gate={"index": "NIFTY 500", "sma_days": 200, "mode": "all_cash",
                    "confirm_days": 1},
        execution={"participation": 0.02, "max_sessions": 10},
    )
    assert fl.locked_signature(fl.TrialSpec(**body)) == "e451befc97e3ff85"
    v1_path = Path("D:/RealityEngine/w3/specs/v1_final_20261211_single.json")
    if v1_path.exists():
        raw = json.loads(v1_path.read_text(encoding="utf-8"))
        item = raw[0] if isinstance(raw, list) else raw
        spec_v1 = fl.TrialSpec.from_dict(dict(item))
        assert spec_v1.spec_hash() == "a4f7ee96ceb7"
        assert fl.locked_signature(spec_v1) == "e451befc97e3ff85"
    assert synth_data.index_history_meta is None
    assert synth_data.index_proxies == {}
    spec = _spec(trial_id="W3-9998")
    out = fl.run_trial(spec, synth_data, write_ledger=False, write_postmortem=False)
    assert out["status"] == "ok", out["error"]
    assert out["index_history_sha256"] is None
    assert out["verdict"]["index_history_sha256"] is None
    row = fl._ledger_row(spec, synth_data, out["result"], out["verdict"],
                         out["placebos"], fingerprint="fp", run_id="r",
                         ran_at="2026-01-01T00:00:00Z", seconds=0.1)
    assert "index_history_sha256" not in row
    assert "index_history_path" not in row
    assert "index_history_sha256" not in synth_data.fingerprint_parts
    with pytest.raises(ValueError, match="index_history_path"):
        fl.run_trial(_spec(), synth_data, index_history_path=Path("x.parquet"),
                     write_ledger=False, write_postmortem=False)


def test_lock_strategy_binds_index_history_hash(tmp_path, monkeypatch):
    import hashlib
    import subprocess
    from reality_engine.research import strategy_check as sc
    spec = _spec()
    spec_json = tmp_path / "spec.json"
    spec_json.write_text(json.dumps([spec.to_dict()]), encoding="utf-8")
    locks = tmp_path / "locks"
    ih = tmp_path / "idx.parquet"
    ih.write_bytes(b"fake-parquet-bytes")

    class _Res:
        returncode = 0
        stdout = "{}\n"
        stderr = ""

    def fake_run(cmd, capture_output=True, text=True):
        if cmd[3] == "lock":
            locks.mkdir(parents=True, exist_ok=True)
            (locks / "vtest9.json").write_text(
                json.dumps({"lock_version": "vtest9", "spec_sha256": "x"}),
                encoding="utf-8")
        else:
            rec_p = locks / "vtest9.json"
            rec = json.loads(rec_p.read_text(encoding="utf-8"))
            rec["record_sha256"] = sc._record_sha256(rec)
            rec_p.write_text(json.dumps(rec), encoding="utf-8")
        return _Res()

    monkeypatch.setattr(subprocess, "run", fake_run)
    rc = fl.lock_strategy(spec_json, "vtest9", tmp_path / "snap.duckdb",
                          tmp_path / "panel.parquet", [], locks,
                          index_history_path=ih)
    assert rc == 0
    rec = json.loads((locks / "vtest9.json").read_text(encoding="utf-8"))
    want = hashlib.sha256(b"fake-parquet-bytes").hexdigest()
    assert rec["index_history"]["sha256"] == want
    assert sc._record_payload(rec)["index_history_sha256"] == want
    assert rec["record_sha256"] == sc._record_sha256(rec)
    # Legacy records carry no index-history key, so their sealed payload
    # (and record_sha256) is unchanged.
    assert "index_history_sha256" not in sc._record_payload(
        {"lock_id": "v1", "spec_sha256": "x"})


def test_index_covers_window_gap_at_window_start():
    # D2: a gap straddling the window start counts. Last pre-window date
    # 2016-07-20, next 2016-09-05 (47 days) across lo=2016-07-29; seeding
    # prev=None missed this and wrongly reported coverage.
    lo, hi = "2016-07-29", "2020-12-31"

    def _data(series):
        return _v2_data(start="2015-06-01", end="2021-03-31",
                        price_fn=lambda e, d, i: 100.0,
                        index_series={"NIFTY 500": series})

    gapped = [("2016-07-20", 100.0)] + [
        (d.strftime("%Y-%m-%d"), 100.0)
        for d in pd.bdate_range("2016-09-05", "2021-01-31")]
    assert fl._index_covers_window(_data(gapped), "NIFTY 500", lo, hi) is False
    dense = [(d.strftime("%Y-%m-%d"), 100.0)
             for d in pd.bdate_range("2016-07-01", "2021-01-31")]
    assert fl._index_covers_window(_data(dense), "NIFTY 500", lo, hi) is True
    late = [(d.strftime("%Y-%m-%d"), 100.0)
            for d in pd.bdate_range("2016-08-01", "2021-01-31")]
    assert fl._index_covers_window(_data(late), "NIFTY 500", lo, hi) is False
    # A gap straddling the window end counts too: last in-window date 40
    # days before `hi`, next date 3 days after it.
    end_gap = [(d.strftime("%Y-%m-%d"), 100.0)
               for d in pd.bdate_range("2016-07-01", "2020-11-20")] + [
        ("2021-01-04", 100.0), ("2021-01-05", 100.0)]
    assert fl._index_covers_window(_data(end_gap), "NIFTY 500", lo, hi) is False


def test_extended_warmup_legacy_truncation_reproduces_old_gate():
    # Early ctx from 2019-01-01. Index drops to 50 on 2021-01-08 (below any
    # 200-day mean). Extended warm-up counts the full 200-session window and
    # the gate sells; legacy (default) counts only from 2020-09-01, so the
    # 200-session window is still incomplete in Mar 2021 and nothing sells.
    data = _v2_data(start="2019-01-01", end="2021-03-31",
                    price_fn=lambda e, d, i: 100.0,
                    index_fn=lambda d, i: 50.0 if d >= "2021-01-08" else 100.0)
    gate = {"index": "NIFTY 500", "sma_days": 200, "mode": "all_cash", "confirm_days": 1}
    legacy = fl.run_trial(_spec(index_gate=gate), data,
                          write_ledger=False, write_postmortem=False)
    extended = fl.run_trial(_spec(index_gate=gate, extended_warmup=True), data,
                            write_ledger=False, write_postmortem=False)
    assert legacy["status"] == "ok" and extended["status"] == "ok", (legacy["error"], extended["error"])
    assert legacy["result"]["v2"]["index_gate"]["trades"] == 0
    assert extended["result"]["v2"]["index_gate"]["trades"] > 0
    assert extended["result"]["v2"]["days_in_cash"] > 0


def test_rolling_helper_descriptive_table(synth_data, tmp_path):
    rows = fl.run_rolling(_spec(), ["2021-01"], 2, data=synth_data,
                          out_csv=tmp_path / "rolling.csv")
    assert len(rows) == 1
    row = rows[0]
    assert row["start"] == "2021-01" and row["window_end"] == "2021-02-28"
    assert row["length_months"] == 2 and 0 <= row["n_beaten"] <= 5
    assert row["cagr"] == row["cagr"]  # finite check via self-equality is weak; use math below
    import math
    assert math.isfinite(row["cagr"]) and math.isfinite(row["sharpe_ann"])
    assert (tmp_path / "rolling.csv").exists()
    with pytest.raises(ValueError):
        fl.run_rolling(_spec(), ["2020-12"], 24, data=synth_data)
    with pytest.raises(ValueError):
        fl.run_rolling(_spec(), ["2024-12"], 24, data=synth_data)  # would touch 2026


def test_expand_variants_and_grid_csv(tmp_path):
    base = _gate_spec()
    variants = fl.expand_variants(base, {"sma_days": [5, 10], "n_stocks": [15, 20]})
    assert len(variants) == 4
    assert {v.index_gate["sma_days"] for v in variants} == {5, 10}
    assert {v.n_stocks for v in variants} == {15, 20}
    sig_variants = fl.expand_variants(_spec(), {"signal_window": ["sig", "sig2"]})
    assert [v.score[0][0] for v in sig_variants] == ["sig", "sig2"]
    data = _v2_data()
    out_csv = tmp_path / "grid.csv"
    results = fl.run_grid_expanded(
        base, {"sma_days": [5]}, data=data, write_ledger=False,
        write_postmortem=False, placebo_draws=0, out_csv=out_csv)
    assert [r["status"] for r in results] == ["ok"]
    df = pd.read_csv(out_csv)
    assert len(df) == 1 and str(df.iloc[0]["status"]) == "ok"
    assert str(df.iloc[0]["spec_hash"]) == base.spec_hash()


def test_default_off_v3_identity(synth_data):
    plain = fl.run_trial(_spec(), synth_data, write_ledger=False, write_postmortem=False)
    assert plain["status"] == "ok", plain["error"]
    assert plain["result"]["v3"]["orders"] == 0
    assert plain["result"]["v3"]["participation"] is None
    same = fl.run_trial(_spec(execution=None, extended_warmup=False), synth_data,
                        write_ledger=False, write_postmortem=False)
    assert same["result"]["nav_after_tax"] == plain["result"]["nav_after_tax"]
    assert same["spec_hash"] == plain["spec_hash"]


def test_lock_strategy_adds_engine_signature(tmp_path, monkeypatch):
    import subprocess
    spec = _spec()
    spec_json = tmp_path / "spec.json"
    spec_json.write_text(json.dumps([spec.to_dict()]), encoding="utf-8")
    locks = tmp_path / "locks"

    class _Res:
        returncode = 0
        stdout = '{"status": "checker-ok"}\n'
        stderr = ""

    calls = []

    def fake_run(cmd, capture_output=True, text=True):
        calls.append(cmd[3])
        if cmd[3] == "lock":
            assert "--version" in cmd
            locks.mkdir(parents=True, exist_ok=True)
            (locks / "vtest.json").write_text(
                json.dumps({"lock_version": "vtest", "spec_sha256": "x"}), encoding="utf-8")
        else:
            assert cmd[3] == "seal"
            rec = json.loads((locks / "vtest.json").read_text(encoding="utf-8"))
            rec["record_sha256"] = "sealed-by-test"
            (locks / "vtest.json").write_text(json.dumps(rec), encoding="utf-8")
        return _Res()

    monkeypatch.setattr(subprocess, "run", fake_run)
    rc = fl.lock_strategy(spec_json, "vtest", tmp_path / "snap.duckdb", tmp_path / "panel.parquet", [], locks)
    assert rc == 0
    rec = json.loads((locks / "vtest.json").read_text(encoding="utf-8"))
    assert calls == ["lock", "seal"]  # the record is sealed after the engine adds its fields
    assert rec["record_sha256"] == "sealed-by-test"
    assert rec["lock_id"] == "vtest"
    assert rec["engine_signature"] == fl.locked_signature(spec)
    assert "hypothesis" in rec["engine_signature_fields_excluded"]
    live = _spec(phase="live", lock_id="vtest")
    fl.check_live_guard(live, locks, tmp_path / "none.jsonl")  # same economics: allowed once


# --------------------------------------------------------------------------- #
# Engine v4 (T-292): sleeves + wider W2 target-column blocklist
# --------------------------------------------------------------------------- #
def _sleeve_spec(sleeves, **kw) -> fl.TrialSpec:
    base: Dict[str, Any] = dict(
        hypothesis="two sleeves", expected="known merged targets",
        score=(), n_stocks=None, weighting="equal", phase="prove", sleeves=sleeves,
    )
    base.update(kw)
    return fl.TrialSpec(**base)


def _ranked(ents):
    return [(e, float(len(ents) - i)) for i, e in enumerate(ents)]


def test_sleeve_validation_and_hash_roundtrip():
    sleeves = [
        {"score": (("sig", 1, 1.0),), "n_stocks": 10, "weight": 0.6},
        {"score": (("sig2", 1, 1.0),), "n_stocks": 10, "weight": 0.4,
         "filters": ({"column": "sig", "op": ">=", "value": 0.0},)},
    ]
    s = _sleeve_spec(sleeves)
    rt = fl.TrialSpec.from_dict(json.loads(json.dumps(s.to_dict())))
    assert rt.spec_hash() == s.spec_hash()
    assert rt.to_dict() == s.to_dict()
    assert rt.sleeves[1]["filters"][0]["column"] == "sig"
    with pytest.raises(ValueError, match="top-level score must be empty"):
        _sleeve_spec(sleeves, score=(("sig", 1, 1.0),))
    with pytest.raises(ValueError, match="top-level n_stocks must be empty"):
        _sleeve_spec(sleeves, n_stocks=20)
    with pytest.raises(ValueError, match="top-level filters must be empty"):
        _sleeve_spec(sleeves, filters=({"column": "sig", "op": ">=", "value": 0.0},))
    with pytest.raises(ValueError, match="weights must sum to 1"):
        _sleeve_spec([{"score": (("sig", 1, 1.0),), "n_stocks": 10, "weight": 0.5}])
    with pytest.raises(ValueError, match="needs weight"):
        _sleeve_spec([{"score": (("sig", 1, 1.0),), "n_stocks": 10}])
    with pytest.raises(ValueError, match="future-outcome"):
        _sleeve_spec([
            {"score": (("target_rev_4q", 1, 1.0),), "n_stocks": 10, "weight": 0.5},
            {"score": (("sig", 1, 1.0),), "n_stocks": 10, "weight": 0.5},
        ])
    with pytest.raises(ValueError, match="future-outcome"):
        _sleeve_spec([
            {"score": (("sig", 1, 1.0),), "n_stocks": 10, "weight": 0.5,
             "vetoes": ({"column": "target_pat_2q", "op": ">=", "value": 0.0},)},
            {"score": (("sig2", 1, 1.0),), "n_stocks": 10, "weight": 0.5},
        ])
    # Default-off identity: a plain spec's hash is unchanged by the v4 field.
    assert _spec().spec_hash() == _spec(sleeves=None).spec_hash()
    assert _spec().to_dict().get("sleeves") is None


def test_w2_predictions_column_blocklist_real_list():
    # Real column list of D:/RealityEngine/forecaster/predictions.parquet
    # (checked when the file is present; the hardcoded list is the same).
    real_cols = [
        "date", "entity_id", "isin", "sector", "size_bucket",
        "target_rev_2q", "naive_rev_2q", "target_rev_4q", "naive_rev_4q",
        "target_rev_8q", "naive_rev_8q", "target_pat_2q", "naive_pat_2q",
        "target_pat_4q", "naive_pat_4q", "target_pat_8q", "naive_pat_8q",
        "score_rev_2q", "pred_rev_2q", "score_rev_4q", "pred_rev_4q",
        "score_rev_8q", "pred_rev_8q", "score_pat_2q", "pred_pat_2q",
        "score_pat_4q", "pred_pat_4q", "score_pat_8q", "pred_pat_8q",
    ]
    path = Path("D:/RealityEngine/forecaster/predictions.parquet")
    if path.exists():
        import pyarrow.parquet as pq
        assert pq.ParquetFile(path).schema_arrow.names == real_cols
    for col in real_cols:
        if col.startswith(("target_rev_", "target_pat_")):
            assert fl.is_future_outcome_column(col), col
            with pytest.raises(ValueError, match="future-outcome"):
                _spec(score=((col, 1, 1.0),))
            with pytest.raises(ValueError, match="future-outcome"):
                _spec(filters=({"column": col, "op": ">=", "value": 0.0},))
            with pytest.raises(ValueError, match="future-outcome"):
                _spec(vetoes=({"column": col, "op": ">=", "value": 0.0},))
        elif col.startswith(("score_", "pred_", "naive_")):
            assert not fl.is_future_outcome_column(col), col
            _spec(score=((col, 1, 1.0),))
    # Extra-feature joins refuse the target columns too, accept predictions.
    panel = pd.DataFrame([{"date": "2021-01-29", "entity_id": "E00", "isin": "ISINE00"}])
    bad = pd.DataFrame([{"entity_id": "E00", "date": "2021-01-15", "known_at": "2021-01-15",
                         "target_rev_4q": 1.0}])
    with pytest.raises(ValueError, match="future-outcome"):
        fl.pit_join_features(panel, bad)
    good = pd.DataFrame([{"entity_id": "E00", "date": "2021-01-15", "known_at": "2021-01-15",
                          "score_rev_4q": 1.0, "pred_rev_4q": 2.0, "naive_rev_4q": 3.0}])
    joined = fl.pit_join_features(panel, good)
    assert float(joined.iloc[0]["score_rev_4q"]) == 1.0


def test_two_sleeve_overlap_handcomputed_targets(synth_data):
    # A (60%, top10 E00..E09) + B (40%, top10 E05..E14): overlap E05..E09.
    # Equal within-sleeve: A-only 0.06, overlap 0.06+0.04=0.10, B-only 0.04.
    spec = _sleeve_spec([
        {"score": (("sig", 1, 1.0),), "n_stocks": 10, "weight": 0.6},
        {"score": (("sig", 1, 1.0),), "n_stocks": 10, "weight": 0.4},
    ])
    ranked_a = _ranked(ENTS)
    ranked_b = _ranked([f"E{i:02d}" for i in range(5, 20)])
    desired, diag, info = fl._select_sleeves(
        spec, synth_data, "2020-12-31", [ranked_a, ranked_b],
        [frozenset(), frozenset()], frozenset(), 10_000_000.0, 1.0)
    assert info["unique_count"] == 15
    assert info["overlap_names"] == [f"E{i:02d}" for i in range(5, 10)]
    assert info["fill_names"] == [] and info["trimmed_names"] == []
    for i in range(0, 5):
        assert desired[f"E{i:02d}"] == pytest.approx(600_000.0)
    for i in range(5, 10):
        assert desired[f"E{i:02d}"] == pytest.approx(1_000_000.0)
    for i in range(10, 15):
        assert desired[f"E{i:02d}"] == pytest.approx(400_000.0)
    assert info["per_sleeve"][0]["names"] == [f"E{i:02d}" for i in range(0, 10)]
    assert info["per_sleeve"][1]["names"] == [f"E{i:02d}" for i in range(5, 15)]
    assert info["combined_weights"]["E00"] == pytest.approx(0.06)
    assert info["combined_weights"]["E07"] == pytest.approx(0.10)


def test_two_sleeve_under15_fill_from_larger_sleeve(synth_data):
    # A (60%, top10 E00..E09) + B (40%, top10 E02..E11): unique 12 < 15.
    # Fill from A (larger weight): next A candidates not already held are
    # E10, E11 (held via B, skipped), then E12, E13, E14 -> 15 unique.
    # A's membership grows to 13, so A within-weight = 1/13 per name
    # (contrib 0.6/13); B stays 0.4/10 = 0.04. Overlap E02..E09 = sum.
    spec = _sleeve_spec([
        {"score": (("sig", 1, 1.0),), "n_stocks": 10, "weight": 0.6},
        {"score": (("sig", 1, 1.0),), "n_stocks": 10, "weight": 0.4},
    ])
    ranked_a = _ranked(ENTS)
    ranked_b = _ranked([f"E{i:02d}" for i in range(2, 20)])
    desired, diag, info = fl._select_sleeves(
        spec, synth_data, "2020-12-31", [ranked_a, ranked_b],
        [frozenset(), frozenset()], frozenset(), 10_000_000.0, 1.0)
    assert info["fill_applied"] is True
    assert info["filler_sleeve"] == 0
    assert info["fill_names"] == ["E12", "E13", "E14"]
    assert info["unique_count"] == 15
    a_w = 0.6 / 13.0
    for e in ["E00", "E01", "E12", "E13", "E14"]:
        assert desired[e] == pytest.approx(10_000_000.0 * a_w)
    for i in range(2, 10):
        assert desired[f"E{i:02d}"] == pytest.approx(10_000_000.0 * (a_w + 0.04))
    for e in ["E10", "E11"]:
        assert desired[e] == pytest.approx(400_000.0)
    assert len(desired) == 15


def test_one_sleeve_equals_plain_spec_numerically(synth_data):
    plain = _spec()  # top-15 by sig, equal
    one = _sleeve_spec([{"score": (("sig", 1, 1.0),), "n_stocks": 15, "weight": 1.0}])
    out_p = fl.run_trial(plain, synth_data, write_ledger=False, write_postmortem=False,
                         placebo_draws=0)
    out_1 = fl.run_trial(one, synth_data, write_ledger=False, write_postmortem=False,
                         placebo_draws=0)
    assert out_p["status"] == "ok" and out_1["status"] == "ok", (out_p["error"], out_1["error"])
    assert out_1["result"]["nav_after_tax"] == out_p["result"]["nav_after_tax"]
    assert out_1["result"]["nav_pre_tax"] == out_p["result"]["nav_pre_tax"]
    assert out_1["result"]["costs_inr"] == pytest.approx(out_p["result"]["costs_inr"])
    assert out_1["result"]["taxes_inr"] == pytest.approx(out_p["result"]["taxes_inr"])
    assert out_1["result"]["trades"] == out_p["result"]["trades"]
    assert out_1["result"]["v4"]["enabled"] is True
    assert out_p["result"]["v4"]["enabled"] is False


def test_two_sleeve_book_attribution_handcomputed(synth_data):
    # Disjoint sleeves: A sig top10 (E00 winner), B sig2 top10 (E19..E10 flat).
    # Per name principal p = 1e7*0.05/1.0015 (buy scale 1/(1+half)).
    p = 1e7 * 0.05 / 1.0015
    spec = _sleeve_spec([
        {"score": (("sig", 1, 1.0),), "n_stocks": 10, "weight": 0.5},
        {"score": (("sig2", 1, 1.0),), "n_stocks": 10, "weight": 0.5},
    ])
    out = fl.run_trial(spec, synth_data, write_ledger=False, write_postmortem=False,
                       placebo_draws=0)
    assert out["status"] == "ok", out["error"]
    v4 = out["result"]["v4"]
    assert v4["avg_overlap_names"] == 0.0
    assert v4["rebalances"][0]["unique_count"] == 20
    # B: 10 flat names. Engine entity P&L is sale-side: proceeds net of the
    # 0.15% sell cost minus buy principal = -0.0015p per flat name (the buy
    # cost stays in cash, unallocated, exactly as in post-mortem sector P&L).
    assert v4["per_sleeve"][1]["pnl_inr"] == pytest.approx(-0.0015 * p * 10, rel=1e-6)
    # A: 9 flat names as above + E00 doubles, STCG 15% on its gain p.
    assert v4["per_sleeve"][0]["pnl_inr"] == pytest.approx(
        -0.0015 * p * 9 + (2 * p * 0.9985 - 0.15 * p - p), rel=1e-6)
    assert v4["per_sleeve"][0]["names_ever"] == [f"E{i:02d}" for i in range(10)]
    assert v4["per_sleeve"][1]["n_names_ever"] == 10
    assert v4["unattributed_pnl_inr"] == pytest.approx(0.0, abs=1e-6)
    assert len(v4["daily_attributed_value_inr"]) == 2
    assert len(v4["daily_attributed_value_inr"][0]) == len(out["result"]["dates"])


# --------------------------------------------------------------------------- #
# corr_skip: correlation-aware selection (W3/W5 v2 option, default off)
# --------------------------------------------------------------------------- #
_CORR_CFG: Dict[str, Any] = {"lookback": 20, "max_mean_corr": 0.5, "min_obs": 10}


def _corr_data(*, missing_e01=(), after_drift=None, sectors=None):
    """Synthetic book where E01 exactly duplicates E00's returns.

    Returns in the 20 sessions ending 2020-12-31 come from orthonormal,
    zero-mean columns (QR of a centred random matrix): E00 gets column 0,
    E02..E19 the others, and E01 copies E00. So any later candidate's mean
    correlation with the already-selected names is 0, while E01's against
    [E00] is exactly 1. Prices are flat outside that window unless
    ``after_drift`` (entity -> per-session slope) moves them after the
    signal date only. ``missing_e01`` drops E01 closes (NaN) on those day
    indices while its traded-value rows stay, so ADV still passes.
    """
    days = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2020-12-01", "2021-03-31")]
    sig_i = days.index("2020-12-31")
    win = np.arange(sig_i - 19, sig_i + 1)  # 20 return sessions ending at signal
    basis_ents = ["E00"] + [f"E{i:02d}" for i in range(2, 20)]
    rng = np.random.default_rng(20261210)
    mat = rng.normal(size=(len(win), len(basis_ents)))
    mat = mat - mat.mean(axis=0, keepdims=True)
    q_mat, _ = np.linalg.qr(mat)
    rets: Dict[str, np.ndarray] = {ent: np.zeros(len(days)) for ent in ENTS}
    for j, ent in enumerate(basis_ents):
        rets[ent][win] = 0.01 * q_mat[:, j]
    rets["E01"] = rets["E00"].copy()
    prices: Dict[str, np.ndarray] = {}
    for ent in ENTS:
        px = np.empty(len(days))
        px[0] = 100.0
        for t in range(1, len(days)):
            px[t] = px[t - 1] * (1.0 + rets[ent][t])
        prices[ent] = px
    miss = set(missing_e01)

    def price_fn(ent, d, i):
        if ent == "E01" and i in miss:
            return float("nan")
        px = float(prices[ent][i])
        if after_drift is not None and i > sig_i:
            px *= max(0.05, 1.0 + float(after_drift.get(ent, 0.0)) * (i - sig_i))
        return px

    return _v2_data(price_fn=price_fn, sectors=sectors)


def test_corr_skip_validation_and_serialisation():
    s = _spec(corr_skip={"lookback": 60, "max_mean_corr": 0.5, "min_obs": 40})
    assert s.corr_skip == {"lookback": 60, "max_mean_corr": 0.5, "min_obs": 40}
    assert _spec(corr_skip={}).corr_skip == {"lookback": 60, "max_mean_corr": 0.5, "min_obs": 40}
    assert _spec(corr_skip={"max_mean_corr": 0.7}).corr_skip == {
        "lookback": 60, "max_mean_corr": 0.7, "min_obs": 40}
    # A whole-number float lookback is stored as an int (JSON-friendly).
    assert _spec(corr_skip={"lookback": 60.0}).corr_skip["lookback"] == 60
    rt = fl.TrialSpec.from_dict(json.loads(json.dumps(s.to_dict())))
    assert rt.corr_skip == s.corr_skip
    assert rt.spec_hash() == s.spec_hash()
    assert fl.locked_signature(rt) == fl.locked_signature(s)
    assert s.spec_hash() != _spec().spec_hash()
    assert fl.locked_signature(s) != fl.locked_signature(_spec())
    # Absent / explicit None: hash and locked signature are the plain spec's.
    assert _spec().corr_skip is None
    assert _spec(corr_skip=None).spec_hash() == _spec().spec_hash()
    assert fl.locked_signature(_spec(corr_skip=None)) == fl.locked_signature(_spec())
    bads = [
        0.5, True, "corr", {"lookback": 19}, {"lookback": 60.5}, {"lookback": "60"},
        {"lookback": True}, {"max_mean_corr": 0}, {"max_mean_corr": 1},
        {"max_mean_corr": 1.5}, {"max_mean_corr": -0.1}, {"max_mean_corr": "0.5"},
        {"max_mean_corr": True}, {"min_obs": 9}, {"min_obs": 61},
        {"lookback": 30, "min_obs": 40}, {"min_obs": 10.5}, {"min_obs": True},
        {"lookback": 60, "bogus": 1},
    ]
    for bad in bads:
        with pytest.raises(ValueError, match="corr_skip"):
            _spec(corr_skip=bad)


def test_corr_skip_skips_correlated_candidate_and_backfills():
    data = _corr_data()
    # Direct _select (the function the fast placebo path also uses).
    ranked = [(ent, float(100 - k)) for k, ent in enumerate(ENTS)]
    desired, diag = fl._select(
        _spec(corr_skip=dict(_CORR_CFG)), data, "2020-12-31", ranked,
        frozenset(), frozenset(), 10_000_000.0, 1.0)
    expected = ["E00"] + [f"E{i:02d}" for i in range(2, 16)]
    assert diag["selected"] == expected
    assert set(desired.keys()) == set(expected)
    assert diag["corr_skipped"] == 1
    assert diag["corr_skipped_names"] == ["E01"]
    # Full run: plain book holds E00..E14; corr book drops E01, backfills E15.
    plain = fl.run_trial(_spec(), _corr_data(), write_ledger=False,
                         write_postmortem=False, placebo_draws=0)
    corr = fl.run_trial(_spec(corr_skip=dict(_CORR_CFG)), data, write_ledger=False,
                        write_postmortem=False, placebo_draws=0)
    assert plain["status"] == "ok" and corr["status"] == "ok", (plain["error"], corr["error"])
    assert set(plain["result"]["entity_pnl"].keys()) == {f"E{i:02d}" for i in range(15)}
    assert set(corr["result"]["entity_pnl"].keys()) == set(expected)
    assert "E01" not in corr["result"]["entity_pnl"]
    # (e) Skips per run are reported in the result.
    assert corr["result"]["counts"]["corr_skipped"] == 1
    assert corr["result"]["corr_skip"] == {
        "enabled": True, "config": dict(_CORR_CFG),
        "skipped": 1, "skipped_names": ["E01"],
    }
    assert plain["result"]["counts"]["corr_skipped"] == 0
    assert plain["result"]["corr_skip"]["enabled"] is False
    assert plain["result"]["corr_skip"]["skipped"] == 0


def test_corr_skip_no_lookahead_from_later_closes():
    drift = {ent: (0.02 if k % 2 == 0 else -0.01) for k, ent in enumerate(ENTS)}
    data_a = _corr_data()
    data_b = _corr_data(after_drift=drift)  # differs only after 2020-12-31
    cfg = dict(_CORR_CFG)
    mean_a = fl._mean_pairwise_corr_with_selected(data_a, "E01", ["E00"], "2020-12-31", cfg)
    mean_b = fl._mean_pairwise_corr_with_selected(data_b, "E01", ["E00"], "2020-12-31", cfg)
    assert mean_a == pytest.approx(1.0)
    assert mean_b == pytest.approx(mean_a)
    outs = []
    for data in (data_a, data_b):
        out = fl.run_trial(_spec(corr_skip=dict(cfg)), data, write_ledger=False,
                           write_postmortem=False, placebo_draws=0)
        assert out["status"] == "ok", out["error"]
        outs.append(out["result"])
    for res in outs:
        assert res["corr_skip"]["skipped_names"] == ["E01"]
        assert set(res["entity_pnl"].keys()) == {"E00"} | {f"E{i:02d}" for i in range(2, 16)}
    # The later closes do move the later NAV path (the change bites, later only).
    assert outs[0]["nav_after_tax"][-1] != pytest.approx(outs[1]["nav_after_tax"][-1])


def test_corr_skip_min_obs_pair_left_out_of_mean():
    # E01 closes missing on day indices 5..11: 12 overlapping valid returns
    # with E00 inside the 20-session window, all identical to E00's. With
    # min_obs=10 the pair counts (and skips); with min_obs=15 it is left
    # out of the mean, so E01 has no valid pair and is taken.
    missing = set(range(5, 12))
    data = _corr_data(missing_e01=missing)
    cfg_in = {"lookback": 20, "max_mean_corr": 0.5, "min_obs": 10}
    cfg_out = {"lookback": 20, "max_mean_corr": 0.5, "min_obs": 15}
    assert fl._mean_pairwise_corr_with_selected(
        data, "E01", ["E00"], "2020-12-31", cfg_in) == pytest.approx(1.0)
    assert fl._mean_pairwise_corr_with_selected(
        data, "E01", ["E00"], "2020-12-31", cfg_out) is None  # 12 < 15: pair excluded
    taken = fl.run_trial(_spec(corr_skip=dict(cfg_out)), _corr_data(missing_e01=missing),
                         write_ledger=False, write_postmortem=False, placebo_draws=0)
    skipped = fl.run_trial(_spec(corr_skip=dict(cfg_in)), _corr_data(missing_e01=missing),
                           write_ledger=False, write_postmortem=False, placebo_draws=0)
    assert taken["status"] == "ok" and skipped["status"] == "ok", (taken["error"], skipped["error"])
    assert "E01" in taken["result"]["entity_pnl"]  # no valid pair -> not skipped
    assert "E01" not in taken["result"]["corr_skip"]["skipped_names"]
    assert "E01" not in skipped["result"]["entity_pnl"]
    assert skipped["result"]["corr_skip"]["skipped_names"] == ["E01"]
    assert set(skipped["result"]["entity_pnl"].keys()) == (
        {"E00"} | {f"E{i:02d}" for i in range(2, 16)})


def test_corr_skip_absent_keeps_v1_hashes_and_identical_nav():
    assert _spec().spec_hash() == _spec(corr_skip=None).spec_hash()
    assert fl.locked_signature(_spec()) == fl.locked_signature(_spec(corr_skip=None))
    v1_path = Path("D:/RealityEngine/w3/specs/v1_final_20261211_single.json")
    if v1_path.exists():
        raw = json.loads(v1_path.read_text(encoding="utf-8"))
        item = raw[0] if isinstance(raw, list) else (
            raw["specs"][0] if isinstance(raw, dict) and "specs" in raw else raw)
        spec = fl.TrialSpec.from_dict(dict(item))
        assert spec.corr_skip is None
        assert spec.spec_hash() == "a4f7ee96ceb7"
        assert fl.locked_signature(spec) == "e451befc97e3ff85"
        spec_none = fl.TrialSpec.from_dict(dict(item, corr_skip=None))
        assert spec_none.spec_hash() == spec.spec_hash()
        assert fl.locked_signature(spec_none) == fl.locked_signature(spec)
        lock_path = Path("D:/RealityEngine/w3/locks/v1.json")
        if lock_path.exists():
            lock = json.loads(lock_path.read_text(encoding="utf-8"))
            assert lock.get("engine_signature") == "e451befc97e3ff85"
            assert fl.locked_signature(spec) == lock["engine_signature"]
    navs = []
    for kw in ({}, {"corr_skip": None}):
        out = fl.run_trial(_spec(**kw), _corr_data(), write_ledger=False,
                           write_postmortem=False, placebo_draws=0)
        assert out["status"] == "ok", out["error"]
        navs.append((out["result"]["nav_after_tax"], out["result"]["nav_pre_tax"]))
    assert navs[0] == navs[1]  # byte-identical NAV path with the key absent


def test_corr_skip_after_sector_cap_first():
    # Sector cap 2 with A = E00,E01,E02,E03. E01 passes the cap check (A has
    # 1) then is corr-skipped, so it consumes no A slot and E02 is taken;
    # E03 is then sector-capped. B contributes E04, E05.
    sectors = {ent: ("A" if ent in {"E00", "E01", "E02", "E03"} else "B") for ent in ENTS}
    out = fl.run_trial(_spec(corr_skip=dict(_CORR_CFG), sector_cap=2),
                       _corr_data(sectors=sectors), write_ledger=False,
                       write_postmortem=False, placebo_draws=0)
    assert out["status"] == "ok", out["error"]
    res = out["result"]
    assert set(res["entity_pnl"].keys()) == {"E00", "E02", "E04", "E05"}
    assert res["corr_skip"]["skipped_names"] == ["E01"]
    assert res["counts"]["corr_skipped"] == 1
    assert res["counts"]["sector_capped"] >= 1


def test_corr_skip_within_each_sleeve_only():
    # Sleeve A (sig): E01 corr-skipped against E00. Sleeve B (sig <= 99, so
    # E00 filtered out): E01 is B's first name and is never skipped there.
    # Merged unique E00..E10 = 11 < 15, so the under-15 fill adds E11..E14
    # from sleeve A. E01 is still held (via B) despite the A-sleeve skip.
    spec = _sleeve_spec([
        {"score": (("sig", 1, 1.0),), "n_stocks": 10, "weight": 0.5},
        {"score": (("sig", 1, 1.0),), "n_stocks": 10, "weight": 0.5,
         "filters": ({"column": "sig", "op": "<=", "value": 99.0},)},
    ], corr_skip=dict(_CORR_CFG))
    out = fl.run_trial(spec, _corr_data(), write_ledger=False,
                       write_postmortem=False, placebo_draws=0)
    assert out["status"] == "ok", out["error"]
    res = out["result"]
    assert res["corr_skip"]["skipped_names"] == ["E01"]
    assert res["counts"]["corr_skipped"] == 1
    assert set(res["entity_pnl"].keys()) == {f"E{i:02d}" for i in range(15)}
    assert res["v4"]["rebalances"][0]["unique_count"] == 15
    assert "E01" in res["v4"]["per_sleeve"][1]["names_ever"]
    assert "E01" not in res["v4"]["per_sleeve"][0]["names_ever"]


# --------------------------------------------------------------------------- #
# Event-triggered sleeves (P9c): first session after known_at, PIT 80th pctile
# --------------------------------------------------------------------------- #
def _events_frame(rows):
    return pd.DataFrame([
        {"entity_id": e, "known_at": pd.Timestamp(k), "surprise": float(v)}
        for e, k, v in rows
    ])


def _event_spec(tmp_path, rows, *, monthly_n=15, monthly_weight=0.5,
                hold=3, maxpos=10, top_pct=0.2, lookback=92, gate=None,
                execution=None, name="events.parquet"):
    path = tmp_path / name
    _events_frame(rows).to_parquet(path, index=False)
    sleeves = []
    if monthly_n:
        sleeves.append({"score": (("sig", 1, 1.0),), "n_stocks": monthly_n,
                        "weight": monthly_weight})
    ev_weight = 1.0 - sum(float(s["weight"]) for s in sleeves)
    sleeves.append({"event": {"file": str(path), "value_col": "surprise",
                              "top_pct": top_pct, "lookback_days": lookback,
                              "hold_sessions": hold, "max_positions": maxpos},
                    "weight": ev_weight})
    kw: Dict[str, Any] = {}
    if gate is not None:
        kw["index_gate"] = gate
    if execution is not None:
        kw["execution"] = execution
    return _sleeve_spec(sleeves, **kw)


def _ev_out(out):
    res = out["result"]
    assert len(res["event_sleeves"]) == 1
    return res["event_sleeves"][0]


def test_event_sleeve_validation_and_roundtrip(tmp_path):
    spec = _event_spec(tmp_path, [("E01", "2021-01-04", 10.0)])
    cfg = spec.sleeves[1]["event"]
    assert cfg["value_col"] == "surprise" and cfg["top_pct"] == pytest.approx(0.2)
    assert cfg["lookback_days"] == 92 and cfg["hold_sessions"] == 3
    assert cfg["max_positions"] == 10
    rt = fl.TrialSpec.from_dict(json.loads(json.dumps(spec.to_dict())))
    assert rt.spec_hash() == spec.spec_hash()
    assert rt.to_dict() == spec.to_dict()
    assert fl.locked_signature(rt) == fl.locked_signature(spec)
    assert spec.spec_hash() != _spec().spec_hash()
    path = str(tmp_path / "events.parquet")
    bad_sleeves = [
        [{"event": {"file": path}, "score": (("sig", 1, 1.0),), "weight": 1.0}],
        [{"event": {"file": path}, "n_stocks": 10, "weight": 1.0}],
        [{"event": {"top_pct": 0.2}, "weight": 1.0}],
        [{"event": {"file": path, "top_pct": 0.0}, "weight": 1.0}],
        [{"event": {"file": path, "top_pct": 1.5}, "weight": 1.0}],
        [{"event": {"file": path, "hold_sessions": 0}, "weight": 1.0}],
        [{"event": {"file": path, "max_positions": 0}, "weight": 1.0}],
        [{"event": {"file": path, "max_positions": 31}, "weight": 1.0}],
        [{"event": {"file": path, "bogus": 1}, "weight": 1.0}],
        [{"event": {"file": path}, "weight": 0.5}],
    ]
    for sleeves in bad_sleeves:
        with pytest.raises(ValueError):
            _sleeve_spec(sleeves)


def test_event_threshold_uses_only_past_events():
    rows = [(f"E{i:02d}", "2021-01-04", float(v))
            for i, v in enumerate([0.0, 10.0, 20.0, 30.0, 40.0])]
    recs = fl._qualify_event_records(_events_frame(rows), "surprise", 0.2, 92)
    by_ent = {r["entity_id"]: r for r in recs}
    # Pool [0,10,20,30,40]: 80th percentile (linear) = 32.
    assert by_ent["E04"]["threshold"] == pytest.approx(32.0)
    assert by_ent["E04"]["qualified"] is True
    assert by_ent["E03"]["qualified"] is False
    # A huge later event must not move the earlier threshold (point in time).
    rows2 = rows + [("E00", "2021-01-05", 100000.0)]
    recs2 = fl._qualify_event_records(_events_frame(rows2), "surprise", 0.2, 92)
    by_ent2 = {r["entity_id"]: r for r in recs2 if r["known_at"] == "2021-01-04"}
    assert by_ent2 == by_ent
    # Lookback boundary: with lookback=92 the window is [known-91d, known].
    rows3 = [("E00", "2021-01-01", 100.0), ("E01", "2021-04-02", 1.0),
             ("E02", "2021-04-03", 1.0)]
    recs3 = fl._qualify_event_records(_events_frame(rows3), "surprise", 0.5, 92)
    # 2021-04-02 is 91 days after 2021-01-01: the 100 is still in the pool,
    # median of [100, 1] = 50.5. On 2021-04-03 it has left: pool [1, 1].
    assert [r for r in recs3 if r["known_at"] == "2021-04-02"][0]["threshold"] == pytest.approx(50.5)
    assert [r for r in recs3 if r["known_at"] == "2021-04-03"][0]["threshold"] == pytest.approx(1.0)


def test_event_entry_session_after_known_and_exit_session(tmp_path):
    # Known Friday 2021-01-08 -> entry Monday 2021-01-11. Known Saturday
    # 2021-01-09 -> also Monday 2021-01-11 (DATE precision). Hold 3 sessions
    # (Jan 11,12,13) -> exit at the Jan 14 open.
    data = _v2_data(price_fn=lambda e, d, i: 100.0)
    spec = _event_spec(tmp_path, [("E01", "2021-01-08", 10.0),
                                  ("E02", "2021-01-09", 11.0)], hold=3)
    out = fl.run_trial(spec, data, write_ledger=False, write_postmortem=False,
                       placebo_draws=0)
    assert out["status"] == "ok", out["error"]
    ev = _ev_out(out)
    assert ev["entered"] == 2 and ev["events_seen"] == 2 and ev["qualified"] == 2
    log_dates = [r["date"] for r in ev["rebalance_log"]]
    assert log_dates == ["2021-01-11", "2021-01-14"]
    assert ev["rebalance_log"][0]["open_positions"] == ["E01", "E02"]
    assert ev["rebalance_log"][0]["weights"]["E01"] == pytest.approx(0.25)  # 0.5 / 2
    assert ev["average_holding_count"] > 0.0


def test_event_max_positions_skip_counts(tmp_path):
    # 20 same-day values 0..19: 80th percentile = 15.2, so E16..E19 qualify.
    # max_positions=2: strongest two (E19, E18) enter, rest skipped-max.
    rows = [(f"E{i:02d}", "2021-01-04", float(i)) for i in range(20)]
    data = _v2_data(price_fn=lambda e, d, i: 100.0)
    spec = _event_spec(tmp_path, rows, hold=10, maxpos=2)
    out = fl.run_trial(spec, data, write_ledger=False, write_postmortem=False,
                       placebo_draws=0)
    assert out["status"] == "ok", out["error"]
    ev = _ev_out(out)
    assert ev["qualified"] == 4 and ev["entered"] == 2
    assert ev["skipped"]["max_positions"] == 2
    assert ev["rebalance_log"][0]["open_positions"] == ["E18", "E19"]


def test_event_gate_off_skip_counts(tmp_path):
    import datetime as _dt

    def idx_fn(d, i):
        dd = _dt.date.fromisoformat(d)
        base = _dt.date(2021, 1, 8)
        return 100.0 if dd < base else 90.0 - (dd - base).days
    data = _v2_data(price_fn=lambda e, d, i: 100.0, index_fn=idx_fn)
    gate = {"index": "NIFTY 500", "sma_days": 5, "mode": "all_cash", "confirm_days": 1}
    # Known Fri Jan 8 -> entry Mon Jan 11; the Jan 8 close turns the gate off.
    spec = _event_spec(tmp_path, [("E01", "2021-01-08", 10.0)], gate=gate)
    out = fl.run_trial(spec, data, write_ledger=False, write_postmortem=False,
                       placebo_draws=0)
    assert out["status"] == "ok", out["error"]
    ev = _ev_out(out)
    assert ev["skipped"]["gate"] == 1 and ev["entered"] == 0


def test_event_ineligible_and_already_held_then_retrigger(tmp_path):
    # E03 has tiny traded value (ADV far below Rs 50 lakh at the panel date).
    data = _v2_data(
        price_fn=lambda e, d, i: 100.0,
        value_fn=lambda e, d, i: 10.0 if e == "E03" else 100_000_000.0)
    days = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2020-12-01", "2021-03-31")]
    entry_i = days.index("2021-01-05")
    exit_day = days[entry_i + 5]  # hold 5: Jan 5,6,7,8,11 held; exit Jan 12
    rows = [
        ("E03", "2021-01-04", 10.0),   # ineligible (ADV)
        ("E01", "2021-01-04", 10.0),   # enters Jan 5
        ("E01", "2021-01-06", 10.0),   # entry Jan 7: already held, no extension
        ("E01", "2021-01-12", 10.0),   # entry Jan 13: after exit, re-triggers
    ]
    spec = _event_spec(tmp_path, rows, hold=5)
    out = fl.run_trial(spec, data, write_ledger=False, write_postmortem=False,
                       placebo_draws=0)
    assert out["status"] == "ok", out["error"]
    ev = _ev_out(out)
    assert ev["skipped"]["ineligible"] == 1
    assert ev["skipped"]["already_held"] == 1
    assert ev["entered"] == 2
    log_dates = [r["date"] for r in ev["rebalance_log"]]
    assert log_dates[0] == "2021-01-05"
    assert exit_day in log_dates  # first hold exits on schedule, unextended
    assert "2021-01-13" in log_dates  # later event re-enters after the exit


def test_event_overlap_with_monthly_sleeve_and_staged(tmp_path):
    data = _v2_data(price_fn=lambda e, d, i: 100.0)
    spec = _event_spec(
        tmp_path, [("E01", "2021-01-04", 10.0)], hold=3,
        execution={"participation": 0.02, "max_sessions": 10})
    out = fl.run_trial(spec, data, write_ledger=False, write_postmortem=False,
                       placebo_draws=2)
    assert out["status"] == "ok", out["error"]
    ev = _ev_out(out)
    assert ev["entered"] == 1
    res = out["result"]
    # E01 is in the monthly top-15 (sig) and the event sleeve: overlap allowed,
    # summed into one holding (the book runs and E01 has realised P&L).
    assert "E01" in res["entity_pnl"]
    assert "E01" in res["v4"]["per_sleeve"][1]["names_ever"]
    assert any(r.get("origin") == "event" for r in res["v3"]["records"])
    assert out["placebos"]["event_sleeve_placebo"] == "held_as_observed"


def test_event_absent_keeps_v1_hashes_and_identical_nav(synth_data):
    v1_path = Path("D:/RealityEngine/w3/specs/v1_final_20261211_single.json")
    if v1_path.exists():
        raw = json.loads(v1_path.read_text(encoding="utf-8"))
        item = raw[0] if isinstance(raw, list) else (
            raw["specs"][0] if isinstance(raw, dict) and "specs" in raw else raw)
        spec = fl.TrialSpec.from_dict(dict(item))
        assert spec.spec_hash() == "a4f7ee96ceb7"
        assert fl.locked_signature(spec) == "e451befc97e3ff85"
        from reality_engine.research import strategy_check as sc
        assert sc.spec_sha256(sc.parse_spec(item)) == (
            "bf2d6a91c77da1d0800904316124497bed6ea5cfe6cb7b5e2ff82280ccd91759")
    assert _spec().to_dict()["sleeves"] is None
    out_plain = fl.run_trial(_spec(), synth_data, write_ledger=False,
                             write_postmortem=False, placebo_draws=0)
    assert out_plain["status"] == "ok", out_plain["error"]
    assert out_plain["result"]["event_sleeves"] == []
    assert out_plain["result"]["event_sleeve"] is None
    # Hand NAV of the plain synthetic book (unchanged by the event option).
    p = 1e7 / (15 * 1.0015)
    assert out_plain["result"]["nav_after_tax"][-1] == pytest.approx(
        p * (16 * 0.9985 - 0.15), rel=1e-6)


def test_strategy_check_refuses_event_sleeves(tmp_path):
    from reality_engine.research import strategy_check as sc
    spec = _event_spec(tmp_path, [("E01", "2021-01-04", 10.0)])
    with pytest.raises(ValueError, match="event"):
        sc.parse_spec(spec.to_dict())


# --------------------------------------------------------------------------- #
# Event-triggered sleeves, season_batch mode (P10a): ranked results-season
# batches, previous batch exited at the next batch entry, no threshold.
# --------------------------------------------------------------------------- #
def _season_spec(tmp_path, rows, *, season_days=None, hold=3, maxpos=10,
                 monthly_n=15, monthly_weight=0.5, gate=None, execution=None,
                 name="season_events.parquet"):
    path = tmp_path / name
    _events_frame(rows).to_parquet(path, index=False)
    sleeves = []
    if monthly_n:
        sleeves.append({"score": (("sig", 1, 1.0),), "n_stocks": monthly_n,
                        "weight": monthly_weight})
    ev_weight = 1.0 - sum(float(s["weight"]) for s in sleeves)
    cfg: Dict[str, Any] = {"file": str(path), "value_col": "surprise",
                           "mode": "season_batch", "hold_sessions": hold,
                           "max_positions": maxpos}
    if season_days is not None:
        cfg["season_days"] = season_days
    sleeves.append({"event": cfg, "weight": ev_weight})
    kw: Dict[str, Any] = {}
    if gate is not None:
        kw["index_gate"] = gate
    if execution is not None:
        kw["execution"] = execution
    return _sleeve_spec(sleeves, **kw)


def test_season_batch_config_validation_and_roundtrip(tmp_path):
    rows = [("E01", "2021-01-04", 10.0)]
    spec = _season_spec(tmp_path, rows, season_days={"3": 60, 6: 45})
    cfg = spec.sleeves[1]["event"]
    assert cfg["mode"] == "season_batch"
    assert cfg["season_days"] == {"3": 60, "6": 45, "9": 45, "12": 45}
    assert "top_pct" not in cfg and "lookback_days" not in cfg
    rt = fl.TrialSpec.from_dict(json.loads(json.dumps(spec.to_dict())))
    assert rt.spec_hash() == spec.spec_hash()
    assert rt.to_dict() == spec.to_dict()
    assert fl.locked_signature(rt) == fl.locked_signature(spec)
    # Same file, first-come config (today's mode): a different hash.
    old = _event_spec(tmp_path, rows, name="season_events.parquet")
    assert old.sleeves[1]["event"]["file"] == cfg["file"]
    assert spec.spec_hash() != old.spec_hash()
    path = str(tmp_path / "season_events.parquet")
    bad_sleeves = [
        [{"event": {"file": path, "mode": "season_batch", "top_pct": 0.2}, "weight": 1.0}],
        [{"event": {"file": path, "mode": "season_batch", "lookback_days": 92}, "weight": 1.0}],
        [{"event": {"file": path, "mode": "bogus"}, "weight": 1.0}],
        [{"event": {"file": path, "mode": "season_batch",
                    "season_days": {"1": 10}}, "weight": 1.0}],
        [{"event": {"file": path, "mode": "season_batch",
                    "season_days": {"3": 0}}, "weight": 1.0}],
        [{"event": {"file": path, "season_days": {"3": 60}}, "weight": 1.0}],
        [{"event": {"file": path, "mode": "season_batch",
                    "season_days": {"3": 10, 3: 20}}, "weight": 1.0}],
    ]
    for sleeves in bad_sleeves:
        with pytest.raises(ValueError):
            _sleeve_spec(sleeves)
    from reality_engine.research import strategy_check as sc
    with pytest.raises(ValueError, match="event"):
        sc.parse_spec(spec.to_dict())


def test_season_batch_windows_ranking_and_dedup():
    days = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2020-12-01", "2021-09-30")]
    rows = [
        # Dec 2020 season (45d): (2020-12-31, 2021-02-14]
        ("E10", "2020-12-31", 100.0),   # on Q: excluded
        ("E11", "2021-01-01", 1.0),
        ("E12", "2021-02-14", 2.0),     # on the close date: included
        ("E13", "2021-02-15", 3.0),     # after the close: no season
        # Mar 2021 season (60d): (2021-03-31, 2021-05-30]
        ("E01", "2021-03-31", 100.0),   # on Q: excluded
        ("E02", "2021-04-01", 10.0),
        ("E01", "2021-04-10", 20.0),
        ("E01", "2021-04-20", 30.0),    # highest E01 value survives dedup
        ("E03", "2021-04-10", 30.0),    # ties at 30: entity asc after E01
        ("E04", "2021-04-11", 30.0),
        ("E05", "2021-05-30", 5.0),     # on the close date: included
        ("E06", "2021-05-31", 99.0),    # after the close: no season
        # Jun 2021 season (45d): (2021-06-30, 2021-08-14]
        ("E07", "2021-06-30", 100.0),   # on Q: excluded
        ("E08", "2021-07-01", 7.0),
        ("E09", "2021-08-14", 8.0),
        ("E10", "2021-08-15", 9.0),     # after the close: no season
    ]
    schedule, seasons = fl._season_batch_plan(
        _events_frame(rows), "surprise", fl.SEASON_DAYS_DEFAULTS, days)
    by_q = {s["quarter_end"]: s for s in seasons}
    assert by_q["2020-12-31"]["season_close"] == "2021-02-14"
    assert by_q["2020-12-31"]["entry_day"] == "2021-02-15"
    assert by_q["2021-03-31"]["season_close"] == "2021-05-30"
    assert by_q["2021-03-31"]["entry_day"] == "2021-05-31"
    assert by_q["2021-03-31"]["ranked"] == 5
    assert by_q["2021-06-30"]["season_close"] == "2021-08-14"
    assert by_q["2021-06-30"]["entry_day"] == "2021-08-16"
    mar = schedule["2021-05-31"]
    assert [r["entity_id"] for r in mar] == ["E01", "E03", "E04", "E02", "E05"]
    assert [r["value"] for r in mar] == [30.0, 30.0, 30.0, 10.0, 5.0]
    assert mar[0]["known_at"] == "2021-04-20"  # the highest-value E01 event
    assert all(r["qualified"] for r in mar)
    assert [r["entity_id"] for r in schedule["2021-02-15"]] == ["E12", "E11"]
    assert [r["entity_id"] for r in schedule["2021-08-16"]] == ["E09", "E08"]
    all_ents = {r["entity_id"] for recs in schedule.values() for r in recs}
    assert "E06" not in all_ents and "E13" not in all_ents and "E10" not in all_ents
    # Batch entry is strictly after a close that is itself a trading day.
    sched2, seasons2 = fl._season_batch_plan(
        _events_frame([("E01", "2021-04-01", 10.0)]), "surprise",
        {"3": 1, "6": 1, "9": 1, "12": 1}, days)
    mar2 = {s["quarter_end"]: s for s in seasons2}["2021-03-31"]
    assert mar2["season_close"] == "2021-04-01"
    assert mar2["entry_day"] == "2021-04-02"
    assert [r["entity_id"] for r in sched2["2021-04-02"]] == ["E01"]


def test_season_batch_run_replaces_previous_and_eligibility_strictly_before(tmp_path):
    # E05: liquid through Apr 2021, near-zero traded value from May 1 (its
    # ADV20 at the 2021-05-31 panel date fails). E06 is the mirror image.
    # The batch entry is 2021-05-31 itself a panel date; eligibility must
    # use the latest panel date strictly before it (2021-04-30): E05 enters,
    # E06 is ineligible despite its top value.
    def _value_fn(ent, d, i):
        if ent == "E03":
            return 10.0
        if ent == "E05":
            return 10.0 if d >= "2021-05-01" else 100_000_000.0
        if ent == "E06":
            return 100_000_000.0 if d >= "2021-05-01" else 10.0
        return 100_000_000.0

    def _sig(ent, k):
        return 100.0 - k

    extra = [(d, _sig) for d in ("2021-03-31", "2021-04-30", "2021-05-31", "2021-06-30")]
    data = _v2_data(end="2021-09-30", price_fn=lambda e, d, i: 100.0,
                    value_fn=_value_fn, extra_signals=extra)
    rows = [
        ("E06", "2021-04-10", 99.0),   # top ranked, ineligible strictly-before
        ("E01", "2021-04-10", 55.0),
        ("E01", "2021-04-12", 60.0),   # one event per company: 60 survives
        ("E02", "2021-04-10", 60.0),   # tie at 60: E01 ranks first (entity asc)
        ("E03", "2021-04-10", 40.0),   # ineligible (ADV)
        ("E04", "2021-04-10", 30.0),
        ("E05", "2021-04-10", 25.0),   # eligible strictly-before (Apr 30 panel)
        ("E07", "2021-04-10", 20.0),   # eligible but the 4 slots are full
        ("E08", "2021-07-10", 10.0),   # Jun season
        ("E09", "2021-07-10", 9.0),
    ]
    spec = _season_spec(tmp_path, rows, hold=200, maxpos=4)
    out = fl.run_trial(spec, data, write_ledger=False, write_postmortem=False,
                       placebo_draws=2)
    assert out["status"] == "ok", out["error"]
    ev = _ev_out(out)
    assert ev["mode"] == "season_batch"
    # Dec 2020 season (empty, entry 2021-02-15) + Mar + Jun seasons.
    assert ev["seasons_seen"] == 3
    assert ev["batches_entered"] == 3 and ev["batches_skipped"] == 0
    assert ev["ranked_per_season"] == [0, 7, 2]
    assert ev["names_ranked_per_season_median"] == pytest.approx(2.0)
    assert ev["entered"] == 6
    assert ev["skipped_ineligible"] == 2 and ev["ineligible_skips"] == 2
    assert ev["skipped"]["max_positions"] == 1
    assert ev["events_seen"] == 9 and ev["qualified"] == 9
    # Hold 200: nothing expires; the Jun batch replaces all 4 Mar positions.
    assert ev["exits_expiry"] == 0 and ev["exits_by_expiry"] == 0
    assert ev["exits_replacement"] == 4 and ev["exits_by_replacement"] == 4
    assert ev["exits"] == {"expiry": 0, "replacement": 4}
    log = {r["date"]: r for r in ev["rebalance_log"]}
    assert log["2021-05-31"]["open_positions"] == ["E01", "E02", "E04", "E05"]
    assert log["2021-05-31"]["weights"]["E01"] == pytest.approx(0.125)
    assert log["2021-08-16"]["open_positions"] == ["E08", "E09"]
    assert [s["entered"] for s in ev["season_log"]] == [0, 4, 2]
    assert ev["season_log"][1]["ranked"] == 7
    assert ev["season_log"][2]["exits_replacement"] == 4
    assert out["placebos"]["event_sleeve_placebo"] == "held_as_observed"


def test_season_batch_exits_by_expiry_vs_replacement(tmp_path):
    # Uneven season lengths make the two exit kinds both occur: the Mar
    # batch (entry Apr 12, hold 30) expires long before the Jun batch
    # (entry Sep 20); the Sep batch (entry Oct 11) replaces the still-open
    # Jun batch.
    def _sig(ent, k):
        return 100.0 - k

    extra = [(d, _sig) for d in ("2021-03-31", "2021-06-30", "2021-09-30")]
    data = _v2_data(end="2021-10-31", price_fn=lambda e, d, i: 100.0,
                    extra_signals=extra)
    rows = [
        ("E01", "2021-04-05", 10.0),   # Mar season (close Apr 10)
        ("E02", "2021-07-05", 10.0),   # Jun season (close Sep 18)
        ("E03", "2021-10-05", 10.0),   # Sep season (close Oct 10)
    ]
    spec = _season_spec(
        tmp_path, rows, hold=30, maxpos=10,
        execution={"participation": 0.02, "max_sessions": 10},
        season_days={"3": 10, "6": 80, "9": 10, "12": 10})
    out = fl.run_trial(spec, data, write_ledger=False, write_postmortem=False,
                       placebo_draws=0)
    assert out["status"] == "ok", out["error"]
    assert any(r.get("origin") == "event" for r in out["result"]["v3"]["records"])
    ev = _ev_out(out)
    assert ev["seasons_seen"] == 4  # Dec 2020 (empty) + Mar + Jun + Sep
    assert ev["batches_entered"] == 4 and ev["batches_skipped"] == 0
    assert ev["entered"] == 3
    assert ev["exits_expiry"] == 1
    assert ev["exits_replacement"] == 1
    days = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2020-12-01", "2021-10-31")]
    expiry_day = days[days.index("2021-04-12") + 30]
    log = {r["date"]: r for r in ev["rebalance_log"]}
    assert log["2021-04-12"]["open_positions"] == ["E01"]
    assert log[expiry_day]["open_positions"] == []
    assert log["2021-09-20"]["open_positions"] == ["E02"]
    assert log["2021-10-11"]["open_positions"] == ["E03"]
    by_entry = {s["entry_day"]: s for s in ev["season_log"]}
    assert by_entry["2021-09-20"]["exits_replacement"] == 0
    assert by_entry["2021-10-11"]["exits_replacement"] == 1
    assert by_entry["2021-10-11"]["exits_expiry"] == 0


def test_season_batch_gate_off_skips_batch_and_stays_empty(tmp_path):
    import datetime as _dt

    def idx_fn(d, i):
        dd = _dt.date.fromisoformat(d)
        if dd < _dt.date(2021, 4, 8):
            return 100.0
        if dd < _dt.date(2021, 7, 1):
            return 90.0 - (dd - _dt.date(2021, 4, 8)).days
        return 100.0

    def _sig(ent, k):
        return 100.0 - k

    extra = [(d, _sig) for d in ("2021-03-31", "2021-06-30")]
    data = _v2_data(end="2021-07-31", price_fn=lambda e, d, i: 100.0,
                    index_fn=idx_fn, extra_signals=extra)
    rows = [
        ("E01", "2021-01-04", 10.0),   # Dec season, entry Jan 11 (gate on)
        ("E02", "2021-04-05", 10.0),   # Mar season, entry Apr 12 (gate off)
        ("E03", "2021-07-05", 10.0),   # Jun season, entry Jul 12 (gate on)
    ]
    gate = {"index": "NIFTY 500", "sma_days": 5, "mode": "all_cash", "confirm_days": 1}
    spec = _season_spec(
        tmp_path, rows, hold=200, maxpos=10, gate=gate,
        season_days={"3": 10, "6": 10, "9": 10, "12": 10})
    out = fl.run_trial(spec, data, write_ledger=False, write_postmortem=False,
                       placebo_draws=0)
    assert out["status"] == "ok", out["error"]
    ev = _ev_out(out)
    assert ev["seasons_seen"] == 3
    assert ev["batches_entered"] == 2 and ev["batches_skipped"] == 1
    assert ev["batches_skipped_gate"] == 1
    assert ev["entered"] == 2
    assert ev["skipped_gate"] == 1  # one ranked name in the skipped batch
    # The Jan batch is exited by replacement on the gate-off batch day, so
    # the sleeve stays empty until the Jul batch.
    assert ev["exits_replacement"] == 1 and ev["exits_expiry"] == 0
    log_dates = [r["date"] for r in ev["rebalance_log"]]
    assert log_dates == ["2021-01-11", "2021-04-12", "2021-07-12"]
    log = {r["date"]: r for r in ev["rebalance_log"]}
    assert log["2021-01-11"]["open_positions"] == ["E01"]
    assert log["2021-04-12"]["open_positions"] == []
    assert log["2021-04-12"]["weights"] == {}
    assert log["2021-07-12"]["open_positions"] == ["E03"]
    by_entry = {s["entry_day"]: s for s in ev["season_log"]}
    assert by_entry["2021-04-12"]["gate_off"] is True
    assert by_entry["2021-04-12"]["entered"] == 0
    assert by_entry["2021-04-12"]["exits_replacement"] == 1


def test_event_default_mode_cfg_unchanged_and_v1_hashes(tmp_path):
    # Absent mode: the normalised cfg is exactly the P9c dict (no mode or
    # season_days keys), so spec hashes and NAVs are byte-identical.
    spec = _event_spec(tmp_path, [("E01", "2021-01-04", 10.0)])
    cfg = spec.sleeves[1]["event"]
    assert cfg == {
        "file": str(tmp_path / "events.parquet"), "value_col": "surprise",
        "top_pct": 0.2, "lookback_days": 92, "hold_sessions": 3,
        "max_positions": 10,
    }
    assert spec.to_dict()["sleeves"][1]["event"] == cfg
    v1_path = Path("D:/RealityEngine/w3/specs/v1_final_20261211_single.json")
    if v1_path.exists():
        raw = json.loads(v1_path.read_text(encoding="utf-8"))
        item = raw[0] if isinstance(raw, list) else (
            raw["specs"][0] if isinstance(raw, dict) and "specs" in raw else raw)
        v1 = fl.TrialSpec.from_dict(dict(item))
        assert v1.spec_hash() == "a4f7ee96ceb7"
        assert fl.locked_signature(v1) == "e451befc97e3ff85"


# --------------------------------------------------------------------------- #
# Blind periods (rule 7): outcome windows refused without a locked look;
# warm-up reads before the window stay allowed
# --------------------------------------------------------------------------- #
def test_blind_periods_constant_and_overlap_windows():
    assert fl.BLIND_PERIODS == (("2010-01-01", "2015-12-31"),
                                ("2027-01-01", "2027-06-30"))
    assert fl._blind_overlaps("2015-06-01", "2016-12-31") == [("2010-01-01", "2015-12-31")]
    assert fl._blind_overlaps("2016-07-29", "2020-12-31") == []
    assert fl._blind_overlaps("2027-03-01", "2027-03-31") == [("2027-01-01", "2027-06-30")]
    assert fl._blind_period_label(("2010-01-01", "2015-12-31")) == "2010-01-01..2015-12-31"


def test_blind_custom_window_refused_without_lock(tmp_path):
    data = _v2_data(start="2015-01-01", end="2016-12-31",
                    price_fn=lambda e, d, i: 100.0,
                    extra_signals=[("2015-12-31", lambda e, k: 100.0 - k)])
    spec = _spec()
    ranked, veto, _ = fl._prepare_signals(spec, data)
    with pytest.raises(fl.BlindPeriodError, match="blind period"):
        fl._run_book(spec, data, ranked, veto,
                     window_override=("2015-06-01", "2016-12-31"),
                     locks_dir=tmp_path / "locks", live_looks=tmp_path / "looks.jsonl")
    with pytest.raises(fl.BlindPeriodError, match="blind period"):
        fl.check_blind_guard(spec, ("2015-06-01", "2016-12-31"),
                             tmp_path / "locks", tmp_path / "looks.jsonl")
    assert not (tmp_path / "looks.jsonl").exists()  # a refusal logs nothing


def test_blind_holdout_window_with_2014_warmup_allowed(tmp_path):
    data = _v2_data(start="2015-06-01", end="2021-03-31",
                    price_fn=lambda e, d, i: 100.0,
                    extra_signals=[("2016-07-29", lambda e, k: 100.0 - k)])
    spec = _spec(phase="holdout")
    assert fl.run_window(spec) == ("2016-07-29", "2020-12-31")
    assert fl._warmup_starts([spec]) == (fl.HOLDOUT_MARKET_START,
                                         fl.HOLDOUT_INDEX_START) == ("2014-01-01", "2014-01-01")
    looks = tmp_path / "looks.jsonl"
    assert fl.check_blind_guard(spec, locks_dir=tmp_path / "locks", live_looks=looks) == []
    out = fl.run_trial(spec, data, write_ledger=False, write_postmortem=False,
                       locks_dir=tmp_path / "locks", live_looks=looks)
    assert out["status"] == "ok", out["error"]
    assert not looks.exists()  # a clear window logs no blind look


def test_blind_2027_window_refused_today_even_locked(tmp_path):
    locks = tmp_path / "locks"
    locks.mkdir()
    spec = _spec(lock_id="L-BLIND-27")
    (locks / "L-BLIND-27.json").write_text(json.dumps(
        {"lock_id": "L-BLIND-27", "engine_signature": fl.locked_signature(spec)}),
        encoding="utf-8")
    data = _v2_data(start="2027-01-01", end="2027-06-30",
                    price_fn=lambda e, d, i: 100.0,
                    extra_signals=[("2027-02-26", lambda e, k: 100.0 - k)])
    ranked, veto, _ = fl._prepare_signals(spec, data)
    with pytest.raises(fl.BlindPeriodError, match="waits until the period has ended"):
        fl._run_book(spec, data, ranked, veto,
                     window_override=("2027-03-01", "2027-03-31"),
                     locks_dir=locks, live_looks=tmp_path / "looks.jsonl")
    with pytest.raises(fl.BlindPeriodError, match="blind period"):
        fl.check_blind_guard(spec, ("2027-03-01", "2027-06-30"), locks,
                             tmp_path / "looks.jsonl", today="2027-06-30")


def test_blind_2027_allowed_after_period_ends(tmp_path):
    locks = tmp_path / "locks"
    locks.mkdir()
    spec = _spec(lock_id="L-BLIND-27")
    (locks / "L-BLIND-27.json").write_text(json.dumps(
        {"lock_id": "L-BLIND-27", "engine_signature": fl.locked_signature(spec)}),
        encoding="utf-8")
    data = _v2_data(start="2027-01-01", end="2027-06-30",
                    price_fn=lambda e, d, i: 100.0,
                    extra_signals=[("2027-02-26", lambda e, k: 100.0 - k)])
    ranked, veto, _ = fl._prepare_signals(spec, data)
    looks = tmp_path / "looks.jsonl"
    res = fl._run_book(spec, data, ranked, veto,
                       window_override=("2027-03-01", "2027-03-31"),
                       locks_dir=locks, live_looks=looks, today="2027-07-05")
    assert res["dates"][0] >= "2027-03-01" and res["dates"][-1] <= "2027-03-31"
    entries = [json.loads(x) for x in looks.read_text(encoding="utf-8").splitlines()]
    assert len(entries) == 1
    assert entries[0]["blind_period"] == "2027-01-01..2027-06-30"
    assert entries[0]["earlier_looks"] == 0


def test_blind_locked_spec_one_look_then_refused_and_signature(tmp_path):
    data = _v2_data(start="2015-01-01", end="2016-12-31",
                    price_fn=lambda e, d, i: 100.0,
                    extra_signals=[("2015-12-31", lambda e, k: 100.0 - k)])
    spec = _spec(lock_id="L-BLIND-1")
    locks = tmp_path / "locks"
    locks.mkdir()
    (locks / "L-BLIND-1.json").write_text(json.dumps(
        {"lock_id": "L-BLIND-1", "engine_signature": fl.locked_signature(spec)}),
        encoding="utf-8")
    looks = tmp_path / "looks.jsonl"
    ranked, veto, _ = fl._prepare_signals(spec, data)
    res = fl._run_book(spec, data, ranked, veto,
                       window_override=("2015-06-01", "2016-12-31"),
                       locks_dir=locks, live_looks=looks)
    assert res["dates"][0] >= "2015-06-01" and res["dates"][-1] <= "2016-12-31"
    entries = [json.loads(x) for x in looks.read_text(encoding="utf-8").splitlines()]
    assert len(entries) == 1
    assert entries[0]["blind_period"] == "2010-01-01..2015-12-31"
    assert entries[0]["earlier_looks"] == 0
    assert entries[0]["lock_id"] == "L-BLIND-1"
    assert not Path(str(looks) + ".lock").exists()  # looks lock released (D8)
    with pytest.raises(fl.BlindPeriodError, match="already had its one look"):
        fl._run_book(spec, data, ranked, veto,
                     window_override=("2015-06-01", "2016-12-31"),
                     locks_dir=locks, live_looks=looks)
    # Signature mismatch: a different economic field never spends the look.
    other = _spec(lock_id="L-BLIND-1", n_stocks=25)
    assert fl.locked_signature(other) != fl.locked_signature(spec)
    fresh = tmp_path / "looks2.jsonl"
    with pytest.raises(fl.BlindPeriodError, match="signature"):
        fl.check_blind_guard(other, ("2015-06-01", "2016-12-31"), locks, fresh)
    assert not fresh.exists()


def test_blind_looks_do_not_block_live_run(tmp_path):
    # D1: blind looks never count against the one 2026 live look.
    spec = _spec(phase="live", lock_id="L-LIVE-1")
    locks = tmp_path / "locks"
    locks.mkdir()
    (locks / "L-LIVE-1.json").write_text(json.dumps(
        {"lock_id": "L-LIVE-1", "engine_signature": fl.locked_signature(spec)}),
        encoding="utf-8")
    looks = tmp_path / "looks.jsonl"
    for period in ("2010-01-01..2015-12-31", "2027-01-01..2027-06-30"):
        with looks.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"lock_id": "L-LIVE-1", "blind_period": period}) + "\n")
    assert fl._live_looks_for("L-LIVE-1", looks) == 0
    assert fl._blind_looks_for("L-LIVE-1", "2010-01-01..2015-12-31", looks) == 1
    fl.check_live_guard(spec, locks, looks)  # legitimate live look still allowed
    with looks.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"lock_id": "L-LIVE-1", "phase": "live"}) + "\n")
    assert fl._live_looks_for("L-LIVE-1", looks) == 1
    with pytest.raises(fl.LiveGuardError, match="already had its one 2026 look"):
        fl.check_live_guard(spec, locks, looks)


def test_blind_counter_fails_closed(tmp_path):
    # D4: malformed looks lines refuse instead of being skipped.
    spec = _spec(lock_id="L-BLIND-1")
    locks = tmp_path / "locks"
    locks.mkdir()
    (locks / "L-BLIND-1.json").write_text(json.dumps(
        {"lock_id": "L-BLIND-1", "engine_signature": fl.locked_signature(spec)}),
        encoding="utf-8")
    looks = tmp_path / "looks.jsonl"
    looks.write_text("not json\n", encoding="utf-8")
    with pytest.raises(fl.BlindPeriodError, match="malformed line 1"):
        fl._blind_looks_for("L-BLIND-1", "2010-01-01..2015-12-31", looks)
    with pytest.raises(fl.BlindPeriodError, match="malformed"):
        fl.check_blind_guard(spec, ("2015-06-01", "2016-12-31"), locks, looks)
    looks.write_text(json.dumps({"nope": 1}) + "\n", encoding="utf-8")
    with pytest.raises(fl.BlindPeriodError, match="malformed line 1"):
        fl._blind_looks_for("L-BLIND-1", "2010-01-01..2015-12-31", looks)
    looks.write_text(json.dumps({"lock_id": "L-BLIND-1"}) + "\n\n", encoding="utf-8")
    with pytest.raises(fl.BlindPeriodError, match="blank line"):
        fl._blind_looks_for("L-BLIND-1", "2010-01-01..2015-12-31", looks)


def test_blind_invalid_window_logs_nothing(tmp_path):
    # D5: cheap window validation runs before the look is logged.
    spec = _spec(lock_id="L-BLIND-1")
    locks = tmp_path / "locks"
    locks.mkdir()
    (locks / "L-BLIND-1.json").write_text(json.dumps(
        {"lock_id": "L-BLIND-1", "engine_signature": fl.locked_signature(spec)}),
        encoding="utf-8")
    looks = tmp_path / "looks.jsonl"
    thin = _v2_data()  # Dec 2020..Mar 2021 only: no days inside the blind window
    ranked, veto, _ = fl._prepare_signals(spec, thin)
    with pytest.raises(ValueError, match="insufficient trading days"):
        fl._run_book(spec, thin, ranked, veto,
                     window_override=("2015-06-01", "2016-12-31"),
                     locks_dir=locks, live_looks=looks)
    assert not looks.exists()  # the invalid window spent no look
    data = _v2_data(start="2015-01-01", end="2016-12-31",
                    price_fn=lambda e, d, i: 100.0,
                    extra_signals=[("2015-12-31", lambda e, k: 100.0 - k)])
    ranked, veto, _ = fl._prepare_signals(spec, data)
    res = fl._run_book(spec, data, ranked, veto,
                       window_override=("2015-06-01", "2016-12-31"),
                       locks_dir=locks, live_looks=looks)
    assert res["dates"][0] >= "2015-06-01"
    assert looks.exists()


def test_blind_window_spanning_2026_refused(tmp_path):
    # D3: a blind look never covers a window overlapping the 2026 live year.
    spec = _spec(lock_id="L-BLIND-1")
    locks = tmp_path / "locks"
    locks.mkdir()
    (locks / "L-BLIND-1.json").write_text(json.dumps(
        {"lock_id": "L-BLIND-1", "engine_signature": fl.locked_signature(spec)}),
        encoding="utf-8")
    looks = tmp_path / "looks.jsonl"
    with pytest.raises(fl.BlindPeriodError, match="2026 live year"):
        fl.check_blind_guard(spec, ("2015-06-01", "2026-06-30"), locks, looks)
    data = _v2_data(start="2015-01-01", end="2016-12-31",
                    price_fn=lambda e, d, i: 100.0,
                    extra_signals=[("2015-12-31", lambda e, k: 100.0 - k)])
    ranked, veto, _ = fl._prepare_signals(spec, data)
    with pytest.raises(fl.BlindPeriodError, match="2026 live year"):
        fl._run_book(spec, data, ranked, veto,
                     window_override=("2015-06-01", "2026-06-30"),
                     locks_dir=locks, live_looks=looks)
    assert not looks.exists()  # refused before logging


def test_live_looks_counter_fails_closed(tmp_path):
    # Merge review of the blind guard: the live counter refuses a malformed
    # looks file instead of skipping lines (as the blind counter does).
    looks = tmp_path / "looks.jsonl"
    looks.write_text('{"lock_id": "L1"}\nnot json\n', encoding="utf-8")
    with pytest.raises(fl.LiveGuardError, match="malformed"):
        fl._live_looks_for("L1", looks)
    looks.write_text('{"lock_id": "L1"}\n{"lock_id": "L1", "blind_period": "2010-01-01..2015-12-31"}\n',
                     encoding="utf-8")
    assert fl._live_looks_for("L1", looks) == 1
