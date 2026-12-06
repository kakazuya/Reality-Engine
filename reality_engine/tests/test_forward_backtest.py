"""Synthetic & unit tests for T-260 forward_backtest (technicals, Stage 1-3, trading_limits)."""

from __future__ import annotations

import math
from typing import Dict, List, Tuple

import numpy as np
import pandas as pd
import pytest

from reality_engine.processing import trading_limits as tl
from reality_engine.research import forward_backtest as fb


# --------------------------------------------------------------------------- #
# 1. Classic Technicals: exact formulas & zero look-ahead
# --------------------------------------------------------------------------- #
def test_technicals_exact_formulas_and_zero_lookahead():
    n = 270
    dates = pd.bdate_range("2023-01-02", periods=n)
    # Deterministic ascending ramp with a sharp uptick on the final day
    adj_close = np.linspace(100.0, 200.0, n)
    adj_close[-1] = 220.0  # clear breakout above prior 20 sessions
    adj_high = adj_close + 2.0
    adj_low = adj_close - 2.0
    adj_vol = np.full(n, 1000.0)
    adj_vol[-20:] = 2500.0

    df = pd.DataFrame({
        "entity_id": "ENT1",
        "date": dates,
        "adj_close": adj_close,
        "adj_high": adj_high,
        "adj_low": adj_low,
        "adj_volume": adj_vol,
    })
    res = fb.compute_technicals_for_series(df)

    # NaN guards before lookback windows complete
    assert math.isnan(res.loc[250, "tech_52w_high_prox"])
    assert math.isfinite(res.loc[251, "tech_52w_high_prox"])
    assert math.isnan(res.loc[198, "tech_dist_sma200"])
    assert math.isfinite(res.loc[199, "tech_dist_sma200"])
    assert math.isnan(res.loc[48, "tech_dist_sma50"])
    assert math.isfinite(res.loc[49, "tech_dist_sma50"])
    assert math.isnan(res.loc[13, "tech_rsi_14"])
    assert math.isfinite(res.loc[14, "tech_rsi_14"])
    assert math.isnan(res.loc[13, "tech_atr_pct_14"])
    assert math.isfinite(res.loc[14, "tech_atr_pct_14"])
    assert math.isnan(res.loc[19, "tech_breakout_20d"])
    assert math.isfinite(res.loc[20, "tech_breakout_20d"])

    # Exact final-day checks
    last = n - 1
    assert res.loc[last, "tech_52w_high_prox"] == pytest.approx(220.0 / np.max(adj_close[last - 251 : last + 1]))
    assert res.loc[last, "tech_dist_sma200"] == pytest.approx(220.0 / np.mean(adj_close[last - 199 : last + 1]) - 1.0)
    assert res.loc[last, "tech_dist_sma50"] == pytest.approx(220.0 / np.mean(adj_close[last - 49 : last + 1]) - 1.0)
    # Breakout must compare t against strictly t-20..t-1 (so > 0 here, not capped at 0)
    expected_brk = 220.0 / np.max(adj_close[last - 20 : last]) - 1.0
    assert res.loc[last, "tech_breakout_20d"] == pytest.approx(expected_brk)
    assert res.loc[last, "tech_breakout_20d"] > 0.0

    # Volume ratio: 20d mean = 2500, 200d mean = (180*1000 + 20*2500)/200 = 1150
    assert res.loc[last, "tech_vol_ratio_20_200"] == pytest.approx(2500.0 / 1150.0)

    # Zero lookahead: truncating future rows leaves row t=255 identical
    df_trunc = df.iloc[:256].copy()
    res_trunc = fb.compute_technicals_for_series(df_trunc)
    for col in fb.TECH_FACTORS:
        assert res_trunc.loc[255, col] == pytest.approx(res.loc[255, col])


def test_wilder_rsi_and_atr_fallback_edge_cases():
    # Purely rising series -> RSI = 100; purely falling -> RSI = 0
    up = np.arange(10.0, 30.0)
    down = np.arange(30.0, 10.0, -1.0)
    assert fb.wilder_rsi(up, 14)[-1] == pytest.approx(100.0)
    assert fb.wilder_rsi(down, 14)[-1] == pytest.approx(0.0)

    # Hand-verified mixed 16-point RSI-14
    prices = [100, 102, 101, 103, 106, 105, 107, 108, 106, 109, 111, 110, 112, 114, 113, 115]
    deltas = np.diff(prices)
    g0 = np.mean(np.where(deltas[:14] > 0, deltas[:14], 0.0))
    l0 = np.mean(np.where(deltas[:14] < 0, -deltas[:14], 0.0))
    g1 = (g0 * 13 + max(deltas[14], 0.0)) / 14.0
    l1 = (l0 * 13 + max(-deltas[14], 0.0)) / 14.0
    expected_rsi15 = 100.0 - 100.0 / (1.0 + g1 / l1)
    got = fb.wilder_rsi(prices, 14)
    assert got[15] == pytest.approx(expected_rsi15)

    # ATR fallback without high/low uses |C[t] - C[t-1]|
    atr_pct = fb.wilder_atr_pct(prices, None, None, period=14)
    tr = np.abs(deltas)
    atr0 = np.mean(tr[:14])
    atr1 = (atr0 * 13 + tr[14]) / 14.0
    assert atr_pct[15] == pytest.approx(atr1 / prices[15])


def test_vol_ratio_prefers_adj_volume_across_splits():
    n = 210
    dates = pd.bdate_range("2024-01-01", periods=n)
    raw_vol = np.full(n, 1000.0)
    raw_vol[-20:] = 10000.0  # 10:1 split raw volume jump
    adj_vol = np.full(n, 10000.0)  # split-adjusted volume is flat
    df = pd.DataFrame({
        "entity_id": "SPLIT1",
        "date": dates,
        "adj_close": np.full(n, 50.0),
        "volume": raw_vol,
        "adj_volume": adj_vol,
    })
    res = fb.compute_technicals_for_series(df)
    assert res["tech_vol_ratio_20_200"].iloc[-1] == pytest.approx(1.0)


# --------------------------------------------------------------------------- #
# 2. Stage 1 & Stage 2: Forecast error math, splits, BH & ex-post flag
# --------------------------------------------------------------------------- #
def _make_synthetic_forward_panel() -> pd.DataFrame:
    rng = np.random.default_rng(42)
    dates = list(pd.date_range("2021-01-31", "2026-06-30", freq="ME"))
    rows = []
    sectors = ["IT", "Auto", "Pharma"]
    for dt in dates:
        for i in range(45):
            ent = f"E{i:03d}"
            ttm_rev = 1000.0 + i * 20.0
            ttm_pat = 100.0 + i * 3.0
            ttm_ocf = 110.0 + i * 2.5
            true_g = 0.05 + 0.008 * (i - 22) + rng.normal(0.0, 0.02)
            realised_pat = ttm_pat * (1.0 + true_g)
            # Model forecast tracks true_g much closer than naive TTM (which predicts ttm_pat)
            est_pat = ttm_pat * (1.0 + 0.85 * true_g + rng.normal(0.0, 0.015))
            est_rev = ttm_rev * (1.0 + 0.5 * true_g + rng.normal(0.0, 0.01))
            realised_rev = ttm_rev * (1.0 + 0.55 * true_g + rng.normal(0.0, 0.02))
            est_ocf = ttm_ocf * (1.0 + 0.4 * true_g)
            realised_ocf = ttm_ocf * (1.0 + 0.45 * true_g + rng.normal(0.0, 0.02))
            fwd_ey = 0.04 + 0.002 * i + rng.normal(0.0, 0.005)
            rows.append({
                "date": dt,
                "entity_id": ent,
                "sector": sectors[i % 3],
                "mcap": 5000.0 * (i + 1),
                "ttm_rev": ttm_rev,
                "ttm_pat": ttm_pat,
                "ttm_ocf": ttm_ocf,
                "est_rev_1y": est_rev,
                "est_pat_1y": est_pat,
                "est_ocf_1y": est_ocf,
                "est_rev_naive": ttm_rev,
                "est_pat_naive": ttm_pat,
                "est_ocf_naive": ttm_ocf,
                "est_pat_trend": ttm_pat * 1.05,
                "realised_rev_1y": realised_rev,
                "realised_pat_1y": realised_pat,
                "realised_ocf_1y": realised_ocf,
                "fwd_ey_1y": fwd_ey,
                "fwd_ocf_yield_1y": fwd_ey * 1.1,
                "roe": 0.12 + 0.002 * i,
                "ocf_yield": fwd_ey,
                "op_margin_pctile": (i % 10) / 10.0,
                "promoter_chg_4q": 0.0,
                "tech_52w_high_prox": 0.8 + 0.003 * i,
                "tech_dist_sma200": 0.05 + 0.002 * i,
                "tech_dist_sma50": 0.02,
                "tech_rsi_14": 55.0,
                "tech_atr_pct_14": 0.02,
                "tech_breakout_20d": 0.01,
                "tech_vol_ratio_20_200": 1.1,
                # Positive return relationship with fwd_ey + true surprise
                "excess_126": 0.01 * (i - 22) + rng.normal(0.0, 0.05),
                "excess_252": 0.015 * (i - 22) + rng.normal(0.0, 0.06),
            })
    return pd.DataFrame(rows)


def test_stage1_forecast_error_math_and_splits():
    panel = _make_synthetic_forward_panel()
    res = fb.run_stage1(panel, placebo_draws=5)
    acc = res["accuracy"]
    ic = res["ic"]

    assert not acc.empty
    assert not ic.empty
    # Check Prove vs Live splits exist, plus sector and size splits
    assert set(acc[acc["split_kind"] == "phase"]["split_value"]) == {"prove", "live"}
    assert set(acc[acc["split_kind"] == "size"]["split_value"]) == {"small", "mid", "large"}
    assert set(acc[acc["split_kind"] == "sector"]["split_value"]) == {"Auto", "IT", "Pharma"}

    pat_naive = acc[(acc["split_kind"] == "overall") & (acc["metric"] == "pat") & (acc["baseline_name"] == "naive_ttm")].iloc[0]
    assert pat_naive["delta_mdape"] == pytest.approx(pat_naive["baseline_mdape"] - pat_naive["model_mdape"])
    assert pat_naive["delta_mdape"] > 0.0
    assert pat_naive["paired_win_rate"] > 0.70
    assert pat_naive["model_dir_hit"] > 0.80


