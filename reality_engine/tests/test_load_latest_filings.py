import datetime as dt
import sqlite3

import pytest

from reality_engine.scripts import load_latest_filings as m


def _stores(tmp_path):
    store, stage, ann = tmp_path / "store.db", tmp_path / "staging.db", tmp_path / "ann.db"
    with sqlite3.connect(store) as c:
        c.executescript("""
        create table master_companies(isin text, nse_symbol text, bse_code text);
        create table symbol_isin_history(exchange text, symbol text, isin text, first_date text, last_date text);
        insert into symbol_isin_history values('BSE','500001','INE2','2026-01-01','2026-12-24'), ('NSE','ABCNEW','INE2','2026-01-01','2026-12-24'),
          ('NSE','OLDNAME','INE2','2011-01-01','2015-01-01');
        create table corporate_documents(id integer primary key, isin text, symbol text, doc_type text, title text,
          doc_date text, source_url text unique, is_processed int, source text, discovery_source text,
          event_date text, event_source text, publication_date text);
        create table raw_documents(doc_id integer primary key, title text, source_type text, published_date text, isin_x text,
          source_url text unique, sha256_hash text unique, symbol text, isin text, symbol_source text, event_date text, event_source text);
        create table document_chunks(chunk_id integer primary key, doc_id int, chunk_index int, content text,
          published_date text, symbol text, isin text, event_date text, event_source text);
        create virtual table intelligence_fts using fts5(chunk_id unindexed, symbol, isin,
          source_type unindexed, document_date unindexed, document_text);
        insert into corporate_documents(isin,symbol,doc_type,source_url,is_processed,event_date)
          values('INE1','ABC','INVESTOR_PRESENTATION','https://www.bseindia.com/x/AnnPdfOpen.aspx?Pname=a.pdf',0,'2026-11-06');
        insert into master_companies values('INE1', 'ABC', '500001');
        """)
    with sqlite3.connect(stage) as c:
        c.executescript("""
        create table filing(name text, symbol text, filed text, kind text, status text);
        create table page(name text, page int, text text);
        create table filing_company(name text, scrip text, symbol text, filed text);
        insert into filing values('a.pdf','ABC','2026-11-06','Investor Presentation','ok');
        insert into filing values('b.pdf','XYZ','2026-11-07','Investor Presentation','ok');
        insert into filing values('c.pdf','ABC','2026-11-08','Investor Presentation','notice only');
        insert into filing_company values('a.pdf','500001','ABC','2026-11-06');
        insert into filing_company values('b.pdf','599999','XYZ','2026-11-07');
        """)
        c.execute("insert into page values('a.pdf',1,?)", ("dredger fleet " * 300,))
    with sqlite3.connect(ann) as c:
        c.execute("create table ann(DT_TM text, SUBCATNAME text, ATTACHMENTNAME text)")
        c.execute("insert into ann values('2026-11-07T10:00:00','Investor Presentation','a.pdf')")
    return store, stage, ann


def test_dry_run_apply_rerun_and_freshness(tmp_path):
    store, stage, ann = _stores(tmp_path)
    today = dt.date(2026, 11, 8)
    with sqlite3.connect(stage) as c:  # same text filed twice, and a second kind for the check
        c.execute("insert into filing values('d.pdf','ABC','2026-11-06','Investor Presentation','ok')")
        c.execute("insert into filing_company values('d.pdf','500001','ABC','2026-11-06')")
        c.execute("insert into page select 'd.pdf', page, text from page where name='a.pdf'")
        c.execute("insert into filing values('e.pdf','ABC','2026-11-07','Earnings Call Transcript','ok')")
        c.execute("insert into filing_company values('e.pdf','500001','ABC','2026-11-07')")
        c.execute("insert into page values('e.pdf',1,'call about order book')")
    with sqlite3.connect(ann) as c:
        c.execute("insert into ann values('2026-11-07T10:00:00','Earnings Call Transcript','e.pdf')")
    assert m.check(store, ann, 2, today)[0] is False
    dry = m.load(stage, store, apply=False)
    assert (dry["documents"], dry["unmapped_scrips"]) == (2, ["599999"])
    assert sqlite3.connect(store).execute("select count(*) from document_chunks").fetchone()[0] == 0
    done = m.load(stage, store, apply=True)
    con = sqlite3.connect(store)
    assert done["chunks"] > 1 and done["listed_without_text"] == 1 and done["same_text_twice"] == 1
    assert con.execute("select distinct symbol, isin from document_chunks").fetchall() == [("ABCNEW", "INE2")]
    assert con.execute("select count(*), max(is_processed) from corporate_documents").fetchone() == (2, 1)
    assert con.execute("select count(*) from intelligence_fts").fetchone()[0] == done["chunks"]
    assert con.execute("select distinct isin from corporate_documents where source='latest_filings'").fetchall() in ([], [("INE1",)])
    assert m.load(stage, store, apply=True)["already_held"] == 2
    assert m.check(store, ann, 2, today)[0] is True
    assert m.check(store, ann, 2, dt.date(2026, 12, 1))[0] is False  # feed itself is old
    with sqlite3.connect(ann) as c:
        c.execute("insert into ann values('2026-11-07T11:00:00','Investor Presentation','missing.pdf')")
    assert m.check(store, ann, 2, today)[0] is False


