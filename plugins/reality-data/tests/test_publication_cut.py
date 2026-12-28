"""Fresh, deterministic cutoffs. Real query engines, no live stores."""
import sqlite3
import sys
from pathlib import Path

import duckdb
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import core
import lookups_docs as docs
import lookups_market as market
import lookups_pilot3 as pilot
import lookups_tech as tech
from reality_engine.query.planners import facts, screen

DAY = "2024-07-10"
STAMP = DAY + "T23:59:59"
LATE = "2024-07-11T00:00:00"
QUARTER = "2024-06-30"
IDENTITY = {"isin": "INE000A01001", "nse_symbol": "DEMO", "isin_history": []}


@pytest.fixture
def stores(monkeypatch):
    duck = duckdb.connect(":memory:", config={"threads": 1})
    sql = sqlite3.connect(":memory:")
    sql.row_factory = sqlite3.Row
    shp = """CREATE TABLE shp_index(isin TEXT, symbol TEXT, quarter_end TEXT, broadcast_at TEXT,
             submission_date TEXT, promoter_pct REAL, public_pct REAL, revised TEXT)"""
    duck.execute(shp)
    sql.execute(shp)
    sql.executescript("""
        CREATE TABLE ar_facts(isin, doc_id, page, item, value, unit, period, fiscal_year,
                              category, quote, filed_at);
        CREATE TABLE filings(file, period_end, symbol, consolidated, dissem_ts, broadcast_ts, filing_ts);
        CREATE TABLE filings_isin(file, isin);
        CREATE TABLE facts(file, concept, context, value, unit);
        CREATE TABLE master_companies(isin, nse_symbol);
        CREATE TABLE symbol_isin_history(exchange, symbol, isin, first_date, last_date);
        INSERT INTO symbol_isin_history VALUES ('NSE','DEMO','INE000A01001','2024-01-01','2024-12-31');
    """)
    monkeypatch.setattr(core, "resolve_one", lambda _, as_of=None: IDENTITY)
    monkeypatch.setattr(core, "quarantined_doc_ids", set)
    monkeypatch.setattr(core, "provenance", lambda *a, **kw: {"generated_at": STAMP})
    monkeypatch.setattr(market, "_sqlite", lambda _, q, p: list(map(dict, sql.execute(q, p))))
    def run_duck(q, p, **kw):
        result = duck.execute(q, p)
        return [c[0] for c in result.description], result.fetchall()
    monkeypatch.setattr(core, "_run_duck", run_duck)
    yield duck, sql
    sql.close()
    duck.close()


def add_shp(db, stamp, pct, period=QUARTER):
    db.execute("INSERT INTO shp_index VALUES (?, 'DEMO', ?, ?, '2024-07-01', ?, ?, 'N')",
               (IDENTITY["isin"], period, stamp, pct, 100 - pct))


def add_result(db, file, published, count):
    db.execute("INSERT INTO filings VALUES (?, ?, 'DEMO', 'Standalone', ?, NULL, '2024-07-01T12:00:00')",
               (file, QUARTER, published))
    db.execute("INSERT INTO filings_isin VALUES (?, ?)", (file, IDENTITY["isin"]))
    for concept, value in (("PaidUpValueOfEquityShareCapital", count), ("FaceValueOfEquityShareCapital", 1)):
        db.execute("INSERT INTO facts VALUES (?, ?, 'OneD', ?, 'INR')", (file, concept, value))


def add_ar(db, stamp, item="Total equity shares"):
    db.execute("""INSERT INTO ar_facts VALUES (?, 1, 2, ?, 98765, 'number', 'FY24',
                   '2024-03-31', 'shareholding', 'private future quote', ?)""",
               (IDENTITY["isin"], item, stamp))


@pytest.mark.parametrize("stamp", [None, "", DAY, "2024-02-30T12:00:00", "2024-01-01Tbad", LATE])
def test_unproven_or_later_filing_never_answers(stores, stamp):
    duck, sql = stores
    add_shp(duck, stamp, 90)
    add_ar(sql, stamp)
    add_result(sql, "bad", stamp, 99000)
    reply = market.holding("DEMO", DAY)
    assert not reply["found"]
    assert "publication" in reply["hint"].lower()


def test_cut_before_percentage_ranking_but_never_promote_an_older_count(stores):
    duck, sql = stores
    add_shp(duck, "2024-07-08T01:00:00", 10)
    add_shp(duck, STAMP, 20)
    for i in range(14):
        add_shp(duck, LATE, 80)
        add_result(sql, f"later{i}", LATE, 99990)
    add_result(sql, "visible", STAMP, 98000)
    add_ar(sql, LATE)
    reply = market.holding("DEMO", DAY)
    assert reply["promoter_pct"] == 20
    assert reply["shareholding"]["broadcast_at"] == STAMP
    assert reply["total_shares"] is None
    assert reply["share_count_candidates"] == []
    assert "private future quote" not in str(reply)


