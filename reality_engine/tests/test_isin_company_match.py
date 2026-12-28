"""WF-01: old and new ISINs of one company match it; two companies that share a symbol stay apart."""
from __future__ import annotations

import sqlite3

import duckdb
import pytest

from reality_engine import identity
from reality_engine.query.planners import compare, facts
from reality_engine.research import factor_weights as fw
from reality_engine.research import flow_signals
from reality_engine.scripts import resolve_results_isin as rri
from reality_engine.scripts import snapshot_research_tables as srt
from reality_engine.scripts import ssd_write_lint

OLD, NEW = "INE111A01017", "INE111A01025"          # one company before and after a split
OTHER = "INE222B01011"                             # another company that took over the symbol later
HISTORY = [("NSE", "AAA", OLD, "2019-01-01", "2022-06-30", 800),
           ("NSE", "AAA", NEW, "2022-07-01", "2024-03-31", 400),
           ("NSE", "AAA", OTHER, "2025-01-01", "2026-12-04", 400)]


def _identity_db(path):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE symbol_isin_history (exchange, symbol, isin, first_date, last_date, n_days)")
    db.executemany("INSERT INTO symbol_isin_history VALUES (?,?,?,?,?,?)", HISTORY)
    db.execute("CREATE TABLE security_master (isin)")
    db.executemany("INSERT INTO security_master VALUES (?)", [(OLD,), (NEW,), (OTHER,)])
    db.commit()
    db.close()


def _results_db(path):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE filings (file, isin, symbol, scrip_code, period_end, dissem_ts)")
    db.executemany("INSERT INTO filings VALUES (?,?,?,?,?,?)", [
        ("before_split", OLD, "AAA", None, "2021-03-31", "2021-05-10T10:00:00"),
        ("after_split", OLD, "AAA", None, "2023-03-31", "2023-05-10T10:00:00"),
        ("new_owner", OTHER, "AAA", None, "2025-03-31", "2025-05-10T10:00:00"),
    ])
    db.execute("CREATE TABLE filings_isin (file TEXT PRIMARY KEY, isin_filed TEXT, isin TEXT, method TEXT, "
               "same_issuer INTEGER, as_of TEXT, resolved_at TEXT)")
    db.execute("INSERT INTO filings_isin (file, isin) VALUES ('before_split', NULL)")
    db.commit()
    db.close()


def _stored(path):
    db = sqlite3.connect(path)
    try:
        return {r[0]: r[1:] for r in db.execute("SELECT file, isin, isin_at_date FROM filings_isin")}
    finally:
        db.close()


def test_resolver_gives_current_isin_and_never_merges_a_shared_symbol(tmp_path):
    ei, rx, out, backup = (tmp_path / n for n in ("ei.db", "rx.db", "out.db", "backup.db"))
    _identity_db(ei)
    _results_db(rx)
    untouched = rx.read_bytes()
    expected = {"before_split": (NEW, OLD), "after_split": (NEW, NEW), "new_owner": (OTHER, OTHER)}

    rri.main(["--ei", str(ei), "--results-db", str(rx), "--out", str(out)])
    assert _stored(out) == expected
    assert rx.read_bytes() == untouched                          # --out never writes the results store
    with pytest.raises(FileExistsError):
        rri.main(["--ei", str(ei), "--results-db", str(rx), "--out", str(out)])

    rri.main(["--ei", str(ei), "--results-db", str(rx), "--backup", str(backup)])
    assert _stored(rx) == expected                               # old table gains the isin_at_date column
    db = sqlite3.connect(backup)
    assert db.execute("SELECT file, isin FROM filings_isin").fetchall() == [("before_split", None)]
    db.close()
    with pytest.raises(FileExistsError):                         # a backup is never overwritten
        rri.main(["--ei", str(ei), "--results-db", str(rx), "--backup", str(backup)])


