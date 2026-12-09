"""T-259 info speed: pure helpers and the price-path arithmetic on a synthetic in-memory snapshot."""

from __future__ import annotations

import duckdb
import numpy as np
import pandas as pd
import pytest

from reality_engine.research import info_speed as s


def _sessions(n=10, start="2024-01-01"):
    return pd.bdate_range(start, periods=n)


def test_time_bucket_pre_open_market_post_close_and_holiday():
    sess = _sessions()
    utc = pd.to_datetime([
        "2024-01-02 03:00:00",  # 08:30 IST, session day -> pre_open
        "2024-01-02 05:00:00",  # 10:30 IST -> market
        "2024-01-02 10:00:00",  # 15:30 IST exactly -> market (rule is "at or before 15:30")
        "2024-01-02 10:01:00",  # 15:31 IST -> post_close
        "2024-01-06 05:00:00",  # Saturday -> post_close
    ], utc=True)
    got = s.time_bucket(pd.Series(utc), sess).tolist()
    assert got == ["pre_open", "market", "market", "post_close", "post_close"]


def test_half_life_first_k_reaching_half_of_day60():
    assert s.half_life({0: 0.01, 1: 0.02, 5: 0.03, 20: 0.035, 60: 0.04}) == 1.0
    assert s.half_life({0: 0.03, 60: 0.04}) == 0.0
    assert np.isnan(s.half_life({0: 0.01, 60: -0.02}))


def test_placebos_deterministic_outside_window_and_inside_history():
    anchors = pd.DataFrame({"eid": [0, 1], "company": ["A", "B"], "j0": [400, 300]})
    max_j = pd.Series({"A": 800, "B": 340})
    p1 = s.draw_placebos(anchors, max_j, per_event=50)
    p2 = s.draw_placebos(anchors, max_j, per_event=50)
    pd.testing.assert_frame_equal(p1, p2)
    gap = (p1["j0"] - p1["eid"].map({0: 400, 1: 300})).abs()
    assert (gap >= s.PLACEBO_MIN_GAP).all() and (gap <= s.PLACEBO_SPAN).all()
    last = p1["company"].map(max_j)
    assert (p1["j0"] + 60 <= last).all() and (p1["j0"] > s.RUNUP).all()


def test_fama_macbeth_beta_recovers_continuation_slope():
    rng = np.random.default_rng(1)
    rows = []
    for m in range(24):
        x = rng.normal(0, 0.05, 200)
        rows.append(pd.DataFrame({"month": f"2024-{m:02d}", "p0": x, "p60": x + 0.3 * x + rng.normal(0, 0.01, 200)}))
    beta, t, months = s.fama_macbeth_beta(pd.concat(rows), 60)
    assert months == 24 and abs(beta - 0.3) < 0.02 and t > 10


def test_pick_results_prefers_consolidated_first_filing_and_seasonal_change():
    # F12 (9 Dec 2026): the pre-F12 expectation (always Consolidated pat=130) encoded the
    # look-ahead defect -- with <4 Consolidated periods public the causal basis is
    # Standalone, so the first Standalone filings (90, then 50) are served and the
    # later Consolidated 130/999 never override them.
    rows = pd.DataFrame({
        "isin": ["I1"] * 5,
        "consolidated": ["Consolidated", "Non-Consolidated", "Consolidated", "Consolidated", "Non-Consolidated"],
        "period_start": ["2023-04-01", "2023-04-01", "2024-04-01", "2024-04-01", "2024-04-01"],
        "period_end": ["2023-06-30", "2023-06-30", "2024-06-30", "2024-06-30", "2024-06-30"],
        "known_at_utc": pd.to_datetime(["2023-08-01", "2023-08-01", "2024-08-01", "2024-08-05", "2024-07-30"]),
        "pat": [100.0, 90.0, 130.0, 999.0, 50.0],
    })
    got = s.pick_results(rows).sort_values("period_end")
    assert got["basis"].tolist() == ["S", "S"]
    last = got.iloc[-1]
    assert last["pat"] == 50.0 and last["pat_prev"] == 90.0 and last["d_pat"] == -40.0


