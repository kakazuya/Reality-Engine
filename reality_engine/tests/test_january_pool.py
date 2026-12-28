"""January rehearsal. Every external input and every receipt is synthetic."""
import gzip
import hashlib
import json
from datetime import datetime, timedelta

from types import SimpleNamespace
from uuid import UUID

import pytest

from reality_engine.research import first_release as fr, forecast_log as log, forecast_score as score
from reality_engine.research import january_pool as jp
from reality_engine.tests.test_baseline_split import pool_freeze
from reality_engine.tests.test_results_calendar import _init_equity_db, _write_cohort, _with_check_digit
from reality_engine.scripts import results_calendar as rc

NOW = datetime(2027, 1, 5, 9, 30, tzinfo=fr.IST)
ISIN = _with_check_digit("INE905A0101")
PRIOR = _with_check_digit("INE906A0101")


def panel(positive=10, negative=40):
    # Two equally weighted dates, 10 winners and 40 losers, probability 1/2 not 1/5.
    rows = [["fit", "2024-01-03", 1, 6, "2024-01-11", 4, None, None, i] for i in range(positive)]
    rows += [["tune", "2025-01-06", 260, 265, "2025-01-14", -2, None, None, i] for i in range(negative)]
    return gzip.compress(b"".join(json.dumps(r).encode() + b"\n" for r in rows), mtime=0)


def test_panel_restrictions():
    assert jp.fit(panel()) == (.5, -2, -2, 4)
    assert jp.fit(panel(50, 0))[0] == pytest.approx(50.5 / 51)
    with pytest.raises(ValueError, match="sparse"):
        jp.fit(panel(9, 40))
    for before, after in [(b'"fit"', b'"final"'), (b"2025-01-14", b"2027-01-01"),
                          (b"2024-01-03", b"2025-01-03")]:
        with pytest.raises(ValueError, match="development"):
            jp.fit(gzip.compress(gzip.decompress(panel()).replace(before, after)))


def rehearsal_calendar(tmp_path, monkeypatch):
    db, cohort = tmp_path / "test.db", tmp_path / "group.csv"
    table = tmp_path / "first_release.csv.gz"
    monkeypatch.setattr(fr, "TABLE_PATH", table)
    _write_cohort(cohort, [(ISIN, "CASE", 2e8), (PRIOR, "GUESS", 2e8)])
    con = _init_equity_db(db)
    for isin, day, notice in [(ISIN, "2027-01-06", "2027-01-04T16:00:00"),
                              (PRIOR, "2026-01-07", "2025-12-30T16:00:00")]:
        con.execute("INSERT INTO board_meetings VALUES (?,?,?,?,?,?,?,?,?,?)",
                    ("CASE" if isin == ISIN else "GUESS", isin, "equities", day,
                     "Financial Results", "", notice, "", "", ""))
    con.commit()
    con.close()
    fr.write_csv_gz([dict(entity_id="E", isin=ISIN, period_end="2026-12-31", state="none")], table)
    (tmp_path / "summary.json").write_text('{"data_through":"2027-01-04"}')
    rows, summary = rc.build_calendar(cohort_path=cohort, db_path=db, as_of=NOW.isoformat())
    assert [r["date_kind"] for r in sorted(rows, key=lambda r: r["isin"])] == ["announced", "expected"]
    summary["built_at"] = NOW.isoformat()
    return rows, summary


def make_panels(folder, monkeypatch, d1=None):
    stamp = pool_freeze(folder)
    files = {}
    for name, raw in [("D1price.gz", d1 or panel()), ("D5price.gz", panel(50, 0))]:
        (folder / name).write_bytes(raw)
        files[name] = hashlib.sha256(raw).hexdigest()
    manifest = json.dumps(dict(config=stamp.config, digest=stamp.digest, files=files)).encode()
    (folder / "freeze.json").write_bytes(manifest)
    monkeypatch.setattr(jp, "MANIFEST_SHA256", hashlib.sha256(manifest).hexdigest())


