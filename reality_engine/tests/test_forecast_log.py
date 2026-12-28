"""Tests for the sealed forecast log, its scorer and the release-day commands (T-266)."""
import hashlib
import json
import math
import os
import shutil
import sqlite3
import subprocess
import sys
import types
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from reality_engine.research import baseline_inputs as bi
from reality_engine.research import baseline_replay as br
from reality_engine.research import forecast_cli as cli
from reality_engine.research import forecast_log as fl
from reality_engine.research import forecast_score as fs

UTC = timezone.utc
IST = fl.IST
NOW = datetime(2027, 1, 5, 4, 0, tzinfo=UTC)  # Tuesday 09:30 IST
QUARTER = "results:2026-12-31"
RELEASE = datetime(2027, 1, 5, 17, 0, tzinfo=IST)  # after the close: D1 is 5 Jan -> 6 Jan
DAYS = [d for d in (date(2027, 1, 4) + timedelta(days=n) for n in range(26)) if d.weekday() < 5]


def make_isin(i):
    return next(s for s in (f"INE{i:03d}A0101{c}" for c in range(10)) if fl._isin_ok(s))


ISINS = tuple(make_isin(i) for i in range(1, 9))


class World:
    """A store, a moving clock, a synthetic calendar and a price file."""

    def __init__(self, tmp, monkeypatch):
        self.tmp, self.now, self.store, self.batch = tmp, NOW, tmp / "log" / "s.sqlite", 0
        self.patch = monkeypatch
        monkeypatch.setattr(fl, "_now", lambda: self.now)
        self.calendar = tmp / "calendar.json"
        self.calendar.write_text(json.dumps({"sessions": [str(d) for d in DAYS], "holidays": {}}), encoding="utf-8")
        self.closes = {}
        fl.init(self.store, self.calendar)  # seal 1 approves the calendar

    def next(self):
        self.batch += 1
        return f"batch{self.batch}"

    def price_file(self, moves):
        """moves: {isin: percent}. Closes are 100 before and 100+move after; the benchmark is flat."""
        lines = ["date,id,close"]
        for index, day in enumerate(DAYS):
            lines.append(f"{day},B,500")
            lines += [f"{day},{isin},{100 if index <= 1 else 100 + move}" for isin, move in moves.items()]
        path = self.tmp / f"prices{self.next()}.csv"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def log(self, rows, batch=None):
        return fl.log_batch(self.store, batch or self.next(), rows, known_isins=ISINS)["records"]

    def event(self, *isins, when=RELEASE, typed=False, revision_of=None, **kw):
        """Recorded after the filing: the clock is moved to it for this one step. Automatic (a stand-in
        release-window reader) unless typed."""
        early, late = kw.get("not_before", when.isoformat()), kw.get("public_by", when.isoformat())
        rows = [{"isin": i, "event": QUARTER, "revision_of": revision_of} for i in isins]
        if typed:
            rows = [{**r, "source": "manual", "reason": "t", "not_before": early, "public_by": late} for r in rows]
        else:
            times = {"not_before": datetime.fromisoformat(early), "public_by": datetime.fromisoformat(late),
                     "state": "usable" if early == late else "wide"}
            self.patch.setitem(sys.modules, "reality_engine.research.first_release", types.SimpleNamespace(
                load_table=lambda **_: {}, release_window=lambda *a, **_: dict(times)))
        saved, self.now = self.now, max(self.now, datetime.fromisoformat(late))
        try:
            return fl.record_events(self.store, self.next(), rows)["records"]
        finally:
            self.now = saved

    def outcome(self, moves, horizon="D1", **kw):
        rows = [{"isin": i, "event": QUARTER, "horizon": horizon, **kw} for i in moves]
        prices = None if kw else self.price_file(moves)
        return fl.record_outcomes(self.store, self.next(), rows, prices=prices, calendar=self.calendar)["records"]

    def drive(self, *, skip=(), at=None):
        """What Drive would list: each seal's bytes, one minute after it was made."""
        listing = []
        for number, _, blob in fl._seals(self.store):
            if number not in skip:
                made = datetime.fromisoformat(json.loads(blob)["made_at"])
                when = (at or {}).get(number, made + timedelta(minutes=1))
                listing.append((fl.seal_name(number), hashlib.sha256(blob).hexdigest(), when))
        return listing

    def score(self, **kw):
        return fs.score(self.store, outside=self.drive(**kw))

    def table(self, method="m1", horizon="D1", **kw):
        return self.score(**kw)["tables"][(method, horizon)]


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def row(i=0, p=0.9, method="m1", **kw):
    data = {"snapshot": "s", "snapshot_size": 1, "snapshot_created_at": (NOW - timedelta(days=2)).isoformat(),
            "method": method, "git_commit": "c", "input_hash": "h"}
    base = {"isin": ISINS[i], "event": QUARTER, "horizon": "D1", "target": "excess_return", "benchmark": "B",
            "p_positive": p, "data_cutoff": (NOW - timedelta(days=1)).isoformat(), "data_used": data}
    return {**base, **kw}


LATE = NOW + timedelta(days=30)


@pytest.mark.parametrize("bad", [
    {"target": "direction"}, {"level": 10}, {"event": "horizon:2026-12-31"}, {"event": "results:2026-12-30"},
    {"horizon": "6M"}, {"p_positive": None}, {"p_positive": 1.0}, {"p_positive": float("nan")}, {"q10": 1.0},
    {"q10": 3, "q50": 2, "q90": 4}, {"isin": "INE999A01010"}, {"made_at": NOW.isoformat()}, {"abstained": True},
    {"data_cutoff": (NOW + timedelta(seconds=1)).isoformat()}, {"data_cutoff": "2027-01-04"},
    {"data_cutoff": (NOW - timedelta(days=3)).isoformat()}, {"benchmark": None}, {"data_used": {}},
])
def test_refused_at_writing(world, bad):
    with pytest.raises(fl.ForecastRefused):
        world.log([{**row(), **bad}])
    assert len(fl._seals(world.store)) == 1


def test_one_forecast_per_key_and_replacement_never_changes_headline(world):
    first = world.log([row(p=0.2)])[0]["forecast_id"]
    for bad in (row(p=0.9), row(p=0.9, replaces="nothing")):
        with pytest.raises(fl.ForecastRefused, match="one forecast per"):
            world.log([bad])
    with pytest.raises(fl.ForecastRefused, match="one forecast per"):
        world.log([row(1), row(1)])
    world.log([row(p=0.9, replaces=first)])
    with pytest.raises(fl.ForecastRefused, match="benchmark differs"):
        world.log([row(method="m2", benchmark="other")])
    world.event(ISINS[0])
    world.now = LATE
    world.outcome({ISINS[0]: 5})
    report = world.score()
    table = report["tables"][("m1", "D1")]
    assert table["brier"] == pytest.approx(0.64) and table["counts"]["forecasts"] == 2
    assert f"replaced forecast: {ISINS[0]}|{QUARTER}|D1|m1 {first}" in report["flagged"]


def test_replacement_sealed_late_is_named(world):
    first = world.log([row(p=0.2)])[0]["forecast_id"]
    world.log([row(p=0.9, replaces=first)])
    world.event(ISINS[0])
    report = world.score(at={3: RELEASE})
    assert f"late forecast: {ISINS[0]}|{QUARTER}|D1|m1" in report["flagged"]
    assert report["tables"][("m1", "D1")]["counts"]["late_seal"] == 0  # the headline row itself was in time


def test_events_and_outcomes_follow_the_clock_and_the_calendar(world, monkeypatch):
    world.log([row()])
    with pytest.raises(fl.ForecastRefused, match="record the event"):
        world.outcome({ISINS[0]: 5})
    world.event(ISINS[0])
    with pytest.raises(fl.ForecastRefused, match="known_at"):
        world.outcome({ISINS[0]: 5})  # the end session has not closed
    world.now = datetime(2027, 1, 6, 15, 30, tzinfo=IST) - timedelta(seconds=1)
    with pytest.raises(fl.ForecastRefused, match="known_at"):
        world.outcome({ISINS[0]: 5})
    world.now += timedelta(seconds=1)
    record = world.outcome({ISINS[0]: 5})[0]
    assert [s[:10] for s in record["sessions"]] == ["2027-01-05", "2027-01-06"] and record["value"] == 5.0
    with pytest.raises(fl.ForecastRefused, match="event already past"):
        world.log([row(method="m2")])


