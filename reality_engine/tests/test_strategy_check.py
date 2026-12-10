"""T-278 tests for the independent strategy checker.

Synthetic frames only (plus tiny temp snapshot/panel files for the CLI and
lock tests). Run with an empty REALITY_DATA_ROOT:

    PYTHONPATH=. python -m pytest -q reality_engine/tests/test_strategy_check.py
"""

from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path

import duckdb
import pandas as pd
import pytest

from reality_engine.research import strategy_check as sc

CAP = 10_000_000.0
DAYS = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2020-12-01", "2021-03-31")]


def _frames(veto_winner: bool = False):
    """Two stocks: AAA doubles on 2021-01-15, BBB flat; value Rs 10 cr/day."""
    mkt = []
    for d in DAYS:
        for ent in ("AAA", "BBB"):
            px = 200.0 if (ent == "AAA" and d >= "2021-01-15") else 100.0
            mkt.append({"entity_id": ent, "date": d, "raw_close": px,
                        "tr_open": px, "tr_close": px, "value_inr": 100_000_000.0})
    panel = pd.DataFrame([
        {"date": "2020-12-31", "entity_id": "AAA", "sig": 2.0,
         "bad": 1 if veto_winner else 0},
        {"date": "2020-12-31", "entity_id": "BBB", "sig": 1.0, "bad": 0},
    ])
    idx = {name: [(d, 100.0) for d in DAYS] for name in (*sc.INDEX5, "NIFTY 500")}
    return panel, pd.DataFrame(mkt), idx


def _spec(**kw):
    base = {"hypothesis": "checker hand case", "expected": "known NAV",
            "score": [["sig", 1, 1.0]], "n_stocks": 15,
            "weighting": "equal", "phase": "prove", "cash_rule": "none"}
    base.update(kw)
    return base


def _run(panel, mkt, idx, spec_dict):
    market = sc.build_market(mkt, idx, None)
    return sc.compute_result(sc.parse_spec(spec_dict), panel, market)


