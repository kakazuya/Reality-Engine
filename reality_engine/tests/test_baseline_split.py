"""Fit, tune and final use different synthetic rows. No price inputs."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from io import StringIO
import json

import pytest

from reality_engine.research.baseline_inputs import Features, IST
from reality_engine.research.baseline_replay import Observation, Origin, replay
from reality_engine.research.baseline_split import (
    DATES, PHASES, Freeze, LeakageError, check_disjoint, method_hash, phase,
)


def at(day):
    return datetime.fromisoformat(day+"T15:30").replace(tzinfo=IST)


def row(day, end, horizon="D1"):
    start = at(day)
    o = Origin(Features("A", start-timedelta(days=1), "x", 2e8, .01), start-timedelta(minutes=1),
               horizon, day, "BSE Sensex", start-timedelta(days=2))
    return Observation(o, start, at(end), at(end), 0.5)


def freeze(path):
    config = dict(methods=["pool", "sector", "sector_vol", "own"],
                  features=["weekly_adv", "vol60"], thresholds=[50, 10, 12],
                  bands=[0, .2, .4, .6, .8, 1])
    return Freeze(path, config, method_hash(config))


def triple():
    return [row("2024-12-02","2024-12-03"), row("2025-02-03","2025-02-04"),
            row("2026-01-05","2026-01-06")]


@pytest.mark.parametrize("h", DATES)
def test_inclusive_dates_in_ist(h):
    for part, (begin, last) in zip(PHASES, DATES[h]):
        for d in (begin,last):
            o = row(d,d,h).origin
            assert phase(replace(o,seal=o.seal.astimezone(timezone.utc))) == part


@pytest.mark.parametrize("h,day", [("D1","2026-12-16"), ("6M","2024-06-30"),
                                   ("12M","2023-06-30"), ("12M","2024-12-31")])
def test_origin_gap_not_a_fit_row(h,day):
    x = row(day,day,h)
    r = replay([x.origin],[])
    assert r.reports[h]["gap_origins"] == 1 and not r.forecasts


def test_crossing_and_pending_are_counted_separately():
    cross = row("2023-12-31","2024-07-01","6M")
    pending = row("2024-07-31","2025-01-31","6M")
    r = replay([cross.origin,pending.origin],[cross,pending],cutoff=at("2024-12-31"))
    report = r.reports["6M"]
    assert (report["crossing"],report["pending"]) == (1,1)
    assert not any(r.scorable["6M"].values())


def test_reject_overlap_even_with_different_issuer():
    a,b,c = triple()
    a = replace(a,end=b.start,available=b.start)
    b = replace(b,origin=replace(b.origin,features=replace(b.origin.features,isin="B")))
    with pytest.raises(LeakageError) as exc:
        check_disjoint({"fit":[a],"tune":[b],"final":[c]}, {}, {})
    assert exc.value.report["overlap"]["fit-tune"] == {"rows":0,"days":1}


def test_reject_same_forecast_even_with_different_dates():
    a,b,c = triple()
    with pytest.raises(LeakageError) as exc:
        check_disjoint({"fit":[a],"tune":[replace(b,origin=a.origin)],"final":[c]}, {}, {})
    assert exc.value.report["overlap"]["fit-tune"] == {"rows":1,"days":0}


@pytest.mark.parametrize("i", [0,1])
def test_late_publication_blocks_equality_before_seal(tmp_path,i):
    rows = triple()
    rows[i] = replace(rows[i],available=rows[i+1].origin.seal)
    with pytest.raises(LeakageError):
        replay([x.origin for x in rows],rows,freeze=freeze(tmp_path),cutoff=at("2026-12-25"))
    assert not list(tmp_path.iterdir())


def test_final_once_and_report(tmp_path):
    rows = bundle()
    args = ([x.origin for x in rows], rows)
    with pytest.raises(ValueError,match="requires frozen"):
        replay(*args)
    stamp = freeze(tmp_path)
    r = replay(*args,freeze=stamp,cutoff=at("2026-12-25"))
    f = StringIO()
    r.print_report(f)
    report = json.loads(f.getvalue())["D1"]
    assert all(item["rows"] == 1 and item["forecast_dates"] for item in report["periods"].values())
    assert all(item == {"days":0, "rows":0} for item in report["overlap"].values())
    assert report["publication"]["final"]["ok"]
    assert report["descriptive_only"] and report["method_hash"] == stamp.digest
    with pytest.raises(FileExistsError):
        replay(*args,freeze=freeze(tmp_path),cutoff=at("2026-12-25"))


def test_changed_thresholds_and_incomplete_data(tmp_path):
    rows = bundle()
    stamp = freeze(tmp_path)
    stamp.config["thresholds"][0] = 20
    with pytest.raises(ValueError,match="changed"):
        replay([x.origin for x in rows],rows,freeze=stamp,cutoff=at("2026-12-25"))
    with pytest.raises(ValueError,match="incomplete"):
        replay([x.origin for x in rows],rows,cutoff=max(x.origin.seal for x in rows),freeze=freeze(tmp_path))
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("h,windows", [
    ("6M", [("2023-11-30","2024-05-30"),("2025-06-30","2025-12-30"),
            ("2026-01-30","2026-07-30")]),
    ("12M", [("2022-06-30","2023-06-30"),("2023-12-29","2024-12-30"),
             ("2025-01-31","2026-02-02")]),
])
def test_maturation_gap_and_final_data_date(h,windows,tmp_path):
    xs = [row(a,b,h) for a,b in windows] + [x for x in bundle() if x.origin.horizon != h]
    xs.append(row("2026-06-30" if h=="6M" else "2025-12-31","2026-12-31",h))
    r = replay([x.origin for x in xs], xs, cutoff=at("2026-12-25"), freeze=freeze(tmp_path))
    assert r.reports[h]["pending"] == 1
    assert r.reports[h]["descriptive_only"]
    assert all(len(rows)==1 for rows in r.scorable[h].values())


def test_final_without_data_date_fails_closed(tmp_path):
    rows = triple()
    with pytest.raises(ValueError,match="explicit verified"):
        replay([x.origin for x in rows],rows,freeze=freeze(tmp_path))
    assert not list(tmp_path.iterdir())


def bundle():
    return triple() + [
        row("2024-11-01","2024-11-08","D5"), row("2025-01-03","2025-01-10","D5"),
        row("2026-01-05","2026-01-12","D5"),
        row("2023-11-30","2024-05-30","6M"), row("2025-06-30","2025-12-30","6M"),
        row("2026-01-30","2026-07-30","6M"),
        row("2022-06-30","2023-06-30","12M"), row("2023-12-29","2024-12-30","12M"),
        row("2025-01-31","2026-02-02","12M"),
    ]


@pytest.mark.parametrize("rows", [triple(), bundle()[:-1]])
def test_partial_final_never_seals(tmp_path, rows):
    with pytest.raises(ValueError, match="all four"):
        replay([x.origin for x in rows], rows, cutoff=at("2026-12-25"), freeze=freeze(tmp_path))
    assert not list(tmp_path.iterdir())


def test_imported_benchmark_is_hashed(tmp_path, monkeypatch):
    from pathlib import Path
    original = Path.read_bytes
    before = freeze(tmp_path).digest
    def modified(path):
        return original(path) + (b"# changed" if path.name == "benchmark.py" else b"")
    monkeypatch.setattr(Path, "read_bytes", modified)
    assert freeze(tmp_path).digest != before


def test_registry_and_variant(tmp_path):
    r = replay([triple()[0].origin], [])
    assert r.reports["D1"]["registry"] == "D:/RealityEngine/forecasts/final_seals"
    assert r.reports["D1"]["variant"] == "empirical_unanimous_half_count"
    rows = bundle()
    r = replay([x.origin for x in rows], rows, cutoff=at("2026-12-25"), freeze=freeze(tmp_path))
    assert all(rep["registry_type"] == "test registry" for rep in r.reports.values())


def test_eligible_missing_and_high_liquidity():
    eligible = row("2023-01-31","2023-07-31","6M").origin
    gap = row("2024-01-31","2024-07-31","6M").origin
    excluded = replace(eligible,features=replace(eligible.features,isin="B",exclusion="missing call"))
    small = replace(eligible,features=replace(eligible.features,isin="C",adv=199999999))
    rep = replay([eligible,gap,excluded,small],[]).reports["6M"]
    assert rep["without_observation"] == 2
    assert eligible.features.adv20 and not small.features.adv20
    assert rep["periods"]["fit"]["adv20_origins"] == 1


def test_own_history_overlapping_pairs():
    xs = [row("2024-01-%02d" % i,"2024-01-%02d" % (i+1)) for i in range(1,13)]
    later = row("2024-02-01","2024-02-02").origin
    r = replay([x.origin for x in xs]+[later],xs)
    assert r.forecasts[-1].own_overlap_pairs == 11
    assert r.reports["D1"]["max_own_overlap_pairs"] == 11


def test_documented_registry_and_relative_owner():
    from pathlib import Path
    text = Path("docs/BASELINE_REPLAY.md").read_text(encoding="utf8")
    assert "2021-24" in text and "D:/RealityEngine/forecasts/final_seals" in text
    assert "index-relative D1/D5" in text


def test_package_initializer_is_hashed(tmp_path, monkeypatch):
    from pathlib import Path
    read = Path.read_bytes
    before = freeze(tmp_path).digest
    monkeypatch.setattr(Path, "read_bytes", lambda p: read(p) + (
        b"# change" if p.name == "__init__.py" and p.parent.name == "research" else b""))
    assert freeze(tmp_path).digest != before

# Historical development inputs, byte hashes from rnd-prob26 c6cd7ac59.
POOL = "4a46bc3d1e122a2744edb2576092a419dc75ec0a20eb484e734d406e41bed226"


def pool_freeze(path):
    files = {
        "docs/BASELINE_DEVELOPMENT.md": "2831cefc91c088c75fbf87fbf992421f012e1a4ffe03c8059c80caf972dae680",
        "reality_engine/research/baseline_driver.py": "1a8715efa0cf713e6c7fd11232ac40a8b1db04b08331d4dd6cb29af8c7e5df27",
        "reality_engine/research/first_release.py": "cd0729bd4fde125421568cda001956aaa88372b78bb9ff65dfb2dfdd84827247",
        "reality_engine/research/probability_stats.py": "0c3077c515fe12fb6ebfc0d2543432d812f0530e412fd0c8f88fa59f4449cd73",
    }
    config = dict(methods=["pool"], features=dict(cohort="price", weekly_adv=1e8, files=files),
                  thresholds=[50, 10], bands=[0, .2, .4, .6, .8, 1])
    return Freeze(path, config, POOL)


def test_pool_only_once_and_no_extra_methods(tmp_path):
    stamp = pool_freeze(tmp_path)
    rows = bundle()
    result = replay([r.origin for r in rows], rows, cutoff=at("2026-12-25"), freeze=stamp)
    assert len(result.forecasts) == len(rows)
    assert {e.method for e in result} == {"pool"}
    record = json.loads((tmp_path / (POOL + ".json")).read_text())
    assert record["hash"] == POOL and record["runtime_hash"] == method_hash(stamp.config)
    with pytest.raises(FileExistsError):
        stamp.reserve()


def test_pool_rejects_new_rule_even_rehashed_and_changed_code(tmp_path, monkeypatch):
    from reality_engine.research import baseline_split as split
    stamp = pool_freeze(tmp_path)
    stamp.config["features"]["weekly_adv"] = 1
    for digest in (POOL, method_hash(stamp.config)):
        with pytest.raises(ValueError, match="changed"):
            replace(stamp, digest=digest).reserve()
    hashes = split.project_hashes()
    hashes["reality_engine/research/baseline_replay.py"] = "0" * 64
    monkeypatch.setattr(split, "project_hashes", lambda: hashes)
    with pytest.raises(ValueError, match="changed"):
        pool_freeze(tmp_path).reserve()
    assert not list(tmp_path.iterdir())


def test_production_no_alternate_four_method_attempt(tmp_path, monkeypatch):
    from reality_engine.research import baseline_split as split
    monkeypatch.setattr(split, "DEFAULT_REGISTRY", tmp_path)
    with pytest.raises(ValueError, match="changed"):
        freeze(tmp_path).reserve()
    assert not list(tmp_path.iterdir())

def test_pool_score_needs_matching_receipt(tmp_path):
    from reality_engine.research.forecast_score import ForecastRefused, score_replay
    stamp = pool_freeze(tmp_path)
    rows = bundle()
    result = replay([r.origin for r in rows], rows, cutoff=at("2026-12-25"), freeze=stamp)
    estimates = [e for e in result if e.origin.horizon == "D1"]
    args = dict(horizon="D1", phase_name="final", cutoff=at("2026-12-25"), registry=tmp_path)
    report = score_replay(estimates, triple(), **args)
    assert report["guard_receipt"]["method_digest"] == POOL
    with pytest.raises(ForecastRefused, match="pool"):
        score_replay([replace(e, method="own") for e in estimates], triple(), **args)
    with pytest.raises(ForecastRefused, match="pool"):
        score_replay(estimates, triple(), **{**args, "registry": tmp_path / "empty"})