def test_window_and_manual_prices(world):
    closes, _ = fl.load_calendar(world.calendar)

    def days(early, late, horizon):
        return [s[8:10] for s in fl.window(closes, early, late, horizon)]

    filed = datetime(2027, 1, 5, 11, 0, tzinfo=IST)  # during market hours
    assert days(filed, filed, "D1") == ["04", "05"] and days(filed, filed, "D5")[-1] == "11"
    assert days(RELEASE, RELEASE, "D1") == ["05", "06"] and days(RELEASE, RELEASE, "D5")[-1] == "12"
    close = datetime(2027, 1, 6, 15, 30, tzinfo=IST)  # strictly before and strictly after
    assert days(close, close, "D1") == ["05", "06", "07"]
    assert days(filed, RELEASE, "D1") == ["04", "05", "06"]
    for bad in (datetime(2027, 1, 1, 9, 0, tzinfo=IST), datetime(2027, 2, 1, 9, 0, tzinfo=IST)):
        with pytest.raises(fl.ForecastRefused):
            fl.window(closes, bad, bad, "D1")
    world.log([row()])
    typed = world.event(ISINS[0], typed=True)[0]
    world.now = LATE
    prices = {"start_date": "2027-01-05", "end_date": "2027-01-06", "start_price": 100.0, "end_price": 105.0,
              "benchmark_start": 50.0, "benchmark_end": 50.0}
    with pytest.raises(fl.ForecastRefused, match="automatic release_window"):
        world.outcome({ISINS[0]: 0}, source="manual", reason="x", prices=prices)
    text = fs.format_report(world.score())
    assert "1 timing_unproven" in text and f"timing unproven: {ISINS[0]}|" in text
    assert f"1 manual [{ISINS[0]}|{QUARTER}|D1|m1 (event)]" in text
    world.event(ISINS[0], revision_of=typed["event_id"])
    with pytest.raises(fl.ForecastRefused, match="2027-01-05 and end_date 2027-01-06"):
        world.outcome({ISINS[0]: 0}, source="manual", reason="x", prices={**prices, "end_date": "2027-01-07"})
    with pytest.raises(fl.ForecastRefused, match="reason"):
        world.outcome({ISINS[0]: 0}, source="manual", prices=prices)
    with pytest.raises(fl.ForecastRefused, match="never typed"):
        world.outcome({ISINS[0]: 0}, prices=prices)
    record = world.outcome({ISINS[0]: 0}, source="manual", reason="x", prices=prices)[0]
    assert record["value"] == 5.0  # not 5.000000000000004
    text = fs.format_report(world.score())
    assert f"1 manual [{ISINS[0]}|{QUARTER}|D1|m1 (outcome)]" in text
    assert "0 timing_unproven" in text and "1 resolved" in text


def test_exact_bound_of_the_range_is_covered(world):
    world.log([row(q10=1.0, q50=3.0, q90=5.0)])
    world.event(ISINS[0])
    world.now = LATE
    world.outcome({ISINS[0]: 5})
    table = world.table()
    assert table["coverage"] == 1.0 and table["interval_loss"] == 4.0 and table["miss_high"] == 0


def test_event_comes_from_release_window(world, monkeypatch):
    asked = []

    def release_window(isin, period_end, as_of=None, *, table):
        assert table == as_of.astimezone(IST).replace(tzinfo=None)
        asked.append((isin, period_end, as_of))
        if isin != ISINS[0] or as_of < RELEASE:
            return {"not_before": None, "public_by": None, "state": "none"}
        return {"not_before": RELEASE - timedelta(hours=6), "public_by": RELEASE, "state": "wide", "ids": ["F1"]}

    fake = types.SimpleNamespace(release_window=release_window, load_table=lambda *, fresh_at: fresh_at)
    monkeypatch.setitem(sys.modules, "reality_engine.research.first_release", fake)
    ask = [{"isin": ISINS[0], "event": QUARTER}]
    world.log([row()])
    with pytest.raises(fl.ForecastRefused, match="no release window"):
        fl.record_events(world.store, "early", ask)  # not yet public
    world.now = LATE
    with pytest.raises(fl.ForecastRefused, match="never typed"):
        fl.record_events(world.store, "typed", [{**ask[0], "public_by": RELEASE.isoformat()}])
    record = fl.record_events(world.store, "good", ask)["records"][0]
    assert asked[-1] == (ISINS[0], "2026-12-31", LATE) and record["evidence"] == {"ids": ["F1"]}
    assert (record["state"], record["source"]) == ("wide", "release_window")
    sessions = world.outcome({ISINS[0]: 5})[0]["sessions"]
    assert [s[8:10] for s in sessions] == ["04", "05", "06"]
    report = world.score()
    assert report["tables"][("m1", "D1")]["counts"]["wide"] == 1
    assert f"wide release window: {ISINS[0]}|{QUARTER}|D1|m1 (wide)" in fs.format_report(report)


@pytest.mark.parametrize("status", [*(s for s in fl.STATUSES[1:] if s != "no_filing"), None])
def test_no_state_removes_a_row(world, status):
    world.log([row(0, 0.9, q10=1.0, q50=2.0, q90=3.0), row(1, 0.2)])
    world.event(*ISINS[:2])
    world.now = LATE
    if status:
        world.outcome({ISINS[0]: 0}, status=status)
    world.outcome({ISINS[1]: -5})
    table = world.table()
    counts = table["counts"]
    assert counts["scored"] == 2 and counts["worst_case"] == 1 and counts[status or "missing"] == 1
    assert table["brier"] == pytest.approx((0.81 + 0.04) / 2)
    assert table["resolved_only"]["n"] == 1 and table["resolved_only"]["brier"] == pytest.approx(0.04)
    assert table["coverage"] == 0.0 and table["interval_loss"] == pytest.approx(2.0 + 10 * 101.0)


def test_worst_case_bound_never_shrinks(world):
    world.log([row(0, 0.5), row(1, 0.3, q10=-3.0, q50=0.0, q90=1.0)])
    world.event(*ISINS[:2])
    world.now = LATE
    first = world.outcome({ISINS[0]: 250})[0]
    assert world.table()["interval_loss"] == pytest.approx(4.0 + 10 * 249.0)
    world.outcome({ISINS[0]: 0}, status="no_price", revision_of=first["outcome_id"])
    assert world.score()["bound"] == 250.0
    assert world.table()["interval_loss"] == pytest.approx(4.0 + 10 * 249.0)


def test_an_outcome_or_revision_counts_only_once_it_is_on_drive(world):
    world.log([row()])
    world.event(ISINS[0])
    world.now = LATE
    first = world.outcome({ISINS[0]: -5})[0]
    rows = [{"isin": ISINS[0], "event": QUARTER, "horizon": "D1", "revision_of": first["outcome_id"]}]
    fl.record_outcomes(world.store, "rev", rows, prices=world.price_file({ISINS[0]: 5}), calendar=world.calendar)
    hidden = world.table(skip=(5,))
    assert hidden["counts"]["unlisted_outcome"] == 1 and hidden["brier"] == pytest.approx(0.81)
    assert hidden["resolved_only"]["n"] == 0
    assert world.table()["brier"] == pytest.approx(0.01)
    assert any(note.startswith("outcome_revision") for note in world.score()["notes"])


def test_proof_faults_are_scored_at_worst(world):
    world.log([row(0)], "a")
    world.log([row(1)], "b")
    world.log([row(2)], "c")
    world.event(ISINS[0], ISINS[1])
    world.now = LATE
    world.outcome({ISINS[0]: 5, ISINS[1]: 5})
    table = world.table(skip=(2,), at={3: RELEASE})
    counts = table["counts"]
    assert (counts["unproven"], counts["late_seal"], counts["missing"]) == (1, 1, 1)
    assert counts["unchecked"] == 1 and table["brier"] == pytest.approx(0.81)
    assert table["resolved_only"]["brier"] == pytest.approx(0.01)
    assert world.table(at={3: RELEASE - timedelta(seconds=1)})["counts"]["late_seal"] == 0
    assert world.table(skip=(5,))["counts"]["unchecked"] == 3  # the event seal is not on Drive