def test_split_keeps_every_word():
    text = ("word " * 1000).strip()
    parts = m.split(text)
    assert all(len(p) <= m.CHUNK for p in parts) and " ".join(parts).split() == text.split()


def test_expired_ticker_is_not_used(tmp_path):
    store = _stores(tmp_path)[0]
    with sqlite3.connect(store) as c:
        c.execute("delete from symbol_isin_history where symbol='ABCNEW'")
        c.execute("insert into symbol_isin_history values('NSE','LIVE','INE9','2026-01-01','2026-12-24')")
    assert m.Identity(sqlite3.connect(store)).resolve("500001", "2026-11-06", "ABC") == ("INE2", "ABC", "INE1")


def _fetch_world(tmp_path, rows=None):
    store, ann = tmp_path / "fetch_store.db", tmp_path / "fetch_ann.db"
    with sqlite3.connect(store) as c:
        c.executescript("""
        create table master_companies(isin text, nse_symbol text, bse_code text);
        create table symbol_isin_history(exchange text, symbol text, isin text, first_date text, last_date text);
        insert into master_companies values('INE1', 'ABC', '500001');
        insert into symbol_isin_history values('BSE', '500001', 'INE2', '2026-01-01', '2026-12-24'),
          ('NSE', 'ABC', 'INE2', '2026-01-01', '2026-12-24');
        create table corporate_documents(id integer primary key, isin text, symbol text, doc_type text, title text,
          doc_date text, source_url text unique, is_processed int, source text, discovery_source text,
          event_date text, event_source text, publication_date text);
        create table raw_documents(doc_id integer primary key, title text, source_type text, published_date text,
          isin_x text, source_url text unique, sha256_hash text unique, symbol text, isin text, symbol_source text,
          event_date text, event_source text);
        create table document_chunks(chunk_id integer primary key, doc_id int, chunk_index int, content text,
          published_date text, symbol text, isin text, event_date text, event_source text);
        create virtual table intelligence_fts using fts5(chunk_id unindexed, symbol, isin,
          source_type unindexed, document_date unindexed, document_text);
        """)
    rows = rows if rows is not None else [
        ("2026-11-07T10:00:00", "Investor Presentation", "a.pdf", "Deck", "Disclosure", "500001", "ABC"),
        ("2026-11-07T10:00:00", "Earnings Call Transcript", "b.pdf", "Earnings call transcript",
         "Disclosure", "500001", "ABC"),
        ("2026-11-07T10:00:00", "General", "c.pdf", "Earnings Call Transcript", "Disclosure", "500001", "ABC"),
    ]
    with sqlite3.connect(ann) as c:
        c.execute("create table ann(DT_TM text, SUBCATNAME text, ATTACHMENTNAME text, HEADLINE text,"
                  " NEWSSUB text, SCRIP_CD text, symbol text)")
        c.executemany("insert into ann values(?,?,?,?,?,?,?)", rows)
    return store, ann