# --------------------------------------------------------------------------- #
# Independence: no engine imports (AST)
# --------------------------------------------------------------------------- #
def test_no_engine_imports():
    src = Path(sc.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            imported.append(node.module or "")
    banned = ("factor_loop", "forward_backtest", "strategy_runner")
    # The blind-periods constants module is the one allowed reality_engine
    # import: dates only, no engine logic (single source, never copied).
    allowed_re = {"reality_engine.research.blind_periods"}
    for mod in imported:
        assert not any(b in mod for b in banned), mod
        assert not mod.startswith("reality_engine") or mod in allowed_re, mod


# --------------------------------------------------------------------------- #
# Synthetic two-stock hand case: NAV, cost, tax to the rupee
# --------------------------------------------------------------------------- #
def test_two_stock_hand_nav_cost_tax():
    panel, mkt, idx = _frames()
    res = _run(panel, mkt, idx, _spec())
    # Top-15 equal weight with only 2 eligible names: each targets
    # CAP/15 and the buy scale is 1, so principal per name p = CAP/15.
    p = CAP / 15.0
    # AAA: buy p at 100 (2021-01-01 open), terminal sell 2p at 200.
    # BBB: buy p at 100, terminal sell p at 100.
    # Costs: buys 2 * 0.0015p; sells 0.0015 * (2p + p) = 0.0045p -> 0.0075p.
    # Tax: AAA gain p is short-term (Jan->Mar 2021), 15% -> 0.15p.
    # Final after tax  = CAP - (2p + 0.003p) + (3p - 0.0045p - 0.15p)
    #                  = CAP + 0.8425p ; pre-tax = CAP + 0.9925p.
    assert res["strategy"]["costs_inr"] == pytest.approx(0.0075 * p, abs=1e-6)
    assert res["strategy"]["taxes_inr"] == pytest.approx(0.15 * p, abs=1e-6)
    assert res["strategy"]["trades"] == 4
    assert res["strategy"]["final_nav_inr"] == pytest.approx(CAP + 0.8425 * p, rel=1e-9)
    assert res["strategy"]["final_nav_pre_tax_inr"] == pytest.approx(
        CAP + 0.9925 * p, rel=1e-9)
    # First prove session: bought at the open, marked at close (both 100):
    # NAV = CAP - buy costs 0.003p.
    assert res["nav_path"]["dates"][0] == "2021-01-01"
    assert res["nav_path"]["after_tax"][0] == pytest.approx(CAP - 0.003 * p, rel=1e-9)


def test_veto_backfills_second_name():
    panel, mkt, idx = _frames(veto_winner=True)
    # Veto rules are pass-rules: names failing the rule are vetoed, so
    # bad==0 keeps BBB and vetoes AAA (bad=1), with backfill to BBB.
    res = _run(panel, mkt, idx, _spec(
        vetoes=[{"column": "bad", "op": "==", "value": 0}]))
    p = CAP / 15.0
    # Only BBB chosen: buy p, sell p flat; costs 0.003p, no gain, no tax.
    assert res["strategy"]["trades"] == 2
    assert res["strategy"]["costs_inr"] == pytest.approx(0.003 * p, abs=1e-6)
    assert res["strategy"]["taxes_inr"] == pytest.approx(0.0, abs=1e-6)
    assert res["strategy"]["final_nav_inr"] == pytest.approx(CAP - 0.003 * p, rel=1e-9)
    assert res["strategy"]["counts"]["vetoed"] == 1


# --------------------------------------------------------------------------- #
# Tax hand checks (derived independently of the engine test numbers)
# --------------------------------------------------------------------------- #
def test_tax_rates_and_no_retroactive_retax():
    tax = sc.FiscalYearTax(None)
    assert tax.rates("2021-03-31") == (0.15, 0.10, 100_000.0)
    assert tax.rates("2024-08-01") == (0.20, 0.125, 125_000.0)
    # FY25 ST gains keep their sale-date rate across 2024-07-23.
    assert tax.charge("2024-06-10", 200_000.0, 0.0) == pytest.approx(30_000.0)
    assert tax.charge("2024-08-10", 200_000.0, 0.0) == pytest.approx(40_000.0)
    # A later ST loss offsets the latest (20%) pool first: refund 55,000.
    assert tax.charge("2024-09-10", -300_000.0, 0.0) == pytest.approx(-55_000.0)


def test_tax_lt_exemption_and_cross_bucket():
    tax = sc.FiscalYearTax(None)
    # LT gain 3,00,000 in FY22: exempt 1,00,000, 10% of 2,00,000 = 20,000.
    assert tax.charge("2021-06-01", 0.0, 300_000.0) == pytest.approx(20_000.0)
    # ST loss 1,00,000 same FY then offsets LT: net LT 2,00,000 -> tax 10,000.
    assert tax.charge("2021-07-01", -100_000.0, 0.0) == pytest.approx(-10_000.0)


# --------------------------------------------------------------------------- #
# Spec refusals: anything outside the locked subset is a clear error
# --------------------------------------------------------------------------- #
def test_spec_refusals():
    with pytest.raises(ValueError, match="unsupported spec keys"):
        sc.parse_spec(_spec(unknown_field=1))
    with pytest.raises(ValueError, match="inv_vol"):
        sc.parse_spec(_spec(weighting="inv_vol"))
    with pytest.raises(ValueError, match="cash_rule"):
        sc.parse_spec(_spec(cash_rule="regime"))
    with pytest.raises(ValueError, match="exactly one score"):
        sc.parse_spec(_spec(score=[["sig", 1, 1.0], ["sig2", 1, 1.0]]))
    with pytest.raises(ValueError, match="future-outcome"):
        sc.parse_spec(_spec(score=[["ret_ex_12m", 1, 1.0]]))
    with pytest.raises(ValueError, match="breadth_gate"):
        sc.parse_spec(_spec(breadth_gate={"sma_days": 50}))
    with pytest.raises(ValueError, match="phase"):
        sc.parse_spec(_spec(phase="live", lock_id="L1"))
    with pytest.raises(ValueError, match="extended_warmup"):
        sc.parse_spec(_spec(extended_warmup=True))
    with pytest.raises(ValueError, match="index_gate mode"):
        sc.parse_spec(_spec(index_gate={"index": "NIFTY 500", "mode": "quarter"}))
    with pytest.raises(ValueError, match="participation"):
        sc.parse_spec(_spec(execution={"participation": 0.0, "max_sessions": 10}))
    with pytest.raises(ValueError, match="exactly column/op/value"):
        sc.parse_spec(_spec(filters=[{"column": "sig", "op": ">=", "value": 0, "x": 1}]))
    with pytest.raises(ValueError, match="needs a finite numeric"):
        sc.parse_spec(_spec(filters=[{"column": "sig", "op": ">=", "value": "high"}]))


def test_spec_parse_demo_shape():
    spec = sc.parse_spec(_spec(
        index_gate={"index": "nifty 500", "sma_days": 200,
                    "mode": "all_cash", "confirm_days": 1},
        execution={"participation": 0.02, "max_sessions": 10}))
    assert spec.index_gate["index"] == "NIFTY 500"
    assert spec.execution == {"participation": 0.02, "max_sessions": 10}
    assert sc.spec_sha256(spec) == sc.spec_sha256(
        sc.parse_spec(json.loads(json.dumps(spec.to_dict()))))


# --------------------------------------------------------------------------- #
# Score sleeves (engine v4 subset): parsing, summed weights, refusals, hashes
# --------------------------------------------------------------------------- #
def _sleeve_raw(**kw):
    base = {"hypothesis": "checker sleeve hand case", "expected": "known NAV",
            "score": [], "n_stocks": None, "weighting": "equal",
            "phase": "prove", "cash_rule": "none",
            "sleeves": [
                {"score": [["sig_a", 1, 1.0]], "n_stocks": 2, "weight": 0.5},
                {"score": [["sig_b", 1, 1.0]], "n_stocks": 2, "weight": 0.5},
            ]}
    base.update(kw)
    return base


def _sleeve_frames():
    """16 names flat at 100 except AAA doubles on 2021-01-15; Rs 10 cr/day."""
    fillers = [f"F{i:02d}" for i in range(1, 13)]
    ents = ["AAA", "BBB", "CCC", *fillers]
    mkt = []
    for d in DAYS:
        for ent in ents:
            px = 200.0 if (ent == "AAA" and d >= "2021-01-15") else 100.0
            mkt.append({"entity_id": ent, "date": d, "raw_close": px,
                        "tr_open": px, "tr_close": px, "value_inr": 100_000_000.0})
    rows = [
        {"date": "2020-12-31", "entity_id": "AAA", "sig_a": 100.0, "sig_b": 90.0, "bad": 0},
        {"date": "2020-12-31", "entity_id": "BBB", "sig_a": 90.0, "sig_b": 80.0, "bad": 0},
        {"date": "2020-12-31", "entity_id": "CCC", "sig_a": 70.0, "sig_b": 100.0, "bad": 0},
    ]
    for i, ent in enumerate(fillers):
        rows.append({"date": "2020-12-31", "entity_id": ent,
                     "sig_a": 89.0 - i, "sig_b": 79.0 - i, "bad": 0})
    panel = pd.DataFrame(rows)
    idx = {name: [(d, 100.0) for d in DAYS] for name in (*sc.INDEX5, "NIFTY 500")}
    return panel, pd.DataFrame(mkt), idx


def test_sleeve_summed_weights_hand_case():
    panel, mkt, idx = _sleeve_frames()
    spec = sc.parse_spec(_sleeve_raw())
    assert [s["weight"] for s in spec.sleeves] == [0.5, 0.5]
    assert spec.sleeves[0]["weighting"] is None
    assert spec.sleeves[0]["rank_buffer"] == 0
    assert spec.to_dict()["sleeves"][0] == {
        "score": [["sig_a", 1, 1.0]], "filters": [], "vetoes": [],
        "n_stocks": 2, "weight": 0.5, "weighting": None, "rank_buffer": 0}
    market = sc.build_market(mkt, idx, None)
    res = sc.compute_result(spec, panel, market)
    # Sleeve A (sig_a top 2: AAA, BBB) and sleeve B (sig_b top 2: CCC, AAA)
    # sum AAA to 0.5*1/2 + 0.5*1/2 = 0.5 before the under-15 fill. The merged
    # book has 3 unique names, so the largest sleeve (tie: the first) fills
    # from its ranked stream F01..F12 until 15 unique names; its membership
    # grows to 14, so its within weight rescales to 1/14. Combined raw
    # weights: AAA 1/28 + 1/4 = 2/7, BBB 1/28, CCC 1/4, each filler 1/28
    # (sum 1). Unstaged buys scale pro-rata by s = 1/1.0015 (targets sum to
    # CAP, cash is CAP including the buy fee). Only AAA gains (doubles).
    s = 1.0 / 1.0015
    p_a = CAP * (2.0 / 7.0) * s
    want_final = CAP * s + p_a - 0.0015 * (CAP * s + p_a) - 0.15 * p_a
    want_costs = 0.0015 * CAP * s + 0.0015 * (CAP * s + p_a)
    assert res["strategy"]["final_nav_inr"] == pytest.approx(want_final, rel=1e-9)
    assert res["strategy"]["costs_inr"] == pytest.approx(want_costs, abs=1e-6)
    assert res["strategy"]["taxes_inr"] == pytest.approx(0.15 * p_a, abs=1e-6)
    assert res["strategy"]["trades"] == 30


def test_sleeve_refusals():
    with pytest.raises(ValueError, match="refuses event sleeves"):
        sc.parse_spec(_sleeve_raw(sleeves=[
            {"event": {"file": "events.parquet", "value_col": "surprise",
                       "top_pct": 0.2, "lookback_days": 92, "hold_sessions": 63,
                       "max_positions": 10}, "weight": 1.0}]))
    with pytest.raises(ValueError, match="must sum to 1"):
        sc.parse_spec(_sleeve_raw(sleeves=[
            {"score": [["sig_a", 1, 1.0]], "n_stocks": 2, "weight": 0.5},
            {"score": [["sig_b", 1, 1.0]], "n_stocks": 2, "weight": 0.4}]))
    with pytest.raises(ValueError, match="inv_vol"):
        sc.parse_spec(_sleeve_raw(sleeves=[
            {"score": [["sig_a", 1, 1.0]], "n_stocks": 2, "weight": 1.0,
             "weighting": "inv_vol"}]))
    with pytest.raises(ValueError, match="rank_buffer"):
        sc.parse_spec(_sleeve_raw(sleeves=[
            {"score": [["sig_a", 1, 1.0]], "n_stocks": 2, "weight": 1.0,
             "rank_buffer": 20}]))
    with pytest.raises(ValueError, match="future-outcome"):
        sc.parse_spec(_sleeve_raw(sleeves=[
            {"score": [["ret_ex_12m", 1, 1.0]], "n_stocks": 2, "weight": 1.0}]))
    with pytest.raises(ValueError, match="top-level score must be empty"):
        sc.parse_spec(_sleeve_raw(score=[["sig_a", 1, 1.0]]))
    with pytest.raises(ValueError, match=r"1\.\.30"):
        sc.parse_spec(_sleeve_raw(sleeves=[
            {"score": [["sig_a", 1, 1.0]], "n_stocks": 31, "weight": 1.0}]))
    with pytest.raises(ValueError, match="needs weight"):
        sc.parse_spec(_sleeve_raw(sleeves=[
            {"score": [["sig_a", 1, 1.0]], "n_stocks": 2}]))
    with pytest.raises(ValueError, match="corr_skip"):
        sc.parse_spec(_sleeve_raw(corr_skip={"lookback": 60,
                                              "max_mean_corr": 0.5,
                                              "min_obs": 40}))
    with pytest.raises(ValueError, match="corr_skip"):
        sc.parse_spec(_spec(corr_skip={"lookback": 60}))


def test_sleeve_hash_equality_with_factor_loop():
    from reality_engine.research import factor_loop as fl
    raw_sleeve = _sleeve_raw(
        sleeves=[
            {"score": [["sig_a", 1, 1.0], ["sig_b", -1, 0.5]], "n_stocks": 10,
             "weight": 0.6, "weighting": "equal",
             "filters": [{"column": "bad", "op": "==", "value": 0}]},
            {"score": [["sig_b", 1, 1.0]], "n_stocks": 5, "weight": 0.4,
             "vetoes": [{"column": "bad", "op": "==", "value": 1}]},
        ],
        index_gate={"index": "nifty 500", "sma_days": 200,
                    "mode": "all_cash", "confirm_days": 1},
        execution={"participation": 0.02, "max_sessions": 10})
    ts = fl.TrialSpec.from_dict(json.loads(json.dumps(raw_sleeve)))
    cs = sc.parse_spec(json.loads(json.dumps(raw_sleeve)))
    assert cs.to_dict()["sleeves"] == ts.to_dict()["sleeves"]
    assert sc.spec_hash(cs) == ts.spec_hash()
    assert sc.locked_signature(cs) == fl.locked_signature(ts)
    # The mirror also holds for a plain spec (no sleeves key in the payload
    # the engine hashes for spec_hash; kept as null in locked_signature).
    raw_plain = _spec(index_gate={"index": "NIFTY 500", "sma_days": 200,
                                  "mode": "all_cash", "confirm_days": 1},
                      execution={"participation": 0.02, "max_sessions": 10})
    ts_p = fl.TrialSpec.from_dict(json.loads(json.dumps(raw_plain)))
    cs_p = sc.parse_spec(json.loads(json.dumps(raw_plain)))
    assert sc.spec_hash(cs_p) == ts_p.spec_hash()
    assert sc.locked_signature(cs_p) == fl.locked_signature(ts_p)


@pytest.mark.parametrize("gate_name", [
    "NIFTY SMALLCAP 250", "BSE 250 SMALLCAP", "NIFTY MIDCAP 150",
    "BSE SENSEX", "BSE IPO", "NIFTY 500"])
def test_hash_mirror_every_gate_name(gate_name):
    """Check D1: the mirror hashes equal the engine's for every gate index,
    including the two BSE names the engine spells in mixed case."""
    from reality_engine.research import factor_loop as fl
    gate = {"index": gate_name, "sma_days": 200, "mode": "all_cash",
            "confirm_days": 1}
    raw_plain = _spec(index_gate=gate,
                      execution={"participation": 0.02, "max_sessions": 10})
    raw_sleeve = _sleeve_raw(
        sleeves=[{"score": [["sig_a", 1, 1.0]], "n_stocks": 10, "weight": 0.5},
                 {"score": [["sig_b", 1, 1.0]], "n_stocks": 10, "weight": 0.5}],
        index_gate=gate, execution={"participation": 0.02, "max_sessions": 10})
    for raw in (raw_plain, raw_sleeve):
        ts = fl.TrialSpec.from_dict(json.loads(json.dumps(raw)))
        cs = sc.parse_spec(json.loads(json.dumps(raw)))
        assert sc.spec_hash(cs) == ts.spec_hash()
        assert sc.locked_signature(cs) == fl.locked_signature(ts)


def test_sleeve_lock_and_verify(tmp_path):
    spec_path, snap, panel_path = _write_tiny_inputs(tmp_path)
    spec_path.write_text(json.dumps(_sleeve_raw(
        sleeves=[{"score": [["sig", 1, 1.0]], "n_stocks": 1, "weight": 0.6},
                 {"score": [["sig", 1, 1.0]], "n_stocks": 1, "weight": 0.4}])),
        encoding="utf-8")
    locks = tmp_path / "locks_sleeve"
    assert sc.main(["lock", str(spec_path), "--version", "vsleeve",
                    "--out", str(locks), "--snapshot", str(snap),
                    "--panel", str(panel_path)]) == 0
    lockfile = locks / "vsleeve.json"
    record = json.loads(lockfile.read_text(encoding="utf-8"))
    assert record["spec"]["sleeves"][0]["n_stocks"] == 1
    assert record["spec_sha256"] == sc.spec_sha256(
        sc.parse_spec(record["spec"]))
    assert sc.main(["verify", str(lockfile)]) == 0
    assert sc.main(["verify", str(lockfile), "--recompute"]) == 0


def test_pit_join_known_after_signal_not_used():
    panel = pd.DataFrame([
        {"date": "2021-01-29", "entity_id": "AAA"},
        {"date": "2021-02-26", "entity_id": "AAA"},
    ])
    extra = pd.DataFrame([
        {"entity_id": "AAA", "date": "2021-01-15", "known_at": "2021-01-15", "feat": 1.0},
        {"entity_id": "AAA", "date": "2021-02-01", "known_at": "2021-02-10", "feat": 99.0},
    ])
    joined = sc.pit_join_features(panel, extra)
    by_date = {str(r.date): float(r.feat) for r in joined.itertuples(index=False)}
    assert by_date["2021-01-29"] == 1.0
    assert by_date["2021-02-26"] == 99.0


# --------------------------------------------------------------------------- #
# --expect comparison tolerances
# --------------------------------------------------------------------------- #
def test_compare_expect_pass_and_fail():
    result = {"strategy": {
        "windows": {"prove": {"after_tax": {"cagr": 0.3023, "sharpe_ann": 1.698,
                                            "max_dd": -0.1423}}},
        "costs_inr": 1_882_123.62, "taxes_inr": 5_759_907.81, "trades": 3999}}
    good = {"prove_cagr": 0.3023 + 0.0004, "prove_sharpe": 1.698 + 0.004,
            "prove_max_dd": -0.1423, "costs_inr": 1_882_123.62 + 5,
            "taxes_inr": 5_759_907.81, "trades": 3999}
    cmp_good = sc.compare_expect(result, good)
    assert cmp_good["overall"] == "PASS", cmp_good
    bad = dict(good, taxes_inr=5_759_907.81 + 50)
    cmp_bad = sc.compare_expect(result, bad)
    assert cmp_bad["overall"] == "FAIL"
    tax_row = [r for r in cmp_bad["rows"] if r["metric"] == "taxes_inr"][0]
    assert tax_row["pass"] is False and tax_row["tolerance"] == 10.0


# --------------------------------------------------------------------------- #
# CLI end-to-end on tiny temp files + lock/verify tamper detection
# --------------------------------------------------------------------------- #
def _write_tiny_inputs(tmp_path: Path):
    panel, mkt, idx = _frames()
    panel_path = tmp_path / "panel.parquet"
    panel.to_parquet(panel_path, index=False)
    snap = tmp_path / "snap.duckdb"
    con = duckdb.connect(str(snap))
    con.execute("CREATE TABLE px_daily (entity_id VARCHAR, date DATE, close DOUBLE,"
                " adj_open DOUBLE, cum_div_factor DOUBLE, tr_close DOUBLE,"
                " adj_close DOUBLE, value_inr DOUBLE, exch VARCHAR)")
    con.execute("CREATE TABLE index_tri (index_name VARCHAR, date DATE, tri DOUBLE)")
    con.execute("CREATE TABLE tax_rules (rule VARCHAR, value DOUBLE,"
                " effective_from DATE, effective_to DATE)")
    px = mkt.copy()
    px["adj_open"] = px["tr_open"]
    px["cum_div_factor"] = 1.0
    px["adj_close"] = px["tr_close"]
    px["exch"] = "NSE"
    px = px.rename(columns={"raw_close": "close"})
    con.register("_px", px[["entity_id", "date", "close", "adj_open",
                            "cum_div_factor", "tr_close", "adj_close",
                            "value_inr", "exch"]])
    con.execute("INSERT INTO px_daily SELECT * FROM _px")
    con.unregister("_px")
    rows = []
    for name, pairs in idx.items():
        rows += [{"index_name": name, "date": d, "tri": v} for d, v in pairs]
    idf = pd.DataFrame(rows)
    con.register("_idx", idf)
    con.execute("INSERT INTO index_tri SELECT * FROM _idx")
    con.unregister("_idx")
    con.close()
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(_spec()), encoding="utf-8")
    return spec_path, snap, panel_path


