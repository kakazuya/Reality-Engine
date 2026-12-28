"""Deterministic history truth. No live market or filing reads."""
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import core
import lookups_market as market
import search_docs
from reality_engine.query import route
from reality_engine.query.planners import isin_of, resolve, compare
from reality_engine.query.v4 import execute, run

OLD, NEW = "INE000A01001", "INE000A01002"
DAY = "2024-06-04"


@pytest.fixture
def db(monkeypatch):
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript("""
    CREATE TABLE symbol_isin_history(exchange, symbol, isin, first_date, last_date, n_days);
    CREATE TABLE master_companies(isin, nse_symbol, bse_code, company_name, industry, sector,
                                  market_cap_tier, is_active, is_nifty500);
    CREATE TABLE security_master(isin, nse_symbol, bse_code, name, bse_status, first_trade, last_trade);
    CREATE TABLE mkt_nse_full_daily(symbol, date, close, series, deliverable_qty);
    CREATE TABLE px_nse(date, symbol, isin, volume, deliverable_qty);
    CREATE TABLE px_bse(date, symbol, isin, sc_code, volume, deliverable_qty);
    INSERT INTO mkt_nse_full_daily VALUES ('INFRA','2024-06-04',1,'EQ',2);
    INSERT INTO px_nse VALUES ('2024-06-04','INFRA','INE000A01001',999,888),
                              ('2024-06-04','INFRA','INE000A01002',30,20);
    """)
    for i in (OLD, NEW):
        con.execute("INSERT INTO master_companies VALUES (?, 'INFRA', '', ?, '', '', '', 1, 1)", (i, i))
    con.executemany("INSERT INTO symbol_isin_history VALUES (?,?,?,?,?,1)", [
        ("NSE", "INFRA", OLD, "2020-01-01", "2024-06-01"),
        ("NSE", "INFRA", NEW, DAY, "2025-01-01"),
        ("NSE", "INFRA", NEW, DAY, "2024-06-30"),
        ("BSE", "500001", NEW, DAY, "2025-01-01")])

    def duck(sql, params=(), **kwargs):
        cur = con.execute(sql, [str(p) for p in params])
        return [d[0] for d in cur.description], cur.fetchall()

    monkeypatch.setattr(core, "_run_duck", duck)
    monkeypatch.setattr(core, "provenance", lambda *a, **k: {"generated_at": DAY})
    monkeypatch.setattr(core, "_identity_rows", lambda *a, **k: [
        {"isin": i, "nse_symbol": "INFRA", "name": i} for i in (OLD, NEW)
        if "isin" not in a[0] or i in a[1]])
    monkeypatch.setattr(core, "_fund_matches", lambda _: [])
    yield con
    con.close()


def context(db):
    def rows(store, sql, params):
        return [dict(r) for r in db.execute(sql, params)]
    return SimpleNamespace(rows=rows, one=lambda *a: next(iter(rows(*a)), None))


@pytest.mark.parametrize("key,day,expected", [
    ("infra", "2024-06-01", OLD), ("INFRA", DAY, NEW), ("500001", DAY, NEW),
    ("INFRA", "2024-06-02", None), ("INFRA", "2025-01-02", None),
    ("INFRA", "2019-12-31", None), (OLD, DAY, None)])
def test_tools_and_planners_agree(db, key, day, expected):
    slots = {"symbol": key}
    ctx = context(db)
    assert isin_of(slots, ctx, day) == expected
    hop = resolve.plan(slots, day, ctx)
    assert hop["ok"] == bool(expected)
    assert [r["isin"] for r in hop["rows"]] == ([expected] if expected else [])
    if expected:
        assert core.resolve_one(key, day)["isin"] == expected
        assert core._identity_isins(core.resolve(key, day)["matches"][0]) == [expected]
    else:
        with pytest.raises(core.DataError):
            core.resolve_one(key, day)


