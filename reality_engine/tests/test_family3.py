"""Fresh, hand-computed cases for the count-only third family."""
from datetime import date, timedelta
from statistics import NormalDist

import numpy as np
import pytest

from reality_engine.harness import signals_f3 as f
from reality_engine.harness.cards.h01_pead import quarter_back
from reality_engine.harness.data import Calendar


def calendar(start="2024-01-01", n=100):
    first = date.fromisoformat(start)
    return Calendar.normal_sessions(first + timedelta(days=i) for i in range(n))


def test_exact_four_day_accumulation_not_one_big_trade():
    value = np.full((25, 3), 100.)
    value[-4:, 0] = 150
    value[-3:, 1] = 500
    value[-4:, 2] = 150
    pct = np.full_like(value, 50)
    pct[0, 2] = np.nan
    score = f.delivery("H03_v2", value, pct)
    assert score[0] == pytest.approx(1.4)
    assert np.isnan(score[1:]).all()


def test_spike_needs_both_gates_and_valid_history():
    value = np.full((21, 5), 100.)
    pct = np.full_like(value, 50)
    value[-1] = [250, 249, 400, 250, 250]
    pct[-1] = [60, 60, 59, 60, 101]
    pct[0, 3] = 0
    score = f.delivery("H05_v2", value, pct)
    assert score[0] == 3
    assert np.isnan(score[1:]).all()


def test_pre_results_cannot_use_later_replacement_or_published_quarter():
    cal = calendar()
    d = cal.days
    q = date(2023, 12, 31)
    notices = [(f.cut(d[10]) - timedelta(seconds=1), d[20]), (f.cut(d[16]), d[30])]
    args = cal, "A", q, notices
    assert f.meeting(*args, {}, None) == (15, 10)
    assert f.meeting(*args, {}, f.cut(d[14])) is None
    assert f.meeting(cal, "A", q, [(f.cut(d[10]), d[20])], {}, None) is None
    assert f.meeting(cal, "A", q, [notices[0], (notices[0][0], d[22])], {}, None) is None
    published = {("A", q): dict(public_by=f.cut(d[12]), known_at=f.cut(d[13]))}
    assert f.meeting(*args, published, None) is None


def test_both_checked_surprises_and_first_available_cutoff():
    cal = calendar()
    d = cal.days
    q = date(2023, 12, 31)
    # Earlier YoY differences are 1,2,3,4,1,2,3,4. Current difference 2.
    values = [10, 2, 4, 6, 8, 1, 2, 3, 4, 0, 0, 0, 0]
    filings = [dict(period_end=quarter_back(q, k), basis="Standalone", bank=False,
                    PAT=x, RevenueFromOperations=x, known=f.cut(d[5 if k == 0 else 0]))
               for k, x in enumerate(values)]
    row = dict(state="usable", public_by=f.cut(d[3]), known_at=f.cut(d[4]))
    table = {("A", q): row}
    args = cal, "A", q, filings, filings[0]["known"], table
    assert f.drift(*args)[0] == 6
    assert f.drift(*args)[1] == pytest.approx(2 / (10 / 7)**0.5)
    row["known_at"] = f.cut(d[6])
    assert f.drift(*args) is None
    row.update(known_at=f.cut(d[4]), state="wide")
    assert f.drift(*args) is None
    row["state"] = "usable"
    filings[0]["RevenueFromOperations"] = 2
    assert f.drift(*args) is None


def test_lagged_regime_uses_one_basket_and_ignores_today():
    days = calendar().days
    flows = {days[0]: (1, 1), days[1]: (0, 3), days[2]: (2, np.nan)}
    assert f.flow_on(days, 1, flows)
    assert not any(f.flow_on(days, i, flows) for i in (0, 2, 3, 4))
    names = f.basket(np.ones(17), [f"IN{16-j:02d}" for j in range(17)])
    assert list(names) == list(range(16, 1, -1))


def test_boundaries_before_occupancy_and_independent_pooled_count():
    cal = calendar("2024-12-16", 45)
    # 30 Dec signal crosses into tune. In pooled it blocks 1 Jan through 7 Jan.
    events = [(10, ("A",)), (12, ("A",)), (15, ("A",)), (16, ("A",))]
    counts = f.count(cal, "H05_v2", events)
    assert [counts[k]["events"] for k in ("fit", "tune", "dev_2021_2025")] == [0, 1, 2]
    assert counts["audit"]["shared_outcome_days"] == counts["audit"]["shared_forecast_rows"] == 0
    assert counts["audit"]["excluded_boundary_crossing"] == 1
    assert counts["tune"]["live_days"] == 6


def test_macro_power_counts_shocks_and_does_not_pretend_15_independent_dates():
    cal = calendar()
    events = [(0, tuple(range(15))), (2, tuple(range(15, 30)))]
    row = f.count(cal, "H08_v2", events)["fit"]
    assert row["events"] == 1 and row["live_days"] == 6
    assert row["mde80"] is None
    n = NormalDist()
    scale = ((.02**2 / 15 + .007**2) / 24)**.5
    assert f.power(np.full(24, 15), 24)["first_bh"] == pytest.approx(
        (n.inv_cdf(1 - .05 / 326) + n.inv_cdf(.8)) * scale)


def test_refuse_any_2026_calendar():
    with pytest.raises(ValueError, match="2026"):
        f.count(calendar("2025-12-31"), "H08_v2", [])