def test_sqlite_planners_cut_before_revisions_and_delta(stores, monkeypatch):
    _, db = stores
    class Context:
        def rows(self, key, q, p):
            return list(map(dict, db.execute(q, p)))
    ctx = Context()
    monkeypatch.setattr(screen, "_t1_rows", lambda *args: [])
    add_shp(db, "2024-04-13T10:00:00", 20, "2024-03-31")
    add_shp(db, "2024-07-05T11:00:00", 60)
    add_shp(db, STAMP, 30)
    add_shp(db, DAY, 70)
    add_shp(db, LATE, 90)
    add_result(db, "unproven", None, 95000)
    key = IDENTITY["isin"]
    rows = facts._promoter_facts(ctx, key, DAY, "promoter share change")
    assert [r["value"] for r in rows] == [10, 30, 20]
    assert [r["value"] for r in screen._holding_rows(ctx, [key], "DEMO", DAY, False, False)] == [30, 20]
    assert [r["value"] for r in screen._universe_holding(ctx, "", {}, DAY, False)] == [30]


def test_no_guessed_document_dates_or_future_nearest(monkeypatch):
    row = dict(id=1, doc_type="DECK", doc_date=DAY, call_date=DAY, bse_dissem_ts=None,
               publication_date=None, local_file_path=None, title="secret", sha256_hash=None,
               bse_newsid=None, source_url=None)
    monkeypatch.setattr(docs, "_query", lambda *args, **kwargs: [row])
    entries = docs._corporate_docs(IDENTITY, DAY, STAMP, 5, [], [])
    assert not entries or entries[0]["known_at"] is None
    monkeypatch.setattr(core, "resolve_one", lambda _, as_of=None: IDENTITY)
    monkeypatch.setattr(docs, "provenance", lambda *a, **kw: {})
    future = docs._entry("deck", LATE[:10], LATE, "secret", 1, "deck", {}, True, False)
    monkeypatch.setattr(docs, "_collect", lambda *a, **kw: ([future], [], []))
    assert not docs.docs("DEMO", as_of=DAY)["nearest"]
    assert not docs.doc_page("DEMO", DAY, 1, "deck", as_of=DAY)["nearest"]


def test_pilot_rejects_unknown_inputs_and_late_sessions(stores, monkeypatch):
    _, db = stores
    assert not pilot._pit_ok(None, DAY)
    assert not pilot._pit_ok("", DAY)
    db.execute("""CREATE TABLE price_delivery(symbol, exchange, date, open, high, low, close,
               prev_close, volume, delivery_pct, adj_close, known_at)""")
    for stamp in (None, "", LATE, STAMP):
        db.execute("INSERT INTO price_delivery(symbol, exchange, date, known_at) VALUES ('DEMO','NSE',?,?)",
                   (DAY, stamp))
    monkeypatch.setattr(pilot, "_q", lambda q, p: list(db.execute(q, p)))
    assert [r["known_at"] for r in tech._sessions("DEMO", DAY, "NSE")] == [STAMP]


def test_v4_mapping_does_not_use_submission_date(stores):
    _, db = stores
    db.executescript("""
        ATTACH ':memory:' AS equity_intelligence;
        CREATE TABLE equity_intelligence.shp_index AS SELECT * FROM main.shp_index;
        CREATE TABLE equity_intelligence.symbol_isin_history(exchange, symbol, isin, first_date, last_date);
        INSERT INTO equity_intelligence.symbol_isin_history VALUES ('NSE','DEMO','I','2024-01-01','2024-12-31');
        CREATE TABLE pilot_universe(isin);
        INSERT INTO pilot_universe VALUES ('I');
        CREATE TABLE fact(entity, atom, dims, start, end, value, unit, known_at, source);
        INSERT INTO equity_intelligence.shp_index VALUES
          ('OLD','DEMO','2024-03-31',NULL,'2024-04-01',40,60,'N'),
          ('OLD','DEMO','2024-06-30','2024-07-01T10:00:00','2024-07-01',55,45,'N');
    """)
    view = Path(__file__).resolve().parents[3] / "reality_engine/query/v4/fact_view_holdings_isin.sql"
    db.executescript(view.read_text(encoding="utf-8"))
    assert [r[0] for r in db.execute("SELECT value FROM fact ORDER BY value")] == [45, 55]


