"""Family three. All dates, filings, prices and ledgers here are made up."""
from datetime import date, timedelta
from types import SimpleNamespace

import numpy as np
import pytest

from reality_engine.harness import matching_f3 as match
from reality_engine.harness.data import Calendar
from reality_engine.harness.signals_f3 import cut


def test_meeting_shadow_is_an_audit_only():
    cal = Calendar.normal_sessions(date(2024, 1, 1) + timedelta(days=i) for i in range(40))
    d = cal.days
    notices = {("X", date(2023, 12, 31)): [(cut(d[0]), d[20])]}
    row = dict(entity_id="X", period_end="2023-12-31", known_at=cut(d[16]), public_by=cut(d[14]))
    assert match.hidden_releases(cal, notices, [row], {}) == {2024: 1}
    row["public_by"] = cut(d[15])
    assert not match.hidden_releases(cal, notices, [row], {})


def test_same_third_no_active_or_nonquiet_and_minimum_five():
    eligible = np.arange(21)
    turnover = np.arange(21, dtype=float)
    quiet = np.ones(21, bool)
    quiet[4] = False
    pools = match.thirds(eligible, turnover, {1, 2, 9}, quiet)
    assert set(pools[1]) == {0, 3, 5, 6}
    assert pools[1] == pools[2]
    assert set(pools[9]) == set(range(7, 14)) - {9}
    # The smallest third has only four controls. Never borrow from the next.
    result = match.paired({1: [1.]}, {1: [match.Control(0, 1, j, 0.) for j in pools[1]]})
    assert result["placebo_p"] is None


def test_control_admission_is_paired_and_cannot_double_book():
    # First event needs five controls and occupies all five through day 9.
    # Second event on day 9 has none. Fifth of six unmatched would be wrong.
    pool = [match.Control(1, 9, j, .01) for j in range(5)]
    occupied = [match.Control(9, 12, j, .01) for j in range(5)]
    events = {1: [.1] * 5, 2: [100.]}
    out = match.paired(events, {1: pool, 2: occupied})
    assert out["placebo_unmatched"] == 1
    assert out["placebo_observed"] == pytest.approx(.1)
    assert out["placebo_p"] == .002
    assert out["placebo_mean"] == pytest.approx(.01)
    assert out == match.paired(events, {1: pool, 2: occupied})
    events[2].append(100.)
    assert match.paired(events, {1: pool, 2: occupied})["placebo_p"] is None


def test_basket_placebo_honours_cross_quarter_lock():
    # Two different constituent lists, but only one market clock.
    q1 = [match.Control(i, 70, None, .1) for i in range(50, 55)]
    q2 = [match.Control(i, i + 5, None, .1) for i in range(61, 66)]
    out = match.paired({1: [.1], 2: [.1]}, {1: q1, 2: q2})
    assert out["placebo_unmatched"] == 1 and out["placebo_p"] is None


def test_basket_placebo_uses_both_lagged_flows_and_rebuilds_ranks():
    days = tuple(date(2024, 3, 1) + timedelta(days=i) for i in range(45))
    flows = {days[19]: (1, 1), days[20]: (1, 0), days[21]: (None, -1),
             days[22]: (np.nan, 1), days[30]: (-1, 1)}
    eligible = np.arange(16)
    names = [f"IN{i:02d}" for i in eligible]
    controls = match.basket_controls(days, flows, lambda i: (eligible,
        eligible.astype(float) * (1 if i == 21 else -1), names))
    assert controls == {(2024, 1): [(21, tuple(range(15, 0, -1)))],
                        (2024, 2): [(31, tuple(range(15)))]}


def test_window_rejects_zero_trade_and_bad_delivery_only_for_delivery_cards():
    p = SimpleNamespace(value=np.ones((25, 4)), pct=np.full((25, 4), 40.),
                        breaks=np.zeros((25, 4), bool), split=np.zeros((25, 4), bool))
    p.value[9, 0] = 0
    p.pct[5, 1] = np.nan
    p.split[24, 2] = True
    p.breaks[1, 3] = True
    days = [date(2024, 1, 1) + timedelta(days=i) for i in range(25)]
    assert list(match.eligible(days, p, 24, np.arange(4), "H06_v3")) == [1, 2, 3]
    assert list(match.eligible(days, p, 24, np.arange(4), "H05_v2")) == [3]
    assert not len(match.eligible(days, p, 24, np.arange(4), "H03_v2"))