def test_cli_check_expect_and_lock_verify(tmp_path):
    spec_path, snap, panel_path = _write_tiny_inputs(tmp_path)
    p = sc.CAPITAL_INR / 15.0
    expect = tmp_path / "expect.json"
    expect.write_text(json.dumps({
        "costs_inr": 0.0075 * p + 5, "taxes_inr": 0.15 * p,
        "trades": 4}), encoding="utf-8")
    out_json = tmp_path / "result.json"
    rc = sc.main(["check", str(spec_path), "--snapshot", str(snap),
                  "--panel", str(panel_path), "--expect", str(expect),
                  "--out", str(out_json)])
    assert rc == 0
    result = json.loads(out_json.read_text(encoding="utf-8"))
    assert result["strategy"]["final_nav_inr"] == pytest.approx(
        sc.CAPITAL_INR + 0.8425 * p, rel=1e-9)
    assert result["expect_comparison"]["overall"] == "PASS"

    locks = tmp_path / "locks"
    rc = sc.main(["lock", str(spec_path), "--version", "v1", "--out", str(locks),
                  "--snapshot", str(snap), "--panel", str(panel_path)])
    assert rc == 0
    lockfile = locks / "v1.json"
    assert lockfile.exists()
    record = json.loads(lockfile.read_text(encoding="utf-8"))
    assert record["snapshot"]["sha256"] == sc.sha256_file(snap)
    assert record["panel"]["sha256"] == sc.sha256_file(panel_path)
    assert record["checker"]["costs_inr"] == pytest.approx(0.0075 * p, abs=1e-6)
    assert sc.main(["verify", str(lockfile)]) == 0

    # Tamper: rewrite the panel with a different score -> hash must fail.
    panel2 = pd.read_parquet(panel_path)
    panel2.loc[panel2["entity_id"] == "AAA", "sig"] = 5.0
    panel2.to_parquet(panel_path, index=False)
    assert sc.main(["verify", str(lockfile)]) == 1
    outcome = sc.verify_lock(lockfile)
    assert outcome["overall"] == "FAIL"
    assert [c for c in outcome["checks"] if c["item"] == "panel"][0]["pass"] is False