def test_panel_binding(tmp_path, monkeypatch):
    make_panels(tmp_path, monkeypatch)
    (tmp_path / "D5price.gz").write_bytes(panel())
    with pytest.raises(ValueError, match="panel changed"):
        jp.development_rates(tmp_path)
    (tmp_path / "freeze.json").write_text("{}")
    with pytest.raises(ValueError, match="manifest changed"):
        jp.development_rates(tmp_path)


def test_rehearsal(tmp_path, monkeypatch):
    make_panels(tmp_path, monkeypatch)

    def prepare(rows, summary, turnover):
        return jp.prepare(rows, summary, turnover, tmp_path, now=NOW, benchmark="TEST",
                      snapshot="test", snapshot_created=NOW - timedelta(minutes=1),
                      snapshot_size=42, revision="synthetic")

    # Truth before the run: 1 announced company, 1 guess. D1 +3 vs +5, D5 -1 vs -5.
    # Expect 2 rows, four local test seals, zero worst cases, identical score on rebuild.
    rows, summary = rehearsal_calendar(tmp_path, monkeypatch)
    days = ["2026-12-29", "2026-12-30", "2026-12-31", "2027-01-01", "2027-01-04"]
    turnover = {i: dict.fromkeys(days, 1e8) for i in (ISIN, PRIOR)}
    forecasts, skipped = prepare(rows, summary, turnover)
    assert skipped == {PRIOR: "no announcement"}
    assert [(r["isin"], r["horizon"]) for r in forecasts] == [(ISIN, "D1"), (ISIN, "D5")]
    assert prepare(rows, summary, {ISIN: {**turnover[ISIN], days[2]: 99999990}})[0] == []
    assert prepare(rows, summary, {})[0] == []
    for patch in ({"first_public_at": NOW.isoformat()}, {"intimated_at": "2027-01-05T10:00:00"},
                  {"seal_by": "2027-01-06T15:30:00+05:30"}, {"release_state": "wide"}, {"release_state": ""}):
        assert prepare([{**r, **patch} for r in rows], summary, turnover)[0] == []
    for patch in ({"stale_warning": True}, {"release_data_through": "2027-01-06"},
                  {"as_of": "2026-12-24T12:00:00+05:30"}):
        with pytest.raises(ValueError, match="calendar"):
            prepare(rows, {**summary, **patch}, turnover)

    clock = NOW
    monkeypatch.setattr(log, "_now", lambda: clock)
    store = tmp_path / "simulation" / "test.sqlite"
    # Pin only this rehearsal's calendar batch id so its child seal is reproducible.
    with monkeypatch.context() as patch:
        patch.setattr(log, "uuid", SimpleNamespace(uuid4=lambda: UUID(int=266)))
        log.init(store)
    monkeypatch.setattr(rc, "build_calendar", lambda: (rows, summary))
    monkeypatch.setattr(jp, "DEVELOPMENT", tmp_path)
    with pytest.raises(log.ForecastRefused, match="January"):
        log.log_batch(store, "preview", forecasts, known_isins={ISIN})
    receipt = log.log_january(store, "jan-test", inputs(turnover))
    assert log.log_january(store, "jan-test", inputs(turnover)) == receipt
    assert [r["p_positive"] for r in receipt["records"]] == [.5, 50.5 / 51]
    assert all(r["pool_proof"]["digest"] == jp.POOL_DIGEST for r in receipt["records"])
    assert score.score(store)["tables"][("base-rate", "D1")]["counts"]["worst_case"] == 1
    clock = datetime(2027, 1, 6, 14, 0, tzinfo=fr.IST)
    fr.write_csv_gz([dict(entity_id="E", isin=ISIN, period_end="2026-12-31", state="usable",
                          not_before=clock.replace(hour=0), public_by=clock, known_at=clock)], fr.TABLE_PATH)
    event = dict(isin=ISIN, event="results:2026-12-31")
    log.record_events(store, "automatic", [event])
    assert log.log_january(store, "jan-test", inputs(turnover)) == receipt
    prices = tmp_path / "prices.csv"
    prices.write_text("date,id,close\n" + "".join(
        f"2027-01-{day},{ISIN},{stock}\n2027-01-{day},TEST,{index}\n"
        for day, stock, index in [("05", 100, 100), ("06", 103, 105), ("12", 99, 95)]))
    clock = datetime(2027, 1, 12, 17, 0, tzinfo=fr.IST)
    results = log.record_outcomes(store, "prices", [dict(event, horizon=h) for h in ("D1", "D5")], prices=prices)
    assert [(r["value"], r["diagnostic_excess_return"]) for r in results["records"]] == [(3, -2), (-1, 4)]
    outside = []
    for path in sorted(log.seal_folder(store).glob("seal_*.txt")):
        raw = path.read_bytes()
        made = datetime.fromisoformat(json.loads(raw)["made_at"])
        outside.append((path.name, hashlib.sha256(raw).hexdigest(), made + timedelta(seconds=30)))
    assert len(outside) == 4 and log.verify(store, outside)["ok"]
    report = score.score(store, outside=outside)
    assert report["tables"]["base-rate", "D1"]["brier"] == .25
    assert report["tables"]["base-rate", "D5"]["brier"] == pytest.approx((50.5 / 51) ** 2)
    assert all(t["counts"]["worst_case"] == 0 for t in report["tables"].values())
    rebuilt = tmp_path / "reconstructed" / "test.sqlite"
    assert log.rebuild(log.seal_folder(store), rebuilt, outside) == 4
    assert score.score(rebuilt, outside=outside) == report
    print("synthetic forecast seal", receipt["seal_hash"])


