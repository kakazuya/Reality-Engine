"""W4 dated-source builder + tagger tests (T-283). Stores live only in tmp_path."""
from pathlib import Path

import pytest

from reality_engine.db.readonly import connect_ro
from reality_engine.ingestion.w4_store import (
    MAX_TAG_SYMBOLS,
    CompanySectorTagger,
    ensure_iso_date,
    merge_into_store,
    sha256_text,
    write_dated_store,
)
from reality_engine.research.build_run import check_source_columns
from reality_engine.scripts.ssd_write_lint import lint_source

ROOT = Path(__file__).resolve().parents[2]


def make_item(**over):
    item = {
        "source_name": "livemint",
        "doc_kind": "article",
        "published_at": "2024-03-05T10:00:00Z",
        "timestamp_origin": "source",
        "fetched_at": "2026-12-09T00:00:00Z",
        "url": "https://example.com/a",
        "title": "Alpha",
        "body": "body a",
    }
    item.update(over)
    return item


def read_rows(db_path):
    con = connect_ro(db_path)
    try:
        return con.execute(
            "SELECT source_name, published_date, published_at, timestamp_origin, url, "
            "title, content_hash, symbols_json FROM dated_items ORDER BY item_id"
        ).fetchall()
    finally:
        con.close()


def test_protocol_a_build_shape(tmp_path):
    db = tmp_path / "news.db"
    late = make_item(url="https://example.com/late", published_at="2024-03-07T09:00:00Z",
                     title="Late", symbols=["SUNPHARMA", "HDFCBANK", "HDFCBANK"])
    early = make_item()  # 2024-03-05
    dupe = make_item()  # exact duplicate: same source/url/content_hash as early
    other_src = make_item(source_name="bs", url="https://example.com/b",
                          published_at="2024-03-05T08:00:00Z", title="Beta")

    out = write_dated_store(db, [late, early, dupe, other_src],
                            run_id="run-1", script_path="test_w4_store.py", notes="first")
    assert out == db and db.is_file()
    assert not Path(str(db) + ".tmp").exists()

    con = connect_ro(db)
    try:
        assert con.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        indexes = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='dated_items'")}
        assert {"ux_dated_items_hash_url", "idx_dated_items_pubdate",
                "idx_dated_items_origin"} <= indexes
        meta = con.execute(
            "SELECT run_id, script_path, notes, row_count, built_at FROM w4_build_meta"
        ).fetchall()
        assert len(meta) == 1
        assert meta[0][0] == "run-1" and meta[0][1] == "test_w4_store.py"
        assert meta[0][2] == "first" and meta[0][3] == 3 and meta[0][4]
    finally:
        con.close()

    rows = read_rows(db)
    assert len(rows) == 3  # duplicate collapsed
    keys = [(r[1], r[0], r[6]) for r in rows]  # (published_date, source_name, content_hash)
    assert keys == sorted(keys)
    assert [r[5] for r in rows].count("Alpha") == 1
    late_row = [r for r in rows if r[5] == "Late"][0]
    assert late_row[7] == '["HDFCBANK", "SUNPHARMA"]'  # sorted + deduplicated
    assert late_row[6] == sha256_text("Late\nbody a")


def test_empty_build_and_extra_tables(tmp_path):
    db = tmp_path / "empty.db"
    write_dated_store(db, [], run_id="run-empty", script_path="s.py",
                      extra_tables={"fetch_log": {
                          "ddl": "CREATE TABLE fetch_log (k TEXT, v TEXT)",
                          "rows": [{"k": "a", "v": "1"}],
                      }})
    con = connect_ro(db)
    try:
        assert con.execute("SELECT COUNT(*) FROM dated_items").fetchone()[0] == 0
        assert con.execute("SELECT row_count FROM w4_build_meta").fetchone()[0] == 0
        assert con.execute("SELECT k, v FROM fetch_log").fetchall() == [("a", "1")]
    finally:
        con.close()


def test_merge_preserves_and_deduplicates(tmp_path):
    db = tmp_path / "news.db"
    write_dated_store(db, [make_item(), make_item(url="https://example.com/b", title="B")],
                      run_id="run-1", script_path="s.py")
    merge_into_store(db, [
        make_item(),  # exact duplicate of an existing row
        make_item(url="https://example.com/c", title="C", published_at="2024-03-06T00:00:00Z"),
    ], run_id="run-2", script_path="s.py", notes="top-up")

    rows = read_rows(db)
    assert sorted(r[5] for r in rows) == ["Alpha", "B", "C"]
    assert len(rows) == 3
    con = connect_ro(db)
    try:
        meta = con.execute("SELECT run_id, row_count, notes FROM w4_build_meta").fetchall()
        assert len(meta) == 1 and meta[0][0] == "run-2" and meta[0][1] == 3
        assert "merge" in meta[0][2] and "top-up" in meta[0][2]
    finally:
        con.close()


def _table_cols(con, table):
    return [r[1] for r in con.execute(f"PRAGMA table_info({table})").fetchall()]


def test_build_run_audit_trail_and_provenance_columns(tmp_path):
    db = tmp_path / "news.db"
    write_dated_store(db, [make_item(), make_item(url="https://example.com/b", title="B")],
                      run_id="run-1", script_path="s.py", notes="first")
    con = connect_ro(db)
    try:
        # W1 build_run table: one finished row for this build.
        runs = con.execute(
            "SELECT run_id, method, script_path, finished_at FROM build_run").fetchall()
        assert runs == [("run-1", "w4_store.write_dated_store", "s.py", runs[0][3])]
        assert runs[0][3]
        # dated_items passes W1's source-column check and every row is stamped.
        assert check_source_columns(_table_cols(con, "dated_items")) == []
        rows = con.execute(
            "SELECT url, run_id, src_doc, src_row FROM dated_items ORDER BY item_id").fetchall()
        assert len(rows) == 2
        for url, run_id, src_doc, src_row in rows:
            assert run_id == "run-1" and src_doc == url and src_row.startswith("livemint:")
            assert len(src_row) == len("livemint:") + 16
    finally:
        con.close()