def test_sessions_needed_uses_spec_participation():
    panel, mkt, idx = _frames()
    market = sc.build_market(mkt, idx, None)
    spec = sc.parse_spec(_spec(execution={"participation": 0.001,
                                           "max_sessions": 10}))
    book = sc.run_book(spec, panel, market)
    # Per name target CAP/15 at 0.1% of Rs 10 cr ADV = Rs 1,00,000/session
    # -> ceil(666666.67 / 100000) = 7 sessions (the old hardcoded 2% gave 1).
    assert book["sessions_needed"] == [7, 7]


def test_lock_numbers_hash_tamper_and_recompute(tmp_path):
    spec_path, snap, panel_path = _write_tiny_inputs(tmp_path)
    locks = tmp_path / "locks_numbers"
    assert sc.main(["lock", str(spec_path), "--version", "v1",
                    "--out", str(locks), "--snapshot", str(snap),
                    "--panel", str(panel_path)]) == 0
    lockfile = locks / "v1.json"
    record = json.loads(lockfile.read_text(encoding="utf-8"))
    assert record["numbers_sha256"]
    assert set(record["indices"]) == set(sc.INDEX5)
    assert sc.main(["verify", str(lockfile)]) == 0
    assert sc.main(["verify", str(lockfile), "--recompute"]) == 0

    # Hand-edit one recorded number: verify must fail on the numbers hash.
    record["checker"]["costs_inr"] += 1.0
    lockfile.write_text(json.dumps(record, indent=1, sort_keys=True),
                        encoding="utf-8")
    outcome = sc.verify_lock(lockfile)
    assert outcome["overall"] == "FAIL"
    assert [c for c in outcome["checks"] if c["item"] == "numbers"][0]["pass"] is False

    # Even if the editor also repairs numbers_sha256, --recompute re-runs
    # the day-loop and still fails.
    payload = {"checker": record["checker"], "indices": record["indices"]}
    record["numbers_sha256"] = hashlib.sha256(
        sc.canonical_json(payload).encode("utf-8")).hexdigest()
    lockfile.write_text(json.dumps(record, indent=1, sort_keys=True),
                        encoding="utf-8")
    assert sc.verify_lock(lockfile)["overall"] == "PASS"
    assert sc.main(["verify", str(lockfile), "--recompute"]) == 1
    outcome = sc.verify_lock(lockfile, recompute=True)
    assert outcome["overall"] == "FAIL"
    rec = [c for c in outcome["checks"] if c["item"] == "recomputed_numbers"][0]
    assert rec["pass"] is False
    assert "checker.costs_inr" in rec["differing_paths"]


def test_cli_refuses_unsupported_spec(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(_spec(cash_rule="regime")), encoding="utf-8")
    rc = sc.main(["check", str(bad), "--snapshot", str(tmp_path / "nope.duckdb"),
                  "--panel", str(tmp_path / "nope.parquet")])
    assert rc == 2


# --------------------------------------------------------------------------- #
# T-295 windowed runs: fresh-cash windows, live guard refusals, CLI
# --------------------------------------------------------------------------- #
def _frames_range(start: str, end: str, double_from: str, panel_rows, declining: bool = False):
    days = [d.strftime("%Y-%m-%d") for d in pd.bdate_range(start, end)]
    mkt = []
    for d in days:
        for ent in ("AAA", "BBB"):
            px = 200.0 if (ent == "AAA" and d >= double_from) else 100.0
            mkt.append({"entity_id": ent, "date": d, "raw_close": px,
                        "tr_open": px, "tr_close": px, "value_inr": 100_000_000.0})
    panel = pd.DataFrame(panel_rows)
    n = len(days)
    idx = {}
    for name in (*sc.INDEX5, "NIFTY 500"):
        if declining:
            idx[name] = [(d, 100.0 - 10.0 * i / max(1, n - 1)) for i, d in enumerate(days)]
        else:
            idx[name] = [(d, 100.0) for d in days]
    return panel, pd.DataFrame(mkt), idx


# 2025-12-31 (pre-window) ranks BBB first; 2026-01-30 ranks AAA first. AAA
# doubles from 2026-02-15, BBB flat. Engine rule (default): the 2025-12-31
# signal trades on the first window session (2026-01-01, AAA still 100) and
# the 2026-01-30 signal rebalances on 2026-02-02. in_window mode instead
# sits in cash until 2026-02-02.
_PANEL_2026 = [
    {"date": "2025-12-31", "entity_id": "AAA", "sig": 1.0, "bad": 0},
    {"date": "2025-12-31", "entity_id": "BBB", "sig": 2.0, "bad": 0},
    {"date": "2026-01-30", "entity_id": "AAA", "sig": 2.0, "bad": 0},
    {"date": "2026-01-30", "entity_id": "BBB", "sig": 1.0, "bad": 0},
]


