"""Tests for atomic document replacement + FTS sync + exact undo in replace_calls.py."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from reality_engine.scripts import replace_calls as rc


def _make_store(path: Path, docs: list[dict], *, with_live_only: bool = False) -> None:
    conn = sqlite3.connect(str(path))
    conn.execute("""
        CREATE TABLE documents(
            doc_id INTEGER PRIMARY KEY, doc_hash TEXT UNIQUE, symbol TEXT, status TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE call_date_candidates(
            candidate_id INTEGER PRIMARY KEY, doc_id INTEGER, doc_hash TEXT, printed TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE turns(
            turn_id INTEGER PRIMARY KEY, doc_id INTEGER, turn_no INTEGER, speaker TEXT, text TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE statements(
            stmt_id INTEGER PRIMARY KEY, doc_id INTEGER, stmt_no INTEGER, turn_no INTEGER,
            offset_start INTEGER, offset_end INTEGER
        )
    """)
    conn.execute("""
        CREATE TABLE leftovers(
            leftover_id INTEGER PRIMARY KEY, doc_id INTEGER, page INTEGER, bucket TEXT, text TEXT, chars INTEGER
        )
    """)
    conn.execute("""
        CREATE TABLE filings(doc_hash TEXT PRIMARY KEY, symbol TEXT)
    """)
    conn.execute("""
        CREATE VIRTUAL TABLE turns_fts USING fts5(
            text, speaker, content='turns', content_rowid='turn_id', detail=none, columnsize=0, tokenize='unicode61'
        )
    """)
    conn.execute("""
        CREATE VIRTUAL TABLE statements_fts USING fts5(
            sentence, content='', detail=none, columnsize=0, tokenize='unicode61'
        )
    """)
    conn.execute("""
        CREATE VIRTUAL TABLE leftovers_fts USING fts5(
            text, content='leftovers', content_rowid='leftover_id', detail=none, columnsize=0, tokenize='unicode61'
        )
    """)
    if with_live_only:
        conn.execute("CREATE TABLE furniture_cuts(plan_id TEXT, doc_id INTEGER, turn_no INTEGER, at INTEGER, page INTEGER, removed TEXT)")
        conn.execute("CREATE TABLE applied_plans(seq INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, plan_id TEXT, doc_id INTEGER)")

    tid = sid = lid = cid = 0
    for d in docs:
        conn.execute("INSERT INTO documents VALUES(?,?,?,?)", (d["doc_id"], d["doc_hash"], d["symbol"], d["status"]))
        conn.execute("INSERT INTO filings VALUES(?,?)", (d["doc_hash"], d["symbol"]))
        cid += 1
        conn.execute("INSERT INTO call_date_candidates VALUES(?,?,?,?)", (cid, d["doc_id"], d["doc_hash"], d["date_printed"]))
        for tno, spk, txt in d["turns"]:
            tid += 1
            conn.execute("INSERT INTO turns VALUES(?,?,?,?,?)", (tid, d["doc_id"], tno, spk, txt))
            conn.execute("INSERT INTO turns_fts(rowid, text, speaker) VALUES(?,?,?)", (tid, txt, spk))
            if len(txt) >= 12:
                sid += 1
                conn.execute("INSERT INTO statements VALUES(?,?,?,?,?,?)", (sid, d["doc_id"], 1, tno, 0, len(txt)))
                conn.execute("INSERT INTO statements_fts(rowid, sentence) VALUES(?,?)", (sid, txt))
        for page, bucket, ltxt in d["leftovers"]:
            lid += 1
            conn.execute("INSERT INTO leftovers VALUES(?,?,?,?,?,?)", (lid, d["doc_id"], page, bucket, ltxt, len(ltxt)))
            if ltxt:
                conn.execute("INSERT INTO leftovers_fts(rowid, text) VALUES(?,?)", (lid, ltxt))
        if with_live_only and d.get("cuts"):
            for row in d["cuts"]:
                conn.execute("INSERT INTO furniture_cuts VALUES(?,?,?,?,?,?)", row)
        if with_live_only and d.get("plans"):
            for row in d["plans"]:
                conn.execute("INSERT INTO applied_plans(kind, plan_id, doc_id) VALUES(?,?,?)", row)
    conn.commit()
    conn.close()


def _fts_hits(db: Path, fts: str, token: str) -> list[int]:
    conn = sqlite3.connect(str(db))
    rows = conn.execute(f"SELECT rowid FROM {fts} WHERE {fts} MATCH ?", (f'"{token}"',)).fetchall()
    conn.close()
    return [r[0] for r in rows]


def test_replace_dry_run_apply_and_exact_undo(tmp_path: Path):
    target = tmp_path / "target.sqlite"
    source = tmp_path / "source.sqlite"
    undo_db = tmp_path / "undo.sqlite"
    cat = tmp_path / "companies.sqlite"

    _make_store(
        target,
        [
            {
                "doc_id": 10,
                "doc_hash": "hashA",
                "symbol": "AAA",
                "status": "unsplittable",
                "date_printed": "OldDateOne",
                "turns": [(1, "OldSpeakerAlpha", "oldalpha unique sentence here")],
                "leftovers": [(1, "title", "oldleftalpha cover text")],
                "cuts": [("p1", 10, 1, 0, 1, "® ")],
                "plans": [("unsplit", "plan1", 10)],
            },
            {
                "doc_id": 20,
                "doc_hash": "hashB",
                "symbol": "BBB",
                "status": "ok",
                "date_printed": "KeepDateTwo",
                "turns": [(1, "KeeperBeta", "keeperbeta untouched sentence")],
                "leftovers": [(1, "title", "keeperleftbeta text")],
            },
        ],
        with_live_only=True,
    )
    _make_store(
        source,
        [
            {
                "doc_id": 1,
                "doc_hash": "hashA",
                "symbol": "AAA",
                "status": "ok",
                "date_printed": "NewDateOne",
                "turns": [
                    (1, "NewSpeakerGamma", "newgamma fresh dialogue one"),
                    (2, "NewSpeakerDelta", "newdelta second dialogue two"),
                ],
                "leftovers": [(1, "front_matter", "newleftgamma cover text")],
            },
        ],
    )
    cc = sqlite3.connect(str(cat))
    cc.execute("CREATE TABLE call_company(doc_hash TEXT PRIMARY KEY, company_id TEXT)")
    cc.execute("INSERT INTO call_company VALUES('hashA','COMP1'),('hashB','COMP2')")
    cc.commit()
    cc.close()

    # 1. Dry run (default): nothing changes
    assert rc.main(["--target", str(target), "--source", str(source), "--catalogue", str(cat)]) == 0
    assert _fts_hits(target, "turns_fts", "oldalpha")
    assert not _fts_hits(target, "turns_fts", "newgamma")

    # 2. Apply: preserves doc_id=10, MAX(doc_id)=20, swaps FTS, retires live-only overlap
    assert rc.main([
        "--target", str(target),
        "--source", str(source),
        "--catalogue", str(cat),
        "--undo-db", str(undo_db),
        "--apply",
    ]) == 0
    conn = sqlite3.connect(str(target))
    assert conn.execute("SELECT MAX(doc_id) FROM documents").fetchone()[0] == 20
    assert conn.execute("SELECT doc_id, status FROM documents WHERE doc_hash='hashA'").fetchone() == (10, "ok")
    assert conn.execute("SELECT COUNT(*) FROM furniture_cuts").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM applied_plans").fetchone()[0] == 0
    conn.close()
    assert not _fts_hits(target, "turns_fts", "oldalpha")
    assert not _fts_hits(target, "statements_fts", "oldalpha")
    assert not _fts_hits(target, "leftovers_fts", "oldleftalpha")
    assert _fts_hits(target, "turns_fts", "newgamma")
    assert _fts_hits(target, "statements_fts", "newdelta")
    assert _fts_hits(target, "leftovers_fts", "newleftgamma")
    assert _fts_hits(target, "turns_fts", "keeperbeta")

    # 3. Undo: restores exact old rows, rowids, FTS, furniture_cuts, applied_plans
    assert rc.main(["--target", str(target), "--undo", str(undo_db)]) == 0
    conn = sqlite3.connect(str(target))
    assert conn.execute("SELECT doc_id, status FROM documents WHERE doc_hash='hashA'").fetchone() == (10, "unsplittable")
    assert conn.execute("SELECT turn_id, speaker FROM turns WHERE doc_id=10").fetchall() == [(1, "OldSpeakerAlpha")]
    assert conn.execute("SELECT COUNT(*) FROM furniture_cuts WHERE doc_id=10").fetchone()[0] == 1
    assert conn.execute("SELECT kind, plan_id, doc_id FROM applied_plans").fetchall() == [("unsplit", "plan1", 10)]
    conn.close()
    assert _fts_hits(target, "turns_fts", "oldalpha") == [1]
    assert _fts_hits(target, "statements_fts", "oldalpha") == [1]
    assert _fts_hits(target, "leftovers_fts", "oldleftalpha") == [1]
    assert not _fts_hits(target, "turns_fts", "newgamma")
    assert not _fts_hits(target, "statements_fts", "newdelta")
    assert not _fts_hits(target, "leftovers_fts", "newleftgamma")
    assert _fts_hits(target, "turns_fts", "keeperbeta") == [2]


def test_replace_refuses_unknown_hash_and_existing_undo(tmp_path: Path):
    import pytest

    target = tmp_path / "target.sqlite"
    source = tmp_path / "source.sqlite"
    undo_db = tmp_path / "undo.sqlite"
    undo_db.write_bytes(b"exists")

    _make_store(target, [{
        "doc_id": 1, "doc_hash": "hashA", "symbol": "AAA", "status": "ok",
        "date_printed": "D1", "turns": [(1, "S1", "hello world here")], "leftovers": [],
    }])
    _make_store(source, [{
        "doc_id": 1, "doc_hash": "unknownHash", "symbol": "ZZZ", "status": "ok",
        "date_printed": "D2", "turns": [(1, "S2", "other text here")], "leftovers": [],
    }])

    with pytest.raises(SystemExit, match="not found in target"):
        rc.main(["--target", str(target), "--source", str(source)])

    # Fix source hash and verify existing undo_db is refused
    conn = sqlite3.connect(str(source))
    conn.execute("UPDATE documents SET doc_hash='hashA'")
    conn.execute("UPDATE filings SET doc_hash='hashA'")
    conn.execute("UPDATE call_date_candidates SET doc_hash='hashA'")
    conn.commit()
    conn.close()
    with pytest.raises(SystemExit, match="already exists"):
        rc.main(["--target", str(target), "--source", str(source), "--undo-db", str(undo_db), "--apply"])


def test_replace_handles_emptied_statements_on_undo(tmp_path: Path):
    target = tmp_path / "target.sqlite"
    source = tmp_path / "source.sqlite"
    undo_db = tmp_path / "undo.sqlite"

    _make_store(target, [{
        "doc_id": 5, "doc_hash": "hashE", "symbol": "EEE", "status": "ok",
        "date_printed": "D1",
        "turns": [(1, "SpkOne", "alphaone sentence for test")],
        "leftovers": [(1, "title", "leftone")],
    }], with_live_only=True)
    # Simulate call_unsplit emptying a statement (offset_end == offset_start)
    conn = sqlite3.connect(str(target))
    conn.execute("INSERT INTO statements VALUES(99, 5, 2, 1, 0, 0)")
    conn.commit()
    conn.close()

    _make_store(source, [{
        "doc_id": 1, "doc_hash": "hashE", "symbol": "EEE", "status": "ok",
        "date_printed": "D2",
        "turns": [(1, "SpkTwo", "betatwo replacement sentence")],
        "leftovers": [(1, "title", "lefttwo")],
    }])

    assert rc.main(["--target", str(target), "--source", str(source), "--undo-db", str(undo_db), "--apply"]) == 0
    assert not _fts_hits(target, "statements_fts", "alphaone")
    assert _fts_hits(target, "statements_fts", "betatwo")
    assert rc.main(["--target", str(target), "--undo", str(undo_db)]) == 0
    conn = sqlite3.connect(str(target))
    assert conn.execute("SELECT COUNT(*) FROM statements WHERE doc_id=5").fetchone()[0] == 2
    conn.close()
    assert _fts_hits(target, "statements_fts", "alphaone")
    assert not _fts_hits(target, "statements_fts", "betatwo")



def test_undo_refuses_edited_row_and_restores_cut_rowids(tmp_path: Path) -> None:
    def docs(text):
        return [{"doc_id": 1, "doc_hash": "h1", "symbol": "A", "status": "ok", "date_printed": "x",
                 "turns": [(1, "M", text)], "leftovers": [(1, "title", "heading words here")]}]
    target, source, undo = tmp_path / "t.db", tmp_path / "s.db", tmp_path / "u.db"
    _make_store(target, docs("old words spoken in this turn"), with_live_only=True)
    _make_store(source, docs("new words spoken in this turn"))
    with sqlite3.connect(target) as c:
        c.execute("INSERT INTO furniture_cuts(rowid, plan_id, doc_id) VALUES(566, 'p', 1)")
    c.close()
    rc.apply_replace(target, source, undo, None)
    c = sqlite3.connect(target)
    c.execute("UPDATE documents SET symbol='EDITED' WHERE doc_id=1")
    c.commit()
    with pytest.raises(SystemExit, match="edited since apply.*documents:1"):
        rc.undo_replace(target, undo)
    c.execute("UPDATE documents SET symbol='A' WHERE doc_id=1")
    c.commit()
    rc.undo_replace(target, undo)
    assert c.execute("SELECT rowid FROM furniture_cuts").fetchall() == [(566,)]
    c.close()


def test_missing_column_refused_then_added_and_undone(tmp_path: Path):
    target, source, undo_db = (tmp_path / n for n in ("target.sqlite", "source.sqlite", "undo.sqlite"))
    doc = {"doc_id": 10, "doc_hash": "hashA", "symbol": "AAA", "status": "ok", "date_printed": "D1",
           "turns": [(1, "Alpha", "oldalpha unique sentence here")], "leftovers": [(1, "title", "cover text")]}
    _make_store(target, [doc])
    _make_store(source, [{**doc, "turns": [(1, "Alpha", "newalpha unique sentence here")]}])
    conn = sqlite3.connect(str(source))
    conn.execute("ALTER TABLE turns ADD COLUMN check_text TEXT")
    conn.execute("ALTER TABLE turns ADD COLUMN closing_note TEXT")
    conn.execute("UPDATE turns SET closing_note='closing note inside turn'")
    conn.commit()
    conn.close()

    def turns():
        c = sqlite3.connect(str(target))
        try:
            return c.execute("SELECT * FROM turns").fetchall()
        finally:
            c.close()

    before = turns()
    for argv in (["--target", str(target), "--source", str(source)],
                 ["--target", str(target), "--source", str(source), "--undo-db", str(undo_db), "--apply"]):
        with pytest.raises(SystemExit, match=r"turns\.check_text, turns\.closing_note.*--add-columns"):
            rc.main(argv)
    assert turns() == before and not undo_db.exists()

    assert rc.main(["--target", str(target), "--source", str(source), "--add-columns"]) == 0  # dry run
    assert turns() == before

    res = rc.apply_replace(target, source, undo_db, None, add_columns=True)
    assert res["added_columns"] == {"turns": [("check_text", "TEXT"), ("closing_note", "TEXT")]}
    assert turns()[0][-2:] == (None, "closing note inside turn")

    rc.undo_replace(target, undo_db)
    assert turns() == [(*before[0], None, None)]


def test_missing_not_null_column_is_refused(tmp_path: Path):
    target, source = tmp_path / "target.sqlite", tmp_path / "source.sqlite"
    doc = {"doc_id": 1, "doc_hash": "h", "symbol": "A", "status": "ok", "date_printed": "D",
           "turns": [(1, "Alpha", "alpha unique sentence here")], "leftovers": []}
    _make_store(target, [doc])
    _make_store(source, [doc])
    conn = sqlite3.connect(str(source))
    conn.execute("ALTER TABLE turns ADD COLUMN must TEXT NOT NULL DEFAULT ''")
    conn.commit()
    conn.close()
    with pytest.raises(SystemExit, match="NOT NULL"):
        rc.main(["--target", str(target), "--source", str(source), "--add-columns"])