def test_stage2_ex_post_surprise_is_flagged_and_excluded_from_bh():
    panel = _make_synthetic_forward_panel()
    s2 = fb.run_stage2(panel, placebo_draws=5)
    overall = s2[s2["split_kind"] == "overall"]
    diag = overall[overall["is_ex_post_diagnostic"]]
    pit = overall[~overall["is_ex_post_diagnostic"]]

    assert not diag.empty
    assert "surprise_pat" in set(diag["factor"])
    # Ex-post diagnostics must NEVER enter BH promotion pool
    assert diag["bh_q"].isna().all()
    assert (~diag["bh_survive"]).all()

    # PIT factors with non-degenerate variance get BH q-values and N-draw placebo p-values
    assert pit["bh_q"].notna().all()
    non_const = pit["nw_t"].notna()
    assert non_const.any()
    assert (pit.loc[non_const, "placebo_p"] >= 1.0 / 6.0).all()
    assert pit[pit["factor"] == "fwd_ey_1y"]["bh_survive"].all()


# --------------------------------------------------------------------------- #
# 3. Stage 3: FRAMEWORK trading_limits book enforcement
# --------------------------------------------------------------------------- #
def _build_five_indices(dates: List[str], rising: bool = True) -> Dict[str, List[Tuple[str, float]]]:
    """5 benchmark indices covering 2019-2026 so choose_benchmark has 12m lookback."""
    full_dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2019-01-01", dates[-1])]
    out: Dict[str, List[Tuple[str, float]]] = {}
    for k, name in enumerate(tl.BENCHMARK_CANDIDATES):
        # Index 0 rises fastest in lookback; during test dates either rises or falls
        pairs = []
        lvl = 100.0
        for d in full_dates:
            if d < dates[0]:
                lvl *= 1.0008 if k == 0 else 1.0002
            else:
                lvl *= 1.0005 if rising else 0.9990
            pairs.append((d, lvl))
        out[name] = pairs
    return out


def test_stage3_adv_cap_penny_gate_costs_tax_and_veto():
    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2021-01-01", "2021-04-30")]
    idx_closes = _build_five_indices(dates, rising=True)

    # Build 4 stocks:
    # A: normal liquid Rs 100 stock, gains +20% (pays 0.30% cost + 15% pre-2024 STCG)
    # B: illiquid stock with ADV = Rs 1,000,000 -> capped at Rs 100,000 (10% ADV)
    # C: penny stock Rs 5 without exception -> rejected
    # D: penny stock Rs 5 WITH structural_shift=True & technical_confirm=True -> accepted
    mkt_rows = []
    for t, d in enumerate(dates):
        mkt_rows.append({"entity_id": "A", "date": d, "raw_close": 100.0, "tr_open": 100.0 * (1.0 + 0.002 * t), "tr_close": 100.0 * (1.0 + 0.002 * t), "value_inr": 50_000_000.0})
        mkt_rows.append({"entity_id": "B", "date": d, "raw_close": 50.0, "tr_open": 50.0, "tr_close": 50.0, "value_inr": 1_000_000.0})
        mkt_rows.append({"entity_id": "C", "date": d, "raw_close": 5.0, "tr_open": 5.0, "tr_close": 5.0, "value_inr": 20_000_000.0})
        mkt_rows.append({"entity_id": "D", "date": d, "raw_close": 5.0, "tr_open": 5.0, "tr_close": 5.0, "value_inr": 20_000_000.0})
        mkt_rows.append({"entity_id": "V", "date": d, "raw_close": 100.0, "tr_open": 100.0, "tr_close": 100.0, "value_inr": 20_000_000.0})
    daily_mkt = pd.DataFrame(mkt_rows)

    # Rebalance at end of Jan (needs >= 5 ADV sessions, Jan has ~21 sessions)
    sig_date = dates[20]
    signals = pd.DataFrame([
        {"date": sig_date, "entity_id": "A", "fwd_ey_1y": 0.10, "structural_shift": False, "technical_confirm": True},
        {"date": sig_date, "entity_id": "B", "fwd_ey_1y": 0.09, "structural_shift": False, "technical_confirm": True},
        {"date": sig_date, "entity_id": "C", "fwd_ey_1y": 0.08, "structural_shift": False, "technical_confirm": True},
        {"date": sig_date, "entity_id": "D", "fwd_ey_1y": 0.07, "structural_shift": True, "technical_confirm": True},
        {"date": sig_date, "entity_id": "V", "fwd_ey_1y": 0.12, "structural_shift": False, "technical_confirm": True},
    ])
    # V has a bad_quarter V1 veto within [e-5, e] -> dropped when V1 active
    vetoes = pd.DataFrame([{"entity_id": "V", "date_known": dates[18], "signal": "bad_quarter"}])

    spec = fb.BookSpec(
        name="test_book", score_cols=("fwd_ey_1y",), weights=(1.0,),
        apply_v1_veto=True, apply_v2_veto=True, top_n=2,
    )
    res = fb.run_portfolio_book(spec, signals, daily_mkt, idx_closes, phase="prove", veto_events=vetoes)
    assert res["status"] == "ok"
    assert res["vetoed_count"] == 1  # V dropped; A and B fill the 2 slots before reaching C
    assert res["penny_rejected"] == 0

    # Add a second rebalance on dates[40] dropping A so A is sold at a profit and pays STCG tax
    sig2 = pd.concat([
        signals,
        pd.DataFrame([
            {"date": dates[40], "entity_id": "B", "fwd_ey_1y": 0.11, "structural_shift": False, "technical_confirm": True},
            {"date": dates[40], "entity_id": "D", "fwd_ey_1y": 0.10, "structural_shift": True, "technical_confirm": True},
        ]),
    ], ignore_index=True)
    spec4 = fb.BookSpec(
        name="test_book4", score_cols=("fwd_ey_1y",), weights=(1.0,),
        apply_v1_veto=True, apply_v2_veto=True, top_n=4,
    )
    res4 = fb.run_portfolio_book(spec4, sig2, daily_mkt, idx_closes, phase="prove", veto_events=vetoes)
    assert res4["vetoed_count"] == 1
    assert res4["penny_rejected"] == 1
    assert res4["penny_exception_count"] >= 1
    assert res4["adv_capped_count"] >= 1  # B desired 250k > 10% of 1M = 100k
    assert res4["costs_inr"] > 0.0
    assert res4["taxes_inr"] > 0.0  # A realised STCG when rotated out on dates[41]
    assert res4["final_alloc_inr"] > res4["initial_alloc_inr"]


def test_stage1_stage2_forward_panel_aliases():
    """Verify exact forward_panel.parquet aliases (fwd_1y_*, ret_ex_6m/12m) map cleanly."""
    panel = _make_synthetic_forward_panel().rename(columns={
        "realised_rev_1y": "fwd_1y_rev",
        "realised_pat_1y": "fwd_1y_pat",
        "realised_ocf_1y": "fwd_1y_ocf",
        "excess_126": "ret_ex_6m",
        "excess_252": "ret_ex_12m",
    })
    s1 = fb.run_stage1(panel, placebo_draws=3)
    s2 = fb.run_stage2(panel, placebo_draws=3)
    assert not s1["ic"].empty
    assert not s1["accuracy"].empty
    assert not s2.empty
    assert {"excess_126", "excess_252"}.issubset(set(s2["target"]))


def test_stage3_strategy_8pct_kill_and_portfolio_breach():
    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2021-01-01", "2021-04-30")]
    idx_rising = _build_five_indices(dates, rising=True)

    # Stock crashes -15% on day 30 -> triggers >8% strategy DD kill at EOD day 30, liquidates day 31;
    # then rebounds to 120 on day 32+ so NAV staying flat proves actual liquidation & no re-entry!
    mkt_rows = []
    for t, d in enumerate(dates):
        if t < 30:
            px = 100.0
        elif t <= 31:
            px = 85.0
        else:
            px = 120.0
        mkt_rows.append({"entity_id": "CRASH", "date": d, "raw_close": px, "tr_open": px, "tr_close": px, "value_inr": 100_000_000.0})
    daily_mkt = pd.DataFrame(mkt_rows)
    signals = pd.DataFrame([
        {"date": dates[10], "entity_id": "CRASH", "fwd_ey_1y": 0.10, "structural_shift": False, "technical_confirm": True},
        {"date": dates[40], "entity_id": "CRASH", "fwd_ey_1y": 0.10, "structural_shift": False, "technical_confirm": True},
    ])
    spec = fb.BookSpec(name="crash_test", score_cols=("fwd_ey_1y",), weights=(1.0,), top_n=1)
    res = fb.run_portfolio_book(spec, signals, daily_mkt, idx_rising, phase="prove")

    assert res["strategy_killed_flag"] is True
    assert res["kill_date"] == dates[30]
    assert res["kill_reason"] == "strategy_dd_gt_8pct"
    assert res["trades"] == 2  # buy on day 11 + kill-sell on day 31
    assert res["costs_inr"] > 0.0
    assert res["nav_series"][-1] == pytest.approx(res["nav_series"][31])

    # strict_limits=True must reject allocation > 10%
    with pytest.raises(ValueError, match="allocation_fraction"):
        fb.run_portfolio_book(spec, signals, daily_mkt, idx_rising, phase="prove", allocation_fraction=0.80)

    # Test 5% vs 8% portfolio breach using strict_limits=False (0.80 * 7.5% = 6.0% portfolio DD)
    mkt_rows3 = []
    for t, d in enumerate(dates):
        px = 100.0 if t < 30 else 92.5  # -7.5% strategy DD (NOT >8% kill), but 0.80 alloc * 7.5% = -6.0% port DD (>5%, <8%)
        mkt_rows3.append({"entity_id": "DROP75", "date": d, "raw_close": px, "tr_open": px, "tr_close": px, "value_inr": 200_000_000.0})
    daily_mkt3 = pd.DataFrame(mkt_rows3)
    sig3 = pd.DataFrame([{"date": dates[10], "entity_id": "DROP75", "fwd_ey_1y": 0.10, "structural_shift": False, "technical_confirm": True}])

    res_rising = fb.run_portfolio_book(
        spec, sig3, daily_mkt3, idx_rising, phase="prove", allocation_fraction=0.80, strict_limits=False,
    )
    assert res_rising["kill_reason"] == "portfolio_breach"
    assert res_rising["portfolio_breach_flag"] is True

    idx_falling = _build_five_indices(dates, rising=False)
    res_falling = fb.run_portfolio_book(
        spec, sig3, daily_mkt3, idx_falling, phase="prove", allocation_fraction=0.80, strict_limits=False,
    )
    assert res_falling["kill_date"] is None
    assert res_falling["portfolio_breach_flag"] is False