def test_windowed_custom_hand_nav_starts_in_cash():
    panel, mkt, idx = _frames_range("2025-12-01", "2026-03-31", "2026-02-15",
                                    _PANEL_2026, declining=True)
    market = sc.build_market(mkt, idx, None)
    # live_authorized simulates the guarded live path (the only caller
    # allowed to set it); direct calls without it refuse 2026 windows
    # (test_direct_api_refuses_2026_window).
    res = sc.compute_result(sc.parse_spec(_spec()), panel, market,
                            window=("2026-01-01", "2026-03-31"), window_label="custom",
                            live_authorized=True)
    p = CAP / 15.0
    # Engine rule (default): fresh cash, but the last pre-window signal
    # (2025-12-31) trades on the first window session 2026-01-01: buy p of
    # AAA and p of BBB at 100 (buy fees 0.003p, so day-1 NAV = CAP-0.003p).
    # The 2026-01-30 signal rebalances on 2026-02-02: open NAV there is
    # CAP-0.003p, so each name's target is (CAP-0.003p)/15 = p-d with
    # d = 0.0002p, and d of each name is sold at 100 (zero gain). Final
    # liquidation 2026-03-31: AAA (p-d) at 200, BBB (p-d) at 100.
    # Costs: buys 0.003p + Feb sells 0.003d + final 0.0045(p-d)
    #      = 0.0075p - 0.0015d.  ST tax 20% (post-2024-07-23 fallback) on
    # AAA's final gain (p-d) -> 0.20(p-d).
    d = 0.0002 * p
    assert res["window"] == {"label": "custom", "start": "2026-01-01",
                             "end": "2026-03-31", "first_signal": "pre_window"}
    assert res["nav_path"]["dates"][0] == "2026-01-01"
    assert res["nav_path"]["after_tax"][0] == pytest.approx(CAP - 0.003 * p, rel=1e-9)
    by_date = dict(zip(res["nav_path"]["dates"], res["nav_path"]["after_tax"]))
    assert by_date["2026-01-30"] == pytest.approx(CAP - 0.003 * p, rel=1e-9)
    assert res["strategy"]["costs_inr"] == pytest.approx(0.0075 * p - 0.0015 * d, abs=1e-6)
    assert res["strategy"]["taxes_inr"] == pytest.approx(0.20 * (p - d), abs=1e-6)
    assert res["strategy"]["trades"] == 6
    assert res["strategy"]["final_nav_inr"] == pytest.approx(
        CAP + 0.7925 * p - 0.7985 * d, rel=1e-9)
    assert res["strategy"]["final_nav_pre_tax_inr"] == pytest.approx(
        CAP + 0.9925 * p - 0.9985 * d, rel=1e-9)
    # total_return is first-to-last NAV in the window (base = day-1 NAV
    # CAP-0.003p after the opening buys), as in slice_stats.
    want_total = (CAP + 0.7925 * p - 0.7985 * d) / (CAP - 0.003 * p) - 1.0
    assert res["strategy"]["total_return"] == pytest.approx(want_total, rel=1e-9)
    st = res["strategy"]["windows"]["custom"]["after_tax"]
    assert st["total_return"] == pytest.approx(want_total, rel=1e-9)
    # Analysis-only in_window mode on the same frames: cash until the
    # 2026-01-30 signal trades on 2026-02-02, no rebalance trim.
    res_iw = sc.compute_result(sc.parse_spec(_spec()), panel, market,
                               window=("2026-01-01", "2026-03-31"), window_label="custom",
                               first_signal="in_window", live_authorized=True)
    assert res_iw["window"]["first_signal"] == "in_window"
    assert res_iw["nav_path"]["after_tax"][0] == pytest.approx(CAP, rel=1e-12)
    assert res_iw["strategy"]["costs_inr"] == pytest.approx(0.0075 * p, abs=1e-6)
    assert res_iw["strategy"]["taxes_inr"] == pytest.approx(0.20 * p, abs=1e-6)
    assert res_iw["strategy"]["trades"] == 4
    assert res_iw["strategy"]["final_nav_inr"] == pytest.approx(CAP + 0.7925 * p, rel=1e-9)
    assert st["cagr"] > 0.0 and st["n"] > 3
    # Indices decline 100 -> 90 over the Dec-Mar frames; the windowed pairs
    # (2026-01-01..2026-03-31) give the index total return for the window.
    win_pairs = [(d, v) for d, v in idx[sc.INDEX5[0]] if "2026-01-01" <= d <= "2026-03-31"]
    want_idx_ret = win_pairs[-1][1] / win_pairs[0][1] - 1.0
    assert want_idx_ret < -0.05
    for name in sc.INDEX5:
        cell = res["indices"][name]["custom"]
        assert cell["index"]["total_return"] == pytest.approx(want_idx_ret, rel=1e-9)
        assert cell["beaten"] is True
        assert set(cell["legs"]) == {"cagr", "sharpe", "drawdown"}
    assert res["verdict"]["n_beaten"] == 5
    assert res["verdict"]["passes_all_five"] is True


def _write_inputs(tmp_path: Path, panel, mkt, idx, stem: str = ""):
    panel_path = tmp_path / f"{stem}panel.parquet"
    panel.to_parquet(panel_path, index=False)
    snap = tmp_path / f"{stem}snap.duckdb"
    con = duckdb.connect(str(snap))
    con.execute("CREATE TABLE px_daily (entity_id VARCHAR, date DATE, close DOUBLE,"
                " adj_open DOUBLE, cum_div_factor DOUBLE, tr_close DOUBLE,"
                " adj_close DOUBLE, value_inr DOUBLE, exch VARCHAR)")
    con.execute("CREATE TABLE index_tri (index_name VARCHAR, date DATE, tri DOUBLE)")
    con.execute("CREATE TABLE tax_rules (rule VARCHAR, value DOUBLE,"
                " effective_from DATE, effective_to DATE)")
    px = mkt.copy()
    px["adj_open"] = px["tr_open"]
    px["cum_div_factor"] = 1.0
    px["adj_close"] = px["tr_close"]
    px["exch"] = "NSE"
    px = px.rename(columns={"raw_close": "close"})
    con.register("_px", px[["entity_id", "date", "close", "adj_open",
                            "cum_div_factor", "tr_close", "adj_close",
                            "value_inr", "exch"]])
    con.execute("INSERT INTO px_daily SELECT * FROM _px")
    con.unregister("_px")
    rows = []
    for name, pairs in idx.items():
        rows += [{"index_name": name, "date": d, "tri": v} for d, v in pairs]
    idf = pd.DataFrame(rows)
    con.register("_idx", idf)
    con.execute("INSERT INTO index_tri SELECT * FROM _idx")
    con.unregister("_idx")
    con.close()
    spec_path = tmp_path / f"{stem}spec.json"
    spec_path.write_text(json.dumps(_spec()), encoding="utf-8")
    return spec_path, snap, panel_path


def _amend_lock(lockfile: Path, signature: bool = True, lock_id: str = "v1") -> None:
    record = json.loads(lockfile.read_text(encoding="utf-8"))
    if signature:
        record["engine_signature"] = "test-signature"
    record["lock_id"] = lock_id
    lockfile.write_text(json.dumps(record, indent=1, sort_keys=True), encoding="utf-8")
    # Simulates factor_loop lock: after adding lock_id/engine_signature
    # the record is re-sealed so record_sha256 covers the new identity.
    sc.seal_lock(lockfile)


def _write_looks(path: Path, lock_id: str, count: int) -> None:
    lines = [json.dumps({"lock_id": lock_id, "phase": "live"}) for _ in range(count)]
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")


def test_live_window_guard_refusals_and_success(tmp_path, capsys):
    panel_rows = [{"date": "2020-12-31", "entity_id": "AAA", "sig": 2.0, "bad": 0},
                  {"date": "2020-12-31", "entity_id": "BBB", "sig": 1.0, "bad": 0}] + _PANEL_2026
    panel, mkt, idx = _frames_range("2020-12-01", "2026-03-31", "2026-02-15", panel_rows)
    spec_path, snap, panel_path = _write_inputs(tmp_path, panel, mkt, idx)
    base = ["check", str(spec_path), "--snapshot", str(snap), "--panel", str(panel_path)]

    # No lock file at all.
    assert sc.main(base + ["--window", "live"]) == 2
    assert "--lock-file" in capsys.readouterr().err

    locks = tmp_path / "locks"
    assert sc.main(["lock", str(spec_path), "--version", "v1", "--out", str(locks),
                    "--snapshot", str(snap), "--panel", str(panel_path)]) == 0
    capsys.readouterr()
    lockfile = locks / "v1.json"
    looks = tmp_path / "live_looks.jsonl"

    # Lock without engine_signature (look already logged).
    _write_looks(looks, "v1", 1)
    rc = sc.main(base + ["--window", "live", "--lock-file", str(lockfile),
                         "--live-looks", str(looks)])
    assert rc == 2
    assert "engine_signature" in capsys.readouterr().err

    _amend_lock(lockfile)

    # No logged look, then two logged looks.
    _write_looks(looks, "v1", 0)
    assert sc.main(base + ["--window", "live", "--lock-file", str(lockfile),
                           "--live-looks", str(looks)]) == 2
    assert "exactly one logged engine look" in capsys.readouterr().err
    _write_looks(looks, "v1", 2)
    assert sc.main(base + ["--window", "live", "--lock-file", str(lockfile),
                           "--live-looks", str(looks)]) == 2
    assert "found 2" in capsys.readouterr().err

    # Spec that differs from the locked spec.
    _write_looks(looks, "v1", 1)
    other = tmp_path / "other.json"
    other.write_text(json.dumps(_spec(n_stocks=16)), encoding="utf-8")
    rc = sc.main(["check", str(other), "--snapshot", str(snap), "--panel", str(panel_path),
                  "--window", "live", "--lock-file", str(lockfile),
                  "--live-looks", str(looks)])
    assert rc == 2
    assert "does not match lock record" in capsys.readouterr().err

    # Unverifiable lock: tamper with the panel after locking.
    good_bytes = panel_path.read_bytes()
    tampered = pd.read_parquet(panel_path)
    tampered.loc[tampered["entity_id"] == "AAA", "sig"] = 9.0
    tampered.to_parquet(panel_path, index=False)
    rc = sc.main(base + ["--window", "live", "--lock-file", str(lockfile),
                         "--live-looks", str(looks)])
    assert rc == 2
    assert "does not verify" in capsys.readouterr().err
    panel_path.write_bytes(good_bytes)

    # A research window touching 2026 without --window live.
    rc = sc.main(base + ["--window-start", "2025-07-01", "--window-end", "2026-01-15"])
    assert rc == 2
    assert "touches 2026" in capsys.readouterr().err

    # in_window is analysis-only: refused for the live recomputation.
    rc = sc.main(base + ["--window", "live", "--lock-file", str(lockfile),
                         "--live-looks", str(looks), "--first-signal", "in_window"])
    assert rc == 2
    assert "analysis-only" in capsys.readouterr().err

    # Success: verified amended lock + exactly one logged look. Engine
    # first-signal rule: 2025-12-31 signal builds the book on 2026-01-01,
    # 2026-01-30 signal trims d=0.0002p per name on 2026-02-02 (hand case
    # in test_windowed_custom_hand_nav_starts_in_cash).
    out_json = tmp_path / "live.json"
    rc = sc.main(base + ["--window", "live", "--lock-file", str(lockfile),
                         "--live-looks", str(looks), "--out", str(out_json)])
    assert rc == 0, capsys.readouterr().err
    result = json.loads(out_json.read_text(encoding="utf-8"))
    p = CAP / 15.0
    d = 0.0002 * p
    assert result["window"] == {"label": "live", "start": "2026-01-01",
                                "end": "2026-03-31", "first_signal": "pre_window"}
    assert result["strategy"]["final_nav_inr"] == pytest.approx(
        CAP + 0.7925 * p - 0.7985 * d, rel=1e-9)
    assert result["strategy"]["taxes_inr"] == pytest.approx(0.20 * (p - d), abs=1e-6)
    assert result["strategy"]["trades"] == 6
    assert result["inputs"]["lock_file"] == str(lockfile)
    assert "live" in result["strategy"]["windows"]
    assert "live" in result["indices"][sc.INDEX5[0]]