def test_overlap_is_not_a_tiebreak(db):
    db.execute("UPDATE symbol_isin_history SET last_date=? WHERE isin=?", (DAY, OLD))
    assert not market.delivery("INFRA", DAY)["found"]
    assert not resolve.plan({"symbol":"INFRA"}, DAY, context(db))["rows"]
    assert not execute.traded_close(db, NEW, DAY)
    assert not execute.panel_delivery(db, NEW, DAY, DAY, "price.delivery_qty")


def test_no_reuse_after_last_day(db):
    db.execute("DELETE FROM symbol_isin_history WHERE isin=?", (NEW,))
    assert not execute.traded_close(db, OLD, DAY)
    assert not execute.panel_delivery(db, OLD, DAY, DAY, "price.delivery_qty")


def test_no_alias_broadening_or_mixed_range(db):
    got = market.delivery("INFRA", DAY)
    assert (got["isin"], got["rows"][0]["volume_sum"]) == (NEW, 30)
    assert not market.delivery("INFRA", ["2024-06-01", DAY])["found"]
    assert not market.delivery("INFRA", "2024-06-02", DAY)["found"]
    assert search_docs._resolve_symbol(SimpleNamespace(db=db), "INFRA", DAY) == (set(), {NEW})


def test_conflict_and_peer(db):
    ctx = context(db)
    assert isin_of({"symbol":"INFRA", "isin":OLD}, ctx, DAY) is None
    assert compare._peer_isins(ctx, {"symbols":["INFRA"]}, None, DAY) == [NEW]
    slots = route({"entities":[{"symbol":"INFRA"}], "as_of":DAY})["slots"]
    assert slots["symbol"] == "INFRA" and not slots.get("isin")


def test_pilot_static_mapping_is_not_proof(db):
    resolver = run.Resolver({"INFRA": OLD}, {}, [OLD, NEW])
    ask = SimpleNamespace(entities=[SimpleNamespace(symbol="INFRA", isin=None)], as_of=DAY)
    assert resolver.resolve(ask, db)[0] == NEW
    assert resolver.from_case({"entities":[{"symbol":"INFRA"}]}, db, DAY)[0] == NEW
    assert resolver.resolve(ask, None)[0] is None


def test_stale_filing_key_requires_quarter_proof(db, monkeypatch):
    import duckdb
    con = duckdb.connect(":memory:")
    con.execute("""CREATE TABLE shp_index(isin VARCHAR, symbol VARCHAR, quarter_end VARCHAR,
        broadcast_at VARCHAR, submission_date VARCHAR, promoter_pct DOUBLE, public_pct DOUBLE, revised VARCHAR);
        INSERT INTO shp_index VALUES ('INE000A01001','INFRA','2024-06-30','2024-07-14T09:00:00',NULL,40,60,'N');
        CREATE TABLE symbol_isin_history(exchange VARCHAR,symbol VARCHAR,isin VARCHAR,
                                         first_date VARCHAR,last_date VARCHAR);""")
    con.executemany("INSERT INTO symbol_isin_history VALUES (?,?,?,?,?)",
                    [tuple(r)[:5] for r in db.execute("SELECT * FROM symbol_isin_history")])

    con.execute("ALTER TABLE symbol_isin_history ADD COLUMN n_days INTEGER")

    def duck(sql, params=(), **kwargs):
        cur = con.execute(sql, [str(p) for p in params])
        return [d[0] for d in cur.description], cur.fetchall()

    monkeypatch.setattr(core, "_run_duck", duck)
    monkeypatch.setattr(market, "_ar_candidates", lambda *a: [])
    monkeypatch.setattr(market, "_xbrl_candidate", lambda *a: None)
    result = market.holding("INFRA", "2024-07-15")
    assert result["isin"] == result["shareholding"]["isin"] == NEW
    assert result["promoter_pct"] == 40
    con.execute("UPDATE symbol_isin_history SET last_date='2024-06-30' WHERE isin=?", [OLD])
    assert not market.holding("INFRA", "2024-07-15")["found"]
    con.close()


