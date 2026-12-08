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
    growth = compare._fin_growth(ctx, [OLD], "2026-12-01")      # asked by the pre-split ISIN
    assert list(growth) == [OLD] and growth[OLD][1] == "2026-06-30"
    rows, _ = facts._results(ctx, OLD, "2026-12-01", (None, None), None)
    assert {r.get("doc_id") for r in rows} == {"q1", "q2"}
    assert identity.isin_bounds("INF204KB14I2") == ("INF204KB14I2", "INF204KB14I2")   # funds: exact only