def test_search_requires_publication_even_when_index_is_older(stores, monkeypatch):
    from types import SimpleNamespace
    import search_docs
    _, db = stores
    db.execute("CREATE TABLE intelligence_fts(chunk_id)")
    rows = [(i, "DEMO", "I", "DECK", DAY, "test text", i, chunk, i, None, raw, "DECK")
            for i, (chunk, raw) in enumerate([(None, None), (DAY, LATE), (DAY, DAY)])]
    monkeypatch.setattr(search_docs, "_run_fts", lambda *a: rows)
    hits = search_docs._equity_fts_rows(SimpleNamespace(db=db), "test", set(), set(), 10)
    assert [hit["date"] for hit in hits] == ["", LATE[:10], DAY]


def test_as_of_sql_requires_publication_including_parent_and_physical_table(stores, monkeypatch):
    _, db = stores
    db.executescript("""
        CREATE TABLE doc(doc_key, known_at);
        CREATE TABLE doc_page(doc_key, known_at);
        CREATE TABLE shp_category(known_at, known_at_source);
        INSERT INTO doc VALUES ('later','2024-07-11'), ('visible','2024-07-10'), ('unknown','');
        INSERT INTO doc_page VALUES ('later','2024-07-09'), ('visible',NULL);
        INSERT INTO shp_category VALUES ('2024-07-01T12:00:00','file name timestamp (pm-safe)'),
            ('2024-07-01','shp_index.broadcast_at'), ('2024-07-09T11:11:11','shp_index.broadcast_at');
    """)
    monkeypatch.setattr(core, "connect_ro", lambda *a, **kw: db)
    monkeypatch.setattr(pilot, "db_path", lambda: "fixture")
    conn = pilot._as_of_connection(DAY)
    assert [r[0] for r in conn.execute("SELECT doc_key FROM doc_page")] == ["visible"]
    assert [r[0] for r in conn.execute("SELECT doc_key FROM doc")] == ["visible"]
    assert sorted(r[0] for r in conn.execute("SELECT known_at FROM shp_category")) == [
        "2024-07-01", "2024-07-01T12:00:00", "2024-07-09T11:11:11"]
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("SELECT doc_key FROM main.doc").fetchall()


def test_v4_refuses_legacy_placeholders_at_read_time(stores):
    from reality_engine.query.v4.execute import fetch_fact
    _, db = stores
    db.execute("CREATE TABLE fact(entity_id, atom, dims, period_start, period_end, value, unit, known_at, source_ref)")
    for stamp in ("2024-06-30T23:59:59", DAY, None, "", STAMP, LATE):
        db.execute("INSERT INTO fact VALUES ('I','hold.pct','',?,?,25,'%',?,'shp_index')",
                   (QUARTER, QUARTER, stamp))
    assert [r["known_at"] for r in fetch_fact(db, "hold.pct", DAY)] == [STAMP]


def test_undated_company_alternative_never_surfaces(stores, monkeypatch):
    _, db = stores
    db.execute("CREATE TABLE kpi_series(symbol, metric, value, unit, scale, fiscal_period, basis, doc_key, page, known_at, raw_label)")
    db.execute("INSERT INTO kpi_series VALUES ('DEMO','sales',10,'inr',1,'FY24','solo','d',1,NULL,'sales')")
    monkeypatch.setattr(pilot, "_has_table", lambda t: t == "kpi_series")
    monkeypatch.setattr(pilot, "_q", lambda q, p: list(db.execute(q, p)))
    assert pilot._fact_company_stated("DEMO", ["sales"], None, None, DAY) is None


def test_capital_keeps_recorded_dates_and_drops_future_rows(stores, monkeypatch):
    _, db = stores
    db.executescript("""
        CREATE TABLE shp_category(symbol, quarter_end, category, shares, known_at, known_at_source);
        CREATE TABLE share_capital(symbol, as_of_date, shares_outstanding, known_at, known_at_source, source_table);
        INSERT INTO shp_category VALUES
          ('DEMO','2024-03-31','shareholding_pattern',100,'2024-04-10T12:00:00','shp_index.broadcast_at'),
          ('DEMO','2024-06-30','shareholding_pattern',200,'2024-07-02T12:00:00','file name timestamp (pm-safe)');
        INSERT INTO share_capital VALUES
          ('DEMO','2024-03-31',100,'2024-04-10T12:00:00','shp_category.known_at','shp_category'),
          ('DEMO','2024-06-30',200,'2024-07-02T12:00:00','shp_category.known_at','shp_category'),
          ('DEMO','2024-06-30',300,'2024-07-01T12:00:00','dissem_ts|filing_ts|file name stamp','quarterly'),
          ('DEMO','2024-06-30',400,'2024-07-11T00:00:00','dissem_ts','quarterly');
    """)
    monkeypatch.setattr(core, "connect_ro", lambda *a, **kw: db)
    monkeypatch.setattr(pilot, "db_path", lambda: "fixture")
    conn = pilot._as_of_connection(DAY)
    assert [r[0] for r in conn.execute("SELECT shares_outstanding FROM share_capital ORDER BY 1")] == [100, 200, 300]


