"""Hand-computed tests for the clean-room strategy (T-293).

All expected values below are worked out by hand in the comments;
no expected value comes from the engine being checked.
"""

import hashlib
import json

import numpy as np
import pandas as pd
import pytest

from reality_engine.research.strategy_cleanroom import (
    GATE_INDEX,
    INDEX_NAMES,
    Bundle,
    LiveGuardError,
    TaxBook,
    _Px,
    _RateRow,
    _signal_dates_for_window,
    _terminal_liquidation_tax_delta,
    adv20,
    main,
    run_bundle,
    run_cleanroom,
    simulate_book,
    validate_live_lock,
    validate_live_looks,
)

D = lambda s: pd.Timestamp(s)  # noqa: E731


def _px(dates, exec_price, val_price, value_inr):
    return _Px(
        dates=np.array([np.datetime64(d.date()) for d in dates]),
        exec_price=np.array(exec_price, dtype=float),
        val_price=np.array(val_price, dtype=float),
        raw_close=np.array(val_price, dtype=float),
        value_inr=np.array(value_inr, dtype=float),
    )


def _tax_rules():
    return [
        _RateRow("stcg_rate", 0.15, D("2000-01-01"), D("2024-07-22")),
        _RateRow("stcg_rate", 0.20, D("2024-07-23"), D("9999-12-31")),
        _RateRow("ltcg_rate", 0.10, D("2000-01-01"), D("2024-07-22")),
        _RateRow("ltcg_rate", 0.125, D("2024-07-23"), D("9999-12-31")),
        _RateRow("ltcg_exemption_inr", 100000.0, D("2018-04-01"), D("2024-03-31")),
        _RateRow("ltcg_exemption_inr", 125000.0, D("2024-04-01"), D("9999-12-31")),
    ]


def test_tax_fy_netting_refund_and_exemption_by_hand():
    # FY 2021-22 (all sales in Apr 2021-Mar 2022), rates ST 15%, LT 10%,
    # LT exemption Rs 1,00,000.
    tax = TaxBook(_tax_rules())
    # ST gain Rs 1,00,000 on 2021-05-03 -> tax 15% = 15,000 paid in cash.
    assert tax.add_realised("ST", 100_000.0, D("2021-05-03")) == pytest.approx(15_000.0)
    # ST loss Rs 40,000 on 2021-06-01, same FY -> net ST 60,000 -> tax
    # 9,000; delta = 9,000 - 15,000 = -6,000 (refund).
    assert tax.add_realised("ST", -40_000.0, D("2021-06-01")) == pytest.approx(-6_000.0)
    # LT gain Rs 2,00,000 on 2021-08-02 -> exemption 1,00,000, taxable
    # 1,00,000 at 10% = 10,000 new tax.
    assert tax.add_realised("LT", 200_000.0, D("2021-08-02")) == pytest.approx(10_000.0)
    assert tax.total_paid == pytest.approx(19_000.0)
    # LT loss Rs 50,000 same FY offsets LT gains first: remaining LT
    # 1,50,000 -> taxable 50,000 -> tax 5,000; delta -5,000 refund.
    assert tax.add_realised("LT", -50_000.0, D("2021-09-01")) == pytest.approx(-5_000.0)
    # ST loss Rs 80,000: net ST = 1,00,000-40,000-80,000 = -20,000 ->
    # ST tax 0 (was 9,000); excess ST loss 20,000 offsets LT gains:
    # LT 1,50,000-20,000 = 1,30,000, taxable 30,000 after exemption ->
    # LT tax 3,000 (was 5,000). FY tax 3,000 -> delta 3,000-14,000.
    assert tax.add_realised("ST", -80_000.0, D("2021-10-01")) == pytest.approx(-11_000.0)
    assert tax.total_paid == pytest.approx(3_000.0)


