"""Made-up data only: the fill rule, plan / apply / undo and the stale-plan refusals."""

import sqlite3
from contextlib import closing

import pytest

from reality_engine.scripts import fill_history_isin as fill

OLD, NEW, OTHER = "INE000A01011", "INE000A01029", "INE999Z01019"


@pytest.fixture
def store(tmp_path):
    path = tmp_path / "s.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(
            "CREATE TABLE symbol_isin_history(exchange, symbol, isin, first_date, last_date, n_days);"
            "CREATE TABLE board_meetings(symbol, isin, meeting_date, intimated_at);"
            "CREATE TABLE bulk_block_deals(symbol, isin, deal_date, exchange);"
        )
        db.executemany(
            "INSERT INTO symbol_isin_history VALUES('NSE',?,?,?,?,9)",
            [
                ("SPLIT", OLD, "2019-01-01", "2020-06-30"),
                ("SPLIT", NEW, "2020-07-10", "2026-12-23"),
                ("GAP", OLD, "2019-01-01", "2019-06-30"),
                ("GAP", OLD, "2019-09-01", "2020-01-31"),
                ("TWO", OLD, "2019-01-01", "2019-12-31"),
                ("TWO", OTHER, "2019-06-01", "2019-12-31"),
            ],
        )
        db.executemany(
            "INSERT INTO board_meetings VALUES(?,?,?,?)",
            [
                ("SPLIT", None, "2019-05-10", "2019-05-01"),
                ("SPLIT", NEW, "2019-05-10", "2019-05-02"),
                ("SPLIT", "", "2020-07-05", "2020-07-05"),
                ("GAP", "", "2019-07-15", ""),
                ("TWO", None, "2019-07-01", "2019-07-01"),
                ("NOPE", None, "2019-07-01", "2019-07-01"),
                ("SPLIT", None, "2018-07-01", "2018-07-01"),
            ],
        )
        db.executemany(
            "INSERT INTO bulk_block_deals VALUES(?,?,?,?)",
            [("SPLIT", None, "2021-01-04", "NSE"), ("SPLIT", None, "2021-01-04", "BSE")],
        )
    return path


def codes(path, table="board_meetings"):
    with closing(sqlite3.connect(path)) as db:
        return [r[0] for r in db.execute(f"SELECT isin FROM {table} ORDER BY rowid")]


def plan_of(path, csv_path):
    fill.main(["--db", str(path), "--csv", str(csv_path)])
    return fill.read_csv(csv_path)


def test_plan_apply_undo(store, tmp_path):
    before = codes(store), codes(store, "bulk_block_deals")
    plan = plan_of(store, tmp_path / "p.csv")
    got = {(r["table"], r["rowid"]): (r["action"], r["new"], r["reason"]) for r in plan}
    assert got == {
        ("board_meetings", 1): ("fill", OLD, "run_on_day"),
        ("board_meetings", 2): ("differs", "", f"history_says_{OLD}"),
        ("board_meetings", 3): ("empty", "", "code_differs_across_gap"),
        ("board_meetings", 4): ("fill", OLD, "between_runs_same_code"),
        ("board_meetings", 5): ("empty", "", "two_codes_on_day"),
        ("board_meetings", 6): ("empty", "", "symbol_has_no_INE_history"),
        ("bulk_block_deals", 1): ("fill", NEW, "run_on_day"),
    }
    assert codes(store) == before[0]  # planning writes nothing
    assert fill.change(store, plan) == 3
    assert codes(store) == [OLD, NEW, "", OLD, None, None, None]
    assert codes(store, "bulk_block_deals") == [NEW, None]
    assert fill.change(store, plan, undo=True) == 3
    assert (codes(store), codes(store, "bulk_block_deals")) == before


@pytest.mark.parametrize(
    "drift",
    [
        "UPDATE bulk_block_deals SET isin='INE999Z01019' WHERE rowid=1",
        "UPDATE symbol_isin_history SET isin='INE999Z01019' WHERE symbol='SPLIT' AND first_date='2020-07-10'",
    ],
)
def test_stale_plan_changes_nothing(store, tmp_path, drift):
    plan = plan_of(store, tmp_path / "p.csv")
    with closing(sqlite3.connect(store)) as db, db:
        db.execute(drift)
    before = codes(store)
    with pytest.raises(ValueError, match="stale plan"):
        fill.change(store, plan)
    assert codes(store) == before


def add_offer(path):
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(
            "CREATE TABLE master_companies(isin, company_name);"
            "CREATE TABLE raw_documents(doc_id INTEGER PRIMARY KEY, title, source_type, published_date, event_date,"
            " symbol, isin);"
            "CREATE TABLE document_chunks(chunk_id, doc_id, chunk_index, content, published_date, event_date,"
            " symbol, isin);"
        )
        db.execute("INSERT INTO master_companies VALUES(?, 'Split Technologies Ltd')", (NEW,))
        docs = [
            (1, "Split Electric Limited - Addendum to DRHP", "OFFER_DOCUMENT", "Split Electric Limited"),
            (2, "Prospectus", "OFFER_DOCUMENT", "SPLIT TECHNOLOGIES LIMITED"),
            (3, "Quarterly filing", "ANNOUNCEMENT", "results"),
        ]
        for doc, title, kind, cover in docs:
            db.execute("INSERT INTO raw_documents VALUES(?,?,?,'2021-01-04',NULL,'SPLIT',NULL)", (doc, title, kind))
            for index, text in enumerate((cover, "group companies: Split Technologies Limited")):
                db.execute(
                    "INSERT INTO document_chunks VALUES(?,?,?,?,'2021-01-04',NULL,'SPLIT',NULL)",
                    (f"{doc}-{index}", doc, index, text),
                )


def test_offer_paper_of_another_issuer_stays_empty(store, tmp_path):
    add_offer(store)
    plan = plan_of(store, tmp_path / "p.csv")
    got = {(r["table"], r["rowid"]): (r["action"], r["reason"]) for r in plan if r["table"] in fill.DOC_TABLES}
    offer = ("empty", fill.OFFER_REASON)
    assert [got["raw_documents", i] for i in (1, 2, 3)] == [offer, ("fill", "run_on_day"), ("fill", "run_on_day")]
    assert [got["document_chunks", i][0] for i in range(1, 7)] == ["empty", "empty", "fill", "fill", "fill", "fill"]
    fill.change(store, plan)
    assert codes(store, "raw_documents") == [None, NEW, NEW]
    assert codes(store, "document_chunks") == [None, None, NEW, NEW, NEW, NEW]


@pytest.mark.parametrize("table", fill.DOC_TABLES)
def test_old_plan_filling_an_offer_is_refused(store, tmp_path, table):
    add_offer(store)
    plan = plan_of(store, tmp_path / "p.csv")
    row = next(r for r in plan if (r["table"], r["rowid"]) == (table, 1))
    row.update(action="fill", new=NEW, reason="run_on_day")
    with pytest.raises(ValueError, match="stale plan.*offer"):
        fill.change(store, plan)
    assert codes(store)[0] is None and codes(store, table)[0] is None


def test_undo_still_reverses_after_history_changed(store, tmp_path):
    before = codes(store)
    plan = plan_of(store, tmp_path / "p.csv")
    fill.change(store, plan)
    with closing(sqlite3.connect(store)) as db, db:
        db.execute("DELETE FROM symbol_isin_history")
    assert fill.change(store, plan, undo=True) == 3
    assert codes(store) == before