def test_past_research_window_without_lock(tmp_path, capsys):
    panel_rows = [{"date": "2020-12-31", "entity_id": "AAA", "sig": 2.0, "bad": 0},
                  {"date": "2020-12-31", "entity_id": "BBB", "sig": 1.0, "bad": 0}] + _PANEL_2026
    panel, mkt, idx = _frames_range("2020-12-01", "2026-03-31", "2026-02-15", panel_rows)
    spec_path, snap, panel_path = _write_inputs(tmp_path, panel, mkt, idx, stem="past_")
    out_json = tmp_path / "past.json"
    rc = sc.main(["check", str(spec_path), "--snapshot", str(snap),
                  "--panel", str(panel_path),
                  "--window-start", "2025-07-01", "--window-end", "2025-12-31",
                  "--out", str(out_json)])
    assert rc == 0, capsys.readouterr().err
    result = json.loads(out_json.read_text(encoding="utf-8"))
    assert result["window"] == {"label": "custom", "start": "2025-07-01",
                                "end": "2025-12-31", "first_signal": "pre_window"}
    # Engine rule: the last pre-window signal (2020-12-31) builds the book
    # on 2025-07-01. Both names stay at 100 through 2025, so the round trip
    # costs 0.006p (0.003p each side) and loses nothing else.
    p = CAP / 15.0
    assert result["strategy"]["trades"] == 4
    assert result["strategy"]["costs_inr"] == pytest.approx(0.006 * p, abs=1e-6)
    assert result["strategy"]["final_nav_inr"] == pytest.approx(CAP - 0.006 * p, rel=1e-9)
    # Base is day-1 NAV (CAP-0.003p after opening buy fees).
    assert result["strategy"]["total_return"] == pytest.approx(
        (CAP - 0.006 * p) / (CAP - 0.003 * p) - 1.0, rel=1e-9)


# --------------------------------------------------------------------------- #
# T-295 check defeats: loaded-file binding, lock identity/seal, fail-closed
# looks, function-level 2026 guard
# --------------------------------------------------------------------------- #
def _make_live_lock(tmp_path: Path, stem: str = "", with_extra: bool = False):
    panel_rows = [{"date": "2020-12-31", "entity_id": "AAA", "sig": 2.0, "bad": 0},
                  {"date": "2020-12-31", "entity_id": "BBB", "sig": 1.0, "bad": 0}] + _PANEL_2026
    panel, mkt, idx = _frames_range("2020-12-01", "2026-03-31", "2026-02-15", panel_rows)
    spec_path, snap, panel_path = _write_inputs(tmp_path, panel, mkt, idx, stem=stem)
    extra_path = None
    lock_args = ["lock", str(spec_path), "--version", "v1",
                 "--out", str(tmp_path / f"{stem}locks"),
                 "--snapshot", str(snap), "--panel", str(panel_path)]
    if with_extra:
        extra_path = tmp_path / f"{stem}extra.parquet"
        pd.DataFrame([
            {"entity_id": "AAA", "date": "2021-01-01", "known_at": "2021-01-01", "feat": 1.0},
            {"entity_id": "BBB", "date": "2021-01-01", "known_at": "2021-01-01", "feat": 1.0},
        ]).to_parquet(extra_path, index=False)
        lock_args += ["--extra-feature", str(extra_path)]
    assert sc.main(lock_args) == 0
    lockfile = tmp_path / f"{stem}locks" / "v1.json"
    _amend_lock(lockfile)
    looks = tmp_path / f"{stem}looks.jsonl"
    _write_looks(looks, "v1", 1)
    return spec_path, snap, panel_path, extra_path, lockfile, looks


def _live_cli(spec_path, snap, panel_path, lockfile, looks, extra=None):
    args = ["check", str(spec_path), "--snapshot", str(snap), "--panel", str(panel_path),
            "--window", "live", "--lock-file", str(lockfile), "--live-looks", str(looks)]
    if extra is not None:
        args += ["--extra-feature", str(extra)]
    return args


def test_live_refuses_substituted_panel_and_extra(tmp_path, capsys):
    spec_path, snap, panel_path, extra_path, lockfile, looks = _make_live_lock(
        tmp_path, stem="bind_", with_extra=True)
    # Substituted panel at a different path; the locked panel is untouched.
    sub_panel = pd.read_parquet(panel_path)
    sub_panel.loc[(sub_panel["entity_id"] == "AAA")
                  & (sub_panel["date"] == "2026-01-30"), "sig"] = 9.0
    sub_panel_path = tmp_path / "bind_sub_panel.parquet"
    sub_panel.to_parquet(sub_panel_path, index=False)
    rc = sc.main(_live_cli(spec_path, snap, sub_panel_path, lockfile, looks, extra_path))
    assert rc == 2
    assert "does not match the lock record" in capsys.readouterr().err
    # Substituted extra feature.
    sub_extra = pd.read_parquet(extra_path)
    sub_extra["feat"] = 2.0
    sub_extra_path = tmp_path / "bind_sub_extra.parquet"
    sub_extra.to_parquet(sub_extra_path, index=False)
    rc = sc.main(_live_cli(spec_path, snap, panel_path, lockfile, looks, sub_extra_path))
    assert rc == 2
    assert "extra-feature" in capsys.readouterr().err
    capsys.readouterr()
    # Extra-feature set must match exactly: omitting it also refuses.
    rc = sc.main(_live_cli(spec_path, snap, panel_path, lockfile, looks, extra=None))
    assert rc == 2
    assert "extra-feature" in capsys.readouterr().err


