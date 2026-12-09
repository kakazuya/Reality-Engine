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
    for mod in imported:
        assert not any(b in mod for b in banned), mod
        assert not mod.startswith("reality_engine"), mod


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
