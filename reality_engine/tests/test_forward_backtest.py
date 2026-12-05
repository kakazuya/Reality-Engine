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