def test_stage3_v2_window_ltcg_loss_netting_and_onesided_bh():
    # Cover > 365 days across post-Jul-2024 regime so LTCG (12.5% above 1.25L exempt) and V2 edges run
    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2024-01-01", "2025-06-30")]
    idx_closes = _build_five_indices(dates, rising=True)
    mkt_rows = []
    for t, d in enumerate(dates):
        mkt_rows.append({"entity_id": "WIN", "date": d, "raw_close": 100.0, "tr_open": 100.0 * (1.0015 ** t), "tr_close": 100.0 * (1.0015 ** t), "value_inr": 100_000_000.0})
        mkt_rows.append({"entity_id": "LOSER", "date": d, "raw_close": 100.0, "tr_open": 100.0 * (0.9998 ** t), "tr_close": 100.0 * (0.9998 ** t), "value_inr": 100_000_000.0})
        mkt_rows.append({"entity_id": "SPIKE_IN", "date": d, "raw_close": 100.0, "tr_open": 100.0, "tr_close": 100.0, "value_inr": 100_000_000.0})
        mkt_rows.append({"entity_id": "SPIKE_OLD", "date": d, "raw_close": 100.0, "tr_open": 100.0, "tr_close": 100.0, "value_inr": 100_000_000.0})
    daily_mkt = pd.DataFrame(mkt_rows)

    s_date = dates[25]
    sig = pd.DataFrame([
        {"date": s_date, "entity_id": "SPIKE_IN", "fwd_ey_1y": 0.15, "structural_shift": False, "technical_confirm": True},
        {"date": s_date, "entity_id": "SPIKE_OLD", "fwd_ey_1y": 0.14, "structural_shift": False, "technical_confirm": True},
        {"date": s_date, "entity_id": "WIN", "fwd_ey_1y": 0.12, "structural_shift": False, "technical_confirm": True},
        {"date": s_date, "entity_id": "LOSER", "fwd_ey_1y": 0.02, "structural_shift": False, "technical_confirm": True},
    ])
    # SPIKE_IN has volume_spike_up at s_date - 20 (inside [e-20, e] -> vetoed);
    # SPIKE_OLD has volume_spike_up at s_date - 21 (outside window -> NOT vetoed)
    vetoes = pd.DataFrame([
        {"entity_id": "SPIKE_IN", "date_known": dates[5], "signal": "volume_spike_up"},
        {"entity_id": "SPIKE_OLD", "date_known": dates[4], "signal": "volume_spike_up"},
    ])
    books = [
        fb.BookSpec(name="winners_v2", score_cols=("fwd_ey_1y",), weights=(1.0,), apply_v2_veto=True, top_n=2),
        fb.BookSpec(name="underperformer", score_cols=("fwd_ey_1y",), weights=(-1.0,), top_n=1),
    ]
    comp = fb.run_stage3_comparison(books, sig, daily_mkt, idx_closes, veto_events=vetoes, phases=("prove",))
    assert len(comp) == 2
    assert set(comp["n_trials"]) == {2}
    w_row = comp[comp["book"] == "winners_v2"].iloc[0]
    u_row = comp[comp["book"] == "underperformer"].iloc[0]
    assert w_row["vetoed_count"] == 1  # SPIKE_IN vetoed, SPIKE_OLD not vetoed
    assert u_row["excess_cagr"] < 0.0
    assert bool(u_row["bh_survive"]) is False  # underperformer must never survive BH
    assert comp["deflated_sharpe"].notna().all()
    assert comp["bh_q"].notna().all()


def test_duckdb_loaders_and_split_gap_flag(tmp_path):
    import duckdb

    db_path = tmp_path / "mini.duckdb"
    con = duckdb.connect(str(db_path))
    try:
        dates = pd.bdate_range("2019-01-01", "2021-06-30")
        px_rows = []
        idx_rows = []
        for t, dt in enumerate(dates):
            d_str = dt.strftime("%Y-%m-%d")
            px_rows.append(("NSE", "E1", dt.date(), "INE001", "SYM1", 100.0, 101.0, 99.0, 100.0 + t * 0.1, 1000, 1000.0, 50_000_000.0, 1.0, 100.0 + t * 0.1, 100.0 + t * 0.1))
            for idx_name in tl.BENCHMARK_CANDIDATES:
                idx_rows.append((idx_name, d_str, 1000.0 + t * 0.5))
        con.execute("CREATE TABLE px_daily (exch VARCHAR, entity_id VARCHAR, date DATE, isin VARCHAR, symbol VARCHAR, close DOUBLE, adj_high DOUBLE, adj_low DOUBLE, adj_close DOUBLE, volume BIGINT, adj_volume DOUBLE, value_inr DOUBLE, cum_div_factor DOUBLE, adj_open DOUBLE, tr_close DOUBLE)")
        con.executemany("INSERT INTO px_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", px_rows)
        con.execute("CREATE TABLE index_tri (index_name VARCHAR, date VARCHAR, tri DOUBLE)")
        con.executemany("INSERT INTO index_tri VALUES (?,?,?)", idx_rows)
        con.execute("CREATE TABLE adj_factor (entity_id VARCHAR, ex_date TIMESTAMP, kind VARCHAR, price_factor DOUBLE)")
        con.execute("INSERT INTO adj_factor VALUES ('E1', TIMESTAMP '2021-05-15 00:00:00', 'split', 0.5)")
        con.execute("CREATE TABLE results_key (trading_isin VARCHAR, period_end DATE, known_at_utc VARCHAR)")
        con.execute("INSERT INTO results_key VALUES ('INE001', DATE '2021-03-31', '2021-05-01T10:00:00Z')")

        idx_loaded = fb.load_index_closes_from_duckdb(con, start="2019-01-01", end="2021-06-30")
        assert len(idx_loaded["NIFTY SMALLCAP 250"]) == len(dates)

        mkt_loaded = fb.load_daily_market_from_duckdb(con, ["E1"], start="2020-11-01", end="2021-06-30")
        assert not mkt_loaded.empty
        assert set(mkt_loaded["entity_id"]) == {"E1"}

        panel = pd.DataFrame([
            {"entity_id": "E1", "date": "2021-04-30"},  # before 2021-05-15 split -> False
            {"entity_id": "E1", "date": "2021-05-31"},  # after 2021-05-15 split -> True
        ])
        flags = fb.flag_split_between_filing_and_rebal(con, panel)
        assert list(flags) == [False, True]
    finally:
        con.close()


def test_b5_switch_back_does_not_double_count_intermediate_returns():
    # Index 0 rises faster in 2020 (chosen Jan 2021), Index 1 beats in Feb 2021 (chosen Feb),
    # then Index 0 is re-chosen in Mar 2021; daily return on switch day must be 1 day, not 1 month.
    full_dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2019-01-01", "2021-03-31")]
    idx: Dict[str, List[Tuple[str, float]]] = {}
    for k, name in enumerate(tl.BENCHMARK_CANDIDATES):
        lvl = 100.0
        pairs = []
        for d in full_dates:
            if d < "2021-01-01":
                lvl *= 1.0010 if k == 0 else 1.0005
            elif d < "2021-02-01":
                lvl *= 0.9980 if k == 0 else 1.0050  # index 1 surges in Jan -> picked for Feb
            elif d < "2021-03-01":
                lvl *= 1.0060 if k == 0 else 0.9950  # index 0 surges in Feb -> picked again for Mar
            else:
                lvl *= 1.0010
            pairs.append((d, lvl))
        idx[name] = pairs
    days = [d for d in full_dates if d >= "2021-01-01"]
    gross, names, meta = fb._build_b5_daily_series(days, idx)
    assert names[0] == tl.BENCHMARK_CANDIDATES[0]
    assert tl.BENCHMARK_CANDIDATES[1] in names
    assert names[-1] == tl.BENCHMARK_CANDIDATES[0]
    # Maximum single-day gross return must stay under 2% (never a multi-month jump)
    daily_rets = [gross[i] / gross[i - 1] - 1.0 for i in range(1, len(gross))]
    assert max(daily_rets) < 0.02


# --------------------------------------------------------------------------- #
# 4. T-260 v2: Financial/Non-Financial OCF slice, Vol-Scaling, Trailing Stops
# --------------------------------------------------------------------------- #
def test_v1_fallback_and_v2_column_normalization():
    # v1-like panel without v2 flags (Financial Services inferred from sector)
    v1 = _make_synthetic_forward_panel().iloc[:90].copy()
    v1.loc[v1.index[:10], "sector"] = "Financial Services"
    prep_v1 = fb.prepare_forward_panel(v1)
    assert prep_v1["is_financial"].dtype == bool
    assert int(prep_v1["is_financial"].sum()) == 10
    assert bool((~prep_v1["is_exceptional_heavy"]).all())
    assert bool((~prep_v1["split_between_filing_and_date"]).all())
    assert "earnings_yield_recurring" not in prep_v1.columns

    # v2 panel with explicit flags & ttm_pat_recurring -> derives earnings_yield_recurring
    v2 = v1.copy()
    v2["is_financial"] = False
    v2.loc[v2.index[:5], "is_financial"] = True
    v2["is_exceptional_heavy"] = False
    v2.loc[v2.index[5:8], "is_exceptional_heavy"] = True
    v2["split_between_filing_and_date"] = False
    v2.loc[v2.index[8:10], "split_between_filing_and_date"] = True
    v2["ttm_pat_recurring"] = v2["ttm_pat"] * 0.9
    prep_v2 = fb.prepare_forward_panel(v2)
    assert int(prep_v2["is_financial"].sum()) == 5
    assert int(prep_v2["is_exceptional_heavy"].sum()) == 3
    assert int(prep_v2["split_between_filing_and_date"].sum()) == 2
    assert "earnings_yield_recurring" in prep_v2.columns
    assert prep_v2["earnings_yield_recurring"].iloc[0] == pytest.approx(
        v2["ttm_pat_recurring"].iloc[0] / v2["mcap"].iloc[0]
    )