def read_event(world, monkeypatch, when, **kw):
    """An automatic release-window event, recorded from a stand-in reader."""
    fake = types.SimpleNamespace(load_table=lambda **_: {},
                                 release_window=lambda *a, **_: dict(state="usable", not_before=when, public_by=when))
    monkeypatch.setitem(sys.modules, "reality_engine.research.first_release", fake)
    return fl.record_events(world.store, world.next(), [{"isin": ISINS[0], "event": QUARTER, **kw}])["records"]


def test_only_a_proven_earlier_event_removes_a_row(world, monkeypatch):
    world.log([row()])
    first = world.event(ISINS[0], when=NOW + timedelta(hours=1))[0]
    world.now = LATE
    read_event(world, monkeypatch, NOW, revision_of=first["event_id"])
    assert world.table(skip=(4,))["counts"]["removed"] == 0
    report = world.score()
    assert report["tables"][("m1", "D1")]["counts"]["scored"] == 0
    assert report["removed"] == [f"{ISINS[0]}|{QUARTER}|D1|m1: not_before {NOW.isoformat()} <= made {NOW.isoformat()}"]


def test_a_typed_event_cannot_remove_a_losing_forecast(world):
    world.log([row()])
    first = world.event(ISINS[0])[0]
    world.now = LATE
    world.outcome({ISINS[0]: -10})
    before = world.table()
    world.event(ISINS[0], when=NOW - timedelta(hours=1), typed=True, revision_of=first["event_id"])
    assert world.table() == before and world.score()["removed"] == []
    assert before["brier"] == pytest.approx(.81)


def test_a_later_read_revision_cannot_rescue_a_late_seal(world):
    world.now = RELEASE + timedelta(hours=1)
    world.log([row(0, 0.99)])
    world.now = LATE
    first = world.event(ISINS[0])[0]
    world.outcome({ISINS[0]: 10})
    world.event(ISINS[0], when=RELEASE + timedelta(hours=3), revision_of=first["event_id"])
    report = world.score()
    table = report["tables"][("m1", "D1")]
    assert (table["counts"]["scored"], table["counts"]["late_seal"], report["removed"]) == (1, 1, [])
    assert table["brier"] == pytest.approx(.99**2)


def test_a_typed_time_earns_no_credit(world, monkeypatch):
    world.now = RELEASE + timedelta(hours=1)
    world.log([row(0, 0.99)])
    world.now = LATE
    first = world.event(ISINS[0], when=RELEASE + timedelta(hours=3), typed=True)[0]
    before = world.drive()
    with pytest.raises(fl.ForecastRefused, match="automatic release_window"):
        world.outcome({ISINS[0]: 10})
    assert world.drive() == before
    report = world.score()
    for tables in (report["tables"], report["without_wide"]["tables"]):
        table = tables[("m1", "D1")]
        assert (table["counts"]["timing_unproven"], table["counts"]["worst_case"]) == (1, 1)
        assert table["brier"] == pytest.approx(.99**2) and table["resolved_only"]["n"] == 0
        assert table["timing_unproven"] == [f"{ISINS[0]}|{QUARTER}|D1|m1"]
    read_event(world, monkeypatch, RELEASE, revision_of=first["event_id"])
    assert world.table()["counts"]["removed"] == 1


@pytest.mark.parametrize("listed", [True, False])
def test_a_typed_wide_revision_drops_nothing(world, listed):
    world.log([row(0, 0.9), row(1, 0.9)])
    first = world.event(*ISINS[:2])
    world.now = LATE
    world.outcome({ISINS[0]: -10, ISINS[1]: 10})
    before = world.score()
    revision = world.event(ISINS[0], typed=True, revision_of=first[0]["event_id"],
                           public_by=(RELEASE + timedelta(minutes=10)).isoformat())[0]
    number = max(number for number, _, _ in fl._seals(world.store))
    after = world.score(skip=() if listed else (number,))
    assert revision["state"] == "wide"
    for key in ("tables", "compare", "removed"):
        assert after[key] == before[key] and after["without_wide"][key] == before["without_wide"][key]
    assert after["without_wide"]["tables"][("m1", "D1")]["brier"] == pytest.approx(.41)


def test_a_typed_revision_does_not_move_the_price_window(world):
    world.log([row(0, 0.9)])
    first = world.event(ISINS[0])[0]
    later = (RELEASE + timedelta(days=1)).isoformat()
    world.now = LATE
    world.event(ISINS[0], typed=True, revision_of=first["event_id"], not_before=later, public_by=later)
    record = world.outcome({ISINS[0]: 10})[0]
    assert world.table()["brier"] == pytest.approx(0.01)
    assert record["sessions"][0].startswith(str(RELEASE.date()))


@pytest.mark.parametrize("move", [10, 150])
def test_moved_window_needs_a_listed_correction(world, move):
    isin = ISINS[0]
    world.log([row(0, .1, q10=-5, q50=-3, q90=-1), row(0, .99, "base-rate")])
    first = world.event(isin)[0]
    world.now = LATE
    later = RELEASE + timedelta(days=1)
    note = world.event(isin, when=later, typed=True, revision_of=first["event_id"])[0]
    original = world.outcome({isin: move})[0]
    assert original["value"] == move
    assert "+0.809900" in world.score()["compare"][0]
    assert world.table()["interval_loss"] == 14 + 10 * move
    world.event(isin, when=later, revision_of=note["event_id"])
    report = world.score()
    assert report["bound"] == 100
    assert f"stale outcome: {isin}|{QUARTER}|D1|m1" in fs.format_report(report)
    for part in (report, report["without_wide"]):
        assert not part["compare"]
        table = part["tables"]["m1", "D1"]
        assert table["counts"]["worst_case"] == 1 and table["resolved_only"]["n"] == 0
        assert table["interval_loss"] == 1014
    request = {"isin": isin, "event": QUARTER, "horizon": "D1", "revision_of": original["outcome_id"]}
    fl.record_outcomes(world.store, world.next(), [request], prices=world.price_file({isin: move}),
                       calendar=world.calendar)
    assert not world.score(skip=(len(world.drive()),))["compare"]
    fixed = world.score()
    assert fixed["bound"] == 100 and "-0.970100" in fixed["compare"][0]
    assert world.table()["counts"]["worst_case"] == 0
    target = world.tmp / "rebuilt" / "s.sqlite"
    fl.rebuild(fl.seal_folder(world.store), target, world.drive())
    assert fs.score(target, outside=world.drive()) == fixed


def test_moving_back_does_not_revive_a_stale_price(world):
    world.log([row()])
    first = world.event(ISINS[0])[0]
    world.now = LATE
    world.outcome({ISINS[0]: 150})
    shifted = world.event(ISINS[0], when=RELEASE + timedelta(days=1), revision_of=first["event_id"])[0]
    world.event(ISINS[0], revision_of=shifted["event_id"])
    assert world.table()["counts"]["stale_outcome"] == 1
    assert world.table()["resolved_only"]["n"] == 0 and world.score()["bound"] == 100


def test_replay_refuses_a_legacy_typed_only_price(world):
    world.log([row()])
    world.event(ISINS[0])
    world.now = LATE
    world.outcome({ISINS[0]: 10})
    # Simulate an older writer with a valid manual event and matching seals.
    rewrite(world.store, lambda r: r.update(source="manual", reason="legacy", evidence=None)
            if r["kind"] == "event" else None)
    listing = world.drive()
    checked = fl.verify(world.store, listing)
    assert not checked["ok"] and checked["failures"] == [
        "seal 4: record the event with the automatic release_window reader before its outcome"]
    with pytest.raises(fl.ForecastRefused, match="automatic release_window"):
        fl.rebuild(fl.seal_folder(world.store), world.tmp / "new" / "s.sqlite", listing)


