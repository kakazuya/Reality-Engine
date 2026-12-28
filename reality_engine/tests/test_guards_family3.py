"""Pre-scoring refusals on synthetic evidence only."""
from dataclasses import replace
from datetime import date
import json

import duckdb
import pytest

from reality_engine.harness import correction_f3 as correction, multiple
from reality_engine.harness.score_family3 import GRID, variant_id
from reality_engine.harness.splits import DEV
from reality_engine.harness import preflight_f3 as pre, signals_f3
from reality_engine.harness import count_family3, family3_ledger as guard, ledger, step5_data
from reality_engine.harness.data import Calendar, file_sha256


def test_wider_pass_requires_same_card_covered_pass(monkeypatch):
    # Isolate the final decision from the statistical tests. Only H03 covered fails.
    monkeypatch.setattr(correction, "_checked", lambda vid, grid: {
        "stability": "fail" if vid == variant_id("H03_v2", "covered") else "pass"})
    monkeypatch.setattr(correction.inference, "reality_check", lambda *a, **kw: dict.fromkeys(GRID, .001))
    ids = multiple.october_list()["row_ids"] + multiple.step5_list()["variant_ids"] + correction.SECOND_IDS
    grids = {vid: {DEV: dict(state="ok", p=.00001, monthly={})} for vid in GRID}
    out = correction.correct(grids, dict.fromkeys(ids, 1.))
    assert out["family_size"] == 326
    wider = out["variants"][variant_id("H03_v2", "all")]
    assert not wider["passes"]
    assert wider["gates"]["covered_pass"] == "fail"
    assert wider["p"] == .00001 and wider["bh_q"] < .10
    assert out["variants"][variant_id("H05_v2", "all")]["passes"]
    assert out["variants"][variant_id("H05_v2", "covered")]["passes"]


def calendar():
    return Calendar([date(2020, 12, 31), date(2021, 1, 1), date(2021, 1, 4),
                     date(2021, 1, 5), date(2021, 1, 6), date(2021, 1, 7), date(2021, 1, 8)])


def vintage():
    return dict(date="2021-01-01", fii_net_cr=-1.5, dii_net_cr=2.,
                published_at="2021-01-04T18:29:58Z", source_id="fixture-1", kind="provisional")


def test_flow_known_before_lagged_cutoff_and_no_imputation():
    expected = {date(2021, 1, 1): (-1.5, 2.)}
    assert pre.verify_vintage(calendar(), expected, [vintage()]) == expected
    with pytest.raises(ValueError, match="missing"):
        pre.verify_vintage(calendar(), expected, [])
    with pytest.raises(ValueError, match="duplicate"):
        pre.verify_vintage(calendar(), expected, [vintage(), vintage()])


@pytest.mark.parametrize("change", [
    dict(published_at="2021-01-04T18:29:59Z"), dict(published_at="2021-01-01T20:00:00"),
    dict(published_at="2020-12-31T15:00:00Z"), dict(published_at="2021-01-01T09:00:00+05:30"), dict(date="2026-01-01"),
    dict(kind="revised"), dict(source_id=" "), dict(fii_net_cr=-1.4),
    dict(dii_net_cr=float("nan")), dict(dii_net_cr=True), dict(date="2021-01-04")])
def test_refuse_unproven_late_or_changed_cash(change):
    with pytest.raises(ValueError):
        pre.verify_vintage(calendar(), {date(2021, 1, 1): (-1.5, 2.)}, [{**vintage(), **change}])


def test_comparison_covers_all_splits_and_binds_same_count_substitutions():
    cal = calendar()
    events = {pair: [(1, (0,))] for pair in GRID.values()}
    expected = json.loads(json.dumps({v: signals_f3.count(cal, c, events[c, u])
                                      for v, (c, u) in GRID.items()}, default=str))
    a = pre.compare(cal, ["A", "B"], events, expected)
    v = variant_id("H06_v3", "covered")
    events[GRID[v]] = [(1, (1,))]
    assert pre.compare(cal, ["A", "B"], events, expected) != a
    expected[v]["fit"]["by_year"]["2021"] = 2
    with pytest.raises(ValueError, match="H06_v3.*fit"):
        pre.compare(cal, ["A", "B"], events, expected)
    del expected[v]
    with pytest.raises(ValueError, match="grid"):
        pre.compare(cal, ["A", "B"], events, expected)



@pytest.fixture(scope="module")
def made_up(tmp_path_factory):
    from reality_engine.tests.test_harness_step5_family2 import inputs_for
    from reality_engine.harness import matching_f3, run_step5
    folder = tmp_path_factory.mktemp("only_synthetic")
    inputs = inputs_for(folder, names=6)
    snapshot, spec = step5_data.open_development(inputs, root=folder)
    with snapshot:
        panel, masks = run_step5.load(snapshot, spec)
        days = panel.calendar.days
        flow_days = [a for a, b in zip(days, days[1:]) if b.year >= 2021]
        flows = {d: (1., -1.) for d in flow_days}
        prepared = matching_f3.prepare(snapshot.connection, panel, masks, flows)
        counts = {vid: signals_f3.count(panel.calendar, c, prepared.events[c, u])
                  for vid, (c, u) in GRID.items()}
    return folder, flows, counts