def test_stage2_financial_vs_non_financial_ocf_slice():
    rng = np.random.default_rng(123)
    dates = list(pd.date_range("2021-01-31", "2026-06-30", freq="ME"))
    rows = []
    for dt in dates:
        for i in range(40):
            is_fin = i >= 25  # 15 financials, 25 non-financials per month
            if not is_fin:
                sig = (i - 12.0) / 12.0
                ocf_y = 0.08 + 0.04 * sig + rng.normal(0.0, 0.005)
                ex_6 = 0.05 * sig + rng.normal(0.0, 0.015)
            else:
                sig = ((i - 25) - 7.0) / 7.0
                # Financial OCF is inverted relative to returns inside the same return range
                ocf_y = 0.08 - 0.06 * sig + rng.normal(0.0, 0.005)
                ex_6 = 0.05 * sig + rng.normal(0.0, 0.015)
            rows.append({
                "date": dt,
                "entity_id": f"E{i:02d}",
                "sector": "Financial Services" if is_fin else "Industrials",
                "is_financial": is_fin,
                "mcap": 10_000.0 * (i + 1),
                "ttm_pat": 100.0 + i,
                "ttm_pat_recurring": 95.0 + i,
                "fwd_ey_1y": 0.05 + 0.01 * sig,
                "earnings_yield": 0.05 + 0.01 * sig,
                "ocf_yield": ocf_y,
                "fwd_ocf_yield_1y": ocf_y * 1.05,
                "excess_126": ex_6,
                "excess_252": ex_6 * 1.3,
            })
    panel = pd.DataFrame(rows)
    s2 = fb.run_stage2(panel, placebo_draws=3)

    all_ocf = s2[(s2["split_kind"] == "overall") & (s2["split_value"] == "all") & (s2["factor"] == "ocf_yield") & (s2["target"] == "excess_126")].iloc[0]
    nf_ocf = s2[(s2["split_kind"] == "financial_slice") & (s2["split_value"] == "non_financial") & (s2["factor"] == "ocf_yield") & (s2["target"] == "excess_126")].iloc[0]
    fin_ocf = s2[(s2["split_kind"] == "financial_slice") & (s2["split_value"] == "financial") & (s2["factor"] == "ocf_yield") & (s2["target"] == "excess_126")].iloc[0]

    assert nf_ocf["mean_ic"] > all_ocf["mean_ic"]
    assert nf_ocf["mean_ic"] > 0.5
    assert fin_ocf["mean_ic"] < 0.0
    assert bool(nf_ocf["bh_survive"]) is True
    # earnings_yield_recurring optional v2 factor should also be evaluated when present
    assert "earnings_yield_recurring" in set(s2["factor"])


def test_stage3_v2_cleanliness_and_financial_ocf_exclusion():
    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2021-01-01", "2021-03-31")]
    idx_closes = _build_five_indices(dates, rising=True)

    mkt_rows = []
    for t, d in enumerate(dates):
        for ent, gain in (("BAD_SPLIT", 0.0), ("BAD_EXC", 0.0), ("FIN_A", 0.0), ("CLEAN_NF", 0.002)):
            px = 100.0 * (1.0 + gain * t)
            mkt_rows.append({"entity_id": ent, "date": d, "raw_close": px, "tr_open": px, "tr_close": px, "value_inr": 50_000_000.0})
    daily_mkt = pd.DataFrame(mkt_rows)

    sig_date = dates[20]
    signals = pd.DataFrame([
        # Highest raw scores, but flagged dirty -> must be excluded
        {"date": sig_date, "entity_id": "BAD_SPLIT", "is_financial": False, "split_between_filing_and_date": True, "is_exceptional_heavy": False, "tech_52w_high_prox": 0.99, "earnings_yield": 0.25, "ocf_yield": 0.30},
        {"date": sig_date, "entity_id": "BAD_EXC", "is_financial": False, "split_between_filing_and_date": False, "is_exceptional_heavy": True, "tech_52w_high_prox": 0.98, "earnings_yield": 0.24, "ocf_yield": 0.28},
        # Financial stock has huge bogus OCF=9.99, low tech & EY -> OCF masked, CLEAN_NF wins
        {"date": sig_date, "entity_id": "FIN_A", "is_financial": True, "split_between_filing_and_date": False, "is_exceptional_heavy": False, "tech_52w_high_prox": 0.50, "earnings_yield": 0.02, "ocf_yield": 9.99},
        {"date": sig_date, "entity_id": "CLEAN_NF", "is_financial": False, "split_between_filing_and_date": False, "is_exceptional_heavy": False, "tech_52w_high_prox": 0.90, "earnings_yield": 0.12, "ocf_yield": 0.14},
    ])
    spec = fb.BookSpec(
        name="clean_fin_test",
        score_cols=("tech_52w_high_prox", "earnings_yield", "ocf_yield"),
        weights=(1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0),
        exclude_financial_ocf=True,
        exclude_split_gap=True,
        exclude_exceptional_heavy=True,
        top_n=1,
    )
    res = fb.run_portfolio_book(spec, signals, daily_mkt, idx_closes, phase="prove")
    assert res["clean_excluded_count"] == 2
    # Only CLEAN_NF could gain +0.2%/day; if FIN_A or BAD_* had entered, return would be <= 0
    assert res["final_alloc_inr"] > res["initial_alloc_inr"]


def test_stage3_vol_scaled_cash_weights_and_causality():
    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2021-01-01", "2021-04-30")]
    idx_closes = _build_five_indices(dates, rising=True)

    # Oscillating +/- 2% daily returns over [0..25] -> ~31.7% annualized vol -> 0.08 / ~0.317 ~ 0.252 gross weight
    mkt_rows_base = []
    mkt_rows_fut = []
    px = 100.0
    s_idx = 25
    for t, d in enumerate(dates):
        if t > 0 and t <= s_idx:
            px *= 1.02 if (t % 2 == 0) else 0.98
        elif t > s_idx:
            px *= 0.995  # gentle post-entry drift for base
        mkt_rows_base.append({"entity_id": "VOL1", "date": d, "raw_close": px, "tr_open": px, "tr_close": px, "value_inr": 100_000_000.0})

        # Future-mutated copy: identical up to s_date (t <= 25), wild +/-15% swings on t >= 26
        px_f = px
        if t > s_idx:
            px_f = mkt_rows_base[s_idx]["tr_close"] * (1.15 if t % 2 == 0 else 0.85)
        mkt_rows_fut.append({"entity_id": "VOL1", "date": d, "raw_close": px_f, "tr_open": px_f, "tr_close": px_f, "value_inr": 100_000_000.0})

    daily_base = pd.DataFrame(mkt_rows_base)
    daily_fut = pd.DataFrame(mkt_rows_fut)
    signals = pd.DataFrame([
        {"date": dates[s_idx], "entity_id": "VOL1", "tech_52w_high_prox": 0.95, "tech_dist_sma200": 0.10, "structural_shift": False, "technical_confirm": True},
    ])

    # Compute expected causal trailing 20d vol strictly on [t-20 .. t-1] relative to exec_day = dates[26]
    closes_sig = [mkt_rows_base[k]["tr_close"] for k in range(s_idx - 20, s_idx + 1)]
    rets_20 = [closes_sig[i] / closes_sig[i - 1] - 1.0 for i in range(1, len(closes_sig))]
    expected_ann_vol = float(np.std(rets_20, ddof=1) * math.sqrt(252.0))
    expected_gw = min(1.0, 0.08 / expected_ann_vol)

    spec_vs = fb.BookSpec(
        name="vs_test",
        score_cols=("tech_52w_high_prox", "tech_dist_sma200"),
        weights=(0.5, 0.5),
        target_ann_vol=0.08,
        vol_lookback_days=20,
        top_n=1,
    )
    res_base = fb.run_portfolio_book(spec_vs, signals, daily_base, idx_closes, phase="prove")
    res_fut = fb.run_portfolio_book(spec_vs, signals, daily_fut, idx_closes, phase="prove")

    assert res_base["avg_gross_weight"] == pytest.approx(expected_gw, rel=1e-6)
    assert res_base["avg_gross_weight"] < 0.35
    # Exact causality: mutating prices at t >= exec_day cannot change rebalance gross weight
    assert res_fut["avg_gross_weight"] == pytest.approx(res_base["avg_gross_weight"], rel=1e-12)
    # Vol-scaled book holds ~75% cash so -15% drop in equity stays under 8% strategy kill, unlike unscaled
    spec_unscaled = fb.BookSpec(name="unscaled", score_cols=("tech_52w_high_prox",), weights=(1.0,), top_n=1)
    res_unscaled = fb.run_portfolio_book(spec_unscaled, signals, daily_fut, idx_closes, phase="prove")
    assert res_unscaled["strategy_killed_flag"] is True
    assert res_fut["strategy_killed_flag"] is False


