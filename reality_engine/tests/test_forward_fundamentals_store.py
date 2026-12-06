"""T-260 forward fundamentals store: synthetic checks, no store or snapshot is opened."""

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
                "_est_rev_v2", "_est_pat_v2", "_est_rev_anchor"):
        assert out[col].notna().any()
    assert not any(c.startswith("_") for c in ffs.COLUMNS)
    assert len(ffs.COLUMNS) == 63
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


def test_symbol_windows_join_a_truncated_history_to_the_older_one():
    old = pd.DataFrame({"symbol": ["H"], "isin": ["I1"], "first_date": ["2018-08-06"], "last_date": ["2026-10-23"]})
    new = pd.DataFrame({"symbol": ["H"], "isin": ["I1"], "first_date": ["2026-11-11"], "last_date": ["2026-12-04"]})
    out = ffs.symbol_windows(old, new)
    assert out[["first_date", "last_date"]].values.tolist() == [[ts("2018-08-06"), ts("2026-12-04")]]