def test_horizons_and_methods_are_separate_tables(world):
    world.log([row(0, 0.9, "a"), row(0, 0.1, "b"), row(0, 0.5, "a", horizon="D5")])
    world.event(ISINS[0])
    world.now = LATE
    world.outcome({ISINS[0]: 5})
    report = world.score()
    assert sorted(report["tables"]) == [("a", "D1"), ("a", "D5"), ("b", "D1")]
    assert report["tables"][("a", "D1")]["brier"] == pytest.approx(0.01)
    assert report["tables"][("a", "D5")]["counts"]["missing"] == 1
    assert report["tables"][("b", "D1")]["brier"] == pytest.approx(0.81)
    text = fs.format_report(report)
    assert "status: descriptive" in text and "verified" not in text and "calibrated" not in text


def test_hand_computed_figures(world):
    world.log([row(0, 0.62, q10=-4.0, q50=0.0, q90=6.0)])
    world.event(ISINS[0])
    missing = world.table()
    assert missing["brier"] == pytest.approx(0.3844) and missing["interval_loss"] == pytest.approx(970.0)
    assert missing["log_loss"] == pytest.approx(-math.log(0.38))
    world.now = LATE
    world.outcome({ISINS[0]: 2.8})
    table = world.table()
    assert table["brier"] == pytest.approx(0.1444) and table["log_loss"] == pytest.approx(-math.log(0.62))
    assert table["interval_loss"] == pytest.approx(10.0)
    assert table["bands"][3] == {"band": "0.6-0.8", "count": 1, "mean_forecast": 0.62, "observed": 1.0}
    assert [table["counts"][key] for key in ("issuers", "release_days", "issuer_quarters")] == [1, 1, 1]


def rewrite(store, change):
    """A full forgery: change sealed rows, then recompute every seal and its chain."""
    con = sqlite3.connect(store, isolation_level=None)
    con.execute("DROP TRIGGER no_update")
    previous = fl.GENESIS
    for number, blob in con.execute("SELECT seal_no, seal_bytes FROM batches ORDER BY seal_no").fetchall():
        data = json.loads(blob)
        for record in data["rows"]:
            change(record)
        data["prev_seal_hash"] = previous
        blob = (fl._canon(data) + "\n").encode()
        previous = fl._sha(blob)
        con.execute("UPDATE batches SET seal_bytes=? WHERE seal_no=?", (blob, number))
        (fl.seal_folder(store) / fl.seal_name(number)).write_bytes(blob)
    con.execute(fl.SCHEMA[1])
    con.close()


@pytest.mark.parametrize("kind, change", [
    ("outcome", {"value": 5.0}), ("forecast", {"p_positive": None}), ("forecast", {"method": "other"}),
    ("forecast", {"replaces": "x"}), ("event", {"reason": None}), ("outcome", {"known_at": NOW.isoformat()}),
])
def test_verify_replays_every_row(world, kind, change):
    world.log([row()])
    typed = world.event(ISINS[0], typed=True)[0]
    world.now = LATE
    world.event(ISINS[0], revision_of=typed["event_id"])
    world.outcome({ISINS[0]: -5})
    assert fl.verify(world.store)["ok"]
    rewrite(world.store, lambda r: r.update(change) if r["kind"] == kind else None)
    assert not fl.verify(world.store)["ok"]
    with pytest.raises(fl.ForecastRefused):
        fs.score(world.store)


def test_drive_copy_catches_rewrite_and_early_receipt(world):
    world.log([row()])
    original = world.drive()
    world.event(ISINS[0])
    rewrite(world.store, lambda r: r.update(p_positive=0.5) if r["kind"] == "forecast" else None)
    assert "outside hash mismatch: seal_2.txt" in fl.verify(world.store, original)["failures"]
    listing = world.drive()
    assert not fl.verify(world.store, [listing[0], listing[0]])["ok"]
    assert not fl.verify(world.store, [("seal_9.txt", "0", NOW)])["ok"]
    early = world.drive(at={2: NOW - timedelta(seconds=1)})
    assert "earlier than the seal was made" in fl.verify(world.store, early)["failures"][0]
    assert fl.verify(world.store, listing)["ok"]


def test_init_once_and_store_and_folder_must_agree(world):
    with pytest.raises(fl.ForecastRefused, match="init refused"):
        fl.init(world.store)
    with pytest.raises(fl.ForecastRefused, match="missing"):
        fl.log_batch(world.tmp / "other.sqlite", "a", [row()], known_isins=ISINS)
    assert not (world.tmp / "other.sqlite").exists()
    world.log([row()])
    folder = fl.seal_folder(world.store)
    saved = (folder / "seal_1.txt").read_bytes()
    (folder / "seal_3.txt").write_bytes(b"x")
    with pytest.raises(fl.ForecastRefused, match="ahead of the database"):
        world.log([row(1)])
    (folder / "seal_3.txt").unlink()
    (folder / "seal_1.txt").write_bytes(b"x")
    with pytest.raises(fl.ForecastRefused, match="differs"):
        world.log([row(1)])
    (folder / "seal_1.txt").unlink()
    with pytest.raises(fl.ForecastRefused, match="run the seals step"):
        world.log([row(1)])
    assert fl.write_seals(world.store) == ["seal_1.txt"] and (folder / "seal_1.txt").read_bytes() == saved
    world.store.unlink()
    with pytest.raises(fl.ForecastRefused, match="missing"):
        world.log([row(1)])
    with pytest.raises(fl.ForecastRefused, match="init refused"):
        fl.init(world.store)


def test_crash_and_repeat_return_the_first_receipt(world, monkeypatch):
    def fail(*args):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(fl.os, "replace", fail)
        with pytest.raises(fl.ForecastRefused, match="saved, copy pending"):
            world.log([row()], "one")
    assert fl.verify(world.store)["failures"] == ["local seal file missing or different: seal_2.txt"]
    again = fl.log_batch(world.store, "one", [row()], known_isins=ISINS)
    assert again["seal_no"] == 2 and fl.verify(world.store)["ok"]
    assert again == fl.log_batch(world.store, "one", [row()], known_isins=ISINS)
    with pytest.raises(fl.ForecastRefused, match="already used with other rows"):
        world.log([row(1)], "one")
    real = sqlite3.connect

    def full(target, *args, **kw):
        if str(target) == str(world.store):
            raise sqlite3.OperationalError("database or disk is full")
        return real(target, *args, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(fl.sqlite3, "connect", full)
        with pytest.raises(fl.ForecastRefused, match="not saved: database or disk is full"):
            world.log([row(1)], "two")
    assert len(fl._seals(world.store)) == 2
    world.log([row(1)], "two")


WRITER = """
import sys
from reality_engine.research import forecast_log as fl
from reality_engine.tests.test_forecast_log import ISINS, NOW, row
fl._now = lambda: NOW
for n in range(12):
    fl.log_batch(sys.argv[1], f"{sys.argv[2]}-{n}", [row(0, method=f"{sys.argv[2]}{n}")], known_isins=ISINS)
"""


def test_two_real_writer_processes(tmp_path):
    store = tmp_path / "s.sqlite"
    fl.init(store)
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(Path(__file__).resolve().parents[2])}
    running = [subprocess.Popen([sys.executable, "-B", "-c", WRITER, str(store), name], env=env,
                                stderr=subprocess.PIPE) for name in ("x", "y")]
    errors = [process.communicate(timeout=120)[1] for process in running]
    assert [p.returncode for p in running] == [0, 0], errors
    checked = fl.verify(store)
    assert checked["ok"] and checked["seals"] == 25
    assert len(list(fl.seal_folder(store).glob("seal_*.txt"))) == 25


