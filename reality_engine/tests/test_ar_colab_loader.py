"""AR 2010-2020 Colab shard loader tests (T-307): offline, tmp_path only.

Tiny parquet shard fixtures (text_layer + OCR) exercise the Protocol-A build:
dedupe preference, per-document aggregate hash, build_run/run_id provenance,
the live-store guards, and temp-shard cleanup after a Drive pull.
"""
import hashlib
import shutil
import sqlite3
from importlib import import_module
from pathlib import Path

import pytest

loader = import_module("reality_engine.ingestion.ar_colab_loader")
from reality_engine.scripts.ssd_write_lint import lint_source  # noqa: E402

pytest.importorskip("pyarrow")

DOC1 = "500001|2012|5000010312"
DOC2 = "500002|2015|5000020315"


def _row(doc_id, page, text, method, *, symbol="AAA"):
    scripcode, year, file_key = doc_id.split("|")
    return {
        "doc_id": doc_id, "scripcode": scripcode, "year": year, "file_key": file_key,
        "isin": f"INE{scripcode}A01010", "symbol": symbol, "page": page,
        "text_zlib": loader.compress_page(text), "method": method,
        "pdf_sha256": "f" * 64, "pdf_url": f"https://x/{file_key}.pdf",
        "fetched_at": "2026-12-10T00:00:00Z",
        "published_date": f"{year}-06-30", "published_at": f"{year}-06-30T10:15:00",
        "notebook_version": loader.NOTEBOOK_VERSION_TEXT if method == "text_layer"
        else loader.NOTEBOOK_VERSION_OCR,
    }


def write_shard(path: Path, rows: list[dict]) -> Path:
    import pyarrow as pa
    import pyarrow.parquet as pq

    columns = {c: [r[c] for r in rows] for c in loader.SHARD_COLUMNS}
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table(columns), path)
    return path


@pytest.fixture()
def shard_dir(tmp_path):
    d = tmp_path / "shards"
    # text shard sorted by (doc_id, page); page 1 of DOC1 only here
    write_shard(d / "text" / "shard_00001.parquet", [
        _row(DOC1, 1, "Alpha page one with enough text.", "text_layer"),
        _row(DOC1, 3, "Alpha page three from the text layer.", "text_layer"),
    ])
    # OCR shard: page 2 (scanned) + a worse duplicate of page 3 + empty page + DOC2
    write_shard(d / "ocr" / "shard_00001.parquet", [
        _row(DOC1, 2, "OCR page two scanned text here.", "ocr_rapidocr"),
        _row(DOC1, 3, "OCR duplicate of page three.", "ocr_rapidocr"),
        _row(DOC1, 4, "   ", "ocr_rapidocr"),
        _row(DOC2, 1, "Beta only page text.", "ocr_paddleocr", symbol="BBB"),
    ])
    return d


def _connect(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    return con


def test_build_text_store_dedupes_and_aggregates(shard_dir, tmp_path):
    out = tmp_path / "ar_2010_2020_text.db"
    stats = loader.build_text_store(out, loader.discover_shards(shard_dir))
    assert stats["documents"] == 2
    assert stats["page_rows"] == 4  # DOC1 p1,p2,p3 + DOC2 p1; empty p4 skipped
    assert stats["dup_pages_dropped"] == 1
    assert stats["empty_pages_skipped"] == 1
    assert out.stat().st_size == stats["size_bytes"] > 0

    con = _connect(out)
    try:
        assert con.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        pages = con.execute(
            "SELECT page, method FROM page_texts WHERE doc_id=? ORDER BY page",
            (DOC1,)).fetchall()
        assert [(p["page"], p["method"]) for p in pages] == [
            (1, "text_layer"), (2, "ocr_rapidocr"), (3, "text_layer")]
        doc = con.execute("SELECT * FROM documents WHERE doc_id=?", (DOC1,)).fetchone()
        assert doc["pages"] == 3
        expected = hashlib.sha256()
        for text in ("Alpha page one with enough text.",
                     "OCR page two scanned text here.",
                     "Alpha page three from the text layer."):
            expected.update(text.encode("utf-8"))
            expected.update(b"\x0c")
        assert doc["full_text_sha256"] == expected.hexdigest()
        assert doc["methods"] == "text_layer,ocr_rapidocr"
        assert doc["src_row"] == DOC1
        assert doc["src_doc"] == f"https://x/{DOC1.split('|')[2]}.pdf"
        runs = con.execute("SELECT run_id FROM build_run").fetchall()
        assert len(runs) == 1
        run_ids = {r[0] for r in con.execute("SELECT DISTINCT run_id FROM page_texts")}
        assert run_ids == {runs[0][0]}
        # decompressed page round-trips
        blob = con.execute(
            "SELECT text_zlib FROM page_texts WHERE doc_id=? AND page=2",
            (DOC1,)).fetchone()[0]
        assert loader.decompress_page(blob) == "OCR page two scanned text here."
    finally:
        con.close()


def test_build_text_store_guards(tmp_path):
    shards = [write_shard(tmp_path / "shard_00001.parquet",
                          [_row(DOC1, 1, "Some usable page text here.", "text_layer")])]
    live = tmp_path / "reality_engine" / "data" / "equity_intelligence.db"
    if live.parent.is_dir() or True:
        # guard is path-based: any *file* under a */data dir of this repo is
        # refused; simulate with the repo path itself when tmp is outside it
        repo_data_out = Path(loader.__file__).resolve().parents[1] / "data" / "x_text.db"
        with pytest.raises(ValueError):
            loader.build_text_store(repo_data_out, shards)
    with pytest.raises(ValueError):
        loader.build_text_store(tmp_path / "ar_2010_2020.db", shards)
    with pytest.raises(ValueError):
        loader.build_text_store(tmp_path / "out.db", [])


def test_unsorted_shard_rejected(tmp_path):
    bad = write_shard(tmp_path / "shard_00001.parquet", [
        _row(DOC1, 2, "Page two text that is long enough.", "text_layer"),
        _row(DOC1, 1, "Page one text that is long enough.", "text_layer"),
    ])
    with pytest.raises(ValueError, match="not sorted"):
        loader.build_text_store(tmp_path / "out.db", [bad])


def test_main_local_shards_dir(shard_dir, tmp_path, monkeypatch):
    out = tmp_path / "built" / "ar_2010_2020_text.db"
    rc = loader.main(["--shards-dir", str(shard_dir), "--out", str(out)])
    assert rc == 0
    assert out.is_file()


def test_main_pull_deletes_temp_shards(shard_dir, tmp_path, monkeypatch):
    def fake_pull(remote, dest_dir):
        dest_dir.mkdir(parents=True, exist_ok=True)
        src = shard_dir / ("text" if remote.endswith("ar_text") else "ocr")
        made = []
        for f in sorted(src.glob("shard_*.parquet")):
            target = dest_dir / f.name
            shutil.copyfile(f, target)
            made.append(target)
        return made

    monkeypatch.setattr(loader, "pull_shards", fake_pull)
    out = tmp_path / "built" / "ar_2010_2020_text.db"
    rc = loader.main(["--out", str(out)])
    assert rc == 0
    assert out.is_file()
    assert list(out.parent.glob("ar_colab_*")) == []  # temp shards deleted


def test_ssd_lint_clean():
    path = Path(loader.__file__)
    assert lint_source(path.read_text(encoding="utf-8"),
                       "reality_engine/ingestion/ar_colab_loader.py") == []