def test_stage3_trailing_stop_stays_in_cash_until_rebalance():
    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2021-01-01", "2021-04-30")]
    idx_closes = _build_five_indices(dates, rising=True)

    # Timeline:
    # t=20: signal; t=21: buy STOP_S at 100.0
    # t=25: peak at 105.0 (unrealized +5% so portfolio DD from peak stays < 8% when we drop -8% from 105 -> ~96.0)
    #Wait: if peak=105 and drop to 96.0 (-8.57% from peak), at t=26 EOD stop triggers;
    # at t=27 open sells at 96.0; then t=28..t=40 rebounds to 140.0 -> NAV must stay FLAT in cash until t=41 rebalance!
    mkt_rows = []
    for t, d in enumerate(dates):
        if t <= 21:
            px = 100.0
        elif t <= 25:
            px = 105.0
        elif t <= 27:
            px = 96.0  # -8.57% from 105 peak (> 8% trailing stop), but NAV DD ~8.57% -> wait: avoid 8% book kill using 2 stocks!
        else:
            px = 140.0
        mkt_rows.append({"entity_id": "STOP_S", "date": d, "raw_close": px, "tr_open": px, "tr_close": px, "adj_close": px, "adj_high": px + 0.5, "adj_low": px - 0.5, "value_inr": 100_000_000.0})
        # Steady flat stock keeps portfolio drawdown well below 8% strategy kill (~4.3% max DD)
        mkt_rows.append({"entity_id": "STEADY", "date": d, "raw_close": 100.0, "tr_open": 100.0, "tr_close": 100.0, "adj_close": 100.0, "adj_high": 100.5, "adj_low": 99.5, "value_inr": 100_000_000.0})
    daily_mkt = pd.DataFrame(mkt_rows)

    signals = pd.DataFrame([
        {"date": dates[20], "entity_id": "STOP_S", "tech_52w_high_prox": 0.99, "structural_shift": False, "technical_confirm": True},
        {"date": dates[20], "entity_id": "STEADY", "tech_52w_high_prox": 0.95, "structural_shift": False, "technical_confirm": True},
        {"date": dates[40], "entity_id": "STOP_S", "tech_52w_high_prox": 0.99, "structural_shift": False, "technical_confirm": True},
        {"date": dates[40], "entity_id": "STEADY", "tech_52w_high_prox": 0.95, "structural_shift": False, "technical_confirm": True},
    ])
    spec = fb.BookSpec(
        name="stop_test",
        score_cols=("tech_52w_high_prox",),
        weights=(1.0,),
        trailing_stop_pct=0.08,
        trailing_stop_atr_mult=2.5,
        top_n=2,
    )
    res = fb.run_portfolio_book(spec, signals, daily_mkt, idx_closes, phase="prove")
    assert res["strategy_killed_flag"] is False
    assert res["stopped_out_count"] == 1
    # Sold at t=27 open; from t=27 through t=40 (before t=41 rebalance), even though STOP_S jumped 96->140,
    # STOP_S cash stayed in cash so NAV remained completely flat across t=27..40
    navs = res["nav_series"]
    for t_check in range(28, 41):
        assert navs[t_check] == pytest.approx(navs[27], rel=1e-9)
    # Rebalanced at t=41 open into STOP_S + STEADY (NAV stays valid and positive)
    assert res["trades"] >= 4

    # Verify tighter 2.5 * ATR_14 branch: with tight H-L=1.0 (~1% ATR -> 2.5% stop), a -5% drop triggers stop (< 8%)
    mkt_atr = []
    for t, d in enumerate(dates):
        if t <= 21:
            px = 100.0
        elif t <= 25:
            px = 104.0
        else:
            px = 98.8  # -5.0% from 104 peak (< 8%, > 2.5 * ~1% ATR)
        mkt_atr.append({"entity_id": "ATR_S", "date": d, "raw_close": px, "tr_open": px, "tr_close": px, "adj_close": px, "adj_high": px + 0.2, "adj_low": px - 0.2, "value_inr": 100_000_000.0})
        mkt_atr.append({"entity_id": "STEADY", "date": d, "raw_close": 100.0, "tr_open": 100.0, "tr_close": 100.0, "adj_close": 100.0, "adj_high": 100.2, "adj_low": 99.8, "value_inr": 100_000_000.0})
    sig_atr = pd.DataFrame([
        {"date": dates[20], "entity_id": "ATR_S", "tech_52w_high_prox": 0.99, "structural_shift": False, "technical_confirm": True},
        {"date": dates[20], "entity_id": "STEADY", "tech_52w_high_prox": 0.95, "structural_shift": False, "technical_confirm": True},
    ])
    res_atr = fb.run_portfolio_book(spec, sig_atr, pd.DataFrame(mkt_atr), idx_closes, phase="prove")
    assert res_atr["stopped_out_count"] == 1


def test_stage3_v2_books_honest_n_trials():
    assert len(fb.V1_BOOKS) == 6
    assert len(fb.V2_BOOKS) == 4
    assert len(fb.V3_BOOKS) == 4
    assert len(fb.DEFAULT_BOOKS) == 14
    for b in fb.V3_BOOKS:
        assert b.target_ann_vol == pytest.approx(0.065)
        assert b.apply_reg30_veto is True
        assert b.regime_gate is True
        assert b.regime_bear_scale == pytest.approx(0.50)

    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2021-01-01", "2021-04-30")]
    idx_closes = _build_five_indices(dates, rising=True)
    mkt_rows = []
    for t, d in enumerate(dates):
        for i in range(5):
            px = 100.0 * (1.0 + 0.001 * i * t / 10.0)
            mkt_rows.append({"entity_id": f"E{i}", "date": d, "raw_close": px, "tr_open": px, "tr_close": px, "value_inr": 50_000_000.0})
    daily_mkt = pd.DataFrame(mkt_rows)
    signals = pd.DataFrame([
        {
            "date": dates[25],
            "entity_id": f"E{i}",
            "is_financial": i == 0,
            "is_exceptional_heavy": False,
            "split_between_filing_and_date": False,
            "tech_52w_high_prox": 0.85 + 0.02 * i,
            "tech_dist_sma200": 0.02 * (i + 1),
            "earnings_yield": 0.05 + 0.01 * i,
            "earnings_yield_recurring": 0.048 + 0.01 * i,
            "ocf_yield": 0.06 + 0.01 * i,
            "fwd_ocf_yield_1y": 0.065 + 0.01 * i,
            "fwd_ey_1y": 0.06 + 0.01 * i,
            "op_margin_pctile": 0.5 + 0.05 * i,
        }
        for i in range(5)
    ])
    comp = fb.run_stage3_comparison(fb.DEFAULT_BOOKS, signals, daily_mkt, idx_closes, phases=("prove",))
    assert len(comp) == 14
    assert set(comp["n_trials"]) == {14}
    assert set(b.name for b in fb.V2_BOOKS).issubset(set(comp["book"]))
    assert set(b.name for b in fb.V3_BOOKS).issubset(set(comp["book"]))


# --------------------------------------------------------------------------- #
# 5. T-260 v3: Reg-30 Vetoes, Causal NIFTY500 SMA200 Regime Gate, 6.5% Vol, Audit
# --------------------------------------------------------------------------- #
def test_stage3_reg30_vetoes_and_cli_integration(tmp_path, monkeypatch):
    import duckdb

    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2021-01-01", "2021-04-30")]
    idx_closes = _build_five_indices(dates, rising=True)

    mkt_rows = []
    for t, d in enumerate(dates):
        for ent, gain in (("R_ENT", 0.0), ("R_ISIN", 0.0), ("R_FALSE", 0.002), ("CLEAN", 0.003)):
            px = 100.0 * (1.0 + gain * t)
            mkt_rows.append({
                "entity_id": ent, "date": d, "raw_close": px,
                "tr_open": px, "tr_close": px, "value_inr": 50_000_000.0,
            })
    daily_mkt = pd.DataFrame(mkt_rows)

    sig_date = dates[20]
    signals = pd.DataFrame([
        {"date": sig_date, "entity_id": "R_ENT", "isin": "INE0001", "tech_52w_high_prox": 0.99, "structural_shift": False, "technical_confirm": True},
        {"date": sig_date, "entity_id": "R_ISIN", "isin": "INE0002", "tech_52w_high_prox": 0.98, "structural_shift": False, "technical_confirm": True},
        {"date": sig_date, "entity_id": "R_FALSE", "isin": "INE0003", "tech_52w_high_prox": 0.95, "structural_shift": False, "technical_confirm": True},
        {"date": sig_date, "entity_id": "CLEAN", "isin": "INE0004", "tech_52w_high_prox": 0.90, "structural_shift": False, "technical_confirm": True},
    ])
    reg30 = pd.DataFrame([
        {"entity_id": "R_ENT", "isin": "INE0001", "date": sig_date, "veto_default_distress": True, "veto_demerger_break": False, "veto_regulatory_tax": False, "veto_any_reg30": True},
        {"entity_id": "OTHER_ID", "isin": "INE0002", "date": sig_date, "veto_default_distress": False, "veto_demerger_break": True, "veto_regulatory_tax": False, "veto_any_reg30": True},
        {"entity_id": "R_FALSE", "isin": "INE0003", "date": sig_date, "veto_default_distress": False, "veto_demerger_break": False, "veto_regulatory_tax": False, "veto_any_reg30": False},
    ])

    spec_on = fb.BookSpec(name="reg30_on", score_cols=("tech_52w_high_prox",), weights=(1.0,), apply_reg30_veto=True, top_n=4)
    spec_off = fb.BookSpec(name="reg30_off", score_cols=("tech_52w_high_prox",), weights=(1.0,), apply_reg30_veto=False, top_n=4)
    res_on = fb.run_portfolio_book(spec_on, signals, daily_mkt, idx_closes, phase="prove", reg30_vetoes=reg30)
    res_off = fb.run_portfolio_book(spec_off, signals, daily_mkt, idx_closes, phase="prove", reg30_vetoes=reg30)
    assert res_on["reg30_vetoed_count"] == 2  # R_ENT by entity_id + R_ISIN by isin
    assert res_off["reg30_vetoed_count"] == 0
    assert res_on["final_alloc_inr"] > res_off["final_alloc_inr"]  # dropped flat R_ENT & R_ISIN

    # End-to-end CLI smoke test with --reg30-vetoes and --books v3 (plus missing path auto-disable)
    db_path = tmp_path / "mini.duckdb"
    con = duckdb.connect(str(db_path))
    try:
        full_dates = pd.bdate_range("2019-01-01", dates[-1])
        px_rows = []
        idx_rows = []
        for t, dt in enumerate(full_dates):
            d_str = dt.strftime("%Y-%m-%d")
            if d_str >= "2020-11-01":
                for ent, isin_c, gain in (("R_ENT", "INE0001", 0.0), ("R_ISIN", "INE0002", 0.0), ("R_FALSE", "INE0003", 0.002), ("CLEAN", "INE0004", 0.003)):
                    px = 100.0 * (1.0 + gain * (t % 50) / 10.0)
                    px_rows.append(("NSE", ent, dt.date(), isin_c, ent, px, px + 0.5, px - 0.5, px, 1000, 1000.0, 50_000_000.0, 1.0, px, px))
            for idx_name in (*tl.BENCHMARK_CANDIDATES, fb.BENCHMARK):
                idx_rows.append((idx_name, d_str, 1000.0 + t * 0.5))
        con.execute("CREATE TABLE px_daily (exch VARCHAR, entity_id VARCHAR, date DATE, isin VARCHAR, symbol VARCHAR, close DOUBLE, adj_high DOUBLE, adj_low DOUBLE, adj_close DOUBLE, volume BIGINT, adj_volume DOUBLE, value_inr DOUBLE, cum_div_factor DOUBLE, adj_open DOUBLE, tr_close DOUBLE)")
        con.executemany("INSERT INTO px_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", px_rows)
        con.execute("CREATE TABLE index_tri (index_name VARCHAR, date VARCHAR, tri DOUBLE)")
        con.executemany("INSERT INTO index_tri VALUES (?,?,?)", idx_rows)
        con.execute("CREATE TABLE adj_factor (entity_id VARCHAR, ex_date TIMESTAMP, kind VARCHAR, price_factor DOUBLE)")
        con.execute("CREATE TABLE results_key (trading_isin VARCHAR, period_end DATE, known_at_utc VARCHAR)")

        idx_loaded = fb.load_index_closes_from_duckdb(con, start="2019-01-01", end=dates[-1])
        assert len(idx_loaded[fb.BENCHMARK]) == len(full_dates)
    finally:
        con.close()

    panel_df = pd.DataFrame([
        {
            "date": sig_date, "entity_id": ent, "isin": isin_c, "is_financial": False,
            "is_exceptional_heavy": False, "split_between_filing_and_date": False,
            "tech_52w_high_prox": sc, "tech_dist_sma200": 0.05, "tech_dist_sma50": 0.02,
            "tech_rsi_14": 55.0, "tech_atr_pct_14": 0.015, "tech_breakout_20d": 0.01, "tech_vol_ratio_20_200": 1.1,
            "earnings_yield_recurring": 0.08, "fwd_ocf_yield_1y": 0.09, "fwd_ey_1y": 0.08,
        }
        for ent, isin_c, sc in (("R_ENT", "INE0001", 0.99), ("R_ISIN", "INE0002", 0.98), ("R_FALSE", "INE0003", 0.95), ("CLEAN", "INE0004", 0.90))
    ])
    panel_p = tmp_path / "forward_panel.parquet"
    reg30_p = tmp_path / "bse_reg30_vetoes.parquet"
    out_on = tmp_path / "out_on"
    out_absent = tmp_path / "out_absent"
    panel_df.to_parquet(panel_p, index=False)
    reg30.to_parquet(reg30_p, index=False)
    monkeypatch.setattr(
        fb,
        "build_t235_vetoes_from_duckdb",
        lambda *a, **kw: pd.DataFrame(columns=["entity_id", "date_known", "signal"]),
    )

    rc = fb.main([
        "--snapshot", str(db_path), "--panel", str(panel_p),
        "--reg30-vetoes", str(reg30_p), "--out", str(out_on),
        "--stage3-only", "--books", "v3", "--placebo-draws", "0",
    ])
    assert rc == 0
    s3_csv = pd.read_csv(out_on / "stage3_books.csv")
    assert set(s3_csv["book"]) == {b.name for b in fb.V3_BOOKS}
    assert set(s3_csv["n_trials"]) == {4}
    assert (s3_csv["reg30_vetoed_count"] == 2).all()

    # Absent --reg30-vetoes path auto-disables cleanly without raising
    rc2 = fb.main([
        "--snapshot", str(db_path), "--panel", str(panel_p),
        "--reg30-vetoes", str(tmp_path / "does_not_exist.parquet"), "--out", str(out_absent),
        "--stage3-only", "--books", "v3", "--placebo-draws", "0",
    ])
    assert rc2 == 0
    s3_absent = pd.read_csv(out_absent / "stage3_books.csv")
    assert (s3_absent["reg30_vetoed_count"] == 0).all()


