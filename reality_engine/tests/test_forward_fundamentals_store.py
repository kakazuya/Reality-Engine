"""T-260 forward fundamentals store: synthetic checks, no store or snapshot is opened."""

import json

import duckdb
import numpy as np
import pandas as pd
import pytest

from reality_engine.research import forward_fundamentals_store as ffs

ts = pd.Timestamp


def _ocf_rows(entity, fy_start_month, values):
    """values: (fy_start_year, "H1" | "FY", ocf, known)."""
    rows = []
    for year, kind, ocf, known in values:
        start = ts(year, fy_start_month, 1)
        end = start + pd.DateOffset(months=6 if kind == "H1" else 12) - pd.Timedelta(days=1)
        rows.append({"entity_id": entity, "period_end": end, "fy_start": start, "ocf": ocf, "known": ts(known)})
    return pd.DataFrame(rows)


# (a) H1 / FY OCF TTM math ---------------------------------------------------- #
@pytest.mark.parametrize("fy_start_month", [4, 1])  # April and calendar fiscal years
def test_ttm_ocf_fy_direct_and_h1_roll_forward(fy_start_month):
    rows = _ocf_rows("A", fy_start_month, [
        (2021, "H1", 40.0, "2021-11-10"),
        (2021, "FY", 100.0, "2022-05-20"),
        (2022, "H1", 70.0, "2022-11-11"),
        (2022, "FY", 150.0, "2023-05-18"),
    ])
    out = ffs.ttm_ocf_series(rows)
    got = dict(zip(out["period_end"].dt.year * 100 + out["period_end"].dt.month, out["ttm_ocf"]))
    # first H1 has no prior FY, so it yields nothing; second H1 = 70 + 100 - 40
    assert sorted(got.values()) == [100.0, 130.0, 150.0]
    h1 = out[out["ttm_ocf"] == 130.0].iloc[0]
    assert h1["avail_date"] == ts("2022-11-11")


def test_ttm_ocf_waits_for_the_latest_input_and_needs_all_three():
    late_fy = _ocf_rows("A", 4, [
        (2021, "H1", 40.0, "2021-11-10"),
        (2021, "FY", 100.0, "2023-01-05"),  # revised after the next H1
        (2022, "H1", 70.0, "2022-11-11"),
    ])
    out = ffs.ttm_ocf_series(late_fy)
    assert out.loc[out["ttm_ocf"] == 130.0, "avail_date"].iloc[0] == ts("2023-01-05")
    no_prior_h1 = late_fy.iloc[1:]
    assert ffs.ttm_ocf_series(no_prior_h1)["ttm_ocf"].tolist() == [100.0]


def test_ttm_ocf_never_borrows_another_company():
    rows = pd.concat([
        _ocf_rows("A", 4, [(2022, "H1", 70.0, "2022-11-11")]),
        _ocf_rows("B", 4, [(2021, "H1", 1.0, "2021-11-10"), (2021, "FY", 2.0, "2022-05-20")]),
    ])
    assert ffs.ttm_ocf_series(rows)["entity_id"].tolist() == ["B"]


def test_equity_priority_and_zero_is_missing():
    wide = pd.DataFrame({
        "Equity": [10.0, 0.0, np.nan],
        "EquityAttributableToOwnersOfParent": [9.0, 8.0, np.nan],
        "ShareholdersFunds": [np.nan, np.nan, 7.0],
    })
    assert ffs.coalesce_equity(wide).tolist() == [10.0, 8.0, 7.0]


# (b) point in time ----------------------------------------------------------- #
def test_after_close_filing_counts_from_the_next_session():
    sessions = pd.DatetimeIndex(["2024-05-31", "2024-06-03"])
    known = pd.Series([ts("2024-05-31 09:00"), ts("2024-05-31 11:00"), ts("2024-06-03 11:00")])  # UTC
    out = ffs.session_known(known, sessions)
    assert out.iloc[0].date() == ts("2024-05-31").date()  # 14:30 IST
    assert out.iloc[1].date() == ts("2024-06-03").date()  # 16:30 IST
    assert pd.isna(out.iloc[2])  # no session after it yet


def test_monotone_periods_drops_a_late_revision_of_an_old_period():
    facts = pd.DataFrame({
        "entity_id": ["A"] * 3,
        "period_end": [ts("2023-06-30"), ts("2023-09-30"), ts("2023-03-31")],
        "avail_date": [ts("2023-08-01"), ts("2023-11-01"), ts("2023-12-01")],
    })
    assert ffs.monotone_periods(facts)["period_end"].tolist() == [ts("2023-06-30"), ts("2023-09-30")]


def test_forward_targets_match_the_window_and_carry_the_latest_date():
    panel = pd.DataFrame({
        "entity_id": ["A", "A"],
        "date": [ts("2022-06-30"), ts("2023-09-29")],
        "period_end": [ts("2022-03-31"), ts("2022-03-31")],
        "ocf_period_end": [ts("2022-03-31"), ts("2022-03-31")],
    })
    quarters = pd.DataFrame({
        "entity_id": ["A", "A", "A"],
        "period_end": [ts("2022-12-31"), ts("2023-03-31"), ts("2023-06-30")],  # 275, 365, 456 days
        "avail_date": [ts("2023-02-01"), ts("2023-05-10"), ts("2023-08-01")],
        "ttm_rev": [1.0, 2.0, 3.0],
        "ttm_pat": [0.1, 0.2, 0.3],
    })
    ocf = pd.DataFrame({
        "entity_id": ["A"], "period_end": [ts("2023-03-31")],
        "avail_date": [ts("2023-07-15")], "ttm_ocf": [5.0],
    })
    out = ffs.attach_forward(panel, quarters, ocf)
    first = out.iloc[0]
    assert (first["fwd_1y_rev"], first["fwd_1y_pat"], first["fwd_1y_ocf"]) == (2.0, 0.2, 5.0)
    assert first["fwd_1y_known_date"] == ts("2023-07-15")  # the later of the two sources
    # on 2023-09-29 the same targets are already public: not forward, blanked
    second = out.iloc[1]
    assert np.isnan(second["fwd_1y_rev"]) and np.isnan(second["fwd_1y_ocf"])
    assert pd.isna(second["fwd_1y_known_date"])


