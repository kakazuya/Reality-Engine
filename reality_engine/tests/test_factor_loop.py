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
]
_LEGITIMATE_ESTIMATES = [
    "fwd_ey_1y", "fwd_ey_1y_secz", "fwd_pe_1y", "fwd_ocf_yield_1y",
    "fwd_p_sales_1y", "fwd_ev_ebitda_1y", "fwd_ebitda_ev_1y",
    "fwd_value_rank", "fwd_vs_ttm_ey_spread", "fwd_valuation_guard",
    "est_rev_1y", "est_pat_1y", "est_ocf_1y", "est_ebitda_1y",
    "earnings_yield_recurring",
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
    (locks / "L-TEST-1.json").write_text('{"lock_id": "L-TEST-1"}\n', encoding="utf-8")
    fl.check_live_guard(spec, locks)  # passes with the lock record on file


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