def test_stage3_causal_nifty500_sma200_regime_gate_and_vol065():
    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2021-01-01", "2021-04-30")]
    hist_dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2019-01-01", dates[-1])]
    s_idx = 25
    s_date = dates[s_idx]

    # Build bull-then-future-crash vs bear-then-future-rally NIFTY 500 TRI series
    idx_bull = _build_five_indices(dates, rising=True)
    idx_bear = _build_five_indices(dates, rising=True)
    bull_n500 = []
    bear_n500 = []
    for k, d in enumerate(hist_dates):
        if d <= s_date:
            bull_n500.append((d, 1000.0 + k * 1.0))  # strictly rising -> TRI[s_date] > SMA_200
            # Flat at 1000 until last 20 sessions before s_date, then drop to 850 -> TRI[s_date] < SMA_200
            bear_n500.append((d, 1000.0 if d < dates[5] else 850.0))
        else:
            # Future mutation strictly >= exec_day: crash bull, rally bear
            bull_n500.append((d, 500.0))
            bear_n500.append((d, 2000.0))
    idx_bull[fb.BENCHMARK] = bull_n500
    idx_bear[fb.BENCHMARK] = bear_n500

    # Oscillating +/- 2% daily returns over [0..25] -> ~31.7% ann vol -> 0.065 / vol ~ 0.205
    mkt_rows = []
    px = 100.0
    for t, d in enumerate(dates):
        if 0 < t <= s_idx:
            px *= 1.02 if (t % 2 == 0) else 0.98
        mkt_rows.append({"entity_id": "G1", "date": d, "raw_close": px, "tr_open": px, "tr_close": px, "value_inr": 100_000_000.0})
    daily_mkt = pd.DataFrame(mkt_rows)
    signals = pd.DataFrame([
        {"date": s_date, "entity_id": "G1", "tech_52w_high_prox": 0.95, "structural_shift": False, "technical_confirm": True},
    ])

    # 1. Regime gate alone (no vol scaling): bull=1.0 even with future crash, bear=0.50 even with future rally
    spec_reg = fb.BookSpec(
        name="reg_only", score_cols=("tech_52w_high_prox",), weights=(1.0,),
        regime_gate=True, regime_bear_scale=0.50, top_n=1,
    )
    res_bull = fb.run_portfolio_book(spec_reg, signals, daily_mkt, idx_bull, phase="prove")
    res_bear = fb.run_portfolio_book(spec_reg, signals, daily_mkt, idx_bear, phase="prove")
    assert res_bull["regime_bear_rebalances"] == 0
    assert res_bull["avg_gross_weight"] == pytest.approx(1.0)
    assert res_bear["regime_bear_rebalances"] == 1
    assert res_bear["avg_gross_weight"] == pytest.approx(0.50)

    # 2. Combined 6.5% vol target + regime gate: bear scales vol_weight by 0.50
    closes_sig = [mkt_rows[k]["tr_close"] for k in range(s_idx - 20, s_idx + 1)]
    rets_20 = [closes_sig[i] / closes_sig[i - 1] - 1.0 for i in range(1, len(closes_sig))]
    expected_vol_w = min(1.0, 0.065 / (float(np.std(rets_20, ddof=1)) * math.sqrt(252.0)))

    spec_v3 = fb.BookSpec(
        name="v3_vol_reg", score_cols=("tech_52w_high_prox",), weights=(1.0,),
        target_ann_vol=0.065, vol_lookback_days=20,
        regime_gate=True, regime_bear_scale=0.50, top_n=1,
    )
    res_v3_bull = fb.run_portfolio_book(spec_v3, signals, daily_mkt, idx_bull, phase="prove")
    res_v3_bear = fb.run_portfolio_book(spec_v3, signals, daily_mkt, idx_bear, phase="prove")
    assert res_v3_bull["avg_gross_weight"] == pytest.approx(expected_vol_w, rel=1e-6)
    assert res_v3_bear["avg_gross_weight"] == pytest.approx(expected_vol_w * 0.50, rel=1e-6)


def test_stage3_kill_missing_quote_no_double_count():
    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2021-01-01", "2021-04-30")]
    idx_closes = _build_five_indices(dates, rising=True)

    # CRASH drops -25% on t=30 -> strategy DD > 8% kill -> liquidates on t=31.
    # SUSP stops having quotes after t=20 (all missing from t=21..end, ~65 trading days).
    # kill_missing_quote must count 1 unique unquoted entity, NOT 65 daily re-counts.
    mkt_rows = []
    for t, d in enumerate(dates):
        px_c = 100.0 if t < 30 else 75.0
        mkt_rows.append({"entity_id": "CRASH", "date": d, "raw_close": px_c, "tr_open": px_c, "tr_close": px_c, "value_inr": 100_000_000.0})
        if t <= 20:
            mkt_rows.append({"entity_id": "SUSP", "date": d, "raw_close": 100.0, "tr_open": 100.0, "tr_close": 100.0, "value_inr": 100_000_000.0})
    daily_mkt = pd.DataFrame(mkt_rows)

    signals = pd.DataFrame([
        {"date": dates[10], "entity_id": "CRASH", "fwd_ey_1y": 0.12, "structural_shift": False, "technical_confirm": True},
        {"date": dates[10], "entity_id": "SUSP", "fwd_ey_1y": 0.11, "structural_shift": False, "technical_confirm": True},
    ])
    spec = fb.BookSpec(name="kill_mq_test", score_cols=("fwd_ey_1y",), weights=(1.0,), top_n=2)
    res = fb.run_portfolio_book(spec, signals, daily_mkt, idx_closes, phase="prove")

    assert res["strategy_killed_flag"] is True
    assert res["kill_date"] == dates[30]
    assert res["kill_missing_quote"] == 1