def test_resolver_ssd_lint_clean():
    path = rri.__file__
    with open(path, encoding="utf-8") as fh:
        assert ssd_write_lint.lint_source(fh.read(), "reality_engine/scripts/resolve_results_isin.py") == []


def test_current_isin_rule_is_the_same_in_python_and_sql():
    rows = [(i, a, b) for _, _, i, a, b, _ in HISTORY]
    con = duckdb.connect()
    con.execute("CREATE TABLE symbol_isin_history (isin VARCHAR, first_date VARCHAR, last_date VARCHAR)")
    con.executemany("INSERT INTO symbol_isin_history VALUES (?,?,?)", rows)
    assert dict(con.execute(identity.CURRENT_ISIN_SQL).fetchall()) == identity.current_isins(rows) == {
        "INE111A": NEW, "INE222B": OTHER}


def test_isin_entity_maps_old_isins_only_in_snapshots_that_carry_it():
    con = duckdb.connect()
    con.execute("CREATE TABLE px_daily (isin VARCHAR, entity_id VARCHAR)")
    con.executemany("INSERT INTO px_daily VALUES (?,?)", [(NEW, "INE111A"), (OTHER, "INE222B")])
    con.execute("CREATE TABLE results_filings (trading_isin VARCHAR)")
    con.executemany("INSERT INTO results_filings VALUES (?)", [(OLD,), ("INE999Z01011",), ("INF204KB14I2",), (None,)])

    frozen = dict(fw._isin_entity(con).values)                  # no table yet: the original join, unchanged
    assert frozen == {NEW: "INE111A", OTHER: "INE222B"}

    srt.add_isin_entity(con, log=lambda *_: None)
    rebuilt = dict(fw._isin_entity(con).values)
    assert rebuilt == {OLD: "INE111A", NEW: "INE111A", OTHER: "INE222B"}   # unpriced company and ETF stay out
    assert dict(flow_signals.isin_entity_map(con).values) == rebuilt


def test_events_sources_carry_the_current_isin_of_the_same_company():
    con = duckdb.connect()
    con.execute("CREATE TABLE symbol_isin_history (exchange VARCHAR, symbol VARCHAR, isin VARCHAR, "
                "first_date VARCHAR, last_date VARCHAR, n_days INTEGER)")
    con.executemany("INSERT INTO symbol_isin_history VALUES (?,?,?,?,?,?)", HISTORY)
    ts = "known_at_utc TIMESTAMP"
    for ddl in (f"nse_insider (symbol VARCHAR, {ts}, did INTEGER, transaction_type VARCHAR, person_category VARCHAR, "
                "securities_value DOUBLE)",
                f"nse_sast (symbol VARCHAR, {ts}, rec_key VARCHAR, sale_or_acq VARCHAR, acquisition_mode VARCHAR)",
                f"nse_deals (symbol VARCHAR, {ts}, date VARCHAR, deal_type VARCHAR, seq INTEGER, buy_sell VARCHAR, "
                "client_name VARCHAR)",
                f"circuit_hits (symbol VARCHAR, {ts}, date VARCHAR, series VARCHAR, high_low VARCHAR)",
                f"board_meetings (symbol VARCHAR, {ts}, meeting_date VARCHAR, purpose VARCHAR)",
                f"bse_ann (SCRIP_CD VARCHAR, {ts}, NEWSID VARCHAR, CATEGORYNAME VARCHAR, SUBCATNAME VARCHAR, "
                "HEADLINE VARCHAR)",
                f"bse_deals (sc_code VARCHAR, {ts}, date VARCHAR, deal_type VARCHAR, seq INTEGER, buy_sell VARCHAR, "
                "client_name VARCHAR)",
                f"results_filings (trading_isin VARCHAR, {ts}, file VARCHAR, period_end VARCHAR, consolidated VARCHAR, "
                "audited VARCHAR)",
                f"cc_docs (isin VARCHAR, {ts}, doc_id INTEGER, status VARCHAR, period_discussed VARCHAR)",
                f"deck_sources (isin VARCHAR, {ts}, source VARCHAR, source_id VARCHAR, title VARCHAR)",
                f"ar_docs (isin VARCHAR, {ts}, doc_id INTEGER, fiscal_year VARCHAR)",
                f"tg_orders (isin VARCHAR, {ts}, order_id VARCHAR, kind VARCHAR, customer VARCHAR, value_cr DOUBLE)",
                f"tg_pead_signals (isin VARCHAR, {ts}, post_id VARCHAR, label VARCHAR, is_test_post VARCHAR)",
                f"shp_index (isin VARCHAR, {ts}, record_id VARCHAR, quarter_end VARCHAR, promoter_pct DOUBLE)"):
        con.execute(f"CREATE TABLE {ddl}")
    for day, series in (("2020-05-04", "early"), ("2025-05-05", "late")):
        con.execute("INSERT INTO circuit_hits VALUES ('AAA', ?, ?, ?, 'H')", [f"{day} 08:00:00", day, series])
    srt.add_events(con, log=lambda *_: None)
    got = dict(con.execute("SELECT split_part(source_ref, '|', 2), isin FROM events").fetchall())
    assert got == {"early": NEW, "late": OTHER}