@pytest.mark.parametrize("name", ["january_pool.py", "first_release.py", "freshness.py", "forecast_log.py"])
def test_live_byte_change_refuses_even_before_prepare(tmp_path, monkeypatch, name):
    from pathlib import Path
    make_panels(tmp_path, monkeypatch)
    read = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda p: read(p) + (b" " if p.name == name else b""))
    with pytest.raises(ValueError, match="changed"):
        jp.development_rates(tmp_path)


def test_replaced_fit_is_not_a_frozen_method(tmp_path, monkeypatch):
    make_panels(tmp_path, monkeypatch)
    monkeypatch.setattr(jp, "fit", lambda panel: (.99, -1., 0., 1.))
    with pytest.raises(ValueError, match="changed"):
        jp.development_rates(tmp_path)


@pytest.mark.parametrize("quarter,deadline", [
    ("2026-09-30", "2027-03-01T15:30:00+05:30"),
    ("2026-12-31", "2027-01-05T15:30:00+05:30"),
])
def test_no_handmade_stock_even_with_valid_deadline(tmp_path, monkeypatch, quarter, deadline):
    monkeypatch.setattr(log, "_now", lambda: NOW)
    store = tmp_path / "test.sqlite"
    log.init(store)
    row = dict(isin=ISIN, event="results:" + quarter, horizon="D1", target="stock_return",
               benchmark="TEST", p_positive=.97, q10=1., q50=2., q90=3., seal_by=deadline,
               data_cutoff=NOW.isoformat(), data_used=dict(snapshot="x", snapshot_size=1,
               snapshot_created_at=NOW.isoformat(), method="base-rate", git_commit="x", input_hash="made-up"))
    with pytest.raises(log.ForecastRefused, match="January"):
        log.log_batch(store, "invented", [row], known_isins={ISIN})
    assert log.verify(store)["seals"] == 1


def inputs(turnover):
    return dict(turnover=turnover, benchmark="TEST", snapshot="test",
                snapshot_created_at=(NOW - timedelta(minutes=1)).isoformat(),
                snapshot_size=42, git_commit="synthetic")


def test_writer_rechecks_before_sealing(tmp_path, monkeypatch):
    make_panels(tmp_path, monkeypatch)
    rows, summary = rehearsal_calendar(tmp_path, monkeypatch)
    monkeypatch.setattr(rc, "build_calendar", lambda: (rows, summary))
    monkeypatch.setattr(jp, "DEVELOPMENT", tmp_path)
    monkeypatch.setattr(log, "_now", lambda: NOW)
    store = tmp_path / "test.sqlite"
    log.init(store)
    dates = ["2026-12-29", "2026-12-30", "2026-12-31", "2027-01-01", "2027-01-04"]
    request = inputs({ISIN: dict.fromkeys(dates, 1e8)})
    with pytest.raises(log.ForecastRefused):
        log.log_january(store, "extra", {**request, "seal_by": "2027-03-01T15:30:00+05:30"})
    # Fresh automatic evidence appeared after preparation. No event has yet been logged.
    fr.write_csv_gz([dict(entity_id="E", isin=ISIN, period_end=jp.PERIOD, state="text_only",
                          not_before=NOW - timedelta(minutes=1), public_by=NOW, known_at=NOW)], fr.TABLE_PATH)
    with pytest.raises(log.ForecastRefused, match="release"):
        log.log_january(store, "late", request)
    assert log.verify(store)["seals"] == 1