def test_stage3_comparison_workers_parity():
    prove_dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2021-01-01", "2021-04-30")]
    live_dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2026-01-01", "2026-04-30")]
    all_dates = sorted(set(prove_dates + live_dates))

    idx_closes = _build_five_indices(all_dates, rising=True)
    hist_dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2019-01-01", all_dates[-1])]
    idx_closes[fb.BENCHMARK] = [(d, 1000.0 + k * 0.4) for k, d in enumerate(hist_dates)]

    mkt_rows = []
    for t, d in enumerate(all_dates):
        for ent, drift, amp in (
            ("E1", 0.0020, 0.01),
            ("E2", 0.0012, 0.02),
            ("E3", -0.0005, 0.015),
            ("E4", 0.0008, 0.005),
        ):
            wave = 1.0 + amp * (1.0 if t % 2 == 0 else -1.0)
            px = max(20.0, 100.0 * (1.0 + drift * t) * wave)
            mkt_rows.append({
                "entity_id": ent,
                "date": d,
                "raw_close": px,
                "tr_open": px,
                "tr_close": px,
                "adj_high": px * 1.01,
                "adj_low": px * 0.99,
                "adj_close": px,
                "value_inr": 80_000_000.0,
            })
    daily_mkt = pd.DataFrame(mkt_rows)

    sig_dates = (prove_dates[22], prove_dates[45], live_dates[22], live_dates[45])
    sig_rows = []
    for sd in sig_dates:
        for ent, isin_c, f_ey, ocf, t52, sma in (
            ("E1", "INE1", 0.14, 0.10, 0.96, 0.08),
            ("E2", "INE2", 0.12, 0.13, 0.92, 0.04),
            ("E3", "INE3", 0.09, 0.08, 0.85, -0.02),
            ("E4", "INE4", 0.06, 0.15, 0.90, 0.03),
        ):
            sig_rows.append({
                "date": sd,
                "entity_id": ent,
                "isin": isin_c,
                "is_financial": False,
                "is_exceptional_heavy": False,
                "split_between_filing_and_date": False,
                "fwd_ey_1y": f_ey,
                "fwd_ocf_yield_1y": ocf,
                "tech_52w_high_prox": t52,
                "tech_dist_sma200": sma,
                "structural_shift": False,
                "technical_confirm": True,
            })
    signals = pd.DataFrame(sig_rows)

    vetoes = pd.DataFrame([
        {"entity_id": "E3", "date_known": prove_dates[21], "signal": "bad_quarter"},
        {"entity_id": "E2", "date_known": live_dates[40], "signal": "volume_spike_up"},
    ])
    reg30 = pd.DataFrame([
        {"entity_id": "E4", "isin": "INE4", "date": prove_dates[22], "veto_any_reg30": True},
        {"entity_id": "E3", "isin": "INE3", "date": live_dates[22], "veto_any_reg30": True},
    ])

    books = (
        fb.BookSpec(name="b_base", score_cols=("fwd_ey_1y",), weights=(1.0,), top_n=3),
        fb.BookSpec(
            name="b_veto",
            score_cols=("fwd_ey_1y", "fwd_ocf_yield_1y"),
            weights=(0.5, 0.5),
            apply_v1_veto=True,
            apply_v2_veto=True,
            apply_reg30_veto=True,
            top_n=3,
        ),
        fb.BookSpec(
            name="b_stop_regime",
            score_cols=("tech_52w_high_prox", "tech_dist_sma200"),
            weights=(0.5, 0.5),
            target_ann_vol=0.065,
            trailing_stop_pct=0.12,
            trailing_stop_atr_mult=3.5,
            regime_gate=True,
            top_n=3,
        ),
    )

    df_single = fb.run_stage3_comparison(
        books,
        signals,
        daily_mkt,
        idx_closes,
        veto_events=vetoes,
        reg30_vetoes=reg30,
        phases=("prove", "live"),
        workers=1,
    )
    df_multi = fb.run_stage3_comparison(
        books,
        signals,
        daily_mkt,
        idx_closes,
        veto_events=vetoes,
        reg30_vetoes=reg30,
        phases=("prove", "live"),
        workers=2,
    )

    expected_order = [(ph, b.name) for ph in ("prove", "live") for b in books]
    assert list(zip(df_single["phase"], df_single["book"])) == expected_order
    assert list(zip(df_multi["phase"], df_multi["book"])) == expected_order
    pd.testing.assert_frame_equal(df_single, df_multi, check_exact=True)
    np.testing.assert_array_equal(df_single["bh_q"].to_numpy(), df_multi["bh_q"].to_numpy())
    np.testing.assert_array_equal(
        df_single["deflated_sharpe"].to_numpy(),
        df_multi["deflated_sharpe"].to_numpy(),
    )


def test_stage3_causal_breadth_gate_and_backward_compatibility():
    # Default V1/V2/V3 books must stay 100% backward-compatible with breadth_gate=False
    assert len(fb.DEFAULT_BOOKS) == 14
    for b in fb.DEFAULT_BOOKS:
        assert b.breadth_gate is False
        assert b.breadth_low_thresh == pytest.approx(0.45)
        assert b.breadth_low_scale == pytest.approx(0.40)

    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2021-01-01", "2021-04-30")]
    hist_dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2019-01-01", dates[-1])]
    s_idx = 25
    s_date = dates[s_idx]

    idx_bull = _build_five_indices(dates, rising=True)
    idx_bear = _build_five_indices(dates, rising=True)
    idx_bull[fb.BENCHMARK] = [(d, 1000.0 + k * 1.0) for k, d in enumerate(hist_dates)]
    idx_bear[fb.BENCHMARK] = [
        (d, 1000.0 if d < dates[5] else 850.0) for d in hist_dates
    ]

    # Build 20 liquid entities oscillating +/-2% up to s_date for uniform deterministic vol_weight
    entities = [f"B{i:02d}" for i in range(20)]
    mkt_rows = []
    px_osc = 100.0
    for t, d in enumerate(dates):
        if 0 < t <= s_idx:
            px_osc *= 1.02 if (t % 2 == 0) else 0.98
        for ent in entities:
            mkt_rows.append({
                "entity_id": ent, "date": d, "raw_close": px_osc,
                "tr_open": px_osc, "tr_close": px_osc, "value_inr": 100_000_000.0,
            })
    daily_mkt = pd.DataFrame(mkt_rows)

    def _make_panel(n_finite: int, n_above: int) -> pd.DataFrame:
        rows = []
        for i, ent in enumerate(entities):
            if i < n_above:
                sma_dist = 0.05
            elif i < n_finite:
                sma_dist = -0.05
            else:
                sma_dist = float("nan")
            rows.append({
                "date": s_date,
                "entity_id": ent,
                "tech_52w_high_prox": 0.98 - 0.01 * i,
                "tech_dist_sma200": sma_dist,
                "earnings_yield": 0.06,
                "earnings_yield_recurring": 0.06,
                "fwd_ey_1y": 0.06,
                "ocf_yield": 0.06,
                "fwd_ocf_yield_1y": 0.06,
                "op_margin_pctile": 0.5,
                "structural_shift": False,
                "technical_confirm": True,
            })
        return pd.DataFrame(rows)

    # Low breadth: 6/18 finite > 0.0 (= 0.3333 < 0.45), with 2 NaNs excluded from denominator
    sig_low = _make_panel(n_finite=18, n_above=6)
    # High breadth: 12/18 finite > 0.0 (= 0.6667 >= 0.45)
    sig_high = _make_panel(n_finite=18, n_above=12)
    # Below MIN_SPLIT_NAMES (10 < 15): all negative, must fall back to breadth=1.0
    sig_small = _make_panel(n_finite=10, n_above=0)

    # 1. Breadth gate alone: low breadth scales desired_alloc by 0.40; high & small stay 1.0
    spec_breadth = fb.BookSpec(
        name="breadth_only",
        score_cols=("tech_52w_high_prox",),
        weights=(1.0,),
        breadth_gate=True,
        breadth_low_thresh=0.45,
        breadth_low_scale=0.40,
        top_n=1,
    )
    res_low = fb.run_portfolio_book(spec_breadth, sig_low, daily_mkt, idx_bull, phase="prove")
    res_high = fb.run_portfolio_book(spec_breadth, sig_high, daily_mkt, idx_bull, phase="prove")
    res_small = fb.run_portfolio_book(spec_breadth, sig_small, daily_mkt, idx_bull, phase="prove")

    assert res_low["breadth_bear_rebalances"] == 1
    assert res_low["avg_gross_weight"] == pytest.approx(0.40)
    # B00 price is flat after s_date in daily_mkt, so final NAV reflects 0.40 invested with 0.30% RT cost
    expected_final_low = 1_000_000.0 * (1.0 - 0.40 * tl.ROUND_TRIP_COST)
    assert res_low["final_alloc_inr"] == pytest.approx(expected_final_low, rel=1e-6)

    assert res_high["breadth_bear_rebalances"] == 0
    assert res_high["avg_gross_weight"] == pytest.approx(1.0)
    assert res_small["breadth_bear_rebalances"] == 0
    assert res_small["avg_gross_weight"] == pytest.approx(1.0)

    # 2. Combined regime_gate + breadth_gate uses min(regime_weight, breadth_weight), not product
    spec_both = fb.BookSpec(
        name="both_gates",
        score_cols=("tech_52w_high_prox",),
        weights=(1.0,),
        regime_gate=True,
        regime_bear_scale=0.50,
        breadth_gate=True,
        breadth_low_thresh=0.45,
        breadth_low_scale=0.40,
        top_n=1,
    )
    res_both = fb.run_portfolio_book(spec_both, sig_low, daily_mkt, idx_bear, phase="prove")
    assert res_both["regime_bear_rebalances"] == 1
    assert res_both["breadth_bear_rebalances"] == 1
    assert res_both["avg_gross_weight"] == pytest.approx(0.40)

    spec_both_reg_tighter = fb.BookSpec(
        name="both_gates_reg_tighter",
        score_cols=("tech_52w_high_prox",),
        weights=(1.0,),
        regime_gate=True,
        regime_bear_scale=0.50,
        breadth_gate=True,
        breadth_low_thresh=0.45,
        breadth_low_scale=0.60,
        top_n=1,
    )
    res_reg_tighter = fb.run_portfolio_book(
        spec_both_reg_tighter, sig_low, daily_mkt, idx_bear, phase="prove"
    )
    assert res_reg_tighter["avg_gross_weight"] == pytest.approx(0.50)

    # 3. Combined with causal vol_weight: gross_weight = vol_weight * min(regime_weight, breadth_weight)
    closes_sig = [
        r["tr_close"] for r in mkt_rows if r["entity_id"] == "B00" and r["date"] <= s_date
    ][-(20 + 1) :]
    rets_20 = [closes_sig[k] / closes_sig[k - 1] - 1.0 for k in range(1, len(closes_sig))]
    expected_vol_w = min(1.0, 0.065 / (float(np.std(rets_20, ddof=1)) * math.sqrt(252.0)))

    spec_vol_both = fb.BookSpec(
        name="vol_both",
        score_cols=("tech_52w_high_prox",),
        weights=(1.0,),
        target_ann_vol=0.065,
        vol_lookback_days=20,
        regime_gate=True,
        regime_bear_scale=0.50,
        breadth_gate=True,
        breadth_low_thresh=0.45,
        breadth_low_scale=0.40,
        top_n=1,
    )
    res_vol_both = fb.run_portfolio_book(spec_vol_both, sig_low, daily_mkt, idx_bear, phase="prove")
    assert res_vol_both["avg_gross_weight"] == pytest.approx(expected_vol_w * 0.40, rel=1e-6)

    # 4. Strict causality: future prices >= exec_day & future signal dates have zero effect on s_date
    # Verify tech_dist_sma200 on s_date is invariant to -40% crash on >= exec_day
    tech_dates = pd.bdate_range("2020-04-01", periods=230)
    base_px = np.linspace(100.0, 140.0, 230)
    crash_px = base_px.copy()
    crash_px[210:] *= 0.60  # crash strictly after signal index 209
    tech_orig = fb.compute_technicals_for_series(
        pd.DataFrame({"entity_id": "B00", "date": tech_dates, "adj_close": base_px})
    )
    tech_crash = fb.compute_technicals_for_series(
        pd.DataFrame({"entity_id": "B00", "date": tech_dates, "adj_close": crash_px})
    )
    assert math.isfinite(tech_orig.loc[209, "tech_dist_sma200"])
    assert tech_crash.loc[209, "tech_dist_sma200"] == pytest.approx(
        tech_orig.loc[209, "tech_dist_sma200"],
        rel=1e-12,
    )

    sig_with_future = pd.concat(
        [sig_low, sig_high.assign(date=dates[s_idx + 20])],
        ignore_index=True,
    )
    end_exec_dates = dates[: s_idx + 2]
    daily_mkt_trunc = daily_mkt[daily_mkt["date"].isin(end_exec_dates)].copy()
    res_orig_trunc = fb.run_portfolio_book(spec_vol_both, sig_low, daily_mkt_trunc, idx_bear, phase="prove")
    res_fut_sig_trunc = fb.run_portfolio_book(
        spec_vol_both, sig_with_future, daily_mkt_trunc, idx_bear, phase="prove"
    )
    assert res_fut_sig_trunc["breadth_bear_rebalances"] == res_orig_trunc["breadth_bear_rebalances"] == 1
    assert res_fut_sig_trunc["avg_gross_weight"] == pytest.approx(res_orig_trunc["avg_gross_weight"], rel=1e-12)
    assert res_fut_sig_trunc["costs_inr"] == pytest.approx(res_orig_trunc["costs_inr"], rel=1e-12)
    assert res_fut_sig_trunc["final_alloc_inr"] == pytest.approx(res_orig_trunc["final_alloc_inr"], rel=1e-12)

    # Also verify _compute_breadth_by_date at s_date is invariant to future signal rows
    b_low = fb._compute_breadth_by_date(sig_low)
    b_with_fut = fb._compute_breadth_by_date(sig_with_future)
    assert b_low[s_date] == pytest.approx(6.0 / 18.0, rel=1e-12)
    assert b_with_fut[s_date] == pytest.approx(b_low[s_date], rel=1e-12)
    assert b_with_fut[dates[s_idx + 20]] == pytest.approx(12.0 / 18.0, rel=1e-12)

    # 5. Default V1/V2/V3 books ignore low breadth (breadth_gate=False) & match workers=2 parity
    from dataclasses import replace

    comp_default = fb.run_stage3_comparison(
        fb.DEFAULT_BOOKS, sig_low, daily_mkt, idx_bull, phases=("prove",), workers=1
    )
    assert (comp_default["breadth_bear_rebalances"] == 0).all()
    v3_spec = next(b for b in fb.V3_BOOKS if b.name == "v3_pure_tech_regime")
    v3_tech = comp_default[comp_default["book"] == "v3_pure_tech_regime"].iloc[0]
    assert v3_tech["avg_gross_weight"] == pytest.approx(expected_vol_w, rel=1e-6)

    v3_with_breadth = replace(v3_spec, breadth_gate=True)
    res_v3_breadth = fb.run_portfolio_book(v3_with_breadth, sig_low, daily_mkt, idx_bull, phase="prove")
    assert res_v3_breadth["breadth_bear_rebalances"] == 1
    assert res_v3_breadth["avg_gross_weight"] == pytest.approx(expected_vol_w * 0.40, rel=1e-6)

    comp_w1 = fb.run_stage3_comparison(
        (spec_breadth, spec_both), sig_low, daily_mkt, idx_bear, phases=("prove",), workers=1
    )
    comp_w2 = fb.run_stage3_comparison(
        (spec_breadth, spec_both), sig_low, daily_mkt, idx_bear, phases=("prove",), workers=2
    )
    pd.testing.assert_frame_equal(comp_w1, comp_w2, check_exact=True)


