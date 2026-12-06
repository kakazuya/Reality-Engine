"""Synthetic tests for T-258 strategy_runner (continuous runner + cumulative trial ledger).

No snapshot, panel or store is read: snapshot files are empty placeholders in
``tmp_path`` and every market/signal/index input comes from a synthetic loader.
Run with ``REALITY_DATA_ROOT`` pointing at an empty temp dir (T-255).
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

import numpy as np
import pandas as pd
import pytest

from reality_engine.processing import trading_limits as tl
from reality_engine.research import forward_backtest as fb
from reality_engine.research import strategy_runner as sr


# --------------------------------------------------------------------------- #
# Synthetic fixtures
# --------------------------------------------------------------------------- #
def _five_indices(dates: List[str]) -> Dict[str, List[Tuple[str, float]]]:
    full = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2019-01-01", dates[-1])]
    out: Dict[str, List[Tuple[str, float]]] = {}
    for k, name in enumerate(tl.BENCHMARK_CANDIDATES):
        lvl, pairs = 100.0, []
        for d in full:
            lvl *= (1.0008 if k == 0 else 1.0002) if d < dates[0] else 1.0004
            pairs.append((d, lvl))
        out[name] = pairs
    out[fb.BENCHMARK] = [(d, 1000.0 + i * 0.4) for i, d in enumerate(full)]
    return out


def _synthetic_inputs() -> Dict[str, Any]:
    prove = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2021-01-01", "2021-04-30")]
    live = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2026-01-01", "2026-04-30")]
    days = sorted(set(prove + live))
    mkt = []
    for t, d in enumerate(days):
        for ent, drift, amp in (("E1", 0.0020, 0.01), ("E2", 0.0012, 0.02),
                                ("E3", -0.0005, 0.015), ("E4", 0.0008, 0.005), ("E5", 0.0015, 0.012)):
            px = max(20.0, 100.0 * (1.0 + drift * t) * (1.0 + amp * (1.0 if t % 2 == 0 else -1.0)))
            mkt.append({"entity_id": ent, "date": d, "raw_close": px, "tr_open": px, "tr_close": px,
                        "adj_high": px * 1.01, "adj_low": px * 0.99, "adj_close": px,
                        "value_inr": 80_000_000.0})
    sig = []
    for sd in (prove[22], prove[45], live[22], live[45]):
        for ent, isin, ey, ocf, t52, sma, eyr, opm, fin in (
            ("E1", "INE1", 0.14, 0.10, 0.96, 0.08, 0.11, 0.80, False),
            ("E2", "INE2", 0.12, 0.13, 0.92, 0.04, 0.09, 0.60, False),
            ("E3", "INE3", 0.09, 0.08, 0.85, -0.02, 0.07, 0.30, True),
            ("E4", "INE4", 0.06, 0.15, 0.90, 0.03, 0.05, 0.70, False),
            ("E5", "INE5", 0.10, 0.11, 0.94, 0.06, 0.10, 0.55, False),
        ):
            sig.append({"date": sd, "entity_id": ent, "isin": isin, "is_financial": fin,
                        "is_exceptional_heavy": False, "split_between_filing_and_date": False,
                        "fwd_ey_1y": ey, "earnings_yield": ey, "ocf_yield": ocf, "fwd_ocf_yield_1y": ocf,
                        "earnings_yield_recurring": eyr, "op_margin_pctile": opm,
                        "tech_52w_high_prox": t52, "tech_dist_sma200": sma,
                        "structural_shift": False, "technical_confirm": True})
    vetoes = pd.DataFrame([
        {"entity_id": "E3", "date_known": prove[21], "signal": "bad_quarter"},
        {"entity_id": "E2", "date_known": live[40], "signal": "volume_spike_up"},
    ])
    reg30 = pd.DataFrame([
        {"entity_id": "E4", "isin": "INE4", "date": prove[22], "veto_any_reg30": True},
    ])
    return {"signals_df": pd.DataFrame(sig), "daily_market": pd.DataFrame(mkt),
            "index_closes": _five_indices(days), "veto_events": vetoes, "reg30_vetoes": reg30}


_INPUTS: Dict[str, Any] = {}


def _loader(snapshot: Path, panel: Path, reg30: Any, books: Sequence[fb.BookSpec]) -> Dict[str, Any]:
    if not _INPUTS:
        _INPUTS.update(_synthetic_inputs())
    return dict(_INPUTS)


SMALL_A = (
    fb.BookSpec(name="tA_ey", score_cols=("fwd_ey_1y",), weights=(1.0,), top_n=3),
    fb.BookSpec(name="tA_tech", score_cols=("tech_52w_high_prox", "tech_dist_sma200"),
                weights=(0.5, 0.5), apply_v1_veto=True, apply_v2_veto=True, top_n=3),
)
SMALL_B = (
    fb.BookSpec(name="tB_ocf", score_cols=("fwd_ocf_yield_1y",), weights=(1.0,), top_n=3),
    fb.BookSpec(name="tB_combo", score_cols=("fwd_ey_1y", "fwd_ocf_yield_1y"), weights=(0.5, 0.5),
                apply_reg30_veto=True, top_n=3),
    fb.BookSpec(name="tB_regime", score_cols=("tech_52w_high_prox",), weights=(1.0,),
                target_ann_vol=0.065, regime_gate=True, top_n=3),
)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    data_root = tmp_path / "empty_data_root"
    data_root.mkdir()
    monkeypatch.setenv("REALITY_DATA_ROOT", str(data_root))
    monkeypatch.setitem(sr.BOOK_SETS, "small_a", SMALL_A)
    monkeypatch.setitem(sr.BOOK_SETS, "small_b", SMALL_B)
    snaps = tmp_path / "snapshots"
    snaps.mkdir()
    snap = snaps / "truth_2026-12-05.duckdb"
    snap.write_bytes(b"")
    panel = tmp_path / "forward_panel.parquet"
    panel.write_bytes(b"")
    reg30 = tmp_path / "bse_reg30_vetoes.parquet"
    reg30.write_bytes(b"")
    return {"root": tmp_path, "snaps": snaps, "snap": snap, "panel": panel, "reg30": reg30,
            "ledger": tmp_path / "ledger"}


def _run(env: Dict[str, Any], **kw: Any) -> Dict[str, Any]:
    args = dict(snapshot_dirs=[env["snaps"]], panel=env["panel"], reg30_vetoes=env["reg30"],
                ledger_dir=env["ledger"], loader=_loader, workers=1)
    args.update(kw)
    return sr.run(**args)


def _bump_mtime(path: Path, seconds: float = 120.0) -> None:
    st = path.stat()
    os.utime(path, (st.st_atime + seconds, st.st_mtime + seconds))


# --------------------------------------------------------------------------- #
# Registry and resolution
# --------------------------------------------------------------------------- #
def test_t258_registry_and_all_set():
    names = [b.name for b in sr.T258_BOOKS]
    assert names == ["t258_breadth_combo_stop", "t258_breadth_tech_ey",
                     "t258_breadth_pure_tech", "t258_low_vol_quality"]
    for b in sr.T258_BOOKS:
        assert b.regime_gate and b.apply_reg30_veto and b.apply_v1_veto and b.apply_v2_veto
        assert abs(sum(abs(w) for w in b.weights) - 1.0) < 1e-9 and len(b.weights) == len(b.score_cols)
        assert getattr(b, "breadth_gate", True) is True  # True when the field exists
    by = {b.name: b for b in sr.T258_BOOKS}
    assert by["t258_breadth_combo_stop"].trailing_stop_pct == 0.12
    assert by["t258_breadth_combo_stop"].trailing_stop_atr_mult == 3.5
    assert by["t258_breadth_tech_ey"].trailing_stop_pct is None
    assert by["t258_low_vol_quality"].target_ann_vol == 0.060
    assert by["t258_breadth_combo_stop"].exclude_financial_ocf
    assert sr.HAS_BREADTH == ("breadth_gate" in fb.BookSpec.__dataclass_fields__)
    all_names = [b.name for b in sr.books_for("all")]
    assert all_names == [b.name for b in (*fb.V1_BOOKS, *fb.V2_BOOKS, *fb.V3_BOOKS, *sr.T258_BOOKS, *sr.T262_BOOKS)]
    assert len(set(all_names)) == len(all_names)
    with pytest.raises(ValueError):
        sr.books_for("nope")


def test_t262_registry_and_spec_hash_backward_compatibility(env):
    names = [b.name for b in sr.T262_BOOKS]
    assert names == [
        "t262_rs_ocf_flow_core",
        "t262_rs_ocf_flow_trail_stop",
        "t262_ey_blend_ocf_flow",
        "t262_pead_ocf_flow",
    ]
    assert [b.name for b in sr.books_for("t262")] == names
    for b in sr.T262_BOOKS:
        assert b.regime_gate and b.breadth_gate
        assert b.apply_reg30_veto and b.apply_v1_veto and b.apply_v2_veto
        assert b.inv_vol_power > 0.0
        assert b.dd_brake_start is not None and b.dd_brake_full is not None
        assert b.dd_brake_start < b.dd_brake_full < tl.STRATEGY_KILL_DD
        assert abs(sum(abs(w) for w in b.weights) - 1.0) < 1e-9 and len(b.weights) == len(b.score_cols)

    # Prior V1/V2/V3/T258 hashes must remain invariant when T-262 fields stay at defaults
    import dataclasses, hashlib
    for b in (*fb.V1_BOOKS, *fb.V2_BOOKS, *fb.V3_BOOKS, *sr.T258_BOOKS):
        d = dataclasses.asdict(b)
        for k in sr._T262_SPEC_DEFAULTS:
            d.pop(k, None)
        legacy_h = hashlib.sha256(json.dumps(d, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:12]
        assert sr.spec_hash(b) == legacy_h

    # Tweaking any T-262 field changes spec_hash
    b0 = sr.T262_BOOKS[0]
    assert sr.spec_hash(dataclasses.replace(b0, dd_brake_min_scale=0.15)) != sr.spec_hash(b0)
    assert sr.spec_hash(dataclasses.replace(b0, inv_vol_power=0.5)) != sr.spec_hash(b0)

    res = _run(env, book_set="t262", workers=2)
    assert res["status"] == "ran" and res["n_books_run"] == 4
    trials = sr.read_trials(env["ledger"])
    assert set(trials["book"]) == set(names)
    assert set(trials["phase"]) == {"prove", "live"}


def test_latest_snapshot_discovery(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    (a / "truth_2026-11-20.duckdb").write_bytes(b"")
    (b / "truth_2026-12-05.duckdb").write_bytes(b"")
    (b / "truth_2026-12-01.duckdb").write_bytes(b"")
    (a / "other.duckdb").write_bytes(b"")
    assert sr.find_latest_snapshot([a, b]).name == "truth_2026-12-05.duckdb"
    assert sr.find_latest_snapshot([a]).name == "truth_2026-11-20.duckdb"
    with pytest.raises(FileNotFoundError):
        sr.find_latest_snapshot([tmp_path / "missing"])


def test_fingerprint_components_change(env):
    books = sr.books_for("small_a")
    f1 = sr.compute_fingerprint(env["snap"], env["panel"], env["reg30"], books)
    assert f1 == sr.compute_fingerprint(env["snap"], env["panel"], env["reg30"], books)
    assert f1["fingerprint"] != sr.compute_fingerprint(env["snap"], env["panel"], env["reg30"],
                                                       sr.books_for("small_b"))["fingerprint"]
    _bump_mtime(env["reg30"])
    assert f1["fingerprint"] != sr.compute_fingerprint(env["snap"], env["panel"], env["reg30"], books)["fingerprint"]
    tweaked = (fb.BookSpec(name="tA_ey", score_cols=("fwd_ey_1y",), weights=(1.0,), top_n=4), SMALL_A[1])
    assert sr.spec_hash(tweaked[0]) != sr.spec_hash(SMALL_A[0])


# --------------------------------------------------------------------------- #
# --check-only / --if-stale / rerun on change
# --------------------------------------------------------------------------- #
def test_check_only_if_stale_and_rerun_on_change(env):
    chk = _run(env, book_set="small_a", check_only=True)
    assert chk["status"] == "stale"
    assert not (env["ledger"] / sr.RUNS_FILE).exists()

    r1 = _run(env, book_set="small_a", if_stale=True)
    assert r1["status"] == "ran" and r1["fingerprint"] == chk["fingerprint"]
    assert r1["n_books_run"] == 2
    runs = sr.read_runs(env["ledger"])
    assert len(runs) == 1
    for key in ("run_id", "ran_at_utc", "snapshot", "fingerprint", "book_set", "workers", "seconds", "n_books_run"):
        assert key in runs[0]

    assert _run(env, book_set="small_a", check_only=True)["status"] == "up_to_date"
    skip = _run(env, book_set="small_a", if_stale=True)
    assert skip["status"] == "up_to_date"
    assert len(sr.read_runs(env["ledger"])) == 1

    _bump_mtime(env["panel"])
    assert _run(env, book_set="small_a", check_only=True)["status"] == "stale"
    r2 = _run(env, book_set="small_a", if_stale=True)
    assert r2["status"] == "ran" and r2["fingerprint"] != r1["fingerprint"]
    assert len(sr.read_runs(env["ledger"])) == 2
    trials = sr.read_trials(env["ledger"])
    assert set(trials["fingerprint"]) == {r1["fingerprint"], r2["fingerprint"]}
    # Same strategies on new data: m_total stays 2, superseded rows keep no global stats
    assert int(trials["m_total_cumulative"].max()) == 2
    latest = trials[trials["is_latest"].astype(bool)]
    assert set(latest["fingerprint"]) == {r2["fingerprint"]}
    assert trials.loc[~trials["is_latest"].astype(bool), "global_bh_q"].isna().all()


def test_forced_rerun_same_fingerprint_dedupes(env):
    r1 = _run(env, book_set="small_a")
    r2 = _run(env, book_set="small_a")
    assert r1["fingerprint"] == r2["fingerprint"]
    assert len(sr.read_runs(env["ledger"])) == 2
    trials = sr.read_trials(env["ledger"])
    assert len(trials) == 2 * 2  # 2 books x 2 phases, latest kept
    assert set(trials["run_id"]) == {r2["run_id"]}


# --------------------------------------------------------------------------- #
# Honest cumulative BH + deflated Sharpe
# --------------------------------------------------------------------------- #
def test_cumulative_global_bh_and_deflated_sharpe_honesty(env):
    _run(env, book_set="small_a")
    r2 = _run(env, book_set="small_b")
    assert r2["m_total_cumulative"] == 5
    trials = sr.read_trials(env["ledger"])
    assert int(trials["m_total_cumulative"].max()) == 5
    assert (trials["m_total_cumulative"] >= trials["run_n_trials"]).all()
    assert int(trials["run_n_trials"].max()) == 3

    latest = trials[trials["is_latest"].astype(bool)]
    assert len(latest) == 5 * 2  # small_a books still in the family after small_b ran
    for phase, fam in latest.groupby("phase"):
        pvals = fam["p_value"].fillna(1.0).tolist()
        np.testing.assert_allclose(fam["global_bh_q"].to_numpy(), sr.global_bh_qvalues(pvals, 5))
        assert [str(x) == "True" for x in fam["global_bh_survive"]] == tl.bh_survivors(pvals, q=0.10, m_total=5)
        # this run alone, judged against every trial ever (padded to m=5), never beats its own q
        run_only = fam[fam["run_id"] == r2["run_id"]]
        alone = sr.global_bh_qvalues(run_only["p_value"].fillna(1.0).tolist(), 5)
        assert (np.asarray(alone) >= run_only["run_bh_q"].to_numpy() - 1e-12).all()
        srs = fam["sharpe_period"].astype(float).to_numpy()
        var = float(np.var(srs, ddof=1))
        for _, r in fam.iterrows():
            want = tl.deflated_sharpe(r["sharpe_period"], n_trials=5, n_obs=int(r["n_obs"]),
                                      skew=r["skew"], kurt=r["kurt"], trials_sr_var=var)
            assert r["global_deflated_sharpe"] == pytest.approx(want, rel=1e-6)


def test_global_bh_qvalues_pad_untested_slots():
    q_small = sr.global_bh_qvalues([0.01, 0.04], m_total=2)
    q_big = sr.global_bh_qvalues([0.01, 0.04], m_total=10)
    assert q_small == pytest.approx([0.02, 0.04])
    assert q_big == pytest.approx([0.1, 0.2])
    assert tl.bh_survivors([0.01, 0.04], q=0.10, m_total=10) == [True, False]


# --------------------------------------------------------------------------- #
# Scoreboard
# --------------------------------------------------------------------------- #
def test_scoreboard_written_and_ranked(env):
    res = _run(env, book_set="small_b")
    md = (env["ledger"] / sr.SCOREBOARD_MD).read_text(encoding="utf-8")
    assert "FRAMEWORK strategy scoreboard" in md and res["run_id"] in md
    for b in SMALL_B:
        assert b.name in md
    sb = pd.read_csv(env["ledger"] / sr.SCOREBOARD_CSV)
    assert len(sb) == 3 and list(sb["rank"]) == [1, 2, 3]
    keys = [(sr._LIVE_ORDER[s], 0 if surv else 1, -ex) for s, surv, ex in
            zip(sb["live_status"], sb["prove_survive"], sb["prove_excess_cagr"].fillna(-np.inf))]
    assert keys == sorted(keys)


def test_scoreboard_status_rules():
    base = {"strategy_killed_flag": False, "portfolio_breach_flag": False, "max_strategy_dd": 0.05,
            "excess_cagr": 0.02}
    assert sr._phase_status(base) == "PASS"
    assert sr._phase_status({**base, "excess_cagr": -0.01}) == "LAG_B5"
    assert sr._phase_status({**base, "max_strategy_dd": 0.081}) == "DD_OVER_8"
    assert sr._phase_status({**base, "strategy_killed_flag": "True"}) == "KILLED"
    assert sr._phase_status({**base, "portfolio_breach_flag": True}) == "KILLED"
    assert sr._phase_status(None) == "N/A"


# --------------------------------------------------------------------------- #
# T-258 books through the real executor, and workers parity
# --------------------------------------------------------------------------- #
def test_t258_books_run_through_stage3(env):
    res = _run(env, book_set="t258")
    assert res["status"] == "ran" and res["n_books_run"] == 4
    trials = sr.read_trials(env["ledger"])
    assert set(trials["book"]) == {b.name for b in sr.T258_BOOKS}
    assert set(trials["phase"]) == {"prove", "live"}
    assert (trials["regime_bear_rebalances"] >= 0).all()


def test_workers_parity(env, tmp_path):
    r1 = _run(env, book_set="small_b", workers=1, ledger_dir=tmp_path / "l1")
    r2 = _run(env, book_set="small_b", workers=2, ledger_dir=tmp_path / "l2")
    assert r1["fingerprint"] == r2["fingerprint"]
    drop = ["run_id", "ran_at_utc"]
    t1 = sr.read_trials(tmp_path / "l1").drop(columns=drop)
    t2 = sr.read_trials(tmp_path / "l2").drop(columns=drop)
    pd.testing.assert_frame_equal(t1, t2, check_exact=True)
    assert sr.read_runs(tmp_path / "l2")[0]["workers"] == 2


def test_cli_check_only_json(env, capsys):
    rc = sr.main(["--snapshot", str(env["snap"]), "--panel", str(env["panel"]),
                  "--reg30-vetoes", str(env["reg30"]), "--ledger-dir", str(env["ledger"]),
                  "--books", "t258", "--check-only"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "stale" and out["snapshot"] == "truth_2026-12-05.duckdb"
    assert not env["ledger"].exists()