def test_feature_projection_works_without_outcome_columns():
    import duckdb
    from reality_engine.harness import count_family3 as run

    with duckdb.connect() as c:
        c.execute("""CREATE TABLE px_daily(entity_id VARCHAR, isin VARCHAR, date DATE,
            exch VARCHAR, segment VARCHAR, value_inr DOUBLE, delivery_pct DOUBLE, deliverable_qty INT);
            CREATE TABLE px_nse(entity_id VARCHAR, isin VARCHAR, date DATE, close DOUBLE);
            CREATE TABLE px_bse AS SELECT * FROM px_nse WHERE false;
            CREATE TABLE security_master(isin VARCHAR, issuer VARCHAR);
            INSERT INTO security_master VALUES ('IA','A'),('IB','B'),('IC','C');
            INSERT INTO px_daily VALUES
            ('A','IA','2024-01-01','NSE','EQ',100,52,3),
            ('B','IB','2024-01-01','NSE','BE',100,100,4),
            ('C','IC','2024-01-01','BSE','A',100,52,0);
            INSERT INTO px_nse VALUES ('A','IA','2024-01-01',10),
            ('B','IB','2024-01-01',20),('B','IB','2024-01-01',20);
            INSERT INTO px_bse VALUES ('C','IC','2024-01-01',9);""")
        result = run.project(c, date(2024, 1, 1), date(2024, 1, 1)).set_index("entity_id")
        assert set(result.columns) == {"date", "isin", "value_inr", "pct", "floor_ok"}
        assert result.loc["A", "floor_ok"] and result.loc["A", "pct"] == 52
        assert not result.loc[["B", "C"], "floor_ok"].any()
        assert result.loc[["B", "C"], "pct"].isna().all()
        with pytest.raises(ValueError, match="2026"):
            run.project(c, date(2024, 1, 1), date(2026, 1, 1))


def test_weekly_liquidity_excludes_today_and_rejects_holes():
    from reality_engine.harness import count_family3 as run

    v = np.full((6, 4), 100_000_000.)
    v[-1] = [1, 1e10, 1e10, 1e10]
    v[0] = [1e8, 99_999_999, np.nan, -1]
    week = run.weekly(v)
    assert np.isnan(week[:5]).all()
    assert week[5, 0] == 1e8 and week[5, 1] < 1e8
    assert np.isnan(week[5, 2:]).all()


def test_broken_window_and_unavailable_coverage_cannot_trigger():
    from reality_engine.harness import count_family3 as run

    days = calendar().days
    v = np.full((25, 3), 1e8)
    breaks = np.zeros_like(v, dtype=bool)
    breaks[0, 0] = breaks[1, 1] = True
    v[0, 2] = np.nan
    assert list(run.window(days[:25], v, breaks)) == [True, False, False]


def test_pinned_cash_input_refuses_changed_or_future_rows(tmp_path):
    from reality_engine.harness import count_family3 as run
    from reality_engine.harness.data import file_sha256

    path = tmp_path / "cash.json"
    path.write_text('[["2025-01-01",1,2]]')
    digest = file_sha256(path)
    assert run.cash(path, digest) == {date(2025, 1, 1): (1, 2)}
    path.write_text('[["2026-01-01",1,2]]')
    with pytest.raises(ValueError, match="digest"):
        run.cash(path, digest)
    with pytest.raises(ValueError, match="2026"):
        run.cash(path, file_sha256(path))


def test_underpowered_dates_cannot_be_replaced_by_stock_count():
    cal = calendar("2021-01-01", 1826)
    starts = [i for i, day in enumerate(cal.days) if day.year < 2025 and day.day == 8]
    tune = [i for i, day in enumerate(cal.days) if day.year == 2025][::7]
    hits = [(i, tuple(range(15))) for i in starts + tune[:29]]
    assert f.count(cal, "H08_v2", hits)["size_shortfalls"] == ["tune_events"]
    hits.append((tune[29], tuple(range(15))))
    assert f.count(cal, "H08_v2", hits)["size_shortfalls"] == []


def test_count_refuses_an_edited_protocol(tmp_path):
    from reality_engine.harness import count_family3 as run

    run.verify_plan()
    changed = tmp_path / "edited.md"
    changed.write_text("different threshold")
    with pytest.raises(ValueError, match="protocol"):
        run.verify_plan(changed)


def test_scan_uses_only_eligible_cells_and_one_frozen_day():
    from types import SimpleNamespace
    from reality_engine.harness import count_family3 as run

    cal = Calendar(calendar("2020-11-30", 50).days[:25])
    v = np.full((25, 3), 1e8)
    v[-1] *= 3
    pct = np.full_like(v, 50.)
    pct[-1] = 65.
    split = np.zeros_like(v, bool)
    split[-1, 1] = True
    p = SimpleNamespace(value=v, pct=pct, split=split, breaks=np.zeros_like(split),
                        entities=list("ABC"), isins=list("XYZ"), isin_code=np.tile(np.arange(3), (25, 1)))
    all_ok = np.zeros_like(split)
    all_ok[-1] = True
    covered = all_ok.copy()
    covered[-1, 2] = False
    results = {"H01_v4": {24: {"A": 1, "C": 2}}, "H06_v3": {}}
    events, _ = run.scan(cal, p, {"all": all_ok, "covered": covered}, results, {cal.days[23]: (2, 1)})
    assert events["H05_v2", "all"] == [(24, (0,)), (24, (2,))]
    assert events["H05_v2", "covered"] == [(24, (0,))]
    assert events["H01_v4", "all"] == [(24, (2,)), (24, (0,))]
    assert events["H08_v2", "covered"] == [(24, (0, 1))]