def test_purge_before_occupancy_and_late_basket_release():
    from reality_engine.harness import score_family3 as score
    from reality_engine.harness.splits import FIT, TUNE, DEV

    days = Calendar.normal_sessions(date(2024, 12, 16) + timedelta(days=i) for i in range(60)).days
    cal = Calendar(days)
    # 30 Dec crosses fit. In pooled, first basket stays locked to index 20.
    calls = []
    def outcome(i, j, h, end):
        calls.append((i, j, end))
        return dict(i=i, j=j, entry=days[i+1], release_date=days[20 if i == 10 and j == 1 else i+1+h])
    m = SimpleNamespace(panel=SimpleNamespace(calendar=cal), index={d: i for i, d in enumerate(days)},
                        fill_block=lambda i, j: None, outcome=outcome)
    hits = [(i, (0, 1)) for i in (10, 12, 16, 19, 20)]
    admitted, _, audit = score.admit(m, "H08_v2", hits)
    assert not admitted[FIT]
    assert [e[0]["i"] for e in admitted[TUNE]] == [12, 19]
    assert [e[0]["i"] for e in admitted[DEV]] == [10, 20]
    assert audit["split"]["excluded_boundary_crossing"] == 1
    assert all(end.year == 2025 for _, _, end in calls)


def test_sealed_dates_refused_before_market_lookup():
    from reality_engine.harness import score_family3 as score
    cal = Calendar([date(2025, 12, 31), date(2026, 1, 1)])
    with pytest.raises(ValueError, match="2026"):
        score.admit(SimpleNamespace(panel=SimpleNamespace(calendar=cal)), "H06_v3", [])


@pytest.fixture(scope="module")
def synthetic(tmp_path_factory):
    from reality_engine.tests.test_harness_step5_family2 import inputs_for
    from reality_engine.harness import run_family2, run_step5, step5_data

    folder = tmp_path_factory.mktemp("f3")
    inputs = inputs_for(folder, names=30, plant="H06", strength=.006)
    snapshot, spec = step5_data.open_development(inputs, root=folder)
    with snapshot:
        panel, masks = run_step5.load(snapshot, spec)
        # Deterministic equal turnover thirds. One persistent burst and one isolated spike.
        panel.value_inr[:] = 2e8
        panel.adtv20 = np.full_like(panel.adtv20, 2e8)
        panel.delivery_pct[:] = 50
        panel.value_inr[370:375, 1] = 4e8
        panel.value_inr[420, 2] = 8e8
        panel.delivery_pct[420, 2] = 75
        masks["covered"] = masks["all"].copy()
        flows = {d: (1, 1 if i % 12 == 0 else -1) for i, d in enumerate(panel.calendar.days)}
        inputs = match.prepare(snapshot.connection, panel, masks, flows)
        market = run_family2._market(snapshot, spec, panel)
        yield market, inputs


def test_all_five_rules_through_shared_market_and_costs(synthetic):
    from reality_engine.harness import score_family3 as score
    from reality_engine.harness.splits import FIT, TUNE, DEV
    market, inputs = synthetic
    got = score._score(market, inputs)
    assert len(got) == 10
    for vid, grid in got.items():
        assert set(grid) == {FIT, TUNE, DEV}
        row = grid[DEV]
        assert row["n_events"] > 0
        assert row["mean_net_excess_50bp"] == pytest.approx(row["mean_net_excess"] - .002)
        assert len(row["monthly"]) == 60
        assert row["book"]["main"] and row["book"]["second"]
        assert row["p"] >= row["p_registered"]
        if vid.startswith("H06"):
            assert row["mean_net_excess"] < 0
            assert row["gates"]["stability"] != "pass"
        if vid.startswith("H08"):
            assert row["n_events"] * 15 >= sum(row["exit_status"].values()) > row["n_events"]
            assert grid[TUNE]["n_events"] < 30 and row["p"] == 1
        if vid.startswith("H05"):
            assert row["n_events"] == 1
            assert row["placebo_p"] is not None
            assert row["gates"]["stability"] == "insufficient"


def test_quiet_pool_excludes_public_results_and_binds_panel(synthetic):
    from reality_engine.harness import score_family3 as score
    market, inputs = synthetic
    hits = inputs.events["H01_v4", "all"]
    assert hits
    for i, (j,) in hits:
        assert j not in inputs.pools["H01_v4", "all"].get((i, j), ())
    with pytest.raises(ValueError, match="panel"):
        score._score(SimpleNamespace(panel=object()), inputs)