def test_fetch_new_resumes_after_a_cut_skips_held_and_rerun_adds_nothing(tmp_path):
    store, ann = _fetch_world(tmp_path)
    staging = tmp_path / "filings" / "staging.db"
    bodies = {
        "a.pdf": ("deck content " * 100).encode(),
        "b.pdf": ("call content moderator " * 80).encode(),
        "c.pdf": ("call content moderator " * 90).encode(),
    }
    extract = lambda body: body.decode().split("\f")  # noqa: E731
    calls = []

    def cut(name):
        calls.append(name)
        if name == "a.pdf":
            return bodies[name]
        raise PermissionError("exchange refused")

    stats = {}
    with pytest.raises(PermissionError):
        m.fetch_new(staging, store, ann, cut, extract=extract, stats=stats)
    assert calls == ["a.pdf", "b.pdf"] and stats["fetched"] == 1  # a.pdf committed before b.pdf refused
    with sqlite3.connect(staging) as c:
        assert c.execute("select name, status from filing").fetchall() == [("a.pdf", "ok")]
        assert c.execute("select count(*) from page").fetchone()[0] == 1

    resumed = []
    stats2 = m.fetch_new(staging, store, ann, lambda name: resumed.append(name) or bodies[name], extract=extract)
    assert resumed == ["b.pdf", "c.pdf"]  # settled a.pdf is not downloaded again
    assert (stats2["already_staged"], stats2["fetched"], stats2["ok"]) == (1, 2, 2)
    # General + transcript headline is one kind, loaded beside the presentation.
    assert m.load(staging, store, apply=True)["documents"] == 3
    assert m.check(store, ann, 2, dt.date(2026, 11, 8))[0] is True
    again = m.load(staging, store, apply=True)
    assert again["documents"] == 0 and again["already_held"] == 3
    with sqlite3.connect(store) as c:
        docs = c.execute("select count(*) from raw_documents").fetchone()[0]
        chunks = c.execute("select count(*) from document_chunks").fetchone()[0]
    stats3 = m.fetch_new(staging, store, ann, lambda name: pytest.fail("downloaded held " + name), extract=extract)
    assert stats3["fetched"] == 0 and stats3["already_held"] == 3
    with sqlite3.connect(store) as c:
        assert c.execute("select count(*) from raw_documents").fetchone()[0] == docs
        assert c.execute("select count(*) from document_chunks").fetchone()[0] == chunks


def test_check_counts_general_headline_transcripts_and_announces_their_date(tmp_path):
    store, ann = _fetch_world(tmp_path, rows=[
        ("2026-11-07T10:00:00", "Investor Presentation", "a.pdf", "Deck", "Disclosure", "500001", "ABC"),
        ("2026-11-07T10:00:00", "Earnings Call Transcript", "b.pdf", "Earnings call transcript",
         "Disclosure", "500001", "ABC"),
        ("2026-11-10T10:00:00", "General", "c.pdf", "Earnings Call Transcript", "Disclosure", "500001", "ABC"),
    ])
    staging = tmp_path / "filings" / "staging.db"
    bodies = {"a.pdf": ("deck content " * 100).encode(), "b.pdf": ("call content moderator " * 80).encode()}
    m.fetch_new(staging, store, ann, lambda name: bodies.get(name),
                extract=lambda body: body.decode().split("\f"))
    assert m.load(staging, store, apply=True)["documents"] == 2
    ok, lines = m.check(store, ann, 2, dt.date(2026, 11, 11))
    assert ok is False
    transcript = next(line for line in lines if line.split(":")[0].endswith("Earnings Call Transcript"))
    assert transcript.startswith("STALE") and "newest announced 2026-11-10" in transcript
    assert "without text 1 of 2 in 30 days" in transcript
    assert next(line for line in lines if "Investor Presentation:" in line).startswith("OK")


def test_load_stops_at_shared_deadline_between_batches_and_resumes(tmp_path, monkeypatch):
    store, ann = _fetch_world(tmp_path)
    staging = tmp_path / "filings" / "staging.db"
    bodies = {
        "a.pdf": ("deck content " * 100).encode(),
        "b.pdf": ("call content moderator " * 80).encode(),
        "c.pdf": ("call content moderator " * 90).encode(),
    }
    m.fetch_new(staging, store, ann, lambda name: bodies[name], extract=lambda body: body.decode().split("\f"))
    monkeypatch.setattr(m, "BATCH", 1)
    clock = [0.0]
    real_write = m.write
    batches = []

    def write(con, plan, listed, empty):
        batches.append([row[0] for row in plan])
        real_write(con, plan, listed, empty)
        clock[0] += 10

    monkeypatch.setattr(m, "write", write)
    first = m.load(staging, store, apply=True, deadline=10.0, clock=lambda: clock[0])
    assert len(batches) == 1 and first["deferred_documents"] == 2
    with sqlite3.connect(store) as c:
        assert c.execute("select count(*) from raw_documents").fetchone()[0] == 1
    again = m.load(staging, store, apply=True, deadline=100.0, clock=lambda: clock[0])
    assert again["deferred_documents"] == 0 and len(batches) == 3
    with sqlite3.connect(store) as c:
        assert c.execute("select count(*) from raw_documents").fetchone()[0] == 3


def test_classify_matches_hand_load_flags():
    assert m.classify(["word " * 200]) == "ok"
    assert m.classify(["short"]) == "needs OCR"
    assert m.classify(["visit www.example.com for the link"]) == "notice only"
    assert m.classify(["\x00" * 60 + "word " * 200]) == "garbled"