def test_release_week_crash_and_rebuild_from_seal_files(world, monkeypatch):
    companies = ISINS[:5]
    world.log([row(i, p, horizon=h, q10=-4.0, q50=0.0, q90=6.0)
               for i, p in enumerate((0.7, 0.6, 0.4, 0.8, 0.3)) for h in ("D1", "D5")], "mon")
    for i, isin in enumerate(companies):  # one company a day, after the close
        world.now = datetime(2027, 1, 5 + i if i < 4 else 11, 18, 0, tzinfo=IST)
        world.event(isin, when=world.now - timedelta(minutes=30))
    world.now = datetime(2027, 1, 11, 19, 0, tzinfo=IST)
    moves = {companies[0]: 3, companies[1]: -2}
    with monkeypatch.context() as patch:
        patch.setattr(fl.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("power cut")))
        prices = world.price_file(moves)
        rows = [{"isin": i, "event": QUARTER, "horizon": "D1"} for i in moves]
        with pytest.raises(fl.ForecastRefused, match="saved, copy pending"):
            fl.record_outcomes(world.store, "thu", rows, prices=prices, calendar=world.calendar)
    with pytest.raises(fl.ForecastRefused, match="run the seals step"):
        world.outcome({companies[2]: 1})
    fl.record_outcomes(world.store, "thu", rows, prices=prices, calendar=world.calendar)
    world.now = datetime(2027, 1, 20, 19, 0, tzinfo=IST)
    world.outcome({companies[2]: 0}, status="no_price")
    world.outcome({companies[3]: 5, companies[4]: -1})
    world.outcome({isin: 2 for isin in companies if isin != companies[2]}, horizon="D5")
    report = world.score()
    counts = report["tables"][("m1", "D1")]["counts"]
    assert (counts["scored"], counts["no_price"], counts["worst_case"], counts["release_days"]) == (5, 1, 1, 5)
    assert report["tables"][("m1", "D5")]["counts"]["missing"] == 1
    listing, copies = world.drive(), world.tmp / "from_drive"
    shutil.copytree(fl.seal_folder(world.store), copies)
    rebuilt = world.tmp / "new" / "s.sqlite"
    assert fl.rebuild(copies, rebuilt, listing) == len(listing)
    assert fl._seals(rebuilt) == fl._seals(world.store)
    for path in copies.glob("seal_*.txt"):
        assert (fl.seal_folder(rebuilt) / path.name).read_bytes() == path.read_bytes()
    assert fs.score(rebuilt, outside=listing) == report
    with pytest.raises(fl.ForecastRefused, match="exists"):
        fl.rebuild(copies, rebuilt, listing)
    with pytest.raises(fl.ForecastRefused, match=f"Drive lacks seal_{len(listing)}.txt"):
        fl.rebuild(copies, world.tmp / "a" / "s.sqlite", listing[:-1])
    with pytest.raises(fl.ForecastRefused, match="seal_2.txt differs"):
        fl.rebuild(copies, world.tmp / "b" / "s.sqlite", [listing[0], ("seal_2.txt", "0", NOW), *listing[2:]])
    (copies / f"seal_{len(listing)}.txt").unlink()  # an interrupted download: no gap, but one short
    with pytest.raises(fl.ForecastRefused, match=f"folder lacks seal_{len(listing)}.txt"):
        fl.rebuild(copies, world.tmp / "c" / "s.sqlite", listing)
    (copies / "seal_2.txt").unlink()
    with pytest.raises(fl.ForecastRefused, match="without a gap"):
        fl.rebuild(copies, world.tmp / "gap" / "s.sqlite", [listing[0], *listing[2:-1]])


def test_replay_scores_missing_at_worst(tmp_path):
    def pair(i, p, value):
        seal = datetime(2023, 6, 30, 10, tzinfo=UTC)
        features = bi.Features(isin=ISINS[i], cutoff=seal - timedelta(days=1), sector="IT", adv=1.0, vol60=0.02,
                               bucket=1, exclusion="")
        origin = br.Origin(features=features, seal=seal, horizon="6M", event="2023-06-30", benchmark="B")
        estimate = br.Estimate(origin=origin, method="pool", group="pool", n=60, issuers=12, dates=20,
                               last_available=seal, probability=p, quantiles=(-5.0, 2.0, 10.0), reason="")
        observation = br.Observation(origin=origin, start=seal + timedelta(days=2), end=seal + timedelta(days=150),
                                     available=seal + timedelta(days=151), value=value)
        return estimate, observation

    first, second = pair(0, 0.9, 5.0), pair(1, 0.8, -3.0)
    args = {"horizon": "6M", "registry": tmp_path / "reg"}
    cutoff = datetime(2024, 1, 1, tzinfo=UTC)
    report = fs.score_replay([first[0], second[0]], [first[1]], cutoff=cutoff, **args)
    table = report["tables"][("pool", "6M")]
    assert table["brier"] == pytest.approx((0.01 + 0.64) / 2) and table["counts"]["missing"] == 1
    assert report["guard_receipt"]["split"] == "fit" and "status: descriptive" in fs.format_report(report)
    assert fs.score_replay([second[0], first[0]], [first[1]], cutoff=cutoff, **args) == report
    pending = fs.score_replay([first[0]], [first[1]], cutoff=datetime(2023, 10, 1, tzinfo=UTC), **args)
    assert pending["tables"][("pool", "6M")]["brier"] == pytest.approx(0.81)
    unseen = pair(2, 0.5, 250.0)
    assert fs.score_replay([first[0]], [first[1], unseen[1]], cutoff=datetime(2023, 10, 1, tzinfo=UTC),
                           **args)["bound"] == 100.0
    with pytest.raises(fl.ForecastRefused, match="duplicate replay estimate"):
        fs.score_replay([first[0], first[0]], [], cutoff=cutoff, **args)
    with pytest.raises(fl.ForecastRefused, match="Estimate and Observation"):
        fs.score_replay([{}], [], cutoff=cutoff, **args)
    with pytest.raises(fl.ForecastRefused, match="log file path"):
        fs.score([row()])


FAKE_RCLONE = """
import hashlib, json, shutil, sys
from datetime import datetime, timedelta
from pathlib import Path
home = Path(__file__).parent
drive, step, args = home / "drive", sys.argv[1], sys.argv[2:]
with open(home / "calls.txt", "a") as log:
    log.write(" ".join(sys.argv[1:]) + chr(10))
if (home / "offline").exists():
    sys.exit(1)
times = json.loads((home / "times.json").read_text()) if (home / "times.json").exists() else {}
if step == "copyto":
    source, name = [a for a in args if not a.startswith("--")]
    target = drive / name.split("/")[-1]
    drive.mkdir(exist_ok=True)
    if target.exists():
        sys.exit(1)
    shutil.copy(source, target)
    made = datetime.fromisoformat(json.loads(target.read_bytes())["made_at"]) + timedelta(minutes=1)
    clock = home / "clock"
    times[target.name] = clock.read_text() if clock.exists() else made.isoformat()
    (home / "times.json").write_text(json.dumps(times))
else:
    if not drive.exists():
        sys.exit(3)
    created = "--drive-use-created-date" in args
    print(json.dumps([{"Name": p.name, "ModTime": times[p.name] if created else "2000-01-01T00:00:00+00:00",
                       "Hashes": {"sha256": hashlib.sha256(p.read_bytes()).hexdigest()}} for p in drive.iterdir()]))
"""


@pytest.fixture
def shell(world, capsys):
    """The commands as typed, against a fake rclone program that keeps its Drive in a folder."""
    home = world.tmp / "fake"
    home.mkdir()
    (home / "fake.py").write_text(FAKE_RCLONE, encoding="utf-8")
    if os.name == "nt":
        program = home / "rclone.cmd"
        program.write_text(f'@"{sys.executable}" -I -B "{home / "fake.py"}" %*\n', encoding="utf-8")
    else:
        program = home / "rclone"
        program.write_text(f'#!/bin/sh\nexec "{sys.executable}" -I -B "{home / "fake.py"}" "$@"\n', encoding="utf-8")
        program.chmod(0o755)
    store = world.tmp / "cli" / "s.sqlite"

    def file(name, value):
        path = world.tmp / name
        path.write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")
        return str(path)

    def run(name, *args, code=0, remote="stand:seals"):
        command = [name, "--store", str(store), "--rclone", str(program), "--remote", remote, *args]
        got = cli.run(command)
        out = capsys.readouterr()
        assert got == code, out
        return out.out + out.err

    return types.SimpleNamespace(run=run, file=file, home=home, store=store)


def cli_release(world):
    world.patch.setitem(sys.modules, "reality_engine.research.first_release", types.SimpleNamespace(
        load_table=lambda **_: {}, release_window=lambda *a, **_: dict(state="usable", not_before=RELEASE,
                                                                      public_by=RELEASE)))
    return {"isin": ISINS[0], "event": QUARTER}