def test_tax_holding_period_boundary():
    tax = TaxBook(_tax_rules())
    # buy 2021-01-04, sell 2022-01-04 = 365 days -> ST (not > 365)
    assert tax.is_long_term(D("2021-01-04"), D("2022-01-04")) is False
    # sell 2022-01-05 = 366 days -> LT
    assert tax.is_long_term(D("2021-01-04"), D("2022-01-05")) is True


def test_adv20_by_hand():
    dates = [D("2021-01-04") + pd.Timedelta(days=i) for i in range(5)]
    px = _px(dates, [100] * 5, [100] * 5,
             [1_000_000, 2_000_000, 0, 3_000_000, 4_000_000])
    mean, n = adv20(px, dates[-1])
    # valid values (>0): 1e6, 2e6, 3e6, 4e6 -> n=4, mean = 10e6/4
    assert n == 4
    assert mean == pytest.approx(2_500_000.0)
    mean20, n20 = adv20(px, dates[-1], denominator="twenty")
    assert n20 == 4
    assert mean20 == pytest.approx(500_000.0)


def test_two_stock_staged_buy_then_forced_sell_by_hand():
    # Sessions Mon 2021-01-04 .. Fri 2021-01-08, plus a 2020-12-31 px row
    # so the previous-session traded value exists for the first open.
    all_dates = [D("2020-12-31")] + [D("2021-01-04") + pd.Timedelta(days=i) for i in range(5)]
    # Stock A: open 100 (Mon-Wed), 150 (Thu forced sell), value Rs 10 lakh
    # every session -> 2% cap = Rs 20,000/session.
    # Stock B: flat Rs 50, never targeted (proves untouched names stay out).
    px = {
        "A": _px(all_dates,
                 [100, 100, 100, 100, 150, 150],
                 [100, 100, 100, 120, 120, 120],
                 [1_000_000] * 6),
        "B": _px(all_dates, [50] * 6, [50] * 6, [5_000_000] * 6),
    }
    sessions = all_dates[1:]
    calls = {"n": 0}

    def provider(sdate, nav_history):
        calls["n"] += 1
        if sdate == D("2021-01-04"):
            # target Rs 50,000 of A; event-close (2020-12-31) price 100
            # -> order qty 500 shares.
            return ({"A": 50_000.0}, D("2020-12-31"))
        if sdate == D("2021-01-07"):
            return ({"A": 0.0}, D("2021-01-06"))  # sell everything
        return None

    # max_sessions is module-level 10 in the real run; here sales must
    # stage: Thu 2021-01-07 sell cap = 2% x Rs 10 lakh = Rs 20,000 at
    # open 150 -> 133.333... shares; the rest needs Thu+more sessions
    # at the cap. With the default 10-session cap it completes over
    # ceil(500 / (20000/150)) = 4 sessions, but only Thu/Fri remain in
    # the window, so 500 - 2*133.333 = 233.333 shares stay in hand.
    tax = TaxBook(_tax_rules())
    sim = simulate_book(sessions, px, provider, tax, capital=100_000.0)
    # Buys: Mon 200 sh (Rs 20,000 + 30 cost), Tue 200 sh (20,000 + 30),
    # Wed 100 sh (10,000 + 15) -> 500 sh complete in 3 sessions.
    # Cash after Wed: 100,000 - 50,075 = 49,925. Wed NAV at close 120:
    # 49,925 + 500*120 = 109,925.
    assert sim["nav"][2] == pytest.approx(109_925.0)
    assert sim["buy_orders"] == 1 and sim["sell_orders"] == 1
    assert sim["orders"] == 2
    # Sells Thu+Fri: 2 * (20000/150) = 266.6667 sh at 150 = Rs 40,000
    # proceeds, cost 0.15% x 40,000 = 60. Gain per share 150-100 = 50
    # (all lots bought Mon-Wed, sold Thu/Fri -> ST, FY21-22, 15%):
    # Thu realised gain 133.333*50 = 6,666.67 -> tax 1,000.00.
    # Fri same -> another 1,000.00. Total tax Rs 2,000.
    assert sim["costs_inr"] == pytest.approx(75.0 + 60.0)
    assert sim["tax_inr"] == pytest.approx(2_000.0)
    assert sim["holdings"]["A"] == pytest.approx(500 - 40000 / 150)
    # Final NAV Fri close (A val price 120): cash 49,925 + 40,000 - 60
    # - 2,000 = 87,865; holdings 233.3333 sh x 120 = 28,000.
    assert sim["cash"] == pytest.approx(87_865.0)
    assert sim["final_nav"] == pytest.approx(87_865.0 + 28_000.0)
    assert "B" not in sim["holdings"]