def test_pick_results_value_accepted_revision_row_wins_over_null_original():
    """Round 7 (B_check_7 critical): the original filing serves pat=NULL at
    its own known_at; the confirmed PAT arrives as a value_accepted revision
    row at the confirming known_at. pick_results must pick the first
    NON-NULL pat per (entity, period) -- drop_duplicates keep='first' on the
    raw order would keep the NULL row and lose the confirmed value. A period
    whose PAT is quarantined outright (no revision row) keeps a NaN row."""
    rows = pd.DataFrame({
        "isin": ["I1"] * 5,
        "consolidated": ["Non-Consolidated"] * 5,
        "period_start": ["2022-04-01", "2023-04-01", "2023-04-01", "2023-07-01", "2023-10-01"],
        "period_end": ["2022-06-30", "2023-06-30", "2023-06-30", "2023-09-30", "2023-12-31"],
        "known_at_utc": pd.to_datetime(["2022-08-01", "2023-08-01", "2023-11-01",
                                        "2023-11-01", "2024-02-01"], utc=True),
        "revision_reason": ["filed", "filed", "value_accepted", "filed", "filed"],
        "pat": [90.0, np.nan, 50.0, 55.0, np.nan],  # served PAT: NULL original, confirmed revision
    })
    got = s.pick_results(rows).sort_values("period_end").reset_index(drop=True)
    confirmed = got[got["period_end"] == pd.Timestamp("2023-06-30")].iloc[0]
    assert confirmed["known_at_utc"] == pd.Timestamp("2023-11-01", tz="UTC")  # confirming time, not 2023-08-01
    assert confirmed["pat"] == 50.0 and confirmed["pat_prev"] == 90.0 and confirmed["d_pat"] == -40.0
    quar = got[got["period_end"] == pd.Timestamp("2023-12-31")].iloc[0]
    assert pd.isna(quar["pat"]) and pd.isna(quar["d_pat"])
    # Truncation: as of before confirmation the pick sees only the NULL
    # original (pat NaN); as of confirmation it sees the confirmed value.
    asof = pd.Timestamp("2023-10-01", tz="UTC")
    trunc = s.pick_results(rows[pd.to_datetime(rows["known_at_utc"], utc=True) <= asof])
    trow = trunc[trunc["period_end"] == pd.Timestamp("2023-06-30")]
    assert len(trow) == 1 and pd.isna(trow.iloc[0]["pat"])


def test_net_by_day_sign_and_zero_dropped():
    fr = pd.DataFrame({"company": ["A", "A", "B", "B"], "day": [1, 1, 1, 1], "value": [5.0, -2.0, 3.0, -3.0],
                       "known_at_utc": pd.to_datetime(["2024-01-02"] * 4)})
    g = s.net_by_day(fr, ["company", "day"])
    assert g["company"].tolist() == ["A"] and g["direction"].tolist() == [1] and g["net"].tolist() == [3.0]


@pytest.fixture()
def tiny_con():
    """A 2-stock snapshot: stock S doubles its excess on day 0 and drifts after; benchmark flat."""
    con = duckdb.connect()
    dates = pd.bdate_range("2019-01-01", periods=120)
    bm = pd.DataFrame({"index_name": "NIFTY 500", "date": dates, "tri": 100.0})
    px = []
    for ent in ("S", "T"):
        close = np.full(len(dates), 10.0)
        if ent == "S":
            close[50:] = 11.0        # +10% on day 0 (index 50)
            close[55:] = 12.1        # +10% more by session 5
        for i, d in enumerate(dates):
            px.append({"exch": "NSE", "entity_id": ent, "date": d, "isin": f"IN{ent}", "close": close[i],
                       "adj_open": 10.5 if (ent == "S" and i == 50) else close[i], "adj_close": close[i],
                       "tr_close": close[i]})
    con.register("bm_df", bm)
    con.register("px_df", pd.DataFrame(px))
    con.execute("CREATE TABLE index_tri AS SELECT * FROM bm_df")
    con.execute("CREATE TABLE px_daily AS SELECT * FROM px_df")
    yield con, dates
    con.close()


def test_anchor_and_paths_on_synthetic_prices(tiny_con):
    con, dates = tiny_con
    cal = s.build_prices(con, start="2019-01-01")
    assert len(cal) == 120
    ev = pd.DataFrame({"eid": [0, 1], "company": ["S", "S"],
                       "day0": [dates[50], dates[50] - pd.Timedelta(days=1)]})  # second lands on a weekend/holiday gap
    anc = s.anchor_events(con, ev)
    assert set(anc["j0"]) <= {50 + 1, 49 + 1} and (anc.loc[anc["eid"].eq(0), "j0"] == 51).all()
    pth = s.paths(con, anc.assign(key=anc["eid"].astype(str))[["key", "company", "j0"]]).set_index("key")
    row = pth.loc["0"]
    assert row["p0"] == pytest.approx(0.10)
    assert row["p5"] == pytest.approx(0.21)
    assert row["gap"] == pytest.approx(0.05) and row["intraday"] == pytest.approx(11.0 / 10.5 - 1)
    assert row["runup"] == pytest.approx(0.0)