def test_release_day_commands(world, shell):
    run, file = shell.run, shell.file
    isins = file("i.json", ISINS)
    run("init", "--calendar", str(world.calendar))
    log = ["log", "--rows", file("f.json", {"batch_id": "f", "rows": [row()]}), "--isins", isins]
    assert "on Drive" in run(*log)
    calls = (shell.home / "calls.txt").read_text()
    assert "copyto" in calls and "--immutable" in calls and "--drive-use-created-date" in calls
    world.now = LATE
    release = cli_release(world)
    run("event", "--rows", file("e.json", {"batch_id": "e", "rows": [release]}))
    result = {"isin": ISINS[0], "event": QUARTER, "horizon": "D1"}
    outcome = ["outcome", "--rows", file("o.json", {"batch_id": "o", "rows": [result]}), "--calendar",
               str(world.calendar), "--prices", str(world.price_file({ISINS[0]: 5}))]
    (shell.home / "offline").write_text("")
    assert "saved, copy pending" in run(*outcome, code=2)
    (shell.home / "offline").unlink()
    assert "seal_4.txt is not on Drive" in run("verify", code=1)
    run("copy")
    run(*outcome)  # repeating the command returns the first receipt
    assert "ok=True seals=4" in run("verify")
    assert "1 resolved" in run("score")
    assert "local path" in run("verify", code=2, remote=str(world.tmp))
    run("rebuild", "--folder", str(world.tmp / "cli" / "seals"), code=2)
    copies = world.tmp / "down"
    shutil.copytree(shell.home / "drive", copies)
    shutil.rmtree(world.tmp / "cli")  # the disk is lost
    assert "rebuilt 4 batches" in run("rebuild", "--folder", str(copies))


@pytest.mark.parametrize("typed", [True, False])
def test_a_copy_that_reaches_drive_after_the_filing_is_late(world, shell, typed):
    shell.run("init", "--calendar", str(world.calendar))
    (shell.home / "clock").write_text((RELEASE + timedelta(hours=1)).isoformat())
    shell.run("log", "--rows", shell.file("f.json", {"batch_id": "f", "rows": [row()]}),
              "--isins", shell.file("i.json", ISINS))
    (shell.home / "clock").unlink()
    world.now = LATE
    release = {"isin": ISINS[0], "event": QUARTER, "source": "manual", "reason": "t",
               "not_before": RELEASE.isoformat(), "public_by": RELEASE.isoformat()}
    if not typed:
        release = cli_release(world)
    shell.run("event", "--rows", shell.file("e.json", {"batch_id": "e", "rows": [release]}))
    text = shell.run("score")
    assert "1 at worst case" in text
    if typed:
        assert "1 timing_unproven" in text and "0 late_seal" in text
    else:
        assert "0 timing_unproven" in text and "1 late_seal" in text


def test_duplicate_json_keys_are_refused(world, shell):
    shell.run("init", "--calendar", str(world.calendar))
    one = json.dumps([row()])
    twice = shell.file("f.json", f'{{"batch_id": "f", "rows": {one}, "rows": {one}}}')
    assert "duplicate key" in shell.run("log", "--rows", twice, "--isins", shell.file("i.json", ISINS), code=2)


def test_a_missing_outcome_and_forecast_on_drive_does_not_crash_the_report(world):
    world.log([row()])
    world.event(ISINS[0])
    world.now = LATE
    world.outcome({ISINS[0]: 5})
    table = world.table(skip=(2, 4))
    assert table["counts"]["unproven"] == 1 and table["resolved_only"]["n"] == 0


def test_a_late_forecast_still_has_its_stale_window_noticed(world):
    world.log([row()])
    first = world.event(ISINS[0])[0]
    world.now = LATE
    world.outcome({ISINS[0]: 5})
    world.event(ISINS[0], when=RELEASE + timedelta(days=3), revision_of=first["event_id"])
    table = world.table(at={2: RELEASE + timedelta(days=4)})
    assert table["counts"]["late_seal"] == 1 and table["resolved_only"]["n"] == 0


@pytest.mark.parametrize("moved", ["not_before", "public_by"])
def test_an_outcome_goes_stale_when_either_end_of_the_window_moves(world, moved):
    filed = datetime(2027, 1, 5, 11, 0, tzinfo=IST)
    world.log([row()])
    wide = {"not_before": filed.isoformat()}
    first = world.event(ISINS[0], **wide)[0]
    world.now = LATE
    world.outcome({ISINS[0]: 5})
    assert world.table()["counts"]["stale_outcome"] == 0
    narrow = filed if moved == "public_by" else RELEASE
    world.event(ISINS[0], when=narrow, revision_of=first["event_id"])
    assert world.table()["counts"]["stale_outcome"] == 1


def test_a_seal_between_the_two_times_is_late(world):
    world.log([row()])
    world.event(ISINS[0], not_before=datetime(2027, 1, 5, 11, 0, tzinfo=IST).isoformat())
    between = datetime(2027, 1, 5, 12, 0, tzinfo=IST)
    assert world.table(at={2: between})["counts"]["late_seal"] == 1


def test_a_copy_is_not_done_until_drive_and_database_agree(world, shell):
    shell.run("init", "--calendar", str(world.calendar))
    (shell.home / "drive" / "seal_9.txt").write_text("x")
    times = json.loads((shell.home / "times.json").read_text())
    (shell.home / "times.json").write_text(json.dumps({**times, "seal_9.txt": NOW.isoformat()}))
    assert "outside seal not in the database: seal_9.txt" in shell.run("copy", code=2)


def test_a_database_behind_its_local_seals_is_refused(world):
    world.log([row()])
    listing = world.drive(skip=(2,))
    con = sqlite3.connect(world.store, isolation_level=None)
    con.execute("DROP TRIGGER no_delete")
    con.execute("DELETE FROM batches WHERE seal_no = 2")
    con.execute(fl.SCHEMA[2])
    con.close()
    failures = fl.verify(world.store, listing[:1])["failures"]
    assert failures == ["the database is behind the local seal files: seal_2.txt"]


@pytest.mark.parametrize("text, message", [
    ("date,id,close\n2027-01-05,B,1,005.00\n", "number of fields"),
    ("date,id,close,close\n2027-01-05,B,1,2\n", "each once"),
])
def test_a_malformed_price_file_is_refused(world, text, message):
    path = world.tmp / "bad.csv"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(fl.ForecastRefused, match=message):
        fl._load_prices(path)


def test_a_blank_close_stops_only_the_row_that_needs_it(world):
    world.log([row(0), row(1)])
    world.event(*ISINS[:2])
    world.now = LATE
    prices = world.price_file({ISINS[0]: 5})
    extra = f"2027-01-06,{ISINS[0]},\n2027-01-06,{ISINS[1]},\n2027-01-06,OTHER,n/a\n"
    prices.write_text(prices.read_text() + extra, encoding="utf-8")
    rows = [{"isin": ISINS[0], "event": QUARTER, "horizon": "D1"},
            {"isin": ISINS[1], "event": QUARTER, "horizon": "D1", "status": "no_price"}]
    done = fl.record_outcomes(world.store, "o", rows, prices=prices, calendar=world.calendar)["records"]
    assert [r["value"] for r in done] == [5.0, None]


def test_an_event_is_recorded_only_after_the_filing(world):
    ahead = {"isin": ISINS[0], "event": QUARTER, "source": "manual", "reason": "expected",
             "not_before": RELEASE.isoformat(), "public_by": RELEASE.isoformat()}
    with pytest.raises(fl.ForecastRefused, match="after the filing"):
        fl.record_events(world.store, "a", [ahead])


@pytest.mark.parametrize("quarter, due", [("2026-12-31", date(2027, 2, 15)), ("2027-03-31", date(2027, 5, 31))])
def test_a_non_filer_is_declared_after_the_deadline(world, quarter, due):
    event = f"results:{quarter}"
    world.log([row(event=event)])
    rows = [{"isin": ISINS[0], "event": event, "horizon": "D1", "status": "no_filing"}]
    world.now = datetime.combine(due - timedelta(days=1), datetime.min.time(), IST) + timedelta(hours=23)
    with pytest.raises(fl.ForecastRefused, match=f"too early for no_filing: from {due}"):
        fl.record_outcomes(world.store, "early", rows)
    world.now += timedelta(hours=2)
    record = fl.record_outcomes(world.store, "due", rows)["records"][0]
    assert record["sessions"] is None and record["known_at"] == world.now.astimezone(UTC).isoformat()
    counts = world.table()["counts"]
    assert (counts["no_filing"], counts["unchecked"], counts["worst_case"]) == (1, 0, 1)


