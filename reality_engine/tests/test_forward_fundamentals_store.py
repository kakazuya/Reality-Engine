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


def test_symbol_windows_join_a_truncated_history_to_the_older_one():
    old = pd.DataFrame({"symbol": ["H"], "isin": ["I1"], "first_date": ["2018-08-06"], "last_date": ["2026-10-23"]})
    new = pd.DataFrame({"symbol": ["H"], "isin": ["I1"], "first_date": ["2026-11-11"], "last_date": ["2026-12-04"]})
    out = ffs.symbol_windows(old, new)
    assert out[["first_date", "last_date"]].values.tolist() == [[ts("2018-08-06"), ts("2026-12-04")]]
