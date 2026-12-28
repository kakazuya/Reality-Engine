"""Only tiny synthetic DuckDB files and action lists."""
from collections import Counter
from datetime import datetime, timedelta

import duckdb
import pytest

from reality_engine.research.baseline_inputs import IST, Features, Sessions, Filing, Member, universe
from reality_engine.research.baseline_replay import Origin, from_levels, BlockedReturn
from reality_engine.research.baseline_snapshot import (
    ADJUSTED, read_actions, schema_counts, snapshot, load_history, load_indices, resolve_counted,
)


def t(day):
    return datetime.fromisoformat(day + "T15:30").replace(tzinfo=IST)


def known(entity, day):
    return t(day.isoformat())


@pytest.fixture
def files(tmp_path):
    path = tmp_path / "fixture.duckdb"
    csv = tmp_path / "events.csv"
    csv.write_text("entity_id,trade_date,kind,factor\n"
                   "A,2021-01-05,restructure,0.5\nA,2021-01-06,rights,0.8\n"
                   "B,2021-01-05,break,1.5\nC,2021-01-06,break,\n", encoding="utf8")
    with duckdb.connect(str(path)) as db:
        db.execute("""CREATE TABLE px_daily(entity_id VARCHAR, date DATE, isin VARCHAR,
          volume BIGINT, value_inr DOUBLE, adj_open DOUBLE, adj_high DOUBLE,
          adj_low DOUBLE, adj_close DOUBLE, adj_volume DOUBLE, tr_close DOUBLE)""")
        db.execute("CREATE TABLE index_tri(index_name VARCHAR, date VARCHAR, tri DOUBLE, method VARCHAR)")
        for entity in ("A","B","C"):
            for day in ("2021-01-01","2021-01-04","2021-01-05","2021-01-06",
                        "2021-02-05","2021-02-20","2021-03-08"):
                isin = entity if day < "2021-01-06" else entity+"2"
                db.execute("INSERT INTO px_daily VALUES (?,?,?,?,?,100,120,80,90,500,110)",
                           [entity, day, isin, 0 if day=="2021-02-20" else 50,
                            0 if day=="2021-02-20" else 1e8])
        db.execute("INSERT INTO index_tri VALUES ('BSE SENSEX','2021-01-01',110,'tri')")
    return path, csv


def test_audit_and_compounding(files):
    path, csv = files
    assert schema_counts(path,csv) == {"px_daily":21,"index_tri":1,"price_breaks":4}
    actions = read_actions(csv)
    with snapshot(path) as db:
        with pytest.raises(duckdb.Error):
            db.execute("DELETE FROM px_daily")
        a = load_history(db,actions,"A",t("2021-01-06"),known)
        early = load_history(db,actions,"A",t("2021-01-05"),known)
        b = load_history(db,actions,"B",t("2021-01-06"),known)
        idx = load_indices(db,t("2021-01-06"),known)
    d,e,f = (t(day).date() for day in ("2021-01-04","2021-01-05","2021-01-06"))
    assert tuple(a.adjusted[d]) == ADJUSTED
    assert list(a.adjusted[d].values()) == pytest.approx([40,48,32,36,200,44])
    assert a.bars[e].total_return_level == pytest.approx(88)
    assert a.bars[f].total_return_level == 110
    assert a.bars[d].traded_inr == 1e8
    assert early.bars[d].total_return_level == 55
    assert early.bars[e].total_return_level == 110 and f not in early.bars
    assert b.bars[d].total_return_level == 110
    assert a.isins[d] == "A" and a.isins[f] == "A2"
    assert idx["BSE Sensex"][t("2021-01-01").date()].total_return_level == 110


def test_late_action_input(files):
    path, csv = files
    with snapshot(path) as db:
        a = load_history(db,read_actions(csv),"A",t("2021-01-06"),
                         lambda k,d: known(k,d)+timedelta(days=1))
    assert a.bars[t("2021-01-04").date()].total_return_level == 55
    assert t("2021-01-06").date() not in a.adjusted