def test_live_binds_index_history_file(tmp_path, capsys):
    # D1: --index-history binds the override parquet to the lock. A lock
    # made with the override refuses no file / absent file / different
    # file and allows a same-hash copy at another path; a lock made
    # without it refuses a run that passes one.
    spec_path, snap, panel_path, _, lockfile, looks = _make_live_lock(tmp_path, stem="ih_")
    ih = tmp_path / "ih_index_history.parquet"
    ih.write_bytes(b"index-history-bytes")
    rc = sc.main(_live_cli(spec_path, snap, panel_path, lockfile, looks)
                 + ["--index-history", str(ih)])
    assert rc == 2
    assert "was made without --index-history" in capsys.readouterr().err
    # --index-history without --window live refuses outright.
    rc = sc.main(["check", str(spec_path), "--snapshot", str(snap), "--panel", str(panel_path),
                  "--index-history", str(ih)])
    assert rc == 2
    assert "honoured only with --window live" in capsys.readouterr().err
    capsys.readouterr()
    # Sealed lock carrying the index_history entry (the factor_loop lock
    # shape): verify also checks that file's hash/size.
    record = json.loads(lockfile.read_text(encoding="utf-8"))
    record["index_history"] = {"path": str(ih), "name": ih.name,
                               "size_bytes": ih.stat().st_size,
                               "sha256": sc.sha256_file(ih)}
    lockfile.write_text(json.dumps(record, indent=1, sort_keys=True), encoding="utf-8")
    sc.seal_lock(lockfile)
    assert sc.verify_lock(lockfile)["overall"] == "PASS"
    base = _live_cli(spec_path, snap, panel_path, lockfile, looks)
    rc = sc.main(base)  # no file passed
    assert rc == 2
    assert "was made with --index-history" in capsys.readouterr().err
    rc = sc.main(base + ["--index-history", str(tmp_path / "missing.parquet")])
    assert rc == 2
    assert "does not exist" in capsys.readouterr().err
    other = tmp_path / "ih_other.parquet"
    other.write_bytes(b"different-bytes")
    rc = sc.main(base + ["--index-history", str(other)])
    assert rc == 2
    assert "does not match the lock record" in capsys.readouterr().err
    copy = tmp_path / "ih_copy.parquet"
    copy.write_bytes(ih.read_bytes())
    rc = sc.main(base + ["--index-history", str(copy)])
    assert rc == 0, capsys.readouterr().err


def test_verify_lock_id_stem_record_and_seal(tmp_path, capsys):
    _, _, _, _, lockfile, _ = _make_live_lock(tmp_path, stem="id_")
    record = json.loads(lockfile.read_text(encoding="utf-8"))
    assert sc.verify_lock(lockfile)["overall"] == "PASS"

    # Lock record copied under another name: lock_id != file stem.
    renamed = tmp_path / "renamed.json"
    renamed.write_bytes(lockfile.read_bytes())
    outcome = sc.verify_lock(renamed)
    assert outcome["overall"] == "FAIL"
    assert [c for c in outcome["checks"] if c["item"] == "lock_id_stem"][0]["pass"] is False

    # Edited engine_signature without re-sealing: record hash mismatch.
    edited = dict(record, engine_signature="forged-signature")
    e1 = tmp_path / "e1" / "v1.json"
    e1.parent.mkdir()
    e1.write_text(json.dumps(edited, indent=1, sort_keys=True), encoding="utf-8")
    outcome = sc.verify_lock(e1)
    assert outcome["overall"] == "FAIL"
    assert [c for c in outcome["checks"] if c["item"] == "record_sha256"][0]["pass"] is False

    # Edited lock_id: both identity checks fail.
    edited2 = dict(record, lock_id="zzz")
    e2 = tmp_path / "e2" / "v1.json"
    e2.parent.mkdir()
    e2.write_text(json.dumps(edited2, indent=1, sort_keys=True), encoding="utf-8")
    outcome = sc.verify_lock(e2)
    assert outcome["overall"] == "FAIL"
    assert [c for c in outcome["checks"] if c["item"] == "record_sha256"][0]["pass"] is False
    assert [c for c in outcome["checks"] if c["item"] == "lock_id_stem"][0]["pass"] is False

    # Seal: a record missing record_sha256 fails, `seal` repairs it.
    unsealed = dict(record)
    unsealed.pop("record_sha256", None)
    e3 = tmp_path / "e3" / "v1.json"
    e3.parent.mkdir()
    e3.write_text(json.dumps(unsealed, indent=1, sort_keys=True), encoding="utf-8")
    assert sc.verify_lock(e3)["overall"] == "FAIL"
    assert sc.main(["seal", str(e3)]) == 0
    capsys.readouterr()
    sealed = json.loads(e3.read_text(encoding="utf-8"))
    assert sealed["record_sha256"] == sc._record_sha256(sealed)
    assert sc.verify_lock(e3)["overall"] == "PASS"


def test_live_refuses_malformed_looks_line(tmp_path, capsys):
    spec_path, snap, panel_path, _, lockfile, looks = _make_live_lock(tmp_path, stem="look_")
    looks.write_text(json.dumps({"lock_id": "v1"}) + "\nnot json\n", encoding="utf-8")
    rc = sc.main(_live_cli(spec_path, snap, panel_path, lockfile, looks))
    assert rc == 2
    assert "malformed line 2" in capsys.readouterr().err
    # Lock ids compare exactly: " v1" is not counted as the look for v1.
    _write_looks(looks, " v1", 1)
    rc = sc.main(_live_cli(spec_path, snap, panel_path, lockfile, looks))
    assert rc == 2
    assert "found 0" in capsys.readouterr().err


def test_direct_api_refuses_2026_window(tmp_path):
    panel, mkt, idx = _frames_range("2025-12-01", "2026-03-31", "2026-02-15", _PANEL_2026)
    market = sc.build_market(mkt, idx, None)
    with pytest.raises(ValueError, match="touches 2026"):
        sc.compute_result(sc.parse_spec(_spec()), panel, market,
                          window=("2026-01-01", "2026-03-31"), window_label="custom")
    # Refuses before reading any file when the window starts in 2026.
    with pytest.raises(ValueError, match="touches 2026"):
        sc.run_check_windowed(_spec(), tmp_path / "nope.duckdb", tmp_path / "nope.parquet",
                              (), window=("2026-01-01", "2026-03-31"))
    with pytest.raises(ValueError, match="touches 2026"):
        sc.run_check_windowed(_spec(), tmp_path / "nope.duckdb", tmp_path / "nope.parquet")


def test_live_looks_invalid_utf8_refuses(tmp_path):
    from reality_engine.research import strategy_check as sc
    p = tmp_path / "looks.jsonl"
    p.write_bytes(b'\xff{"lock_id": "v1"}\n')
    with pytest.raises(ValueError, match="UTF-8"):
        sc._count_live_looks("v1", p)


# --------------------------------------------------------------------------- #
# Blind periods (rule 7): windowed recomputations refused without the
# engine's one logged look in that period; warm-up frames stay allowed
# --------------------------------------------------------------------------- #
def test_blind_custom_window_refused_direct_and_windowed(tmp_path):
    rows = [{"date": "2015-12-31", "entity_id": "AAA", "sig": 2.0, "bad": 0},
            {"date": "2015-12-31", "entity_id": "BBB", "sig": 1.0, "bad": 0},
            {"date": "2016-12-30", "entity_id": "AAA", "sig": 1.0, "bad": 0},
            {"date": "2016-12-30", "entity_id": "BBB", "sig": 2.0, "bad": 0}]
    panel, mkt, idx = _frames_range("2015-01-01", "2017-03-31", "2016-02-15", rows)
    market = sc.build_market(mkt, idx, None)
    spec = sc.parse_spec(_spec())
    with pytest.raises(ValueError, match="blind period"):
        sc.compute_result(spec, panel, market,
                          window=("2015-06-01", "2016-12-31"), window_label="custom")
    with pytest.raises(ValueError, match="blind period"):
        sc.run_book(spec, panel, market, window=("2015-06-01", "2016-12-31"))
    # Refused before any file is read.
    with pytest.raises(ValueError, match="blind period"):
        sc.run_check_windowed(_spec(), tmp_path / "nope.duckdb", tmp_path / "nope.parquet",
                              (), window=("2015-06-01", "2016-12-31"))
    # The guarded path (blind_authorized, as run_blind_check sets after
    # check_blind_lock) computes the same window from the same frames.
    res = sc.compute_result(spec, panel, market,
                            window=("2015-06-01", "2016-12-31"), window_label="custom",
                            blind_authorized=True)
    assert res["window"]["start"] == "2015-06-01"
    assert res["window"]["end"] == "2016-12-31"
    assert res["nav_path"]["dates"][0] >= "2015-06-01"