def test_pro_rata_cash_scaling_no_leverage_by_hand():
    # Rule (A): cash Rs 20,030; two planned buys of Rs 20,000 each
    # (2% of Rs 10 lakh previous value, price 100) plus 0.15% fees =
    # Rs 40,060 all-in. Cash covers exactly half, so one pro-rata
    # factor 20,030/40,060 = 0.5 scales both buys to Rs 10,000
    # (100 shares, fee Rs 15) each; cash ends at exactly 0 and the
    # next session fills nothing (no cash), remainders carry.
    dates = [D("2020-12-31"), D("2021-01-04"), D("2021-01-05")]
    px = {e: _px(dates, [100] * 3, [100] * 3, [1_000_000] * 3) for e in ("A", "B")}

    def provider(sdate, nav_history):
        if sdate == D("2021-01-04"):
            return ({"A": 50_000.0, "B": 50_000.0}, D("2020-12-31"))
        return None

    sim = simulate_book(dates[1:], px, provider, TaxBook(_tax_rules()),
                        capital=20_030.0)
    assert sim["holdings"]["A"] == pytest.approx(100.0)
    assert sim["holdings"]["B"] == pytest.approx(100.0)
    assert sim["cash"] == pytest.approx(0.0)
    assert sim["min_cash"] == pytest.approx(0.0)
    assert sim["costs_inr"] == pytest.approx(30.0)
    assert sim["executed_slices"] == 2
    assert sim["final_nav"] == pytest.approx(20_000.0)


def test_unfilled_buy_dropped_at_session_cap(monkeypatch):
    import reality_engine.research.strategy_cleanroom as sc

    monkeypatch.setattr(sc, "MAX_SESSIONS", 2)
    dates = [D("2020-12-31")] + [D("2021-01-04") + pd.Timedelta(days=i) for i in range(5)]
    px = {"A": _px(dates, [100] * 6, [100] * 6, [1_000_000] * 6)}

    def provider(sdate, nav_history):
        if sdate == D("2021-01-04"):
            return ({"A": 50_000.0}, D("2020-12-31"))  # 500 shares wanted
        return None

    sim = sc.simulate_book(dates[1:], px, provider, TaxBook(_tax_rules()),
                           capital=100_000.0)
    # Cap Rs 20,000/session at Rs 100 = 200 sh/day; 2 sessions fill
    # 400 sh, remaining 100 sh dropped (Rs 10,000 never invested).
    assert sim["dropped_buy_orders"] == 1
    assert sim["dropped_buy_value_inr"] == pytest.approx(10_000.0)
    assert sim["holdings"]["A"] == pytest.approx(400.0)
    # cash: 100,000 - 40,000 - 2*30 cost = 59,940; NAV = +400*100
    assert sim["final_nav"] == pytest.approx(99_940.0)