def test_query_holding_recovers_only_proven_quarters(db, monkeypatch):
    from reality_engine.query.planners import screen, facts
    monkeypatch.setattr(screen, "_t1_rows", lambda *args: [])
    db.executescript("""
        CREATE TABLE shp_index(isin, symbol, quarter_end, broadcast_at, promoter_pct, public_pct);
        INSERT INTO shp_index VALUES ('INE000A01001','INFRA','2024-06-30','2024-07-11T11:00:00',41,59);
    """)
    ctx = context(db)
    day = "2024-07-12"
    assert [r["value"] for r in facts._promoter_facts(ctx, NEW, day, "promoter")] == [41]
    assert [r["isin"] for r in screen._holding_rows(ctx, [NEW], "INFRA", day, False, False)] == [NEW]
    assert [r["isin"] for r in screen._universe_holding(ctx, "", {}, day, False)] == [NEW]
    db.execute("UPDATE symbol_isin_history SET last_date='2024-06-30' WHERE isin=?", (OLD,))
    assert not screen._universe_holding(ctx, "", {}, day, False)


def test_no_pilot_reassignment_on_overlap(db):
    db.executescript("""
        ATTACH ':memory:' AS equity_intelligence;
        CREATE TABLE equity_intelligence.symbol_isin_history AS SELECT * FROM main.symbol_isin_history;
        UPDATE equity_intelligence.symbol_isin_history SET last_date='2024-06-30';
        CREATE TABLE equity_intelligence.shp_index(isin, symbol, quarter_end, broadcast_at, promoter_pct, public_pct);
        INSERT INTO equity_intelligence.shp_index VALUES ('OLD','INFRA','2024-06-30','2024-07-11T11:00:00',41,59);
        CREATE TABLE pilot_universe(isin);
        INSERT INTO pilot_universe VALUES ('INE000A01002');
        CREATE TABLE fact(entity, atom, dims, start, end, value, unit, known_at, source);
    """)
    path = Path(__file__).resolve().parents[3] / "reality_engine/query/v4/fact_view_holdings_isin.sql"
    db.executescript(path.read_text(encoding="utf-8"))
    assert not db.execute("SELECT * FROM fact").fetchall()


def test_pinned_pilot_and_ratings_do_not_bypass_history(db, monkeypatch):
    import lookups_pilot3 as pilot
    import lookups_ratings as ratings
    db.executescript("""
        CREATE TABLE company(symbol, isin, bse_code, name);
        INSERT INTO company VALUES ('INFRA','INE000A01001','500001','Infra');
        CREATE TABLE rating_doc(symbol);
        INSERT INTO rating_doc VALUES ('INFRA');
    """)
    monkeypatch.setattr(pilot, "_pinned", lambda: Path("fixture"))
    monkeypatch.setattr(pilot, "_open", lambda path: db)
    with pytest.raises(core.DataError):
        pilot.resolve_symbol("INFRA", DAY)
    with pytest.raises(core.DataError):
        ratings._resolve(db, "INFRA", "2024-06-02")
    previous = pilot._STORE.get(), pilot._SYMBOL.get()
    try:
        assert pilot.resolve_symbol("INFRA", "2024-06-01") == "INFRA"
    finally:
        pilot._STORE.set(previous[0])
        pilot._SYMBOL.set(previous[1])


def test_dated_readers_never_fall_back_to_symbol(db):
    import lookups_docs as docs
    db.executescript("""
        ALTER TABLE px_bse ADD COLUMN high;
        ALTER TABLE px_nse ADD COLUMN high;
        UPDATE px_nse SET high=volume;
        CREATE VIEW px_nse_adj AS SELECT *, volume AS close FROM px_nse;
    """)
    assert core.price("INFRA", DAY)["rows"][0]["volume"] == 30
    assert market.price_extreme("INFRA", DAY, DAY)["extremes"]["high"]["value"] == 30
    with pytest.raises(core.DataError):
        core.price("INFRA", "2024-06-01", DAY)
    for lookup in (core.facts, docs.docs, docs.doc_page, docs.doc_find):
        args = {docs.doc_page: (DAY, 1), docs.doc_find: ("sales",)}.get(lookup, ())
        with pytest.raises(core.DataError, match="symbol_isin_history"):
            lookup("INFRA", *args, as_of="2024-06-02")


