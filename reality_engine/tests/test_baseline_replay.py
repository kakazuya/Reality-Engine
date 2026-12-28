"""No production readers, stores or prices."""
from datetime import datetime, timedelta, timezone
from dataclasses import replace

import pytest

from reality_engine.research.baseline_inputs import (
    Bar, Filing, Member, Sessions, Features, IST, START, STOP, INDEX_NAMES,
    index_for, universe, month, shift,
)
from reality_engine.research.baseline_replay import (
    Origin, Observation, folds, matured, replay, resolve, results_origins,
    horizon_origins, distribution, fit_month,
)


def t(day):
    return datetime.fromisoformat(day + "T15:30").replace(tzinfo=IST)


DAY = timedelta(days=1)
TICK = timedelta(microseconds=1)
days = [t("2019-01-01")+DAY*i for i in range(2600)]
cal = Sessions(tuple(x for x in days if x.weekday() < 5))
cut = t("2021-01-28")
docs = {k: (Filing(cut, cut),) for k in ("annual_report", "call", "results")}


def member(key="A", scale=.01):
    bars = {d.date(): Bar(d, 100+scale*(i%3), 100_000_000) for i,d in
            enumerate(cal.closes) if cut-100*DAY <= d <= cut}
    return Member(key, "s", cut, docs, bars)


def indices():
    return {k: {t("2019-12-31").date(): Bar(t("2019-12-31"), 100),
                t("2020-12-31").date(): Bar(t("2020-12-31"), 110)}
            for k in INDEX_NAMES}


def test_features_asof_and_volatility_terciles():
    a,b,c = [member(str(i), i) for i in range(3)]
    d = member("late")
    d.bars[cut.date()] = Bar(cut+TICK, 120, 100_000_000)
    e = member("thin")
    e.bars[cut.date()] = Bar(cut, 120, 99_999_999)
    f = member("gap")
    f.bars.pop((cut-10*DAY).date())
    z = universe(cal, cut, [a,b,c,d,e,f])
    assert [z[str(i)].bucket for i in range(3)] == [0,1,2]
    assert z["0"].vol60 == 0 and z["0"].adv == 100_000_000
    assert z["late"].exclusion and z["thin"].exclusion
    assert z["gap"].bucket is None and not z["gap"].exclusion
    with pytest.raises(ValueError):
        universe(cal, cut, [a,a])


@pytest.mark.parametrize("kind",docs)
@pytest.mark.parametrize("late",["public","held"])
def test_each_document_must_be_public_and_held(kind,late):
    doc = replace(Filing(cut,cut), **{late:cut+TICK})
    a = replace(member(), documents={**docs,kind:(doc,)})
    assert universe(cal,cut,[a])["A"].exclusion == "missing "+kind


def test_benchmark_and_origin_no_future_information():
    data = indices()
    data[INDEX_NAMES[-1]][cut.date()] = Bar(cut,999)
    assert index_for(cal,cut,data) == INDEX_NAMES[0]
    origins = list(horizon_origins(cal,t("2021-01-29"),[member()],data))
    assert [o.horizon for o in origins] == ["6M","12M"]
    assert all(o.features.cutoff == cut and o.seal < t("2021-01-29") for o in origins)
    data[INDEX_NAMES[0]][t("2020-12-31").date()] = Bar(START,110)
    assert index_for(cal,cut,data) is None
    assert index_for(cal,cut,{}) is None
    a = list(horizon_origins(cal,t("2021-01-29"),[member()],{}))
    assert all(x.reason == "missing benchmark" for x in replay(a,[]))


def test_month_end_and_calendar_anniversaries():
    close=t("2021-01-29")
    assert cal.window("6M",close) == (close,t("2021-07-29"))
    assert cal.window("12M",close) == (close,t("2022-01-31"))
    assert shift(t("2020-02-29").date(),12) == t("2021-02-28").date()
    with pytest.raises(ValueError):
        cal.window("6M",cut)
    with pytest.raises(ValueError):
        cal.window("D1",cut)
    assert cal.window("D1",cut-TICK) == (cut-DAY,cut)
    assert cal.window("D5",close+DAY) == (close,t("2021-02-05"))
    assert cal.window("D1",close+TICK) == (close,t("2021-02-01"))


def origin(i,when=cut):
    f=Features(str(i%10),when-DAY,"bank",100_000_000,.02,0)
    return Origin(f,when,"D1",str(i),calendar_known=when-TICK)