# ----------------------------------------------------------------------
# T-296: window start (pre-window signal) and the guarded live mode.
# ----------------------------------------------------------------------
def test_signal_dates_pre_window_then_in_window():
    panel = [D("2025-05-30"), D("2025-06-30"), D("2025-07-31"), D("2025-08-29")]
    got = _signal_dates_for_window(panel, D("2025-07-01"), D("2025-12-31"))
    # last month-end before the window trades on day 1; in-window
    # month-ends follow; the earlier May signal is never used.
    assert got == [D("2025-06-30"), D("2025-07-31"), D("2025-08-29")]
    got_window_mode = _signal_dates_for_window(
        panel, D("2025-07-01"), D("2025-12-31"), first_signal_mode="window")
    assert got_window_mode == [D("2025-07-31"), D("2025-08-29")]
    # live (unbounded end): everything from the pre-window signal on.
    got_live = _signal_dates_for_window(panel, D("2026-01-01"), None)
    assert got_live == [D("2025-08-29")]


def test_window_start_uses_pre_window_signal_by_hand():
    # 21 business days of pre-window history (2025-06-02..06-30, so the
    # 2025-06-30 signal has 20 valid ADV sessions), then 5 window
    # sessions 2025-07-01..07-07.  A and B: every price Rs 100, traded
    # value Rs 1 crore every session.
    pre_dates = list(pd.bdate_range("2025-06-02", periods=21))
    assert pre_dates[-1] == D("2025-06-30")
    win_dates = [D("2025-07-01"), D("2025-07-02"), D("2025-07-03"),
                 D("2025-07-04"), D("2025-07-07")]
    all_dates = pre_dates + win_dates

    def raw():
        return {
            "dates": np.array([np.datetime64(d.date()) for d in all_dates]),
            "raw_close": np.full(len(all_dates), 100.0),
            "adj_open": np.full(len(all_dates), 100.0),
            "adj_close": np.full(len(all_dates), 100.0),
            "tr_close": np.full(len(all_dates), 100.0),
            "tr_open": np.full(len(all_dates), 100.0),
            "value_inr": np.full(len(all_dates), 10_000_000.0),
        }

    bundle = Bundle(
        tax_rules=_tax_rules(),
        index_series={n: (all_dates, np.full(len(all_dates), 100.0))
                      for n in [GATE_INDEX] + INDEX_NAMES},
        px_raw={"A": raw(), "B": raw()},
        sessions=win_dates,
        panel_dates=[D("2025-06-30")],
        panel_entities={D("2025-06-30"): ["A", "B"]},
        features={(D("2025-06-30"), "A"): 2.0, (D("2025-06-30"), "B"): 1.0},
        window_start=D("2025-07-01"), window_end=D("2025-07-07"),
    )
    result = run_bundle(bundle)
    # Hand computation: no NAV history on/before the 2025-06-30 signal,
    # so the target uses Rs 1 crore starting cash: Rs 50 lakh/name,
    # capped at 10% x ADV20 (Rs 1 crore) = Rs 10,00,000/name, i.e.
    # 10,000 shares/name at the Rs 100 signal close.  Participation
    # cap 2% x Rs 1 crore previous value = Rs 2,00,000/session =
    # 2,000 shares/session/name, so both buys complete in exactly the
    # 5 window sessions: buy value Rs 20,00,000, fees 5 x 2 x Rs 300
    # = Rs 3,000, no sells, no tax.  Cash = 1,00,00,000 - 20,03,000
    # = Rs 79,97,000; holdings at last close Rs 20,00,000.
    assert result["window"] == {"start": "2025-07-01", "end": "2025-07-07",
                                "label": "window"}
    assert result["totals"]["orders"] == 2
    assert result["totals"]["buy_orders"] == 2
    assert result["totals"]["dropped_buy_orders"] == 0
    assert result["totals"]["costs_inr"] == pytest.approx(3_000.0)
    assert result["totals"]["tax_inr"] == pytest.approx(0.0)
    assert result["final_nav_before_liquidation"] == pytest.approx(9_997_000.0)
    # liquidation fee 0.15% x Rs 20,00,000 holdings = Rs 3,000; lots were
    # bought at Rs 100 and liquidated at Rs 100, so liquidation tax = 0
    # and fee-only and fee+tax finals coincide here.
    assert result["liquidation_fee_inr"] == pytest.approx(3_000.0)
    assert result["liquidation_tax_inr"] == pytest.approx(0.0)
    assert result["final_nav_after_liquidation_fee_only"] == pytest.approx(9_994_000.0)
    assert result["final_nav_after_liquidation"] == pytest.approx(9_994_000.0)
    assert result["strategy"]["final"] == pytest.approx(9_997_000.0)
    assert result["final_holdings_n"] == 2
    # Engine-style CAGR by hand: base = NAV at the first session's close
    # (2025-07-01: cash 99,59,400 + 4,000 sh x Rs 100 = Rs 99,99,400),
    # final = after-liquidation Rs 99,94,000, years = 6/365.25.
    assert result["strategy_engine_style"]["base_first_session_nav"] == \
        pytest.approx(9_999_400.0)
    expected_eng = (9_994_000.0 / 9_999_400.0) ** (365.25 / 6) - 1.0
    assert result["cagr_engine_style"] == pytest.approx(expected_eng)
    assert result["strategy"]["cagr_engine_style"] == pytest.approx(expected_eng)
    # flat index series: engine-style index CAGR is exactly 0
    for im in result["indices_window"].values():
        assert im["cagr_engine_style"] == pytest.approx(0.0)