def _model_panel(n_entities=60, n_months=30, seed=0):
    rng = np.random.default_rng(seed)
    dates = pd.date_range("2020-01-31", periods=n_months, freq="ME")
    rows = n_entities * n_months
    rev = rng.uniform(1e8, 1e10, rows)
    panel = pd.DataFrame({
        "entity_id": np.tile([f"E{i}" for i in range(n_entities)], n_months),
        "date": np.repeat(dates, n_entities),
        "sector": np.tile(["X", "Y", "Z"], rows // 3),
        "ttm_rev": rev,
        "ttm_pat": rev * rng.normal(0.1, 0.05, rows),
        "ttm_ocf": rev * rng.normal(0.1, 0.08, rows),
    })
    panel["ttm_pat_prev"] = panel["ttm_pat"] * 0.9
    for col in ("ttm_rev_yoy", "q_pat_yoy", "op_margin_pctile", "pat_pctile", "size", "roe", "ocf_to_pat"):
        panel[col] = rng.normal(0.1, 0.2, rows)
    panel["fwd_1y_rev"] = rev * (1 + rng.normal(0.1, 0.1, rows))
    panel["fwd_1y_pat"] = panel["ttm_pat"] + rev * rng.normal(0.01, 0.02, rows)
    panel["fwd_1y_ocf"] = panel["ttm_ocf"] + rev * rng.normal(0.01, 0.02, rows)
    panel["fwd_1y_known_date"] = panel["date"] + pd.Timedelta(days=420)
    return panel


def test_training_never_sees_a_target_published_after_t():
    panel = _model_panel()
    out, log = ffs.expanding_estimates(panel, start="2021-01-01", min_train=100)
    assert (log["max_known"] <= log["date"]).all()
    assert out.loc[out["date"] < "2021-01-01", "est_rev_1y"].isna().all()

    t = ts("2021-09-30")
    poisoned = panel.copy()
    future = poisoned["fwd_1y_known_date"] > t
    assert future.any() and (~future).any()
    for col in ("fwd_1y_rev", "fwd_1y_pat", "fwd_1y_ocf"):
        poisoned.loc[future, col] = 1e15
    again, _ = ffs.expanding_estimates(poisoned, start="2021-01-01", min_train=100)
    for col in ("est_rev_1y", "est_pat_1y", "est_ocf_1y"):
        before = out.loc[out["date"] <= t, col]
        assert before.notna().any()
        np.testing.assert_allclose(again.loc[again["date"] <= t, col], before)


def test_workers_give_the_same_estimates_as_in_process():
    panel = _model_panel()
    kw = dict(start="2021-01-01", min_train=100, variants=True)
    serial, serial_log = ffs.expanding_estimates(panel, workers=1, **kw)
    pooled, pooled_log = ffs.expanding_estimates(panel, workers=2, **kw)
    assert serial["est_rev_1y"].notna().any() and len(serial_log) > 0
    for col in ("est_rev_1y", "est_pat_1y", "est_ocf_1y"):
        np.testing.assert_allclose(pooled[col].to_numpy(), serial[col].to_numpy(), rtol=0, atol=0, equal_nan=True)
    pd.testing.assert_frame_equal(pooled_log, serial_log)
    pd.testing.assert_frame_equal(pooled, serial)


def test_no_estimate_without_enough_public_targets():
    out, log = ffs.expanding_estimates(_model_panel(), start="2021-01-01", min_train=10**6)
    assert log.empty
    assert out[["est_rev_1y", "est_pat_1y", "est_ocf_1y"]].isna().all().all()


def test_stale_facts_are_blanked_and_ocf_to_pat_waits_for_pat():
    price = pd.DataFrame({"entity_id": ["A"] * 3,
                          "date": [ts("2023-05-31"), ts("2023-06-30"), ts("2024-06-28")]})
    quarters = pd.DataFrame({"entity_id": ["A"], "period_end": [ts("2023-03-31")],
                             "avail_date": [ts("2023-06-15")]})
    for col in ("ttm_rev", "ttm_rev_prev", "ttm_rev_yoy", "ttm_pat", "ttm_pat_prev", "ttm_pat_yoy",
                "q_pat_yoy", "ttm_op", "ttm_op_prev", "shares"):
        quarters[col] = 10.0
    ocf = pd.DataFrame({"entity_id": ["A"], "period_end": [ts("2023-03-31")],
                        "avail_date": [ts("2023-05-20")], "ttm_ocf": [5.0]})
    equity = pd.DataFrame({"entity_id": ["A"], "period_end": [ts("2023-03-31")],
                           "avail_date": [ts("2023-05-20")], "equity": [40.0]})
    out, stale = ffs.attach_facts(price, quarters, ocf, equity)
    assert out["ttm_ocf"].iloc[:2].tolist() == [5.0, 5.0]
    assert np.isnan(out["ocf_to_pat"].iloc[0])  # PAT not public yet
    assert out["ocf_to_pat"].iloc[1] == 0.5
    assert out.loc[2, ["ttm_rev", "ttm_ocf", "equity", "ocf_to_pat"]].isna().all()
    assert stale == {"period_end": 1, "ocf_period_end": 1, "equity_period_end": 1}


# (c) sign / NaN guards ------------------------------------------------------- #
def test_roe_and_trailing_valuation_guards():
    panel = pd.DataFrame({
        "mcap": [100.0, 100.0, 100.0, 100.0],
        "ttm_pat": [10.0, -10.0, 10.0, 10.0],
        "ttm_rev": [50.0, 50.0, 0.0, 50.0],
        "ttm_ocf": [8.0, -8.0, 8.0, np.nan],
        "equity": [40.0, 40.0, -40.0, 0.0],
    })
    out = ffs.derive_ratios(panel)
    assert out["roe"].iloc[:2].tolist() == [0.25, -0.25]
    assert out["roe"].iloc[2:].isna().all()  # negative or zero equity
    assert np.isnan(out["pe_ratio"].iloc[1]) and np.isnan(out["ps_ratio"].iloc[2])
    assert out["earnings_yield"].iloc[1] == -0.1
    assert out["ocf_yield"].iloc[1] == -0.08 and np.isnan(out["ocf_yield"].iloc[3])


def test_forward_pe_guards():
    panel = pd.DataFrame({
        "mcap": [100.0, 100.0, np.nan, 100.0],
        "est_pat_1y": [20.0, -5.0, 20.0, 20.0],
        "est_ocf_1y": [10.0, -10.0, 10.0, np.nan],
        "ttm_pat": [10.0, 10.0, 10.0, -10.0],
        "earnings_yield": [0.1, 0.1, np.nan, -0.1],
    })
    out = ffs.derive_forward_valuation(panel)
    assert out["fwd_pe_1y"].iloc[0] == pytest.approx(np.log(5.0))
    assert np.isnan(out["fwd_pe_1y"].iloc[1]) and np.isnan(out["fwd_pe_1y"].iloc[2])
    assert out["fwd_ey_1y"].iloc[1] == -0.05  # a forecast loss keeps its sign in the yield
    assert out["fwd_ocf_yield_1y"].iloc[1] == -0.1
    assert out["implied_pat_growth"].iloc[0] == 1.0 and np.isnan(out["implied_pat_growth"].iloc[3])
    assert out["fwd_vs_ttm_ey_spread"].iloc[0] == pytest.approx(0.1)


def test_implausible_share_counts_are_blanked():
    panel = pd.DataFrame({
        "shares": [1e8, 1e14, -1e8, 10.0],
        "close": [100.0] * 4,
        "adv_20d": [5e7] * 4,
    })
    out, blanked = ffs.guard_mcap(panel)
    assert blanked == 3
    assert out["mcap"].iloc[0] == 1e10
    assert out.loc[1:, ["mcap", "shares"]].isna().all().all()


def test_naive_and_trend_estimates():
    out = ffs.naive_estimates(pd.DataFrame(
        {"ttm_rev": [5.0], "ttm_pat": [-2.0], "ttm_pat_prev": [1.0], "ttm_ocf": [3.0]}
    ))
    assert out.loc[0, ["est_rev_naive", "est_pat_naive", "est_ocf_naive", "est_pat_trend"]].tolist() == [
        5.0, -2.0, 3.0, -5.0
    ]


# (d) v2: unit slips, share counts, recurring PAT, AR equity, estimator ------- #
def test_decade_glitch_flags_a_100x_filing_and_accepts_a_confirmed_new_level():
    entity = pd.Series(["A"] * 8 + ["B"] * 3)
    values = pd.Series([1e9, 1.1e9, 1.2e9, 1.0e11, 1.1e9,  # one 100x slip, then normal again
                        1.1e11, 1.15e11, 1.12e11,  # a real 100x level shift: confirmed by the second value
                        2e9, 2e9, 2.4e9])
    flags = ffs.decade_glitch_flags(entity, values)
    assert flags.tolist() == [False, False, False, True, False, True, False, False, False, False, False]


def test_decade_glitch_ignores_small_companies_and_non_decade_steps():
    entity = pd.Series(["A"] * 4)
    assert not ffs.decade_glitch_flags(entity, pd.Series([1e5, 1e5, 1e7, 1e7])).any()  # below Rs 1 crore
    assert not ffs.decade_glitch_flags(entity, pd.Series([1e9, 1e9, 2.5e10, 2.5e10])).any()  # 25x: not a decade


def _events(rows):
    return pd.DataFrame(rows, columns=["entity_id", "ex_date", "kind", "price_factor"]).assign(
        ex_date=lambda f: pd.to_datetime(f["ex_date"]))


def test_share_counts_split_timing_and_face_value_glitch():
    events = _events([("A", "2024-09-19", "split", 0.1)])
    filings = pd.DataFrame({
        "entity_id": ["A"] * 5,
        "period_end": pd.to_datetime(["2024-03-31", "2024-06-30", "2024-09-30", "2024-12-31", "2025-03-31"]),
        "known": pd.to_datetime(["2024-05-20", "2024-08-10", "2024-11-10", "2025-02-10", "2025-05-20"]),
        # Q2 (after the split) still on the old face value; Q3 right; Q4 a face-value slip (1/5)
        "shares": [1e8, 1e8, 1e8, 1e9, 2e8],
    })
    out, counts = ffs.clean_share_counts(filings, events)
    assert out["shares_clean"].tolist() == [1e8, 1e8, 1e8, 1e9, 1e9]
    assert out["shares_basis"].iloc[2] == ts("2024-06-30")  # pre-split count: as of the last good count
    assert counts["pre_event_count"] == 1 and counts["glitch_replaced"] == 1

    panel = pd.DataFrame({
        "entity_id": ["A", "A", "A"],
        "date": pd.to_datetime(["2024-09-30", "2024-11-29", "2025-03-28"]),
        "period_end": pd.to_datetime(["2024-06-30", "2024-09-30", "2024-12-31"]),
        "shares": [1e8, 1e8, 1e9],
        "shares_basis": pd.to_datetime(["2024-06-30", "2024-06-30", "2024-12-31"]),
    })
    adj = ffs.adjust_shares_to_date(panel, events)
    assert adj["shares"].tolist() == pytest.approx([1e9, 1e9, 1e9])
    assert adj["split_between_filing_and_date"].tolist() == [True, False, False]
    assert adj["share_adj_factor"].tolist() == pytest.approx([10.0, 10.0, 1.0])


def test_share_count_filed_after_the_ex_date_is_not_adjusted_twice():
    events = _events([("A", "2024-04-15", "bonus", 0.5)])
    filings = pd.DataFrame({
        "entity_id": ["A", "A"],
        "period_end": pd.to_datetime(["2023-12-31", "2024-03-31"]),
        "known": pd.to_datetime(["2024-02-10", "2024-05-20"]),
        "shares": [1e8, 2e8],  # the March count already shows the April bonus
    })
    out, counts = ffs.clean_share_counts(filings, events)
    assert counts["post_event_count"] == 1
    panel = pd.DataFrame({"entity_id": ["A"], "date": pd.to_datetime(["2024-05-31"]),
                          "period_end": pd.to_datetime(["2024-03-31"]), "shares": [2e8],
                          "shares_basis": [out["shares_basis"].iloc[1]]})
    adj = ffs.adjust_shares_to_date(panel, events)
    assert adj["shares"].iloc[0] == 2e8 and bool(adj["split_between_filing_and_date"].iloc[0])


def test_recurring_pat_strips_exceptional_and_discontinued_items():
    raw = pd.DataFrame({
        "taxonomy": ["INDAS", "BANKING", "INDAS"],
        "pat": [100.0, 50.0, 10.0], "ytd_pat": [200.0, 80.0, np.nan],
        "excbt_q": [40.0, np.nan, np.nan], "disc_q": [-5.0, np.nan, np.nan],
        "extra_q": [np.nan, 10.0, np.nan], "excbt_ytd": [40.0, np.nan, np.nan],
    })
    out = ffs.recurring_pat(raw)
    assert out["pat_rec"].tolist() == pytest.approx([100 - 40 * 0.75 + 5, 50 - 10, 10])
    assert out["ytd_pat_rec"].iloc[0] == pytest.approx(200 - 30)


def test_exceptional_heavy_flag():
    panel = pd.DataFrame({"ttm_pat": [130.0, 101.0, 5.0], "ttm_pat_recurring": [100.0, 100.0, np.nan],
                          "ttm_rev": [1000.0, 1000.0, 50.0]})
    assert ffs.exceptional_flags(panel).tolist() == [True, False, False]


def test_cash_flow_span_prefers_reporting_quarter_over_context_dates():
    rows = pd.DataFrame({
        "period_end": pd.to_datetime(["2024-03-31", "2024-03-31", "2023-09-30"]),
        "fy_start": pd.to_datetime(["2024-01-01", "2023-04-01", "2023-04-01"]),  # first: a Q4-stamped start
        "reporting_quarter": ["Yearly", None, "Second quarter"],
    })
    assert ffs.cash_flow_span(rows).tolist() == ["FY", "FY", "H1"]


@pytest.mark.parametrize("unit,mult", [("Rs lakh", 1e5), ("Rs. in Lacs", 1e5), ("Rs Crores", 1e7),
                                       ("Rs million", 1e6), ("Rs. mln.", 1e6), ("Rs '000", 1e3),
                                       ("Rs.", 1.0), ("INR", 1.0), ("", np.nan), ("USD mln.", np.nan),
                                       ("%", np.nan)])
def test_ar_unit_multiplier(unit, mult):
    got = ffs.ar_unit_multiplier(unit)
    assert (np.isnan(got) and np.isnan(mult)) or got == mult


@pytest.mark.parametrize("period,year", [("FY20", 2020), ("FY 2019-20", 2020), ("2020-21", 2021),
                                         ("as on March 31, 2020", 2020), ("as on 31.03.2019", 2019),
                                         ("2019", np.nan), ("as on date", np.nan)])
def test_ar_period_year(period, year):
    got = ffs.ar_period_year(period)
    assert (np.isnan(got) and np.isnan(year)) or got == year


def test_ar_equity_gates_basis_period_agreement_and_magnitude():
    ar = pd.DataFrame({
        "entity_id": ["A", "A", "A", "B", "C", "C"],
        "fiscal_year": ["2021-03-31", "2021-03-31", "2021-03-31", "2021-03-31", "2021-03-31", "2021-03-31"],
        "item": ["Total equity", "Net worth", "Total equity", "Total equity", "Total equity", "Net worth"],
        "value": [500.0, 501.0, 400.0, 900.0, 100.0, 150.0],
        "unit": ["Rs crore", "Rs crore", "Rs crore", "Rs crore", "Rs crore", "Rs crore"],
        "period": ["FY21", "FY21", "FY20", "FY21", "FY21", "FY21"],  # A's FY20 comparative is not this year
        "basis": ["consolidated", "consolidated", "consolidated", "standalone", "standalone", "standalone"],
        "value_check": ["page"] * 6,
        "avail_date": pd.to_datetime(["2021-08-01"] * 6),
    })
    basis = pd.Series({"A": "Consolidated", "B": "Standalone", "C": "Standalone"})
    reference = pd.DataFrame({"entity_id": ["B"], "equity": [9e7], "avail_date": pd.to_datetime(["2021-01-01"])})
    paid_up = pd.DataFrame({"entity_id": ["A"], "pu": [1e9], "avail_date": pd.to_datetime(["2021-02-01"])})
    out, meta = ffs.ar_equity_points(ar, basis, reference, paid_up)
    # A: two FY21 values agree (500, 501 crore) and pass the paid-up gate; B: 100x its last
    # XBRL equity (a unit slip); C: two values disagree by 50%
    assert out["entity_id"].tolist() == ["A"]
    assert out["equity"].iloc[0] == pytest.approx(500.5e7)
    assert out["period_end"].iloc[0] == ts("2021-03-31")
    assert meta["company_years_failed_magnitude_gate"] == 1


def test_guard_vs_mcap_blanks_unit_slips_but_keeps_bank_cash_flow():
    panel = pd.DataFrame({
        "mcap": [1e9, 1e9, 1e9],
        "ttm_rev": [1e14, 1e9, 1e9], "ttm_pat": [1e12, 1e8, 1e8], "ttm_pat_recurring": [1e12, 1e8, 1e8],
        "ttm_ocf": [1e8, 1e11, 1e11], "ocf_to_pat": [1.0, 1000.0, 1000.0],
        "equity": [1e9, 1e9, 1e12], "is_financial": [False, False, True],
    })
    out, counts = ffs.guard_vs_mcap(panel)
    assert counts == {"revenue": 1, "ocf": 1, "equity": 1}
    assert np.isnan(out["ttm_rev"].iloc[0]) and np.isnan(out["ttm_ocf"].iloc[1])
    assert out["ttm_ocf"].iloc[2] == 1e11 and np.isnan(out["equity"].iloc[2])


def test_margin_clip_bounds_a_thin_margin_blowup():
    n = 12
    panel = pd.DataFrame({"entity_id": ["R"] * n, "date": pd.date_range("2022-01-31", periods=n, freq="ME")})
    margin = pd.Series(np.linspace(0.003, 0.006, n))
    low, high = ffs.own_margin_bounds(panel, margin, 0.005)
    assert high.iloc[-1] == pytest.approx(0.006 + 0.005)  # range 0.003 -> 0.006, pad floor 0.005
    assert low.iloc[0] == pytest.approx(0.003 - max(0.0015, 0.02))  # no history yet: +- max(|m|/2, 4 x floor)


def test_huber_estimates_ignore_a_poisoned_outlier_year():
    panel = _model_panel(seed=1)
    out, _ = ffs.expanding_estimates(panel, start="2021-06-01", min_train=100)
    bad = panel.copy()
    early = bad["date"] < "2020-03-01"  # 2 of the 16 training month-ends
    bad.loc[early, "fwd_1y_rev"] = bad.loc[early, "ttm_rev"] * 0.2  # a crash year in the training targets
    again, _ = ffs.expanding_estimates(bad, start="2021-06-01", min_train=100)
    t = again["date"] == again["date"].max()
    growth_clean = (out.loc[t, "est_rev_1y"] / out.loc[t, "ttm_rev"] - 1).median()
    growth_bad = (again.loc[t, "est_rev_1y"] / again.loc[t, "ttm_rev"] - 1).median()
    assert abs(growth_bad - growth_clean) < 0.05


def test_expanding_estimates_variants_are_summary_only():
    out, log = ffs.expanding_estimates(_model_panel(), start="2021-01-01", min_train=100, variants=True)
    for col in ("_est_rev_ridge", "_est_pat_ridge", "_est_ocf_ridge", "_est_pat_rawbase", "_est_pat_noclip",
                "_est_rev_v2", "_est_pat_v2", "_est_rev_anchor", "_est_pat_v3"):
        assert out[col].notna().any()
    assert not any(c.startswith("_") for c in ffs.COLUMNS)
    assert len(ffs.COLUMNS) == 76  # 63 v3 columns + 13 v4 columns appended
    assert ffs.COLUMNS[62] == "equity_from_ar" and ffs.COLUMNS[63] == "earnings_yield_recurring"
    assert {"rev", "pat", "ocf", "rev_ridge", "pat_rawbase", "rev_v2", "pat_v2"} <= set(log["target"])


def test_v3_revenue_design_has_no_date_level_column():
    panel = _model_panel()
    x = ffs.build_features_v3_rev(panel)
    assert x.shape[1] == ffs.build_features_v2(panel).shape[1] - 1  # 3 level columns -> 2 relative ones
    for j in range(x.shape[1]):
        per_date = pd.Series(x[:, j]).groupby(panel["date"].to_numpy()).std()
        assert (per_date > 0).any() or np.allclose(x[:, j], 0)  # nothing constant within every date


def test_v3_revenue_crash_year_does_not_shift_the_level():
    """A 2020-style crash in every training target moves v2's level, not v3's (date-demeaned)."""
    panel = _model_panel(seed=3)
    crash = panel["date"] < "2020-07-01"  # 6 of the training month-ends
    bad = panel.copy()
    bad.loc[crash, "fwd_1y_rev"] = bad.loc[crash, "ttm_rev"] * 0.6  # every company -40%
    clean, _ = ffs.expanding_estimates(panel, start="2021-06-01", min_train=100, variants=True)
    hit, _ = ffs.expanding_estimates(bad, start="2021-06-01", min_train=100, variants=True)
    t = hit["date"] == hit.loc[hit["est_rev_1y"].notna(), "date"].min()

    def med(frame, col):
        return float((frame.loc[t, col] / frame.loc[t, "ttm_rev"] - 1).median())

    assert abs(med(hit, "est_rev_1y") - med(clean, "est_rev_1y")) < 0.02
    assert med(clean, "_est_rev_v2") - med(hit, "_est_rev_v2") > 0.03  # v2 follows the crash
    anchor = ffs.revenue_anchor(panel)[t].iloc[0]
    assert abs(med(clean, "est_rev_1y") - anchor) < 0.05  # level = the market's trailing growth


def test_v3_revenue_demeaning_uses_only_public_targets():
    """The date median a training target is demeaned by never includes a target not yet public."""
    panel = _model_panel(seed=4)
    panel.loc[panel.index % 2 == 0, "fwd_1y_known_date"] += pd.Timedelta(days=200)  # half the rows public later
    out, log = ffs.expanding_estimates(panel, start="2021-06-01", min_train=100)
    assert (log["max_known"] <= log["date"]).all()
    t = ts("2021-09-30")
    poisoned = panel.copy()
    future = poisoned["fwd_1y_known_date"] > t
    poisoned.loc[future, "fwd_1y_rev"] = poisoned.loc[future, "ttm_rev"] * 50.0
    again, _ = ffs.expanding_estimates(poisoned, start="2021-06-01", min_train=100)
    np.testing.assert_allclose(again.loc[again["date"] <= t, "est_rev_1y"], out.loc[out["date"] <= t, "est_rev_1y"])


def test_pat_denominator_is_own_scale_with_revenue_floor():
    panel = pd.DataFrame({"ttm_rev": [1e10, 1e10, 1e6, 1e10], "ttm_pat": [1e9, 4e7, 1e5, -5e8],
                          "ttm_pat_recurring": [1e9, 4e7, 1e5, -5e8]})
    d = ffs.pat_denominator(panel)
    assert d.iloc[0] == 1e9  # |PAT| above 2% of revenue
    assert d.iloc[1] == pytest.approx(2e8)  # 0.4% margin: 2% of revenue floor
    assert np.isnan(d.iloc[2])  # revenue below Rs 1 crore: not modelled
    assert d.iloc[3] == 5e8


def test_v3_pat_thin_margin_estimate_stays_near_own_margin():
    """A 0.4% margin company in a panel of 10% margins: v3 PAT stays within its own margin band,
    v2's change-over-revenue target lets it jump by the panel's typical change."""
    panel = _model_panel(seed=5)
    thin = panel["entity_id"] == "E7"
    month = panel["date"].dt.month
    # margin history 0.4% / 3% in alternate months, so its own margin range does not bind
    panel.loc[thin, "ttm_pat"] = panel.loc[thin, "ttm_rev"] * np.where(month[thin] % 2 == 0, 0.03, 0.004)
    panel["ttm_pat_recurring"] = panel["ttm_pat"]
    panel["fwd_1y_pat"] = panel["ttm_pat"] * (1 + np.random.default_rng(5).normal(0.1, 0.2, len(panel)))
    panel.loc[~thin, "fwd_1y_pat"] += panel.loc[~thin, "ttm_rev"] * 0.03  # big changes over revenue elsewhere
    out, _ = ffs.expanding_estimates(panel, start="2021-06-01", min_train=100, variants=True)
    row = out[thin & (month % 2 == 1) & out["est_pat_1y"].notna()]
    assert len(row) > 3
    v3 = row["est_pat_1y"] / row["ttm_pat"]
    v2 = row["_est_pat_v2"] / row["ttm_pat"]
    assert v3.median() < v2.median()
    margin3 = row["est_pat_1y"] / row["est_rev_1y"]
    assert (margin3 <= 0.004 + ffs.MAX_MARGIN_CHANGE + 1e-12).all()


def test_v3_pat_margin_change_is_clipped_to_ten_points():
    panel = _model_panel(seed=6)
    panel["ttm_pat_recurring"] = panel["ttm_pat"]
    panel["fwd_1y_pat"] = panel["ttm_pat"] + panel["ttm_rev"] * 0.5  # every target +50 points of margin
    out, _ = ffs.expanding_estimates(panel, start="2021-06-01", min_train=100)
    d = out.dropna(subset=["est_pat_1y"])
    implied = d["est_pat_1y"] / d["est_rev_1y"] - d["ttm_pat"] / d["ttm_rev"]
    assert implied.max() <= ffs.MAX_MARGIN_CHANGE + 1e-9


def test_thin_margin_check_and_live_preview():
    panel = _model_panel()
    out, _ = ffs.expanding_estimates(panel, start="2021-01-01", min_train=100, variants=True)
    out["est_rev_naive"], out["est_pat_naive"], out["est_ocf_naive"] = out["ttm_rev"], out["ttm_pat"], out["ttm_ocf"]
    entity, date = out["entity_id"].iloc[-1], str(out["date"].iloc[-1].date())
    check = ffs.thin_margin_check(out, entity, date)
    assert check["est_over_actual"]["est_pat_1y"] == pytest.approx(
        out["est_pat_1y"].iloc[-1] / out["fwd_1y_pat"].iloc[-1], abs=0.01)
    assert ffs.thin_margin_check(out, "nobody", date) == {"found": False}
    live = ffs.live_preview(out, since="2022-01-01")
    assert live["rev"]["rows"] > 0 and live["rev"]["est_rev_1y"] is not None


def test_op_margin_series_bounds_and_min_scale_gate():
    """F19: normal margins serve; ttm_rev < MIN_SCALE_REV and margins outside
    OP_MARGIN_BOUNDS (-5.0, 1.0) blank, along with op_margin_chg when either
    the current or the previous margin is blank."""
    rev = 1e8  # >= MIN_SCALE_REV
    panel = pd.DataFrame({
        # rows: normal, negative, lo bound, hi bound, small rev, >1.0, <-5.0,
        #       prev >1.0, prev <-5.0, prev small rev
        "ttm_rev": [rev, rev, rev, rev, 5e6, rev, rev, rev, rev, rev],
        "ttm_rev_prev": [rev, rev, rev, rev, rev, rev, rev, rev, rev, 5e6],
        "ttm_op": [0.2 * rev, -0.5 * rev, -5.0 * rev, 1.0 * rev, 1e6,
                   1.5 * rev, -6.0 * rev, 0.2 * rev, 0.2 * rev, 0.2 * rev],
        "ttm_op_prev": [0.1 * rev, 0.0, 0.0, 0.0, 0.1 * rev, 0.1 * rev, 0.1 * rev,
                        1.5 * rev, -6.0 * rev, 1e6],
    })
    margin, chg = ffs.op_margin_series(panel)
    assert margin.iloc[:4].tolist() == pytest.approx([0.2, -0.5, -5.0, 1.0])
    assert chg.iloc[:4].tolist() == pytest.approx([0.1, -0.5, -5.0, 1.0])
    assert margin.iloc[4:7].isna().all()  # small rev, > 1.0, < -5.0
    assert chg.iloc[4:].isna().all()  # blank current or previous blanks the change
    assert margin.iloc[7:].tolist() == pytest.approx([0.2, 0.2, 0.2])  # current serves


def test_symbol_windows_join_a_truncated_history_to_the_older_one():
    old = pd.DataFrame({"symbol": ["H"], "isin": ["I1"], "first_date": ["2018-08-06"], "last_date": ["2026-10-23"]})
    new = pd.DataFrame({"symbol": ["H"], "isin": ["I1"], "first_date": ["2026-11-11"], "last_date": ["2026-12-04"]})
    out = ffs.symbol_windows(old, new)
    assert out[["first_date", "last_date"]].values.tolist() == [[ts("2018-08-06"), ts("2026-12-04")]]


# --------------------------------------------------------------------------- #
# v4 (T-261): recurring-PAT blend, valuation guard, net debt, price ratios, ranks, Prove-only IC
# --------------------------------------------------------------------------- #
def test_v4_pat_is_recurring_plus_half_the_model_change():
    panel = _model_panel(seed=7)
    panel["ttm_pat_recurring"] = panel["ttm_pat"] * 0.95  # recurring differs from reported
    out, _ = ffs.expanding_estimates(panel, start="2021-01-01", min_train=100, variants=True)
    assert ffs.PAT_MODEL_WEIGHT == 0.5
    d = out.dropna(subset=["est_pat_1y", "_est_pat_v3", "_est_pat_noclip"])
    base = d["ttm_pat_recurring"]
    blend = base + ffs.PAT_MODEL_WEIGHT * (d["_est_pat_noclip"] - base)
    unclipped = np.isclose(d["_est_pat_v3"], d["_est_pat_noclip"], rtol=1e-12)
    assert unclipped.mean() > 0.5
    agree = np.isclose(d.loc[unclipped, "est_pat_1y"], blend[unclipped], rtol=1e-9)
    assert agree.mean() > 0.9  # where no margin clip binds, v4 = recurring + half the model change
    # v4 never moves further from recurring PAT than v3 does (clips are monotone)
    assert ((d["est_pat_1y"] - base).abs() <= (d["_est_pat_v3"] - base).abs() + 1e-6 * base.abs()).mean() > 0.95


def test_v4_pat_level_still_respects_the_ten_point_margin_clip():
    panel = _model_panel(seed=6)
    panel["ttm_pat_recurring"] = panel["ttm_pat"]
    panel["fwd_1y_pat"] = panel["ttm_pat"] + panel["ttm_rev"] * 0.9  # +90 points: half is still > 10
    out, _ = ffs.expanding_estimates(panel, start="2021-06-01", min_train=100)
    d = out.dropna(subset=["est_pat_1y"])
    implied = d["est_pat_1y"] / d["est_rev_1y"] - d["ttm_pat"] / d["ttm_rev"]
    assert implied.max() <= ffs.MAX_MARGIN_CHANGE + 1e-9


def _valuation_panel():
    return pd.DataFrame({
        "entity_id": ["A", "B", "C", "D", "E"],
        "date": [ts("2023-06-30")] * 5,
        "mcap": [100.0, 100.0, 100.0, 100.0, 100.0],
        "ttm_rev": [5e8, 5e8, 5e8, 5e8, 5e8],
        "ttm_pat": [10.0, 10.0, 10.0, 10.0, 10.0],
        "ttm_pat_recurring": [8.0, 10.0, 10.0, 10.0, 10.0],
        "earnings_yield": [0.1] * 5,
        "est_pat_1y": [12.0, 200.0, -160.0, 5.0, 20.0],
        "est_ocf_1y": [9.0, 9.0, 9.0, 9.0, 9.0],
        "est_rev_1y": [6e8, 6e8, 6e8, 6e8, 6e8],
    })


def test_valuation_guard_blanks_pathological_forward_yields_only():
    out = ffs.derive_forward_valuation(_valuation_panel())
    assert out["fwd_valuation_guard"].tolist() == [False, True, True, False, False]  # |fwd_ey| 2.0 and 1.6
    for col in ffs.FWD_VALUATION_COLS:
        assert out.loc[1:2, col].isna().all(), col
    assert out.loc[[0, 3, 4], "fwd_ey_1y"].tolist() == [0.12, 0.05, 0.2]
    # F03 (W1, 9 Dec 2026): trailing price-scaled ratios are blanked on guarded rows too
    # (the same bad mcap feeds them); unguarded rows keep theirs.
    assert out["earnings_yield"].iloc[[0, 3, 4]].tolist() == [0.1, 0.1, 0.1]
    assert out["earnings_yield"].iloc[1:3].isna().all()
    assert out["earnings_yield_recurring"].iloc[0] == pytest.approx(0.08)  # recurring PAT, not reported


def test_mcap_step_suspect_flags_a_share_count_out_of_line_with_the_price():
    dates = [ts("2022-05-31"), ts("2022-06-30"), ts("2022-07-29"), ts("2022-08-31"), ts("2022-12-30")]
    panel = pd.DataFrame({
        "entity_id": ["S"] * 5 + ["G"] * 5,
        "date": dates * 2,
        # S: split 1:10 on 2022-07-12; the count is still pre-split in July, so mcap drops 10x
        "mcap": [1000.0, 1050.0, 105.0, 1100.0, 30.0, 100.0, 200.0, 400.0, 800.0, 800.0],
        "tr_close": [10.0, 10.5, 10.5, 11.0, 11.0, 10.0, 20.0, 40.0, 80.0, 80.0],  # G: a genuine 2x a month
    })
    flags = ffs.mcap_step_suspect(panel)
    assert flags.tolist() == [False, False, True, True, False, False, False, False, False, False]
    # S row 5 also drops 36x, but the previous month-end is 4 months earlier: not compared
    assert not ffs.mcap_step_suspect(panel.drop(columns=["tr_close"])).any()


def test_split_trap_row_gets_no_forward_valuation():
    """STEELXIND / NDL pattern: a split between the filing and the date with the count not yet
    adjusted shows a 10x cheaper stock for one month; the guard blanks its forward valuation."""
    panel = pd.DataFrame({
        "entity_id": ["N"] * 3, "date": [ts("2024-07-31"), ts("2024-08-30"), ts("2024-09-30")],
        "mcap": [1000.0, 1010.0, 101.0], "tr_close": [50.0, 50.5, 50.5],
        "ttm_rev": [5e8] * 3, "ttm_pat": [50.0] * 3, "earnings_yield": [0.05, 0.05, 0.5],
        "est_pat_1y": [60.0] * 3, "est_ocf_1y": [40.0] * 3, "est_rev_1y": [6e8] * 3,
        "split_between_filing_and_date": [False, False, True],
    })
    out = ffs.derive_forward_valuation(panel)
    assert out["fwd_valuation_guard"].tolist() == [False, False, True]
    assert out.loc[2, ffs.FWD_VALUATION_COLS].isna().all()
    assert out.loc[0, "fwd_ey_1y"] == pytest.approx(0.06)


def test_net_debt_from_balance_sheet():
    rows = pd.DataFrame({
        "BorrowingsCurrent": [30.0, np.nan, np.nan, np.nan, 10.0],
        "BorrowingsNoncurrent": [70.0, np.nan, np.nan, np.nan, np.nan],
        "ShortTermBorrowings": [np.nan, 5.0, np.nan, np.nan, np.nan],
        "LongTermBorrowings": [np.nan, 15.0, np.nan, np.nan, np.nan],
        "CashAndCashEquivalents": [20.0, np.nan, 40.0, np.nan, 5.0],
        "equity": [500.0, 200.0, 300.0, 300.0, np.nan],
    })
    nd = ffs.net_debt_from_balance_sheet(rows)
    assert nd.iloc[0] == 80.0  # Ind AS: current + non-current - cash
    assert nd.iloc[1] == 20.0  # old schedule: short + long term, no cash line
    assert nd.iloc[2] == -40.0  # debt-free: no borrowing line, net cash
    assert np.isnan(nd.iloc[3])  # balance sheet with no debt or cash item: unknown
    assert np.isnan(nd.iloc[4])  # no balance sheet in the filing


def test_v4_price_ratios_and_their_guards():
    panel = pd.DataFrame({
        "mcap": [1000.0, 1000.0, 1000.0, 1000.0],
        "ttm_rev": [1e8, 1e8, 1e8, 1e8], "est_rev_1y": [1.2e8, 1.2e8, 1.2e8, 1.2e8],
        "ttm_op": [2e7, -1e7, 2e7, 2e7], "ttm_pat": [1e7] * 4, "est_pat_1y": [1.2e7, 1.2e7, 1.2e7, 1.2e7],
        "net_debt": [500.0, 500.0, -2000.0, 500.0], "is_financial": [False, False, False, True],
        "pat_accel": [0.3, 50.0, -50.0, np.nan],
    })
    out = ffs.derive_v4_valuation(panel)
    assert out["est_ebitda_1y"].iloc[0] == pytest.approx(2.4e7)  # trailing EBITDA margin on forecast revenue
    assert out["ev"].iloc[0] == 1500.0
    assert out["fwd_ev_ebitda_1y"].iloc[0] == pytest.approx(np.log(1500.0 / 2.4e7))
    assert out["fwd_ebitda_ev_1y"].iloc[1] == pytest.approx(-1.2e7 / 1500.0)  # loss keeps its sign
    assert np.isnan(out["fwd_ev_ebitda_1y"].iloc[1])
    assert out.loc[2, ["ev", "fwd_ev_ebitda_1y", "fwd_ebitda_ev_1y"]].isna().all()  # EV <= 0
    assert out.loc[3, ["ev", "net_debt", "est_ebitda_1y"]].isna().all()  # financials: no EV / EBITDA
    assert out["fwd_p_sales_1y"].iloc[0] == pytest.approx(np.log(1000.0 / 1.2e8))
    assert out["pat_margin_est"].iloc[0] == pytest.approx(0.1)
    assert out["pat_accel"].tolist()[:3] == [0.3, 5.0, -5.0]


def test_sector_neutral_z_winsorises_and_falls_back_to_the_date():
    n = 120
    rng = np.random.default_rng(11)
    panel = pd.DataFrame({"date": [ts("2023-01-31")] * n,
                          "sector": ["Big"] * 100 + ["Mid"] * 17 + ["Tiny"] * 3,
                          "fwd_ey_1y": rng.normal(0.05, 0.02, n)})
    panel.loc[0, "fwd_ey_1y"] = 50.0  # a pathological value
    z = ffs.sector_neutral_z(panel, "fwd_ey_1y")
    assert z.iloc[0] < 4.0  # winsorised before the z-score
    big = panel["sector"] == "Big"
    assert abs(z[big].mean()) < 1e-9  # z within the sector
    tiny = panel["sector"] == "Tiny"
    x = panel["fwd_ey_1y"].clip(panel["fwd_ey_1y"].quantile(0.01), panel["fwd_ey_1y"].quantile(0.99))
    np.testing.assert_allclose(z[tiny], ((x - x.mean()) / x.std())[tiny])  # < 5 names: the date z-score


def test_forward_value_rank_orders_cheap_high_and_needs_two_parts():
    panel = pd.DataFrame({
        "date": [ts("2023-01-31")] * 4,
        "earnings_yield_recurring": [0.10, 0.05, 0.02, np.nan],
        "fwd_ey_1y": [0.12, 0.06, 0.01, np.nan],
        "fwd_ebitda_ev_1y": [0.2, 0.1, 0.05, np.nan],
        "fwd_ocf_yield_1y": [0.1, 0.05, 0.01, 0.3],
        "fwd_p_sales_1y": [-1.0, 0.0, 1.0, np.nan],
        "is_financial": [False, False, False, False],
        "mom_12_1": [0.1, 0.5, -0.2, 0.0],
    })
    out = ffs.derive_v4_ranks(panel)
    r = out["fwd_value_rank"]
    assert r.iloc[0] > r.iloc[1] > r.iloc[2]
    assert np.isnan(r.iloc[3])  # one yield only
    assert out["value_mom_rank"].iloc[0] > out["value_mom_rank"].iloc[2]
    assert np.isnan(out["value_mom_rank"].iloc[3])
    fin = panel.assign(is_financial=[False, False, False, True], earnings_yield_recurring=[0.1, 0.05, 0.02, 0.2])
    out = ffs.derive_v4_ranks(fin)
    assert np.isnan(out["fwd_value_rank"].iloc[3])  # a bank's OCF yield does not count


def test_attach_facts_serves_net_debt_with_the_half_year_staleness_limit():
    price = pd.DataFrame({"entity_id": ["A"] * 2, "date": [ts("2023-06-30"), ts("2024-06-28")]})
    quarters = pd.DataFrame({"entity_id": ["A"], "period_end": [ts("2023-03-31")],
                             "avail_date": [ts("2023-05-15")]})
    for col in ("ttm_rev", "ttm_rev_prev", "ttm_rev_yoy", "ttm_pat", "ttm_pat_prev", "ttm_pat_yoy",
                "q_pat_yoy", "ttm_op", "ttm_op_prev", "shares", "pat_accel"):
        quarters[col] = 10.0
    ocf = pd.DataFrame({"entity_id": ["A"], "period_end": [ts("2023-03-31")],
                        "avail_date": [ts("2023-05-20")], "ttm_ocf": [5.0]})
    equity = ocf.rename(columns={"ttm_ocf": "equity"})
    debt = ocf.rename(columns={"ttm_ocf": "net_debt"}).assign(net_debt=-7.0)
    later = pd.DataFrame({"entity_id": ["A"], "period_end": [ts("2023-06-30")],
                          "avail_date": [ts("2023-07-15")], "net_debt": [3.0]})  # not public on 2023-06-30
    out, stale = ffs.attach_facts(price, quarters, ocf, equity, pd.concat([debt, later], ignore_index=True))
    assert out["net_debt"].iloc[0] == -7.0 and out["pat_accel"].iloc[0] == 10.0
    assert np.isnan(out["net_debt"].iloc[1])  # 2023-06-30 + 300 days < 2024-06-28: stale
    assert stale["debt_period_end"] == 1


def test_guard_vs_mcap_blanks_an_implausible_net_debt():
    panel = pd.DataFrame({"mcap": [100.0, 100.0], "ttm_rev": [10.0, 10.0], "ttm_pat": [1.0, 1.0],
                          "ttm_ocf": [1.0, 1.0], "equity": [50.0, 50.0], "net_debt": [80.0, 9000.0],
                          "is_financial": [False, False]})
    out, counts = ffs.guard_vs_mcap(panel)
    assert out["net_debt"].iloc[0] == 80.0 and np.isnan(out["net_debt"].iloc[1])
    assert counts["net_debt"] == 1


def _ic_panel(seed=12):
    rng = np.random.default_rng(seed)
    dates = pd.date_range("2020-01-31", "2026-06-30", freq="ME")
    n = 40
    panel = pd.DataFrame({"entity_id": np.tile([f"E{i}" for i in range(n)], len(dates)),
                          "date": np.repeat(dates, n), "is_financial": False})
    signal = rng.normal(size=len(panel))
    panel["ret_ex_6m"] = signal + rng.normal(scale=1.0, size=len(panel))
    panel["ret_ex_12m"] = signal + rng.normal(scale=1.0, size=len(panel))
    panel["fwd_ey_1y"] = signal
    panel["fwd_pe_1y"] = -signal
    return panel


def test_prove_return_ic_reads_only_prove_rows_and_keeps_the_sign():
    panel = _ic_panel()
    res = ffs.prove_return_ic(panel)
    assert res["all"]["ret_ex_12m"]["fwd_ey_1y"]["mean_ic"] > 0.3
    assert res["all"]["ret_ex_12m"]["fwd_pe_1y"]["mean_ic"] < -0.3  # cheap P/E = high return: negative IC
    assert res["all"]["ret_ex_12m"]["fwd_ey_1y"]["months"] == 60  # 2021-01 .. 2025-12
    poisoned = panel.copy()
    outside = (poisoned["date"] >= "2026-01-01") | (poisoned["date"] < "2021-01-01")
    poisoned.loc[outside, "ret_ex_12m"] = -poisoned.loc[outside, "fwd_ey_1y"] * 100
    assert ffs.prove_return_ic(poisoned)["all"] == res["all"]


def test_prove_return_ic_scores_an_earlier_build_on_common_rows(tmp_path):
    panel = _ic_panel()
    old = panel[["entity_id", "date"]].assign(fwd_pe_1y=panel["fwd_pe_1y"] * -1.0, fwd_ey_1y=-panel["fwd_ey_1y"],
                                               fwd_ocf_yield_1y=np.nan, implied_pat_growth=np.nan)
    old.to_parquet(tmp_path / "forward_panel.parquet")
    res = ffs.prove_return_ic(panel, {"v3": tmp_path})
    assert res["all"]["ret_ex_12m"]["v3:fwd_ey_1y"]["mean_ic"] < -0.3
    common = res["common_rows"]["v3_vs_v4:fwd_ey_1y"]["ret_ex_12m"]
    assert common["v3"] == pytest.approx(-common["v4"])


def test_newey_west_t():
    rng = np.random.default_rng(3)
    s = pd.Series(0.05 + rng.normal(scale=0.05, size=60))
    t0 = ffs.newey_west_t(s, 0)
    assert t0 == pytest.approx(s.mean() / (s.std(ddof=0) / np.sqrt(60)), rel=1e-3)
    assert ffs.newey_west_t(s, 11) > 0
    assert ffs.newey_west_t(pd.Series([0.1, 0.2]), 5) is None


def test_accuracy_scores_prove_rows_only():
    panel = _model_panel(n_months=78)  # 2020-01 .. 2026-06
    out, _ = ffs.expanding_estimates(panel, start="2021-01-01", min_train=100, variants=True)
    out["est_rev_naive"], out["est_pat_naive"], out["est_ocf_naive"] = out["ttm_rev"], out["ttm_pat"], out["ttm_ocf"]
    out["est_pat_trend"] = out["ttm_pat"]
    base = ffs.accuracy(out)
    hit = out.copy()
    live = hit["date"] >= ffs.LIVE_FROM
    hit.loc[live, "fwd_1y_pat"] = 1e15
    assert json.dumps(ffs.accuracy(hit), sort_keys=True) == json.dumps(base, sort_keys=True)  # NaN-safe
    assert "median_ape" in base["pat"]["model"] and "v3_full_model" in base["pat"]


# (e) T-307: Silo C clean tables preferred over legacy shp_index / nse_insider -- #
def test_load_promoter_prefers_shp_index_clean_over_poisoned_shp_index():
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE isin_entity (isin VARCHAR, entity_id VARCHAR)")
    con.execute("INSERT INTO isin_entity VALUES ('INE001A01001', 'E1'), ('INE002A01001', 'E2')")
    # Poisoned legacy row: the 7405 outlier must never be served.
    con.execute("CREATE TABLE shp_index (isin VARCHAR, quarter_end DATE, promoter_pct DOUBLE, known_at_utc TIMESTAMP)")
    con.execute("INSERT INTO shp_index VALUES ('INE001A01001', DATE '2024-03-31', 7405.0, TIMESTAMP '2024-04-15 09:00:00')")
    con.execute(
        "CREATE TABLE shp_index_clean (isin VARCHAR, entity_id VARCHAR, quarter_end DATE, "
        "promoter_pct DOUBLE, known_at_utc TIMESTAMP)"
    )
    con.execute(
        "INSERT INTO shp_index_clean VALUES "
        "('INE001A01001', 'E1', DATE '2024-03-31', 55.0, TIMESTAMP '2024-04-15 09:00:00'), "
        "('INE002A01001', NULL, DATE '2024-03-31', 40.0, TIMESTAMP '2024-04-15 09:00:00')"
    )
    sessions = pd.DatetimeIndex(["2024-04-15", "2024-04-16"])
    out = ffs.load_promoter(con, sessions)
    assert sorted(out["promoter_pct"].tolist()) == [40.0, 55.0]  # 7405 ignored
    assert sorted(out["entity_id"].tolist()) == ["E1", "E2"]  # NULL entity_id filled from ISIN map
    assert not any(c.endswith(("_x", "_y")) for c in out.columns)


def test_load_insider_prefers_insider_trades_v2_and_respects_superseded():
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE t118_rebal (date DATE)")
    con.execute("INSERT INTO t118_rebal VALUES (DATE '2024-04-30'), (DATE '2024-07-31')")
    con.execute(
        "CREATE TABLE insider_trades_v2 (entity_id VARCHAR, known_at_utc TIMESTAMP, "
        "transaction_type VARCHAR, securities_value_clean DOUBLE, is_superseded BOOLEAN)"
    )
    con.execute(
        "INSERT INTO insider_trades_v2 VALUES "
        "('E1', TIMESTAMP '2024-04-10 09:00:00', 'Buy', 1000.0, false), "
        "('E1', TIMESTAMP '2024-04-11 09:00:00', 'Buy', 999999.0, true), "
        "('E1', TIMESTAMP '2024-04-12 09:00:00', 'Sell', 400.0, false), "
        "('E1', TIMESTAMP '2024-04-12 09:00:00', 'Buy', 0.0, false), "
        "('E2', TIMESTAMP '2024-04-10 09:00:00', 'Buy', 250.0, false)"
    )
    # Poisoned legacy table: must not be read while insider_trades_v2 exists.
    con.execute(
        "CREATE TABLE nse_insider (symbol VARCHAR, acquirer_name VARCHAR, securities_qty DOUBLE, "
        "acquisition_mode VARCHAR, known_at_utc TIMESTAMP, transaction_type VARCHAR, "
        "securities_value DOUBLE, intimation_date VARCHAR)"
    )
    con.execute(
        "INSERT INTO nse_insider VALUES ('POISON', 'X', 1.0, 'Market Purchase', "
        "TIMESTAMP '2024-04-10 09:00:00', 'Buy', 777777.0, '2024-04-10')"
    )
    sessions = pd.bdate_range("2024-01-01", "2024-08-31")
    out = ffs.load_insider(con, sessions)
    got = {(str(d.date()), e): v for d, e, v in zip(out["date"], out["entity_id"], out["insider_net_3m"])}
    assert got == {("2024-04-30", "E1"): 600.0, ("2024-04-30", "E2"): 250.0}


def test_load_insider_v2_handles_uppercase_buy_sell():
    # audit_02 HIGH: BSE v2 sides are 'BUY'/'SELL'; an exact IN ('Buy','Sell')
    # filter in load_insider dropped every BSE row (and mis-signed buys).
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE t118_rebal (date DATE)")
    con.execute("INSERT INTO t118_rebal VALUES (DATE '2024-04-30')")
    con.execute(
        "CREATE TABLE insider_trades_v2 (entity_id VARCHAR, known_at_utc TIMESTAMP, "
        "transaction_type VARCHAR, securities_value_clean DOUBLE, is_superseded BOOLEAN)"
    )
    con.execute(
        "INSERT INTO insider_trades_v2 VALUES "
        "('E1', TIMESTAMP '2024-04-10 09:00:00', 'BUY', 1000.0, false), "
        "('E1', TIMESTAMP '2024-04-11 09:00:00', 'SELL', 400.0, false), "
        "('E1', TIMESTAMP '2024-04-12 09:00:00', 'buy', 100.0, false), "
        "('E1', TIMESTAMP '2024-04-12 09:00:00', 'BUY', 999999.0, true), "
        "('E1', NULL, 'BUY', 5000.0, false), "
        "('E2', TIMESTAMP '2024-04-10 09:00:00', 'PLEDGE', 777.0, false)"
    )
    sessions = pd.bdate_range("2024-01-01", "2024-08-31")
    out = ffs.load_insider(con, sessions)
    got = {(str(d.date()), e): v for d, e, v in zip(out["date"], out["entity_id"], out["insider_net_3m"])}
    # BUY 1000 - SELL 400 + buy 100 = 700; superseded/undated/PLEDGE excluded.
    assert got == {("2024-04-30", "E1"): 700.0}


# (f) T-307 follow-up fixes on the assembled snapshot/panel: F03, F19, F25 ----- #
def test_trailing_extreme_yields_guard_even_without_a_forward_estimate():
    """F03: extreme trailing earnings/OCF yields guard (and blank) even when est_pat_1y is NaN."""
    panel = pd.DataFrame({
        "entity_id": ["A", "B", "C"],
        "date": [ts("2023-06-30")] * 3,
        "mcap": [100.0, 100.0, 100.0],
        "ttm_rev": [5e8, 5e8, 5e8],
        "ttm_pat": [10.0, 10.0, 10.0],
        "ttm_pat_recurring": [10.0, 10.0, 10.0],
        "earnings_yield": [5.0, 0.1, 0.1],   # A: |ey| > FWD_EY_MAX
        "ocf_yield": [0.1, 4.0, 0.1],         # B: |ocf_yield| > TRAILING_OCF_YIELD_MAX
        "est_pat_1y": [np.nan, np.nan, 5.0],
        "est_ocf_1y": [np.nan, np.nan, 9.0],
        "est_rev_1y": [6e8, 6e8, 6e8],
    })
    out = ffs.derive_forward_valuation(panel)
    assert out["fwd_valuation_guard"].tolist() == [True, True, False]
    for col in (*ffs.FWD_VALUATION_COLS, *ffs.TRAILING_VALUATION_COLS):
        if col in out:
            assert out.loc[0:1, col].isna().all(), col
    assert out["earnings_yield"].iloc[2] == 0.1
    assert out["ocf_yield"].iloc[2] == 0.1
    assert out["fwd_ey_1y"].iloc[2] == pytest.approx(0.05)


def test_sanitise_filed_shares_fixes_pow10_by_eps_and_blanks_unverified():
    """F19: a 1e5x slip verified by same-filing PAT/BasicEPS is divided back; unverified slips blank."""
    filed = pd.DataFrame({
        "entity_id": ["A", "B", "C", "D", "E"],
        "period_end": pd.to_datetime(["2024-03-31"] * 5),
        "known": pd.to_datetime(["2024-05-20"] * 5),
        # A: true 2e7 x 1e5 (PAT/EPS = 2e9/100 = 2e7); B: true 2e7 x 1e6, no EPS evidence;
        # C: tiny count (1e3 x close 100 < 1e6); D: plausible; E: no PIT close within 30d
        "shares": [2e12, 2e13, 1e3, 2e7, 1e15],
        "pat": [2e9, np.nan, np.nan, 2e9, np.nan],
        "eps_basic": [100.0, np.nan, np.nan, 100.0, np.nan],
    })
    px_daily = pd.DataFrame({
        "entity_id": ["A", "A", "B", "C", "D", "E"],
        "date": pd.to_datetime(["2024-04-01", "2024-05-19", "2024-05-19", "2024-05-19",
                                "2024-05-19", "2024-03-01"]),
        "close": [999.0, 100.0, 100.0, 100.0, 100.0, 100.0],
    })
    out, counts = ffs.sanitise_filed_shares(filed, px_daily)
    got = dict(zip(out["entity_id"], out["shares"]))
    assert got["A"] == pytest.approx(2e7)       # 2e12 / 1e5, verified by PAT/BasicEPS
    assert np.isnan(got["B"]) and np.isnan(got["C"])  # unverified implausible counts blanked
    assert got["D"] == 2e7                      # plausible: untouched
    assert got["E"] == 1e15                     # no close within 30D: untouched
    assert counts == {"fixed_pow10_by_eps": 1, "blanked_implausible": 2}


def test_fill_unknown_sector_replaces_null_and_blank_sectors():
    """F25: null/blank/whitespace sectors become "unknown"; real labels are stripped, kept."""
    panel = pd.DataFrame({"sector": [None, " ", "", " Tech ", "Finance", np.nan]})
    out = ffs.fill_unknown_sector(panel)
    assert out["sector"].tolist() == ["unknown", "unknown", "unknown", "Tech", "Finance", "unknown"]
    assert ffs.fill_unknown_sector(pd.DataFrame({"entity_id": ["A"]}))["sector"].tolist() == ["unknown"]