def test_stage3_causal_dd_brake_trims_and_prevents_kill():
    assert fb._causal_dd_brake_scale(0.02, start=0.035, full=0.060) == pytest.approx(1.0)
    assert fb._causal_dd_brake_scale(0.08, start=0.035, full=0.060, min_scale=0.12) == pytest.approx(0.12)
    mid = fb._causal_dd_brake_scale(0.0475, start=0.035, full=0.060, min_scale=0.10, power=2.0)
    assert mid == pytest.approx(1.0 - 0.25 * 0.90, rel=1e-12)

    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2021-01-01", "2021-04-30")]
    idx_closes = _build_five_indices(dates, rising=True)

    # Rally to peak at t=25, then drop -1.5%/day for 7 sessions (t=26..32, -10.0% cumulative), then recover
    px_list = []
    px = 100.0
    for t in range(len(dates)):
        if 10 < t <= 25:
            px *= 1.008
        elif 26 <= t <= 32:
            px *= 0.985
        elif t >= 33:
            px *= 1.006
        px_list.append(px)

    mkt_rows = [
        {"entity_id": "D0", "date": d, "raw_close": p, "tr_open": p, "tr_close": p, "value_inr": 100_000_000.0}
        for d, p in zip(dates, px_list)
    ]
    daily_mkt = pd.DataFrame(mkt_rows)
    signals = pd.DataFrame([
        {"date": dates[9], "entity_id": "D0", "tech_52w_high_prox": 0.95, "structural_shift": False, "technical_confirm": True},
    ])

    spec_nobrake = fb.BookSpec(name="no_brake", score_cols=("tech_52w_high_prox",), weights=(1.0,), top_n=1)
    res_killed = fb.run_portfolio_book(spec_nobrake, signals, daily_mkt, idx_closes, phase="prove")
    assert res_killed["strategy_killed_flag"] is True
    assert res_killed["dd_brake_trims"] == 0

    spec_braked = fb.BookSpec(
        name="with_brake",
        score_cols=("tech_52w_high_prox",),
        weights=(1.0,),
        top_n=1,
        dd_brake_start=0.030,
        dd_brake_full=0.055,
        dd_brake_min_scale=0.10,
        dd_brake_power=1.5,
    )
    res_safe = fb.run_portfolio_book(spec_braked, signals, daily_mkt, idx_closes, phase="prove")
    assert res_safe["strategy_killed_flag"] is False
    assert res_safe["max_strategy_dd"] <= tl.STRATEGY_KILL_DD
    assert res_safe["dd_brake_trims"] >= 1
    assert res_safe["final_alloc_inr"] > res_killed["final_alloc_inr"]


def test_stage3_inv_vol_sizing_causality_and_cash_on_veto():
    # Helper unit checks: equal weight when power=0, capped + cash-preserving when power>0
    assert fb._compute_inv_vol_weights([0.01, 0.03], power=0.0, top_n=4) == pytest.approx([0.25, 0.25])
    ws = fb._compute_inv_vol_weights([0.005, 0.040, 0.040], power=1.0, top_n=4)
    assert sum(ws) == pytest.approx(3.0 / 4.0, rel=1e-12)  # 4th slot dropped -> 25% stays in cash
    assert ws[0] > ws[1] == pytest.approx(ws[2], rel=1e-12)
    # Capped weight before re-norm compressed 0.80 -> 2/3, so renormalized share is strictly < 0.80 * (3/4)
    assert ws[0] == pytest.approx(((2.0 / 3.0) / ((2.0 / 3.0) + 0.20)) * (3.0 / 4.0), rel=1e-12)

    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2021-01-01", "2021-04-30")]
    idx_closes = _build_five_indices(dates, rising=True)
    s_idx = 25
    s_date = dates[s_idx]

    # V_LOW: calm 0.3% oscillation <= s_date, then +10% after exec_day (must not leak)
    # V_HIGH: volatile 3.0% oscillation <= s_date, then +10% after exec_day
    mkt_rows = []
    for t, d in enumerate(dates):
        p_low = 100.0 * (1.0 + (0.003 if t % 2 == 0 else -0.003)) if t <= s_idx else 110.0
        p_high = 100.0 * (1.0 + (0.030 if t % 2 == 0 else -0.030)) if t <= s_idx else 110.0
        mkt_rows.append({"entity_id": "V_LOW", "date": d, "raw_close": p_low, "tr_open": p_low, "tr_close": p_low, "value_inr": 100_000_000.0})
        mkt_rows.append({"entity_id": "V_HIGH", "date": d, "raw_close": p_high, "tr_open": p_high, "tr_close": p_high, "value_inr": 100_000_000.0})
    daily_mkt = pd.DataFrame(mkt_rows)
    signals = pd.DataFrame([
        {"date": s_date, "entity_id": "V_LOW", "tech_52w_high_prox": 0.90, "structural_shift": False, "technical_confirm": True},
        {"date": s_date, "entity_id": "V_HIGH", "tech_52w_high_prox": 0.95, "structural_shift": False, "technical_confirm": True},
    ])

    # Mutate future prices on >= exec_day+5: must not alter V_LOW vs V_HIGH causal vol weights
    mkt_fut = daily_mkt.copy()
    mkt_fut.loc[(mkt_fut["entity_id"] == "V_LOW") & (mkt_fut["date"] >= dates[s_idx + 5]), ["raw_close", "tr_open", "tr_close"]] = 150.0

    spec_iv = fb.BookSpec(
        name="inv_vol_test",
        score_cols=("tech_52w_high_prox",),
        weights=(1.0,),
        top_n=2,
        inv_vol_power=1.0,
    )
    res_a = fb.run_portfolio_book(spec_iv, signals, daily_mkt, idx_closes, phase="prove")
    res_b = fb.run_portfolio_book(spec_iv, signals, mkt_fut, idx_closes, phase="prove")
    # V_LOW went from ~100 to 150 on exec_day+5, so res_b > res_a ONLY because of V_LOW's bigger initial weight;
    # check costs_inr at rebalance (same on exec_day) to prove initial sizing was invariant to future prices
    # Compare on truncated horizon up to s_idx+2:
    trunc_mkt_a = daily_mkt[daily_mkt["date"] <= dates[s_idx + 2]].copy()
    trunc_mkt_b = mkt_fut[mkt_fut["date"] <= dates[s_idx + 2]].copy()
    ra_t = fb.run_portfolio_book(spec_iv, signals, trunc_mkt_a, idx_closes, phase="prove")
    rb_t = fb.run_portfolio_book(spec_iv, signals, trunc_mkt_b, idx_closes, phase="prove")
    assert ra_t["final_alloc_inr"] == pytest.approx(rb_t["final_alloc_inr"], rel=1e-12)
    assert res_b["final_alloc_inr"] > res_a["final_alloc_inr"]