def test_terminal_liquidation_tax_by_hand():
    # ST rate in 2025 from the fixture schedule is 20%.
    # Gain case: 2 x 10,000 sh bought at 100, liquidated at 120 on
    # 2025-12-31 (held 183 days, ST): gain Rs 4,00,000, tax Rs 80,000.
    tax = TaxBook(_tax_rules())
    lots = {e: [[10_000.0, D("2025-07-01"), 100.0]] for e in ("A", "B")}
    delta = _terminal_liquidation_tax_delta(
        tax, lots, {"A": 10_000.0, "B": 10_000.0}, lambda e: 120.0, D("2025-12-31"))
    assert delta == pytest.approx(80_000.0)
    # the window's own book is untouched (deep copy)
    assert tax.total_paid == pytest.approx(0.0)
    # Loss/refund case: earlier ST gain Rs 1,00,000 in FY25-26 already
    # paid Rs 20,000 tax; liquidation at 80 loses Rs 2,00,000, net ST in
    # the FY is a Rs 1,00,000 loss, so FY tax falls to 0: refund -20,000.
    tax2 = TaxBook(_tax_rules())
    assert tax2.add_realised("ST", 100_000.0, D("2025-08-01")) == pytest.approx(20_000.0)
    delta2 = _terminal_liquidation_tax_delta(
        tax2, {"A": [[10_000.0, D("2025-07-01"), 100.0]]}, {"A": 10_000.0},
        lambda e: 80.0, D("2025-12-31"))
    assert delta2 == pytest.approx(-20_000.0)


def _tiny_live_files(tmp_path):
    snap = tmp_path / "truth_test.duckdb"
    panel = tmp_path / "forward_panel.parquet"
    feats = tmp_path / "insider_features.parquet"
    snap.write_bytes(b"tiny snapshot bytes")
    panel.write_bytes(b"tiny panel bytes")
    feats.write_bytes(b"tiny features bytes")
    return snap, panel, feats


def _sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _seal_lock_record(rec):
    """Seal by the exact record format: record_sha256 = SHA-256 of
    the UTF-8 canonical JSON (sort_keys, compact separators,
    ensure_ascii=False, default=str) of {lock_id or lock_version,
    engine_signature, spec_sha256, snapshot_sha256, panel_sha256,
    extra_feature_sha256s: [hashes in extra_features order]}."""
    payload = {
        "lock_id": rec.get("lock_id") or rec.get("lock_version"),
        "engine_signature": rec.get("engine_signature"),
        "spec_sha256": rec.get("spec_sha256"),
        "snapshot_sha256": (rec["snapshot"]["sha256"]
                            if isinstance(rec.get("snapshot"), dict) else None),
        "panel_sha256": (rec["panel"]["sha256"]
                         if isinstance(rec.get("panel"), dict) else None),
        "extra_feature_sha256s": [
            f["sha256"] if isinstance(f, dict) else None
            for f in (rec.get("extra_features") or [])],
    }
    rec["record_sha256"] = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"),
                   ensure_ascii=False, default=str).encode("utf-8")
    ).hexdigest()
    return rec