def event(isin, start):
    return Origin(Features(isin,start-timedelta(days=1),"s",1e8,None),
                  start-timedelta(hours=1),"D1","q",calendar_known=start-timedelta(days=1))


def test_barriers_counted_and_no_zero_for_missing(files):
    from dataclasses import replace
    path, csv = files
    with snapshot(path) as db:
        h = load_history(db,read_actions(csv),"B",t("2021-03-08"),known)
    days = [t(d) for d in ("2021-01-01","2021-01-04","2021-01-05","2021-01-06",
                           "2021-02-05","2021-03-08")]
    cal = Sessions(tuple(days))
    counts = Counter()

    def resolve(i, isin):
        o = event(isin,days[i])
        o = replace(o,features=replace(o.features,cutoff=days[i-1]))
        return resolve_counted(counts,cal,o,days[i]+timedelta(hours=1),h,{},days[-1])

    assert resolve(1,"B") is None
    assert resolve(2,"B").value == 0  # starting on the break
    assert resolve(3,"B").value == 0  # exactly 30 days
    assert resolve(4,"B2") is None   # 31 days, including a zero-volume row
    assert resolve(4,"OTHER") is None
    assert counts == {("D1","resolved"):2, ("D1","break"):1,
                      ("D1","pause_over_30d"):1, ("D1","missing_or_mismatched_isin"):1}
    with pytest.raises(BlockedReturn):
        from_levels(cal,event("B",days[1]),days[1]+timedelta(hours=1),h.bars,{},days[-1])


def test_crossing_inside_full_window_and_volatility(files):
    path,csv = files
    days = tuple(t("2021-01-01")+timedelta(days=i) for i in range(61))
    with duckdb.connect(str(path)) as db:
        db.execute("DELETE FROM px_daily")
        db.executemany("INSERT INTO px_daily VALUES ('C',?,'C',50,1e8,1,1,1,1,1,100)",
                       [(x.date(),) for x in days])
    with snapshot(path) as db:
        h=load_history(db,read_actions(csv),"C",days[-1],known)
    cal=Sessions(days)
    docs={k:(Filing(days[0],days[0]),) for k in ("annual_report","call","results")}
    m=Member("C","s",days[0],docs,h.bars)
    assert universe(cal,days[-1],[m])["C"].vol60 is None
    o=Origin(Features("C",days[0],"s",1e8,None),days[1],"D5","q",calendar_known=days[0])
    with pytest.raises(BlockedReturn):
        from_levels(cal,o,days[2]+timedelta(hours=1),h.bars,{},days[-1])


@pytest.mark.parametrize("line",["A,2021-01-05,rights,2","D,2021-01-02,rights,nan",
                                 "B,2021-01-02,restructure,0","B,2021-01-02,unknown,1"])
def test_invalid_factor(files,line):
    with files[1].open("a") as f:
        f.write(line+"\n")
    with pytest.raises(ValueError):
        read_actions(files[1])


def test_duplicate_price_is_ambiguous(files):
    with duckdb.connect(str(files[0])) as db:
        db.execute("INSERT INTO px_daily SELECT * FROM px_daily WHERE entity_id='A' LIMIT 1")
    with snapshot(files[0]) as db, pytest.raises(ValueError):
        load_history(db,read_actions(files[1]),"A",t("2021-03-08"),known)


def test_missing_close_and_combined_status(files):
    path, csv = files
    with csv.open("a") as f:
        f.write("B,2021-03-08,break,\n")
    days = tuple(map(t, ("2021-01-06", "2021-02-05", "2021-03-08")))
    cal = Sessions(days)
    with snapshot(path) as db:
        full = load_history(db, read_actions(csv), "B", days[-1], known)
        partial = load_history(db, read_actions(csv), "B", days[1], known)
    o = Origin(Features("B2", days[0], "s", 1e8, None), days[1]-timedelta(hours=1),
               "D1", "q", calendar_known=days[0])
    counts = Counter()
    for history in (full, partial):
        assert resolve_counted(counts, cal, o, days[1]+timedelta(hours=1),
                               history, {}, days[-1]) is None
    assert counts == {("D1", "break+pause_over_30d"): 1,
                      ("D1", "pending_or_missing_price"): 1}