def test_earlier_p_by_id_from_synthetic_ledgers_only(tmp_path, monkeypatch):
    import duckdb
    import json
    from reality_engine.harness import correction_f3 as correction, multiple, ledger
    from reality_engine.harness.data import file_sha256

    old = tmp_path / "old.duckdb"
    first = tmp_path / "first.duckdb"
    second = tmp_path / "second.duckdb"
    october = multiple.october_list()
    one = multiple.step5_list()
    with duckdb.connect(str(old)) as db:
        db.execute("create table variants(row_id varchar primary key, p double)")
        db.execute("insert into variants select unnest(?), 0.25", [october["row_ids"][::-1]])
    for path, ids, freeze in [(first, one["variant_ids"], "first"),
                              (second, correction.SECOND_IDS, correction.SECOND_FREEZE)]:
        rows = {vid: {"p": (i + 1) / 100} for i, vid in enumerate(ids)}
        with duckdb.connect(str(path)) as db:
            db.execute("create table step5_correction(freeze_id varchar, results json)")
            db.execute("insert into step5_correction values (?, ?)",
                       [freeze, json.dumps(dict(freeze_id=freeze, variants=rows, family_size=316))])
    for manifest, db, constant in [(october, old, "OCTOBER_SHA256"), (one, first, "STEP5_SHA256")]:
        manifest.update(ledger=str(db), ledger_sha256=file_sha256(db))
        path = db.with_suffix(".json")
        path.write_text(json.dumps(manifest))
        monkeypatch.setattr(multiple, constant, ledger.plan_file_sha256(path))
    args = old.with_suffix(".json"), first.with_suffix(".json"), second
    prior = correction.earlier(*args, file_sha256(second))
    assert len(prior) == 316 and prior[october["row_ids"][100]] == .25
    assert prior[correction.SECOND_IDS[-1]] == .26
    assert prior[one["variant_ids"][0]] == .01
    with pytest.raises(ValueError, match="digest"):
        correction.earlier(*args, "0" * 64)
    with duckdb.connect(str(second)) as db:
        db.execute("update step5_correction set freeze_id='other'")
    with pytest.raises(ValueError, match="freeze"):
        correction.earlier(*args, file_sha256(second))


def test_correction_counts_all_rows_and_rejects_incomplete_or_forged(synthetic):
    from reality_engine.harness import correction_f3 as correction, score_family3 as score
    from reality_engine.harness.splits import DEV
    from reality_engine.harness import multiple

    market, prepared = synthetic
    grids = score._score(market, prepared)
    ids = multiple.october_list()["row_ids"] + multiple.step5_list()["variant_ids"] + correction.SECOND_IDS
    history = dict.fromkeys(ids, .5)
    out = correction.correct(grids, history)
    assert out["family_size"] == 326 and len(out["variants"]) == 10
    assert all(not row["passes"] for row in out["variants"].values())
    assert all(row["p"] == 1 for v, row in out["variants"].items() if v.startswith("H08"))
    with pytest.raises(ValueError, match="316"):
        correction.correct(grids, {**history, "alien": .5})
    vid = next(iter(grids))
    with pytest.raises(ValueError, match="ten"):
        correction.correct({vid: grids[vid]}, history)
    grids[vid][DEV]["p"] = 0
    with pytest.raises(ValueError, match="inconsistent"):
        correction.correct(grids, history)


def test_untyped_postponement_audit_does_not_change_notice():
    import duckdb
    from reality_engine.harness.data import IST
    from datetime import datetime
    with duckdb.connect() as db:
        db.execute("""create table security_master(isin varchar, issuer varchar);
            insert into security_master values ('A1','A'), ('B1','B');
            create table board_meetings(isin varchar, purpose varchar, description varchar,
                                        known_at_utc timestamp, known_at_precision varchar);
            insert into board_meetings values
              ('A1','Postponement','Board meeting', '2024-01-03','second'),
              ('A1','Cancellation of financial results',null, '2024-01-03','second'),
              ('A1','Cancellation',null, '2024-01-20','second'),
              ('B1','Postponed',null, '2024-01-03','second')""")
        notice = (datetime(2024, 1, 1, tzinfo=IST), date(2024, 1, 15))
        notices = {("A", date(2023, 12, 31)): [notice]}
        assert match.untyped_revisions(db, notices) == {2024: 1}
        assert notices["A", date(2023, 12, 31)] == [notice]


def test_quiet_control_cannot_have_recent_public_earnings(synthetic):
    from reality_engine.harness import matching_f3
    market, inputs = synthetic
    # Synthetic issuer pairs k and k+30 would have the same filing day.
    # Here every issuer files on q+25+(7*k)%30. No control can have
    # published in the ten sessions preceding the candidate's entry.
    days = market.panel.calendar.days
    from reality_engine.tests.test_harness_step5_family2 import quarters
    for (i, _), controls in inputs.pools["H01_v4", "all"].items():
        for j in controls:
            assert all(not days[i+1-10] <= q + timedelta(days=25+(7*j)%30) < days[i+1]
                       for q in quarters(date(2025, 9, 30)))
    assert any(inputs.pools["H01_v4", "all"].values())
    assert matching_f3.SEED == 20261225