def _lock_record(snap, panel, feats, lock_id="mylock", sig="engine-sig-1"):
    # Real-record shape (STRATEGY_CHECK.md "Lock record"): nested
    # snapshot/panel entries and an extra_features list.
    rec = {
        "lock_id": lock_id,
        "engine_signature": sig,
        "spec_sha256": hashlib.sha256(b"tiny spec").hexdigest(),
        "snapshot": {"name": snap.name, "path": str(snap),
                     "sha256": _sha(snap), "size_bytes": snap.stat().st_size},
        "panel": {"name": panel.name, "path": str(panel),
                  "sha256": _sha(panel), "size_bytes": panel.stat().st_size},
        "extra_features": [{"name": feats.name, "path": str(feats),
                            "sha256": _sha(feats),
                            "size_bytes": feats.stat().st_size}],
    }
    return _seal_lock_record(rec)


def _write_lock(tmp_path, record, name="mylock.json"):
    p = tmp_path / name
    p.write_text(json.dumps(record), encoding="utf-8")
    return p


def _write_looks(tmp_path, rows, name="looks.jsonl"):
    p = tmp_path / name
    if isinstance(rows, bytes):
        p.write_bytes(rows)
    else:
        p.write_text("".join(
            (r if isinstance(r, str) else json.dumps(r)) + "\n" for r in rows),
            encoding="utf-8")
    return p


def test_live_lock_valid_passes(tmp_path):
    snap, panel, feats = _tiny_live_files(tmp_path)
    rec = _lock_record(snap, panel, feats)
    lock = _write_lock(tmp_path, rec)
    # one line for this lock; a valid line for another lock is allowed
    looks = _write_looks(tmp_path, [{"lock_id": "other"}, {"lock_id": "mylock"}])
    guard = validate_live_lock(lock, snap, panel, feats, looks)
    assert guard["lock_id"] == "mylock"
    assert guard["record_sha256"] == rec["record_sha256"]
    assert guard["sha256"] == {"snapshot": _sha(snap), "panel": _sha(panel),
                               "features": _sha(feats)}


def test_record_seal_tamper_absence_refused(tmp_path):
    snap, panel, feats = _tiny_live_files(tmp_path)
    looks = _write_looks(tmp_path, [{"lock_id": "mylock"}])
    # edit an identity field after sealing, without re-sealing
    for mutate in (
            lambda r: r.update(engine_signature="forged-sig"),
            lambda r: r.update(spec_sha256="0" * 64),
            lambda r: r["snapshot"].update(sha256="0" * 64),
            lambda r: r.update(record_sha256="0" * 64)):
        rec = _lock_record(snap, panel, feats)
        mutate(rec)
        lock = _write_lock(tmp_path, rec)
        with pytest.raises(LiveGuardError, match="record_sha256"):
            validate_live_lock(lock, snap, panel, feats, looks)
    # seal absent entirely
    rec = _lock_record(snap, panel, feats)
    del rec["record_sha256"]
    lock = _write_lock(tmp_path, rec)
    with pytest.raises(LiveGuardError, match="record_sha256"):
        validate_live_lock(lock, snap, panel, feats, looks)
    # deleting the spec hash changes the sealed payload: mismatch
    rec = _lock_record(snap, panel, feats)
    del rec["spec_sha256"]
    lock = _write_lock(tmp_path, rec)
    with pytest.raises(LiveGuardError, match="record_sha256"):
        validate_live_lock(lock, snap, panel, feats, looks)