def test_no_filing_is_refused_once_an_event_is_recorded(world):
    world.log([row()])
    world.event(ISINS[0])
    world.now = LATE + timedelta(days=30)
    with pytest.raises(fl.ForecastRefused, match="no recorded event"):
        world.outcome({ISINS[0]: 0}, status="no_filing")


def test_only_the_approved_calendar_is_used(world):
    world.log([row()])
    world.event(ISINS[0])
    world.now = LATE
    changed = {"sessions": [str(d) for d in DAYS], "holidays": {}, "note": "changed"}
    world.calendar.write_text(json.dumps(changed), encoding="utf-8")
    with pytest.raises(fl.ForecastRefused, match="not the approved one"):
        world.outcome({ISINS[0]: 5})
    fl.approve_calendar(world.store, world.calendar)
    assert world.outcome({ISINS[0]: 5})[0]["value"] == 5.0 and fl.verify(world.store)["ok"]
    changed["sessions"].remove("2027-01-06")
    world.calendar.write_text(json.dumps(changed), encoding="utf-8")
    with pytest.raises(fl.ForecastRefused, match="2027-01-06 is neither"):
        fl.approve_calendar(world.store, world.calendar)


def test_the_repo_calendar_leaves_out_the_evening_session():
    days = {close.date() for close in fl.load_calendar()[0]}
    assert date(2027, 10, 29) not in days and date(2027, 10, 28) in days


@pytest.mark.parametrize("method", ["m1 ", " m1"])
def test_a_method_name_with_surrounding_spaces_is_refused(world, method):
    with pytest.raises(fl.ForecastRefused, match="surrounding spaces"):
        world.log([row(method=method)])


def test_the_base_rate_is_set_beside_each_method_on_common_keys(world):
    world.log([row(0, 0.9), row(1, 0.9), row(0, 0.5, "base-rate"), row(2, 0.5, "base-rate")])
    world.event(ISINS[0])
    world.now = LATE
    world.outcome({ISINS[0]: 5})
    text = fs.format_report(world.score())
    line = "D1 | resolved only | m1 vs base-rate | 1 common | brier 0.010000 vs 0.250000 | difference -0.240000"
    assert line in text
    assert "D1 | with worst case | m1 vs base-rate | 1 common" in text


def test_known_at_in_the_future_and_event_at_the_sealing_time_are_refused(world):
    world.event(ISINS[1], when=NOW)
    with pytest.raises(fl.ForecastRefused, match="event already past"):
        world.log([row(1)])
    world.log([row()])
    world.event(ISINS[0])
    world.now = LATE
    with pytest.raises(fl.ForecastRefused, match="known_at"):
        world.outcome({ISINS[0]: 0}, status="no_price", known_at=(LATE + timedelta(seconds=1)).isoformat())


def test_a_seal_edited_alone_breaks_the_chain(world):
    world.log([row()])
    world.log([row(1)])
    con = sqlite3.connect(world.store, isolation_level=None)
    con.execute("DROP TRIGGER no_update")
    data = json.loads(con.execute("SELECT seal_bytes FROM batches WHERE seal_no=1").fetchone()[0])
    data["request"] = "other"
    con.execute("UPDATE batches SET seal_bytes=? WHERE seal_no=1", ((fl._canon(data) + "\n").encode(),))
    con.execute(fl.SCHEMA[1])
    con.close()
    assert "seal 3: chain or bytes do not agree" not in fl.verify(world.store)["failures"]
    assert "seal 2: chain or bytes do not agree" in fl.verify(world.store)["failures"]


def test_an_outcome_goes_stale_when_the_event_time_moves_past_its_window(world):
    world.log([row()])
    first = world.event(ISINS[0])[0]
    world.now = LATE
    world.outcome({ISINS[0]: 5})
    world.event(ISINS[0], when=RELEASE + timedelta(days=3), revision_of=first["event_id"])
    table = world.table()
    assert table["counts"]["stale_outcome"] == 1 and table["brier"] == pytest.approx(0.81)


def test_no_backdated_batch(world):
    world.log([row()])
    world.now -= timedelta(seconds=1)
    with pytest.raises(fl.ForecastRefused, match="clock"):
        world.log([row(1)])


def test_nonfiler_cannot_backdate_knowledge(world):
    world.log([row()])
    world.now = NOW + timedelta(days=60)
    with pytest.raises(fl.ForecastRefused, match="known_at"):
        world.outcome({ISINS[0]: 0}, status="no_filing", known_at=NOW.isoformat())


@pytest.mark.parametrize("day", ["2026-12-31", "2027-06-30"])
def test_wrong_quarter_cannot_remove_forecast(world, day):
    world.log([row()])
    world.now = datetime(2027, 7, 2, tzinfo=IST)
    with pytest.raises(fl.ForecastRefused, match="quarter"):
        world.event(ISINS[0], when=datetime.fromisoformat(day).replace(tzinfo=IST))


@pytest.mark.parametrize("state", ["none", "invented"])
def test_invalid_release_state(world, monkeypatch, state):
    world.log([row()])
    world.now = LATE
    fake = types.SimpleNamespace(load_table=lambda **kw: {},
                                 release_window=lambda *a, **kw: dict(state=state, not_before=RELEASE,
                                                                      public_by=RELEASE))
    monkeypatch.setitem(sys.modules, "reality_engine.research.first_release", fake)
    with pytest.raises(fl.ForecastRefused, match="state"):
        fl.record_events(world.store, "bad", [{"isin": ISINS[0], "event": QUARTER}])


def test_independent_scores_and_nonusable_split(world):
    # Date weights 1/4, 1/4, 1/2. Outcomes +1, -5, +6. Last two miss by 3 and 4.
    ps = (.2, .4, .8)
    for i, p in enumerate(ps):
        if i == 2:
            world.now += timedelta(days=1)
        world.log([row(i, p, q10=-2, q50=0, q90=2)])
    release = RELEASE + timedelta(days=2)
    world.event(*ISINS[:2], when=release)
    world.event(ISINS[2], when=release, not_before=(release - timedelta(days=1)).isoformat())
    world.now = LATE
    path = world.tmp / "independent.csv"
    lines = ["date,id,close"]
    for day in ("06", "07", "08"):
        lines.append(f"2027-01-{day},B,100")
        for i, end in enumerate((101, 95, 106)):
            lines.append(f"2027-01-{day},{ISINS[i]},{end if day == '08' else 100}")
    path.write_text("\n".join(lines))
    rows = [dict(isin=i, event=QUARTER, horizon="D1") for i in ISINS[:3]]
    fl.record_outcomes(world.store, "real", rows, prices=path, calendar=world.calendar)
    t = world.table()
    assert t["brier"] == pytest.approx((.8**2 + .4**2 + 2 * .2**2) / 4)
    assert t["log_loss"] == pytest.approx(-math.log(.2 * .6 * .8**2) / 4)
    assert (t["coverage"], t["interval_loss"], t["miss_low"], t["miss_high"]) == (.25, 31.5, 1, 1)
    assert [(b["mean_forecast"], b["observed"]) for b in t["bands"] if b["count"]] == list(zip(ps, (1, 0, 1)))
    clean = world.score()["without_wide"]["tables"][("m1", "D1")]
    assert clean["n"] == 2 and clean["brier"] == pytest.approx(.4)
    assert "without non-usable" in fs.format_report(world.score())


def test_rebuild_rejects_duplicate_or_early_receipts(world):
    listing = world.drive()
    for i, bad in enumerate((listing * 2, world.drive(at={1: NOW - timedelta(seconds=1)}))):
        target = world.tmp / str(i) / "s.sqlite"
        with pytest.raises(fl.ForecastRefused):
            fl.rebuild(fl.seal_folder(world.store), target, bad)
        assert not target.exists()