class _Ctx:
    def __init__(self, db):
        self.db = db

    def rows(self, _store, sql, params):
        cur = self.db.execute(sql, params)
        return [dict(zip([c[0] for c in cur.description], r)) for r in cur.fetchall()]


def test_planners_find_filings_stored_under_another_isin_of_the_company(tmp_path):
    db = sqlite3.connect(tmp_path / "rx.db")
    db.execute("CREATE TABLE filings(file TEXT, period_end TEXT, dissem_ts TEXT, broadcast_ts TEXT, filing_ts TEXT, "
               "xbrl_url TEXT)")
    db.execute("CREATE TABLE filings_isin(file TEXT, isin TEXT)")
    db.execute("CREATE TABLE facts(file TEXT, concept TEXT, context TEXT, period_start TEXT, period_end TEXT, "
               "value REAL, unit TEXT)")
    for file, isin, end, value in (("q1", NEW, "2025-06-30", 100.0), ("q2", NEW, "2026-06-30", 150.0),
                                   ("x1", OTHER, "2026-06-30", 999.0)):
        db.execute("INSERT INTO filings VALUES (?,?,?,NULL,NULL,'u')", (file, end, end))
        db.execute("INSERT INTO filings_isin VALUES (?,?)", (file, isin))
        db.execute("INSERT INTO facts VALUES (?,'RevenueFromOperations','OneD',NULL,?,?,'INR')", (file, end, value))
    ctx = _Ctx(db)
    # Day-only raw exchange stamps never prove publication. Supply real clock
    # precision before testing company matching across the split.
    assert not compare._fin_growth(ctx, [OLD], "2026-12-01")
    assert facts._results(ctx, OLD, "2026-12-01", (None, None), None) == ([], 0)
    db.execute("UPDATE filings SET dissem_ts = dissem_ts || 'T16:20:00'")
    growth = compare._fin_growth(ctx, [OLD], "2026-12-01")      # asked by the pre-split ISIN
    assert list(growth) == [OLD] and growth[OLD][1:] == ("2026-06-30", "2026-06-30T16:20:00")
    rows, _ = facts._results(ctx, OLD, "2026-12-01", (None, None), None)
    assert {r.get("doc_id") for r in rows} == {"q1", "q2"}
    assert identity.isin_bounds("INF204KB14I2") == ("INF204KB14I2", "INF204KB14I2")   # funds: exact only