def test_missing_and_incomplete_proof(db):
    db.execute("UPDATE symbol_isin_history SET last_date=NULL WHERE isin=?", (NEW,))
    assert not market.delivery("INFRA", DAY)["found"]
    db.execute("DROP TABLE symbol_isin_history")
    with pytest.raises(core.DataError, match="symbol_isin_history"):
        core.resolve_one("INFRA", DAY)
    assert not resolve.plan({"symbol":"INFRA"}, DAY, context(db))["ok"]


def test_closed_sessions_only_at_the_live_edge(db):
    db.execute("INSERT INTO symbol_isin_history VALUES ('NSE','LAST',?,'2026-12-23','2026-12-24',2)", (NEW,))
    assert core.resolve_one("LAST", "2026-12-26")["isin"] == NEW
    assert isin_of({"symbol": "LAST"}, context(db), "2026-12-25") == NEW
    with pytest.raises(core.DataError):
        core.resolve_one("LAST", "2026-12-28")
    with pytest.raises(core.DataError):
        core.resolve_one("INFRA", "2026-12-26")


def test_rekey_expands_only_filing_keys(db, monkeypatch):
    # A later re-use of the ticker by a different issuer cannot join this chain.
    db.execute("INSERT INTO symbol_isin_history VALUES ('NSE','INFRA','INE999Z01001','2025-01-02','2025-02-01',1)")
    captured = []
    def results(identity, *args):
        captured.extend(core._filing_isins(identity))
        return []
    monkeypatch.setattr(core, "_facts_results", results)
    monkeypatch.setattr(core, "quarantined_doc_ids", set)
    reply = core.facts("INFRA", kind="results", as_of="2024-05-30")
    assert reply["isin"] == OLD
    assert set(captured) == {OLD, NEW}
    assert core._identity_isins(core.resolve_one("INFRA", "2024-05-30")) == [OLD]


def test_planner_separates_rekeyed_archive_from_share_basis(db):
    from reality_engine.query.planners import facts
    db.executescript("""
        CREATE TABLE filings(file, period_end, xbrl_url, dissem_ts, broadcast_ts, filing_ts);
        CREATE TABLE filings_isin(file, isin);
        CREATE TABLE facts(file, concept, context, period_start, period_end, instant, value, unit);
        CREATE TABLE corp_action_raw(isin, kind, ex_date, text);
        CREATE TABLE shp_index(isin, symbol, quarter_end, broadcast_at, promoter_pct, public_pct);
        INSERT INTO filings VALUES ('f','2024-03-31','url','2024-05-11T12:00:00',NULL,NULL);
        INSERT INTO filings_isin VALUES ('f','INE000A01002');
        INSERT INTO facts VALUES
          ('f','Income','OneD','2024-01-01','2024-03-31',NULL,300,'INR'),
          ('f','PaidUpValueOfEquityShareCapital','OneD','2024-01-01','2024-03-31',NULL,100000,'INR'),
          ('f','FaceValueOfEquityShareCapital','OneD','2024-01-01','2024-03-31',NULL,2,'INR');
        INSERT INTO shp_index VALUES ('INE000A01001','INFRA','2024-03-31','2024-04-18T11:00:00',40,60);
    """)
    ctx = context(db)
    ctx.duck_rows = lambda q, p: ctx.rows("snapshot", q, p)
    pre = facts._results(ctx, OLD, "2024-05-31", (None, None), None)[0]
    assert [r["value"] for r in pre] == [300]
    assert not facts._results(ctx, OLD, "2024-05-10", (None, None), None)[0]
    assert [r["value"] for r in facts._promoter_facts(ctx, OLD, "2024-05-31", "promoter shares")] == [40]
    rows = facts._promoter_facts(ctx, NEW, DAY, "promoter shares")
    assert [r["value"] for r in rows] == [50000, 40]
    assert "2024-05-11" in rows[0]["warning"] and "later share issue" in rows[0]["warning"]