def test_empty_or_unprotected_store(world):
    empty = world.tmp / "empty" / "s.sqlite"
    fl._create(empty)
    assert not fl.verify(empty)["ok"]
    con = sqlite3.connect(world.store)
    con.execute("DROP TRIGGER no_delete")
    con.close()
    assert not fl.verify(world.store)["ok"]
    with pytest.raises(fl.ForecastRefused):
        world.log([row()])


def test_copy_refuses_conflicting_remote_before_upload(world, monkeypatch):
    world.log([row()])
    calls = []
    monkeypatch.setattr(cli, "drive_listing", lambda *a: [("seal_1.txt", "wrong", NOW)])
    monkeypatch.setattr(cli, "_rclone", lambda *a: calls.append(a) or types.SimpleNamespace(returncode=0))
    with pytest.raises(fl.ForecastRefused):
        cli.copy_seals("test", "test:dir", world.store)
    assert not calls


def test_timeout_does_not_claim_success(world, monkeypatch):
    def timeout(*a, **kw):
        raise subprocess.TimeoutExpired("rclone", 120)

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(fl.ForecastRefused, match="saved, copy pending"):
        cli.copy_seals("test", "test:dir", world.store)
    assert fl.verify(world.store)["ok"]


@pytest.mark.parametrize("point", ["init", "before_insert", "after_insert", "rename", "published"])
def test_process_death_at_publication(tmp_path, point, monkeypatch):
    monkeypatch.setattr(fl, "_now", lambda: NOW)
    script = """
import os, sys
from reality_engine.tests.test_forecast_log import fl, row, NOW, ISINS
store, point = sys.argv[1:]
fl._now = lambda: NOW
def die(*a):
    os._exit(33)
if point == 'init':
    fl.SCHEMA = (*fl.SCHEMA, 'broken')
    try:
        fl.init(store)
    except fl.ForecastRefused:
        die()
fl.init(store)
if point == 'before_insert':
    fl._check_forecast = die
    fl.CHECKS['forecast'] = (die, fl.ROW_KEYS)
elif point == 'after_insert':
    fl.write_seals = die
elif point == 'rename':
    fl.os.replace = die
elif point == 'published':
    fl._receipt = die
fl.log_batch(store, 'one', [row()], known_isins=ISINS)
"""
    store = tmp_path / "loss.sqlite"
    assert subprocess.run([sys.executable, "-B", "-c", script, str(store), point], timeout=30).returncode == 33
    if point == "init":
        assert not store.exists()
        fl.init(store)
    else:
        assert fl.log_batch(store, "one", [row()], known_isins=ISINS)["seal_no"] == 2
    assert fl.verify(store)["ok"]


def test_selected_rows_and_order_cannot_change_score(world):
    world.log([row(), row(1)])
    world.event(*ISINS[:2])
    world.now = LATE
    world.outcome({ISINS[0]: 5, ISINS[1]: -5})
    listing = world.drive()
    assert world.table()["brier"] == pytest.approx(.41)
    with pytest.raises(fl.ForecastRefused):
        fs.score(fl.verify(world.store)["records"][:1])
    con = sqlite3.connect(world.store, isolation_level=None)
    con.execute("DROP TRIGGER no_update")
    data = json.loads(fl.seal_folder(world.store).joinpath("seal_2.txt").read_bytes())
    data["rows"].reverse()
    con.execute("UPDATE batches SET seal_bytes=? WHERE seal_no=2", ((fl._canon(data) + "\n").encode(),))
    con.execute(fl.SCHEMA[1])
    con.close()
    with pytest.raises(fl.ForecastRefused):
        fs.score(world.store, outside=listing)


def test_missing_reader_is_an_actionable_refusal(world, monkeypatch):
    monkeypatch.setitem(sys.modules, "reality_engine.research.first_release", None)
    with pytest.raises(fl.ForecastRefused, match="January"):
        fl.record_events(world.store, "missing", [{"isin": ISINS[0], "event": QUARTER}])


def test_text_only_excluded_but_unknown_stays_at_worst(world, monkeypatch):
    world.log([row(), row(1)])
    world.now = LATE
    fake = types.SimpleNamespace(load_table=lambda **kw: {},
                                 release_window=lambda *a, **kw: dict(state="text_only", not_before=RELEASE,
                                                                      public_by=RELEASE))
    monkeypatch.setitem(sys.modules, "reality_engine.research.first_release", fake)
    fl.record_events(world.store, "words", [{"isin": ISINS[0], "event": QUARTER}])
    world.outcome({ISINS[0]: 5})
    report = world.score()
    assert report["tables"][("m1", "D1")]["n"] == 2
    clean = report["without_wide"]["tables"][("m1", "D1")]
    assert clean["n"] == clean["counts"]["worst_case"] == 1
    assert clean["brier"] == pytest.approx(.81)


def stock_batch(world, isins):
    """Exercise stock scoring through the input-only writer using 45 gains in 50."""
    import gzip
    from reality_engine.tests.test_january_pool import make_panels, rehearsal_calendar, jp, rc
    patch = world.patch
    panel = [["fit", "2024-01-03", 1, 6, "2024-01-11", 4 if i < 45 else -2, None, None, i]
             for i in range(50)]
    make_panels(world.tmp, patch, gzip.compress(b"".join(json.dumps(r).encode() + b"\n" for r in panel)))
    patch.setattr(jp, "DEVELOPMENT", world.tmp)
    rows, summary = rehearsal_calendar(world.tmp, patch)
    jp.fr.write_csv_gz([dict(entity_id="E" + i, isin=i, period_end=jp.PERIOD, state="none")
                        for i in isins], jp.fr.TABLE_PATH)
    notice = next(r for r in rows if r["status"] == "announced")
    calendar = [dict(notice, isin=i) for i in isins]
    patch.setattr(rc, "build_calendar", lambda: (calendar, dict(summary, cohort_size=len(calendar))))
    world.calendar = fl.CALENDAR
    world.store = world.tmp / "stocks" / "test.sqlite"
    fl.init(world.store)
    days = ["2026-12-29", "2026-12-30", "2026-12-31", "2027-01-01", "2027-01-04"]
    request = dict(turnover={i: dict.fromkeys(days, 1e8) for i in isins}, benchmark="B",
                   snapshot="s", snapshot_created_at=NOW.isoformat(), snapshot_size=1, git_commit="c")
    return fl.log_january(world.store, "stock", request)


def test_stock_gain_is_not_benchmark_excess(world):
    # A gain of 3% against 5% has a positive label, and -2 pp is only a diagnostic.
    deadline = "2027-01-05T15:30:00+05:30"
    stock_batch(world, ISINS[:1])
    with pytest.raises(fl.ForecastRefused, match="target"):
        world.log([row(1)])
    with pytest.raises(fl.ForecastRefused, match="January"):
        world.log([row(1, target="stock_return", seal_by=NOW.isoformat())])
    world.event(ISINS[0])
    world.now = LATE
    prices = world.price_file({ISINS[0]: 3})
    prices.write_text(prices.read_text().replace("2027-01-06,B,500", "2027-01-06,B,525"))
    data = [{"isin": ISINS[0], "event": QUARTER, "horizon": "D1"}]
    result, = fl.record_outcomes(world.store, world.next(), data, prices=prices, calendar=world.calendar)["records"]
    assert result["value"] == 3 and result["diagnostic_excess_return"] == -2
    assert world.table(method="base-rate")["brier"] == pytest.approx(.01)
    assert "stock_return" in fs.format_report(world.score())
    late = world.table(method="base-rate", at={2: datetime.fromisoformat(deadline)})
    assert late["counts"]["late_seal"] == 1 and late["brier"] == pytest.approx(.81)
    assert late["resolved_only"]["n"] == 0


def test_stock_unusable_or_earlier_window_has_no_credit(world):
    stock_batch(world, ISINS[:2])
    world.event(ISINS[0], when=NOW.astimezone(IST) + timedelta(hours=1))
    world.event(ISINS[1], not_before=RELEASE.isoformat(), public_by=(RELEASE + timedelta(days=2)).isoformat())
    world.now = LATE
    world.outcome({ISINS[0]: 3, ISINS[1]: 4})
    table = world.table(method="base-rate")
    assert table["counts"]["worst_case"] == 2 and table["resolved_only"]["n"] == 0