def test_event_timeline_finds_a_company_under_either_isin():
    """The EVENT lookup asks with one ISIN; events of one company sit under its old and new ISINs."""
    from reality_engine.query.planners import event

    con = duckdb.connect()
    con.execute("CREATE TABLE events (isin VARCHAR, known_at_utc TIMESTAMP, kind VARCHAR, source_ref VARCHAR, summary VARCHAR)")
    day0 = sqlite3.connect(":memory:")
    day0.row_factory = sqlite3.Row
    day0.execute("CREATE TABLE event_day0 (event_id TEXT, isin TEXT, event_kind TEXT, known_at TEXT, session_0 TEXT)")
    for isin, ref in ((OLD, "old"), (NEW, "new"), (OTHER, "other")):
        con.execute("INSERT INTO events VALUES (?, TIMESTAMP '2025-01-10 04:00:00', 'results', ?, 'summary')", [isin, ref])
        day0.execute("INSERT INTO event_day0 VALUES (?, ?, 'results', '2025-01-10T09:30:00', '2025-01-10')", (ref, isin))

    class Ctx:
        def duck_rows(self, sql, params):
            cur = con.execute(sql, list(params))
            return [dict(zip([d[0] for d in cur.description], row)) for row in cur.fetchall()]

        def rows(self, _store, sql, params):
            return [dict(row) for row in day0.execute(sql, params)]

    for asked in (OLD, NEW):
        found = event._snapshot_rows(Ctx(), asked, "2025-01-01", "2025-01-31", "2025-01-31")
        assert sorted(r["source_ref"] for r in found) == ["new", "old"]
        stored, ok = event._day0_rows(Ctx(), asked, "2025-01-01", "2025-01-31", "2025-01-31")
        assert ok and sorted(r["event_id"] for r in stored) == ["new", "old"]


def test_pilot_event_build_keeps_events_and_returns_across_an_isin_change(tmp_path, monkeypatch):
    from reality_engine.pilot import build_t1

    snap = tmp_path / "truth.duckdb"
    con = duckdb.connect(str(snap))
    con.execute("CREATE TABLE events (isin VARCHAR, known_at_utc TIMESTAMP, kind VARCHAR, source_ref VARCHAR)")
    con.execute("CREATE TABLE px_daily (isin VARCHAR, date DATE, adj_close DOUBLE, delivery_pct DOUBLE)")
    # the event carries the NEW ISIN, the prices around it still the OLD one (before the split)
    con.execute("INSERT INTO events VALUES (?, TIMESTAMP '2025-01-07 04:00:00', 'results', 'r1')", [NEW])
    for day, isin, close in (("2025-01-06", OLD, 100.0), ("2025-01-07", OLD, 110.0), ("2025-01-08", NEW, 121.0)):
        con.execute("INSERT INTO px_daily VALUES (?, ?, ?, 50.0)", [isin, day, close])
    con.close()
    ei = tmp_path / "ei.db"
    db = sqlite3.connect(ei)
    db.execute("CREATE TABLE insider_trades_v2 (isin, known_at, intimation_date, transaction_type, qty, value_inr)")
    db.execute("CREATE TABLE bulk_block_deals (isin, deal_date, buy_sell, quantity, trade_price)")
    db.commit()
    db.close()
    monkeypatch.setattr(build_t1, "EI", ei)
    monkeypatch.setattr(build_t1, "duckdb_snapshot", lambda: duckdb.connect(str(snap), read_only=True))
    monkeypatch.setattr(build_t1, "trading_calendar", lambda log: ["2025-01-06", "2025-01-07", "2025-01-08"])
    out = sqlite3.connect(":memory:")
    out.execute("CREATE TABLE event_day0 (event_id, isin, event_kind, known_at, session_0, offset, in_session, pit_conf)")
    out.execute("CREATE TABLE event_leakage_window (event_id, isin, offset, date, ret_pct, delivery_z, insider_net_inr, "
                "deal_net_inr, known_at)")
    for universe in ([OLD], [NEW]):                      # the universe may list either ISIN
        done = build_t1.build_events(out, universe, lambda *_: None)
        assert done["day0"] == 1
        returns = dict(out.execute("SELECT date, ret_pct FROM event_leakage_window"))
        assert returns["2025-01-07"] == pytest.approx(10.0) and returns["2025-01-08"] == pytest.approx(10.0)