def test_merge_preserves_build_run_history_and_original_run_id(tmp_path):
    db = tmp_path / "news.db"
    write_dated_store(db, [make_item()], run_id="run-1", script_path="s.py")
    merge_into_store(db, [
        make_item(),  # exact duplicate: must keep its original run-1 stamp
        make_item(url="https://example.com/c", title="C", published_at="2024-03-06T00:00:00Z"),
    ], run_id="run-2", script_path="s.py", notes="top-up")

    con = connect_ro(db)
    try:
        # Both batch rows survive in build_run (history, not just the latest).
        run_ids = {r[0] for r in con.execute("SELECT run_id FROM build_run")}
        assert run_ids == {"run-1", "run-2"}
        assert check_source_columns(_table_cols(con, "dated_items")) == []
        by_title = dict(con.execute("SELECT title, run_id FROM dated_items").fetchall())
        assert by_title == {"Alpha": "run-1", "C": "run-2"}
        empty = con.execute(
            "SELECT COUNT(*) FROM dated_items "
            "WHERE run_id = '' OR src_doc = '' OR src_row = ''").fetchone()[0]
        assert empty == 0
    finally:
        con.close()


def test_merge_creates_when_missing(tmp_path):
    db = tmp_path / "fresh.db"
    merge_into_store(db, [make_item()], run_id="run-1", script_path="s.py")
    assert db.is_file() and len(read_rows(db)) == 1


def test_undated_or_unkeyed_item_raises(tmp_path):
    with pytest.raises(ValueError):
        write_dated_store(tmp_path / "x.db", [make_item(published_at="not-a-date")],
                          run_id="r", script_path="s.py")
    assert not (tmp_path / "x.db").exists()
    with pytest.raises(ValueError):
        write_dated_store(tmp_path / "y.db", [make_item(url="")], run_id="r", script_path="s.py")
    with pytest.raises(ValueError):
        write_dated_store(tmp_path / "z.db", [make_item(timestamp_origin="guessed")],
                          run_id="r", script_path="s.py")


def test_ensure_iso_date_and_sha256():
    assert ensure_iso_date("2024-03-05") == "2024-03-05"
    assert ensure_iso_date("2024-03-05T23:30:00+05:30") == "2024-03-05"  # source-local date kept
    assert ensure_iso_date("2024-03-05T10:00:00Z") == "2024-03-05"
    assert ensure_iso_date("05 Mar 2024") == "2024-03-05"
    assert ensure_iso_date("not-a-date") is None
    assert ensure_iso_date("") is None
    assert ensure_iso_date(None) is None
    assert sha256_text("") == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    assert sha256_text("abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


ROWS = [
    {"isin": "INE264E01027", "nse_symbol": "HDFCBANK", "bse_code": "500180",
     "company_name": "HDFC Bank Limited", "sector": "Financial Services",
     "industry": "Banking", "basic_industry": "Private Sector Bank"},
    {"isin": "INE044A01036", "nse_symbol": "SUNPHARMA", "bse_code": "524715",
     "company_name": "Sun Pharmaceutical Industries Limited", "sector": "Healthcare",
     "industry": "Pharmaceuticals", "basic_industry": "Pharmaceuticals"},
]


def test_tagger_from_rows():
    tagger = CompanySectorTagger.from_rows(ROWS)
    assert len(tagger) == 2

    symbols, isins, sectors = tagger.tag(
        "HDFC Bank rallied while SUNPHARMA held firm; Pharmaceuticals gained. "
        "See INE264E01027 and code 524715."
    )
    assert symbols == ["HDFCBANK", "SUNPHARMA"]
    assert isins == ["INE044A01036", "INE264E01027"]
    for label in ("Financial Services", "Banking", "Healthcare", "Pharmaceuticals"):
        assert label in sectors

    # Sector-only hit tags the label alone (no company is pulled in).
    symbols, isins, sectors = tagger.tag("Pharmaceuticals sector in focus today")
    assert symbols == [] and isins == [] and sectors == ["Pharmaceuticals"]

    assert tagger.tag("") == ([], [], [])
    assert tagger.tag(None) == ([], [], [])
    assert CompanySectorTagger.from_rows([]).tag("HDFCBANK") == ([], [], [])
    assert CompanySectorTagger.from_rows(None).tag("HDFCBANK") == ([], [], [])

    text = "SUNPHARMA and HDFCBANK"
    assert tagger.tag(text) == tagger.tag("HDFCBANK and SUNPHARMA")  # deterministic


def test_tagger_symbol_cap():
    rows = [
        {"isin": f"INE000A010{i:02d}", "nse_symbol": f"CO{i:04d}", "bse_code": "",
         "company_name": f"Company Number {i}", "sector": "Industrials", "industry": ""}
        for i in range(15)
    ]
    tagger = CompanySectorTagger.from_rows(rows)
    text = " ".join(r["nse_symbol"] for r in rows)
    symbols, isins, _ = tagger.tag(text)
    assert len(symbols) == MAX_TAG_SYMBOLS == 12
    assert symbols == sorted(symbols)
    assert len(isins) == 15  # only symbols are capped


def test_ssd_write_lint_zero_findings():
    for rel in ("reality_engine/ingestion/w4_store.py", "reality_engine/scripts/data_inventory.py"):
        src = (ROOT / rel).read_text(encoding="utf-8")
        assert lint_source(src, rel) == [], rel