@pytest.mark.parametrize("fault", ["unknown", "switch", "deadline", "stale", "method", "calendar"])
def test_stock_writer_fails_closed(tmp_path, monkeypatch, fault):
    make_panels(tmp_path, monkeypatch)
    rows, summary = rehearsal_calendar(tmp_path, monkeypatch)
    monkeypatch.setattr(jp, "DEVELOPMENT", tmp_path)
    monkeypatch.setattr(log, "_now", lambda: NOW)
    store = tmp_path / "log.sqlite"
    calendar = log.CALENDAR
    if fault == "calendar":
        calendar = tmp_path / "other.json"
        calendar.write_bytes(log.CALENDAR.read_bytes() + b" ")
    log.init(store, calendar)
    days = ["2026-12-29", "2026-12-30", "2026-12-31", "2027-01-01", "2027-01-04"]
    request = inputs({ISIN: dict.fromkeys(days, 1e8)})

    def build():
        if fault == "switch":
            fr.write_csv_gz([dict(entity_id="E", isin=ISIN, period_end=jp.PERIOD, state="usable",
                                  public_by=NOW, known_at=NOW, not_before=NOW)], fr.TABLE_PATH)
        return rows, summary

    monkeypatch.setattr(rc, "build_calendar", build)
    if fault == "unknown":
        fr.write_csv_gz([dict(entity_id="E", isin=PRIOR, period_end=jp.PERIOD, state="none")], fr.TABLE_PATH)
    if fault == "deadline":
        clock = iter([NOW, NOW, NOW.replace(hour=15, minute=30)])
        monkeypatch.setattr(log, "_now", lambda: next(clock))
    if fault == "stale":
        (tmp_path / "summary.json").write_text('{"data_through":"2026-12-15"}')
    if fault == "method":
        monkeypatch.setattr(jp, "fit", lambda panel: (.99, -1., 0., 1.))
    with pytest.raises(log.ForecastRefused):
        log.log_january(store, "blocked", request)
    assert log.verify(store)["seals"] == 1


def test_january_command_takes_inputs_only(tmp_path, monkeypatch):
    from reality_engine.research import forecast_cli as cli
    make_panels(tmp_path, monkeypatch)
    rows, summary = rehearsal_calendar(tmp_path, monkeypatch)
    monkeypatch.setattr(rc, "build_calendar", lambda: (rows, summary))
    monkeypatch.setattr(jp, "DEVELOPMENT", tmp_path)
    monkeypatch.setattr(log, "_now", lambda: NOW)
    copied = []
    monkeypatch.setattr(cli, "copy_seals", lambda *args: copied.append(args))
    store = tmp_path / "test.sqlite"
    log.init(store)
    days = ["2026-12-29", "2026-12-30", "2026-12-31", "2027-01-01", "2027-01-04"]
    batch = dict(batch_id="cli-test", inputs=inputs({ISIN: dict.fromkeys(days, 1e8)}))
    request = tmp_path / "request.json"
    args = ["january", "--inputs", str(request), "--remote", "test:dummy", "--store", str(store)]
    request.write_text(json.dumps(dict(batch, rows=[{"p_positive": .99}])))
    assert cli.run(args) == 2 and not copied and log.verify(store)["seals"] == 1
    request.write_text(json.dumps(batch))
    assert cli.run(args) == 0 and len(copied) == 1
    result = log.verify(store)
    assert result["ok"] and result["seals"] == 2
    assert [r["horizon"] for r in result["records"] if r["kind"] == "forecast"] == ["D1", "D5"]