def test_release_known_late_and_void():
    f=origin(0).features
    with pytest.raises(ValueError):
        list(results_origins(f,cut,cut.date(),cut+TICK))
    d1,d5=results_origins(f,cut,cut.date(),cut)
    with pytest.raises(ValueError):
        resolve(cal,d1,cut-TICK,cut,1)
    with pytest.raises(ValueError):
        resolve(cal,d5,cut+DAY+TICK,cut+DAY,1)
    assert resolve(cal,d1,cut+DAY+TICK,cut+5*DAY,2,9).value == 2
    o=next(horizon_origins(cal,cut+DAY,[member()],indices()))
    assert resolve(cal,o,cut+DAY,t("2021-07-30"),2,3).value == -1


def sample(n):
    return [Observation(origin(i),cut+DAY,cut+4*DAY,cut+4*DAY,float(i%2))
            for i in range(n)]


def test_purge_and_replay_boundaries():
    months=list(folds())
    assert len(months)==72 and months[0][0]==START and months[-1][1]==STOP
    x=sample(1)[0]
    assert not matured(x,months[1][0])
    assert matured(x,months[2][0])
    assert not matured(replace(x,available=months[2][0]),months[2][0])
    assert not matured(replace(x,end=STOP,available=STOP),STOP)
    assert month(START.astimezone(timezone.utc))==START
    with pytest.raises(ValueError):
        month(datetime(2022,1,1))


def test_replay_cold_start_fallback_and_no_leakage():
    xs=sample(50)
    current=origin(999,t("2021-03-15"))
    newer=replace(current,seal=current.seal+DAY)
    origins=[x.origin for x in xs]+[newer,current]
    results=list(replay(origins,xs))
    assert len(results)==51*4
    assert all(x.reason=="cold start" for x in results[:-4])
    assert [x.group for x in results[-4:]]==["pool","sector","sector_vol","pool"]
    assert all(x.probability==.5 and x.quantiles==(0,0,1) and x.descriptive_only for x in results[-4:])
    assert not fit_month(xs[:-1],month(current.seal))
    assert not fit_month([replace(x,origin=replace(x.origin,features=replace(x.origin.features,
                         isin=str(i%9)))) for i,x in enumerate(xs)],month(current.seal))
    assert ("D1",("own","1")) in fit_month(sample(120),month(current.seal))
    assert not fit_month(sample(50),month(cut))
    with pytest.raises(ValueError):
        list(replay(origins,xs+xs[:1]))
    with pytest.raises(ValueError):
        list(replay(origins,[replace(xs[0],origin=newer)]))


def test_equal_dates_and_no_exact_endpoints():
    a,b,c=sample(3)
    b=replace(b,origin=replace(b.origin,seal=cut+DAY))
    assert distribution([a,b,c])[0]==.5
    assert 0 < distribution([a,c])[0] < 1
    assert 0 < distribution([b])[0] < 1


def test_delayed_verified_close_missing_price_and_fixed_index():
    from reality_engine.research.baseline_replay import from_levels

    start, end = t("2021-01-29"), t("2021-07-29")
    o = next(horizon_origins(cal, start, [member()], indices()))
    stock = {start.date(): Bar(start, 100), end.date(): Bar(end+DAY, 112)}
    idx = {start.date(): Bar(start, 100), end.date(): Bar(end, 109)}
    x = from_levels(cal, o, start, stock, {INDEX_NAMES[0]: idx}, end)
    assert x.available == end + DAY
    assert x.value == pytest.approx(3)
    assert from_levels(cal, o, start, stock, {INDEX_NAMES[1]: idx}, end) is None
    for bad in (Bar(end, 112, valid=False), Bar(STOP, 120), Bar(end, float("nan"))):
        stock[end.date()] = bad
        assert from_levels(cal, o, start, stock, {INDEX_NAMES[0]: idx}, end) is None


def test_coverage_keeps_exclusions_and_abstentions():
    from reality_engine.research.baseline_replay import coverage

    bad = replace(member("B"), documents={})
    origins = horizon_origins(cal, t("2021-01-29"), [member(), bad], indices())
    counts = coverage(replay(origins, []))
    assert sum(counts.values()) == 16
    assert counts[(month(cut), "12M", "pool", "excluded", "missing call")] == 1
    assert counts[(month(cut), "12M", "pool", "abstained", "cold start")] == 1


def test_cross_horizon_contamination_and_revisions():
    xs = sample(50)
    target = replace(origin(998, t("2021-03-10")), horizon="D5")
    estimates = list(replay([x.origin for x in xs]+[target], xs))
    assert all(x.reason == "cold start" for x in estimates[-4:])
    assert all(x.probability is None for x in estimates[-4:])


def test_prior_year_lookback_is_not_training():
    old = replace(origin(0), seal=START-TICK)
    with pytest.raises(ValueError):
        list(replay([old], []))
    with pytest.raises(ValueError):
        list(replay([replace(origin(1), seal=STOP)], []))