def test_blind_holdout_window_allowed_with_warmup_frames():
    rows = [{"date": "2016-06-30", "entity_id": "AAA", "sig": 2.0, "bad": 0},
            {"date": "2016-06-30", "entity_id": "BBB", "sig": 1.0, "bad": 0},
            {"date": "2016-07-29", "entity_id": "AAA", "sig": 2.0, "bad": 0},
            {"date": "2016-07-29", "entity_id": "BBB", "sig": 1.0, "bad": 0}]
    panel, mkt, idx = _frames_range("2014-01-01", "2017-03-31", "2016-09-15", rows)
    market = sc.build_market(mkt, idx, None)
    assert sc._blind_overlaps("2016-07-29", "2020-12-31") == []
    res = sc.compute_result(sc.parse_spec(_spec()), panel, market,
                            window=("2016-07-29", "2016-12-31"), window_label="custom")
    assert res["window"] == {"label": "custom", "start": "2016-07-29",
                             "end": "2016-12-31", "first_signal": "pre_window"}
    assert res["nav_path"]["dates"][0] >= "2016-07-29"


def test_blind_2027_window_refused_today(tmp_path):
    # Today (2026-12-10 at writing) is on or before 2027-06-30, so the 2027
    # blind period refuses in both entry points, before any file is read.
    rows = [{"date": "2027-02-26", "entity_id": "AAA", "sig": 2.0, "bad": 0},
            {"date": "2027-02-26", "entity_id": "BBB", "sig": 1.0, "bad": 0}]
    panel, mkt, idx = _frames_range("2027-01-01", "2027-06-30", "2027-03-15", rows)
    market = sc.build_market(mkt, idx, None)
    # A pure-2027 window no longer hits the 2026 guard (which now covers
    # only the 2026 year); the blind guard refuses it instead.
    with pytest.raises(ValueError, match="blind period"):
        sc.compute_result(sc.parse_spec(_spec()), panel, market,
                          window=("2027-03-01", "2027-03-31"), window_label="custom")
    with pytest.raises(ValueError, match="blind period"):
        sc.run_check_windowed(_spec(), tmp_path / "nope.duckdb", tmp_path / "nope.parquet",
                              (), window=("2027-03-01", "2027-03-31"))


def test_blind_lock_requires_one_logged_look_and_signature(tmp_path):
    panel_rows = [{"date": "2020-12-31", "entity_id": "AAA", "sig": 2.0, "bad": 0},
                  {"date": "2020-12-31", "entity_id": "BBB", "sig": 1.0, "bad": 0}] + _PANEL_2026
    panel, mkt, idx = _frames_range("2020-12-01", "2026-03-31", "2026-02-15", panel_rows)
    spec_path, snap, panel_path = _write_inputs(tmp_path, panel, mkt, idx, stem="blind_")
    locks = tmp_path / "blind_locks"
    assert sc.main(["lock", str(spec_path), "--version", "v1", "--out", str(locks),
                    "--snapshot", str(snap), "--panel", str(panel_path)]) == 0
    lockfile = locks / "v1.json"
    record = json.loads(lockfile.read_text(encoding="utf-8"))
    good_sig = sc.locked_signature(sc.parse_spec(_spec()))
    record["engine_signature"] = good_sig
    record["lock_id"] = "v1"
    lockfile.write_text(json.dumps(record, indent=1, sort_keys=True), encoding="utf-8")
    sc.seal_lock(lockfile)
    assert sc.verify_lock(lockfile)["overall"] == "PASS"
    looks = tmp_path / "blind_looks.jsonl"
    window = ("2015-06-01", "2016-12-31")

    def _blind_looks(n, period="2010-01-01..2015-12-31"):
        lines = [json.dumps({"lock_id": "v1", "blind_period": period})
                 for _ in range(n)]
        looks.write_text("".join(x + "\n" for x in lines), encoding="utf-8")

    _blind_looks(0)
    with pytest.raises(ValueError, match="exactly one logged engine look"):
        sc.check_blind_lock(_spec(), lockfile, looks, window=window)
    _blind_looks(1)
    rec = sc.check_blind_lock(_spec(), lockfile, looks, window=window)
    assert rec["lock_id"] == "v1"
    _blind_looks(2)
    with pytest.raises(ValueError, match="found 2"):
        sc.check_blind_lock(_spec(), lockfile, looks, window=window)
    # Signature mismatch (resealed, so only the signature check can refuse).
    _blind_looks(1)
    record = json.loads(lockfile.read_text(encoding="utf-8"))
    record["engine_signature"] = "0000000000000000"
    lockfile.write_text(json.dumps(record, indent=1, sort_keys=True), encoding="utf-8")
    sc.seal_lock(lockfile)
    with pytest.raises(ValueError, match="signature differs"):
        sc.check_blind_lock(_spec(), lockfile, looks, window=window)
    record["engine_signature"] = good_sig
    lockfile.write_text(json.dumps(record, indent=1, sort_keys=True), encoding="utf-8")
    sc.seal_lock(lockfile)
    # The 2027 look waits until the period has ended, even with a look logged.
    _blind_looks(1, period="2027-01-01..2027-06-30")
    with pytest.raises(ValueError, match="waits until the period has ended"):
        sc.check_blind_lock(_spec(), lockfile, looks,
                            window=("2027-03-01", "2027-03-31"))
    # A non-blind window is not this guard's business.
    with pytest.raises(ValueError, match="does not overlap a blind period"):
        sc.check_blind_lock(_spec(), lockfile, looks,
                            window=("2016-07-29", "2020-12-31"))
    # D3: a window spanning a blind period and 2026 refuses (blind
    # authorisation never covers the live year).
    _blind_looks(1)
    with pytest.raises(ValueError, match="2026 live year"):
        sc.check_blind_lock(_spec(), lockfile, looks,
                            window=("2015-06-01", "2026-06-30"))


def test_blind_look_does_not_satisfy_live_gate(tmp_path, capsys):
    # D1: blind looks never count toward the one 2026 live look.
    p = tmp_path / "looks.jsonl"
    p.write_text(json.dumps({"lock_id": "v1",
                             "blind_period": "2010-01-01..2015-12-31"}) + "\n",
                 encoding="utf-8")
    assert sc._count_live_looks("v1", p) == 0
    assert sc._count_blind_looks("v1", "2010-01-01..2015-12-31", p) == 1
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"lock_id": "v1", "phase": "live"}) + "\n")
    assert sc._count_live_looks("v1", p) == 1
    # Integration: a looks file holding only the blind look fails the
    # guarded live recomputation with found 0.
    spec_path, snap, panel_path, _, lockfile, looks = _make_live_lock(
        tmp_path, stem="d1_")
    looks.write_text(json.dumps({"lock_id": "v1",
                                 "blind_period": "2010-01-01..2015-12-31"}) + "\n",
                     encoding="utf-8")
    rc = sc.main(_live_cli(spec_path, snap, panel_path, lockfile, looks))
    assert rc == 2
    assert "found 0" in capsys.readouterr().err


def test_blind_window_spanning_2026_refused_even_authorized():
    # D3: even a caller-set blind_authorized cannot cover 2026.
    rows = [{"date": "2015-12-31", "entity_id": "AAA", "sig": 2.0, "bad": 0},
            {"date": "2015-12-31", "entity_id": "BBB", "sig": 1.0, "bad": 0}]
    panel, mkt, idx = _frames_range("2015-01-01", "2017-03-31", "2016-02-15", rows)
    market = sc.build_market(mkt, idx, None)
    with pytest.raises(ValueError, match="2026 live year"):
        sc.compute_result(sc.parse_spec(_spec()), panel, market,
                          window=("2015-06-01", "2026-06-30"), window_label="custom",
                          blind_authorized=True)
    with pytest.raises(ValueError, match="2026 live year"):
        sc.run_book(sc.parse_spec(_spec()), panel, market,
                    window=("2015-06-01", "2026-06-30"), blind_authorized=True)


def test_blind_cli_custom_window_refused(tmp_path, capsys):
    panel_rows = [{"date": "2020-12-31", "entity_id": "AAA", "sig": 2.0, "bad": 0},
                  {"date": "2020-12-31", "entity_id": "BBB", "sig": 1.0, "bad": 0}]
    panel, mkt, idx = _frames_range("2020-12-01", "2021-03-31", "2021-01-15", panel_rows)
    spec_path, snap, panel_path = _write_inputs(tmp_path, panel, mkt, idx, stem="bcli_")
    rc = sc.main(["check", str(spec_path), "--snapshot", str(snap),
                 "--panel", str(panel_path),
                 "--window-start", "2015-06-01", "--window-end", "2016-12-31"])
    assert rc == 2
    assert "blind period" in capsys.readouterr().err