def test_renamed_filing_needs_the_same_isin_at_quarter_end(db, monkeypatch):
    import duckdb
    con = duckdb.connect(":memory:")
    con.execute("""
        CREATE TABLE shp_index(isin VARCHAR, symbol VARCHAR, quarter_end VARCHAR, broadcast_at VARCHAR,
                               submission_date VARCHAR, promoter_pct DOUBLE, public_pct DOUBLE, revised VARCHAR);
        INSERT INTO shp_index VALUES ('INE000A01002','AFTER','2024-06-30','2024-07-09T12:00:00',NULL,45,55,'N');
        CREATE TABLE symbol_isin_history(exchange VARCHAR,symbol VARCHAR,isin VARCHAR,
                                         first_date VARCHAR,last_date VARCHAR);
        INSERT INTO symbol_isin_history VALUES
          ('NSE','BEFORE','INE000A01002','2024-01-01','2024-07-10'),
          ('NSE','AFTER','INE000A01002','2024-07-11','2024-09-30');
    """)
    def duck(sql, params=(), **kwargs):
        cur = con.execute(sql, params)
        return [d[0] for d in cur.description], cur.fetchall()
    monkeypatch.setattr(core, "_run_duck", duck)
    cutoff = market.dt.date(2024, 7, 12)
    identity = core.resolve_one("AFTER", cutoff)
    assert market._shareholding(identity, cutoff)[1]
    con.execute("UPDATE shp_index SET isin='INE999Z01001'")
    assert not market._shareholding(identity, cutoff)[1]
    con.close()


def test_bse_ticker_and_company_name_require_dated_ownership(db):
    db.executescript("""
        ALTER TABLE security_master ADD COLUMN bse_symbol;
        INSERT INTO security_master(isin,name,bse_symbol,bse_code) VALUES
          ('INE000A01001','Demo Industries Ltd.','BONLY','500001'),
          ('INE000A01002','Demo Industries Ltd.','BONLY','500001');
        INSERT INTO symbol_isin_history VALUES
          ('BSE','500001','INE000A01001','2020-01-01','2024-06-01',1);
    """)
    for alias in ("bonly", "Demo Industries", "Demo Industries Ltd."):
        assert core.resolve_one(alias, DAY)["isin"] == NEW
        assert core.resolve_one(alias, "2024-06-01")["isin"] == OLD
        with pytest.raises(core.DataError):
            core.resolve_one(alias, "2024-06-02")
    with pytest.raises(core.DataError):
        core.resolve_one("Demo", DAY)
    db.execute("UPDATE security_master SET bse_code='500002' WHERE isin=?", (OLD,))
    db.execute("INSERT INTO symbol_isin_history VALUES ('BSE','500002',?,?,?,1)", (OLD, DAY, DAY))
    with pytest.raises(core.DataError):
        core.resolve_one("BONLY", DAY)


def test_archive_gap_accepts_multiple_keys_only_for_one_company(db, monkeypatch):
    import lookups_pilot3 as pilot
    db.executescript("""
        ALTER TABLE security_master ADD COLUMN bse_symbol;
        CREATE TABLE company(symbol, isin, bse_code);
        INSERT INTO company VALUES ('REPORTS','INE000A01001','500011'),
                                   ('REPORTS','INE000A01002','500011'),
                                   ('REPORTS','INE000A01003','500011');
    """)
    monkeypatch.setattr(pilot, "_pinned", lambda: Path("fixture"))
    monkeypatch.setattr(pilot, "_open", lambda path: db)
    previous = pilot._STORE.get(), pilot._SYMBOL.get()
    try:
        assert pilot._filing_symbol("reports", DAY) == "REPORTS"
        with pytest.raises(core.DataError):
            pilot._filing_symbol("report", DAY)
        db.execute("INSERT INTO symbol_isin_history VALUES ('BSE','500011','INE111A01001',?,?,1)", (DAY, DAY))
        with pytest.raises(core.DataError):
            pilot._filing_symbol("reports", DAY)
    finally:
        pilot._STORE.set(previous[0])
        pilot._SYMBOL.set(previous[1])