@pytest.fixture
def sealed(tmp_path, monkeypatch, made_up):
    folder, flows, counts = made_up
    def write(name, body):
        path = tmp_path / name
        path.write_text(json.dumps(body, default=str))
        return path

    dev = folder / "dev.duckdb"
    reference = write("cash.json", [[d, *pair] for d, pair in flows.items()])
    records = write("dated.json", [dict(date=d, fii_net_cr=a, dii_net_cr=b, source_id=f"doc-{d}",
                     published_at=f"{d}T19:00:00+05:30", kind="provisional") for d, (a, b) in flows.items()])
    monkeypatch.setattr(count_family3, "DEV_HASH", file_sha256(dev))
    monkeypatch.setattr(count_family3, "CASH_HASH", file_sha256(reference))
    expected = write("counts.json", dict(plan=count_family3.PLAN_HASH, trials=326,
                     flows=file_sha256(reference), development=file_sha256(dev), variants=counts))
    monkeypatch.setattr(guard, "COUNTS_HASH", ledger.plan_file_sha256(expected))
    monkeypatch.setattr(ledger, "code_state", lambda: "a" * 40)
    # All 316 values invented. No earlier ledger opened by this fixture.
    history = multiple.october_list()["row_ids"] + multiple.step5_list()["variant_ids"] + correction.SECOND_IDS
    monkeypatch.setattr(correction, "earlier", lambda *args: dict.fromkeys(history, .5))
    second = write("mock-second", {"test": True})
    sources = guard.Sources(dev, reference, records, expected, second, tmp_path / "review.json", "")
    approval = dict(reviewer="test only", model_family="synthetic", decision="approve_development",
                    reviewed_at="2026-12-26T18:00:00+05:30", ledger=str((tmp_path / "new.duckdb").resolve()),
                    pins=guard.pins(sources))
    write("review.json", approval)
    return replace(sources, review_sha256=file_sha256(sources.review)), tmp_path / "new.duckdb"


def test_no_score_without_fresh_freeze_and_one_atomic_correction(sealed, monkeypatch):
    from reality_engine.harness import score_family3
    s, db = sealed
    with pytest.raises(ValueError, match="freeze"):
        guard.score(s, db)
    freeze_id = guard.freeze(s, db)
    with pytest.raises(ValueError, match="new ledger"):
        guard.freeze(s, db)
    with monkeypatch.context() as m:
        m.setattr(ledger, "code_state", lambda: "b" * 40)
        with pytest.raises(ValueError, match="pins|frozen"):
            guard.score(s, db)
    with monkeypatch.context() as m:
        def bad(*args):
            raise ValueError("synthetic correction failure")
        m.setattr(correction, "correct", bad)
        with pytest.raises(ValueError, match="synthetic correction failure"):
            guard.score(s, db)
        assert not ledger._read(db, "SELECT * FROM step5_rows")
    with monkeypatch.context() as m:
        insert = ledger._insert
        def interrupt_after_fifteen(conn, *args):
            insert(conn, *args)
            if conn.execute("SELECT count(*) FROM step5_rows").fetchone()[0] == 15:
                raise RuntimeError("simulated interruption")
        m.setattr(ledger, "_insert", interrupt_after_fifteen)
        with pytest.raises(RuntimeError, match="interruption"):
            guard.score(s, db)
        assert not ledger._read(db, "SELECT * FROM step5_rows")
        assert not ledger._read(db, "SELECT * FROM step5_correction")
    result = guard.score(s, db)
    assert result["freeze_id"] == freeze_id and result["family_size"] == 326
    assert ledger._read(db, "SELECT count(*) FROM step5_rows WHERE freeze_id=?", (freeze_id,)) == [(30,)]
    assert len(ledger._read(db, "SELECT * FROM step5_correction")) == 1
    monkeypatch.setattr(score_family3, "_score", lambda *_: pytest.fail("second scoring attempt"))
    with pytest.raises(ValueError, match="already"):
        guard.score(s, db)


def test_prior_ledger_and_unapproved_or_modified_evidence_refused(sealed):
    s, db = sealed
    with pytest.raises(ValueError, match="new ledger"):
        guard.freeze(s, s.second)
    for key, val in (("decision", "code_check_only"), ("model_family", "GPT"), ("reviewer", "")):
        body = json.loads(s.review.read_text())
        path = db.with_suffix(".review")
        path.write_text(json.dumps({**body, key: val}))
        with pytest.raises(ValueError, match="review"):
            guard.freeze(replace(s, review=path, review_sha256=file_sha256(path)), db)
        assert not db.exists()
    guard.freeze(s, db)
    for path in (s.vintage, s.counts, s.reference, s.second, s.review):
        original = path.read_bytes()
        path.write_bytes(original + b" ")
        with pytest.raises(ValueError, match="pins|digest"):
            guard.score(s, db)
        path.write_bytes(original)


def test_event_substitution_after_freeze_stops_before_market(sealed, monkeypatch):
    from reality_engine.harness import matching_f3, run_family2
    s, db = sealed
    guard.freeze(s, db)
    prepare = matching_f3.prepare
    def tamper(*args):
        obj = prepare(*args)
        hits = obj.events["H06_v3", "all"]
        assert hits
        i, (j,) = hits[0]
        hits[0] = i, ((j + 1) % 6,)
        return obj
    monkeypatch.setattr(matching_f3, "prepare", tamper)
    monkeypatch.setattr(run_family2, "_market", lambda *_: pytest.fail("market reached"))
    with pytest.raises(ValueError, match="event|preflight"):
        guard.score(s, db)


def test_forged_freeze_and_ledger_copy_refused(sealed):
    s, db = sealed
    guard.freeze(s, db)
    other = db.with_name("other.duckdb")
    with pytest.raises(ValueError, match="ledger"):
        guard.freeze(s, other)
    assert not other.exists()
    other.write_bytes(db.read_bytes())
    with pytest.raises(ValueError, match="ledger|frozen"):
        guard.score(s, other)
    with duckdb.connect(str(db)) as con:
        con.execute("UPDATE step5_freeze SET record='{}'")
    with pytest.raises(ValueError, match="frozen"):
        guard.score(s, db)