def test_audit_rejects_incomplete_schema(files):
    with duckdb.connect(str(files[0])) as db:
        db.execute("ALTER TABLE px_daily DROP COLUMN adj_low")
    with pytest.raises(ValueError, match="schema"):
        schema_counts(*files)


def test_horizon_cannot_cross_break(files):
    path, csv = files
    with duckdb.connect(str(path)) as db:
        db.execute("INSERT INTO px_daily SELECT entity_id, DATE '2021-07-29', isin, volume, "
                   "value_inr, adj_open, adj_high, adj_low, adj_close, adj_volume, tr_close "
                   "FROM px_daily WHERE entity_id='B' AND date='2021-01-06'")
    days = tuple(map(t, ("2021-01-06", "2021-01-29", "2021-02-05", "2021-07-29")))
    with duckdb.connect(str(path)) as db:
        db.execute("INSERT INTO px_daily SELECT entity_id, DATE '2021-01-29', isin, volume, "
                   "value_inr, adj_open, adj_high, adj_low, adj_close, adj_volume, tr_close "
                   "FROM px_daily WHERE entity_id='B' AND date='2021-01-06'")
    with csv.open("a") as f:
        f.write("B,2021-02-05,break,\n")
    with snapshot(path) as db:
        h = load_history(db, read_actions(csv), "B", days[-1], known)
    o = Origin(Features("B2", days[0], "s", 1e8, None), days[1]-timedelta(hours=1),
               "6M", "2021-01-29", benchmark="BSE Sensex")
    counts = Counter()
    assert resolve_counted(counts, Sessions(days), o, days[1], h, {}, days[-1]) is None
    assert counts == {("6M", "break+pause_over_30d"): 1}


def test_verified_zero_volume_counts_in_adv(files):
    path, csv = files
    dates = tuple(map(t, ("2021-01-04","2021-01-05","2021-01-06","2021-02-05","2021-02-20")))
    with snapshot(path) as db:
        h = load_history(db,read_actions(csv),"A",dates[-1],known)
    docs = {k:(Filing(dates[0],dates[0]),) for k in ("annual_report","call","results")}
    f = universe(Sessions(dates),dates[-1],[Member("A2","s",dates[0],docs,h.bars)])["A2"]
    assert f.adv == 80_000_000 and f.exclusion == "below weekly floor"
    assert not h.bars[dates[-1].date()].valid


@pytest.mark.parametrize("amount", [None, 50_000_000])
def test_zero_volume_never_replaces_turnover(files, amount):
    path, csv = files
    with duckdb.connect(str(path)) as db:
        db.execute("UPDATE px_daily SET value_inr=? WHERE volume=0", [amount])
    dates = tuple(map(t, ("2021-01-04","2021-01-05","2021-01-06","2021-02-05","2021-02-20")))
    with snapshot(path) as db:
        history = load_history(db, read_actions(csv), "A", dates[-1], known)
    bar = history.bars[dates[-1].date()]
    assert bar.traded_inr == amount and not bar.verified_zero_volume
    docs = {k:(Filing(dates[0],dates[0]),) for k in ("annual_report","call","results")}
    issuer = Member("A2","s",dates[0],docs,history.bars)
    f = universe(Sessions(dates),dates[-1],[issuer])["A2"]
    assert f.adv is None and f.exclusion == "incomplete turnover: zero-volume mismatch"


def test_bad_verified_flag_cannot_override_positive_turnover():
    from reality_engine.research.baseline_inputs import Bar
    dates = tuple(t("2021-01-04")+timedelta(days=i) for i in range(5))
    bars = {d.date(): Bar(d, 10, 2e8) for d in dates}
    bars[dates[0].date()] = Bar(dates[0], 10, 50_000_000, valid=False, verified_zero_volume=True)
    docs = {k:(Filing(dates[0],dates[0]),) for k in ("annual_report","call","results")}
    assert universe(Sessions(dates),dates[-1],[Member("A","s",dates[0],docs,bars)])["A"].adv is None