def test_record_seal_matches_strategy_check_seal_record(tmp_path):
    # Pin the format to the real tool: import seal_record ONLY here
    # (inside the test function); the clean-room module must not
    # import strategy_check at all (its AST independence test).
    import copy

    from reality_engine.research.strategy_check import seal_record

    snap, panel, feats = _tiny_live_files(tmp_path)
    rec = _lock_record(snap, panel, feats)
    base = {k: v for k, v in rec.items() if k != "record_sha256"}
    ours = _seal_lock_record(copy.deepcopy(base))["record_sha256"]
    theirs = seal_record(copy.deepcopy(base))["record_sha256"]
    assert ours == theirs
    # and our guard accepts the record sealed by the real tool
    sealed = seal_record(copy.deepcopy(base))
    lock = _write_lock(tmp_path, sealed)
    looks = _write_looks(tmp_path, [{"lock_id": "mylock"}])
    guard = validate_live_lock(lock, snap, panel, feats, looks)
    assert guard["record_sha256"] == theirs


def test_live_lock_hash_mismatch_each_file_refused(tmp_path):
    snap, panel, feats = _tiny_live_files(tmp_path)
    looks = _write_looks(tmp_path, [{"lock_id": "mylock"}])
    # re-seal after tampering the hash, so the file-hash check itself
    # (not the seal) is what refuses
    for kind in ("snapshot", "panel", "extra_features"):
        rec = _lock_record(snap, panel, feats)
        if kind == "extra_features":
            rec["extra_features"][0]["sha256"] = "0" * 64
            expect = "features"
        else:
            rec[kind]["sha256"] = "0" * 64
            expect = kind
        _seal_lock_record(rec)
        lock = _write_lock(tmp_path, rec)
        with pytest.raises(LiveGuardError, match=expect):
            validate_live_lock(lock, snap, panel, feats, looks)
    rec = _lock_record(snap, panel, feats)
    del rec["panel"]
    lock = _write_lock(tmp_path, rec)
    with pytest.raises(LiveGuardError, match="panel"):
        validate_live_lock(lock, snap, panel, feats, looks)


def test_live_lock_signature_and_stem_refused(tmp_path):
    snap, panel, feats = _tiny_live_files(tmp_path)
    looks = _write_looks(tmp_path, [{"lock_id": "mylock"}])
    for bad_sig in ("", "   ", 123, None):
        rec = _lock_record(snap, panel, feats, sig=bad_sig)
        lock = _write_lock(tmp_path, rec)
        with pytest.raises(LiveGuardError, match="engine_signature"):
            validate_live_lock(lock, snap, panel, feats, looks)
    rec = _lock_record(snap, panel, feats)
    del rec["engine_signature"]
    lock = _write_lock(tmp_path, rec)
    with pytest.raises(LiveGuardError, match="engine_signature"):
        validate_live_lock(lock, snap, panel, feats, looks)
    rec = _lock_record(snap, panel, feats, lock_id="not-the-stem")
    lock = _write_lock(tmp_path, rec)
    with pytest.raises(LiveGuardError, match="stem"):
        validate_live_lock(lock, snap, panel, feats, looks)


def test_live_looks_refusals(tmp_path):
    cases = {
        "zero matching": [{"lock_id": "someone-else"}],
        "two matching": [{"lock_id": "mylock"}, {"lock_id": "mylock"}],
        "invalid json": ["not json"],
        "missing lock_id": [{"other": 1}],
        "non-string lock_id": [{"lock_id": 42}],
        "empty file": [],
        "invalid utf-8": b"\xff\xfe{}",
    }
    for name, rows in cases.items():
        looks = _write_looks(tmp_path, rows)
        with pytest.raises(LiveGuardError):
            validate_live_looks(looks, "mylock")


def test_live_lock_bad_looks_refused(tmp_path):
    snap, panel, feats = _tiny_live_files(tmp_path)
    lock = _write_lock(tmp_path, _lock_record(snap, panel, feats))
    looks = _write_looks(tmp_path, [{"lock_id": "someone-else"}])
    with pytest.raises(LiveGuardError, match="exactly one"):
        validate_live_lock(lock, snap, panel, feats, looks)