def test_mixed_label_keeps_stored_publication_cut(stores, monkeypatch):
    _, db = stores
    db.executescript("""
        CREATE TABLE fin_quarter_xbrl(known_at, known_at_source);
        INSERT INTO fin_quarter_xbrl VALUES
          ('2024-07-01T12:00:00','dissem_ts|filing_ts|file name stamp'),
          ('2024-07-02T12:00:00','dissem_ts'),
          ('2024-07-11T12:00:00','dissem_ts|filing_ts|file name stamp');
    """)
    monkeypatch.setattr(core, "connect_ro", lambda *a, **kw: db)
    monkeypatch.setattr(pilot, "db_path", lambda: "fixture")
    conn = pilot._as_of_connection(DAY)
    assert sorted(r[0] for r in conn.execute("SELECT known_at FROM fin_quarter_xbrl")) == [
        "2024-07-01T12:00:00", "2024-07-02T12:00:00"]

@pytest.mark.parametrize("source", ["ar", "results"])
def test_single_filing_count_keeps_main_value_and_discloses_age(stores, source):
    _, sql = stores
    if source == "ar":
        add_ar(sql, STAMP)
    else:
        add_result(sql, "one", STAMP, 98765)
    reply = market.holding("DEMO", DAY)
    assert reply["total_shares"] == reply["best_share_count"] == 98765
    assert reply["best_share_count_source"]["known_at"] == STAMP
    assert any(DAY in note and "later share issue" in note for note in reply["notes"])


def test_late_reference_cannot_select_an_older_published_ar(stores):
    duck, sql = stores
    add_shp(duck, STAMP, 40)
    add_result(sql, "late", LATE, 98765)
    add_ar(sql, STAMP)
    add_ar(sql, STAMP)
    sql.execute("UPDATE ar_facts SET doc_id=2, value=200000 WHERE rowid=2")
    reply = market.holding("DEMO", DAY)
    # Main would choose 98765 using the late reference. Public inputs alone
    # would choose 200000. Neither may be promoted as the answer.
    assert reply["total_shares"] is None
    assert reply["best_share_count_source"] is None
    assert [r["value"] for r in reply["share_count_candidates"]] == [200000, 98765]
    assert "late" not in [r["doc_id"] for r in reply["share_count_candidates"]]

def test_late_xbrl_never_appears_in_rounding_notes(stores):
    _, sql = stores
    add_ar(sql, STAMP)
    add_result(sql, "late", LATE, 98999)
    reply = market.holding("DEMO", DAY)
    assert reply["total_shares"] == 98765
    assert not reply["xbrl_rounded"]
    assert reply["warning"] is None
    assert "98,999" not in str(reply)
    assert LATE not in str(reply)


def test_late_ar_cannot_promote_public_results(stores):
    duck, sql = stores
    add_shp(duck, STAMP, 30)
    add_ar(sql, LATE)
    add_result(sql, "visible", STAMP, 99000)
    reply = market.holding("DEMO", DAY)
    assert reply["total_shares"] is reply["best_share_count"] is None
    assert [r["value"] for r in reply["share_count_candidates"]] == [99000]
    assert LATE not in str(reply)


def test_late_dissemination_wins_over_early_broadcast(stores):
    _, sql = stores
    add_result(sql, "one", LATE, 90000)
    sql.execute("UPDATE filings SET broadcast_ts=?", (STAMP,))
    assert not market.holding("DEMO", DAY)["found"]
    assert market.holding("DEMO", LATE[:10])["total_shares"] == 90000


def test_pilot_capital_input_preserves_limited_window(stores, monkeypatch):
    _, db = stores
    db.execute("CREATE TABLE share_capital(symbol, as_of_date, shares_outstanding, known_at, source_table, event)")
    for stamp in [STAMP] + [LATE] * 5:
        db.execute("INSERT INTO share_capital VALUES ('DEMO', ?, 100, ?, 'quarterly', NULL)", (QUARTER, stamp))
    monkeypatch.setattr(pilot, "_has_column", lambda *args: False)
    monkeypatch.setattr(pilot, "_q", lambda q, p: list(db.execute(q, p)))
    ref = "sc:DEMO:" + QUARTER
    assert pilot._ref_input("DEMO", ref, None, DAY)["pit_hidden"]
    visible = pilot._ref_input("DEMO", ref, None, LATE[:10])
    assert visible["value"] == 100
    assert visible["known_at"] == LATE
    assert "later share issue" in visible["warning"]