def test_2026_window_without_live_refused(tmp_path, capsys):
    # API level: refused before any data file is touched.
    with pytest.raises(LiveGuardError, match="touches 2026"):
        run_cleanroom("nope.duckdb", "nope.parquet", "nope.parquet",
                      window_start="2025-07-01", window_end="2026-01-15")
    with pytest.raises(LiveGuardError, match="touches 2026"):
        run_cleanroom("nope.duckdb", "nope.parquet", "nope.parquet",
                      window_start="2026-01-01", window_end="2026-02-01")
    # CLI level: exit 2 with a clear message.
    rc = main(["run", "--snapshot", "s", "--panel", "p", "--features", "f",
               "--window-start", "2026-01-01", "--window-end", "2026-02-01"])
    assert rc == 2
    assert "touches 2026" in capsys.readouterr().err


def test_blind_window_refused_outright(tmp_path, capsys):
    # D2: the cleanroom never takes a blind look; blind windows refuse
    # outright (rule 7), before any data file is touched.
    with pytest.raises(LiveGuardError, match="blind period"):
        run_cleanroom("nope.duckdb", "nope.parquet", "nope.parquet",
                      window_start="2015-06-01", window_end="2016-12-31")
    with pytest.raises(LiveGuardError, match="blind period"):
        run_cleanroom("nope.duckdb", "nope.parquet", "nope.parquet",
                      window_start="2027-03-01", window_end="2027-03-31")
    rc = main(["run", "--snapshot", "s", "--panel", "p", "--features", "f",
               "--window-start", "2015-06-01", "--window-end", "2016-12-31"])
    assert rc == 2
    assert "blind period" in capsys.readouterr().err
    # D1 (cleanroom counter): a blind look never satisfies the live gate,
    # and blind+live still counts exactly the one live look.
    from reality_engine.research.strategy_cleanroom import validate_live_looks
    only_blind = _write_looks(tmp_path, [
        {"lock_id": "v1", "blind_period": "2010-01-01..2015-12-31"}])
    with pytest.raises(LiveGuardError, match="exactly one"):
        validate_live_looks(str(only_blind), "v1")
    mixed = _write_looks(tmp_path, [
        {"lock_id": "v1", "blind_period": "2010-01-01..2015-12-31"},
        {"lock_id": "v1", "phase": "live"}], name="mixed_looks.jsonl")
    assert validate_live_looks(str(mixed), "v1") == 1


def test_live_cli_refusals_exit_2(tmp_path, capsys):
    snap, panel, feats = _tiny_live_files(tmp_path)
    base = ["run", "--snapshot", str(snap), "--panel", str(panel),
            "--features", str(feats)]
    # live without a lock file
    assert main(base + ["--window", "live"]) == 2
    assert "--lock-file" in capsys.readouterr().err
    # unknown --window value
    assert main(base + ["--window", "bogus"]) == 2
    assert "--window" in capsys.readouterr().err
    # live with a bad (re-sealed) hash: refused before any data load
    rec = _lock_record(snap, panel, feats)
    rec["snapshot"]["sha256"] = "0" * 64
    _seal_lock_record(rec)
    lock = _write_lock(tmp_path, rec)
    looks = _write_looks(tmp_path, [{"lock_id": "mylock"}])
    rc = main(base + ["--window", "live", "--lock-file", str(lock),
                      "--live-looks", str(looks)])
    assert rc == 2
    assert "snapshot SHA-256 mismatch" in capsys.readouterr().err
    # lock flags on a past window are refused too (guard must not be bypassed)
    rc = main(base + ["--window-start", "2025-07-01", "--window-end", "2025-12-31",
                      "--lock-file", str(lock)])
    assert rc == 2
    capsys.readouterr()
