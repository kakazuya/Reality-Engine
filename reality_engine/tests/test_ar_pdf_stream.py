"""T-313 r5 tests: streaming PDF cache for the Ember bulk path.

Offline only: fake fetchers write into a temp cache dir (a real tiny
PDF via PyMuPDF where layout text is asserted); lane transports are
fakes. No network, no CLI, no live stores.
"""
import hashlib
import json
import sqlite3
import time
from pathlib import Path

import pytest

from reality_engine.ingestion import ar_extract_ember as ember
from reality_engine.ingestion import ar_extract_vllm as ext
from reality_engine.ingestion.ar_layout_text import LAYOUT_METHOD, STORED_TEXT_METHOD

pytest.importorskip("pyarrow")

P_PNL = (
    "Standalone Statement of Profit and Loss for the year ended 31-03-2019\n"
    "(Rs in Lakhs)\n"
    "Year ended 31-03-2019 Year ended 31-03-2018\n"
    "Revenue from operations 1,234.56 987.65\n"
    "Profit before tax 100.00 60.00\n"
    "Tax expense 25.00 15.00\n"
    "Profit after tax 75.00 45.00\n"
)

PDF_LINES = [
    "Standalone Statement of Profit and Loss",
    "for the year ended 31-03-2019",
    "(Rs in Lakhs)",
    "Revenue from operations 1,234.56 987.65",
    "Profit after tax 75.00 45.00",
]


def make_doc(doc_id="500001|2019|5000010319", pages=None, **kw):
    scrip, year, fk = doc_id.split("|")
    doc = {
        "doc_id": doc_id, "scripcode": scrip, "year": year, "file_key": fk,
        "isin": "INE500001A01010", "symbol": "AAA",
        "published_date": "2019-07-01", "published_at": "2019-07-01T10:15:00",
        "pdf_url": f"https://example.invalid/{fk}.pdf", "priority": 1,
        "pages": pages if pages is not None else {10: P_PNL},
        "page_methods": {p: "text_layer" for p in (pages or {10: P_PNL})},
    }
    doc.update(kw)
    return doc


def reply(page):
    return json.dumps([{
        "measure": "profit_after_tax", "printed_label": "Profit after tax",
        "value_text": "75.00", "page": page,
        "snippet": "Profit after tax 75.00 45.00",
        "unit": "Rs Lakhs", "scale": "in lakhs",
        "period": "Year ended 31-03-2019", "period_kind": "current_year",
        "basis": "standalone", "basis_source": "Standalone Statement of Profit and Loss",
        "segment": "", "entity_scope": "company", "statement": "pnl",
        "period_end_date": "2019-03-31", "period_end_date_reason": "",
        "fiscal_year_end": "03-31", "table_or_text": "table",
    }])


def fake_transport(lane, messages, doc):
    pages = doc.get("pages") or {}
    page = 10 if 10 in pages else sorted(pages)[0]
    return reply(page)


def write_real_pdf(dest):
    pymupdf = pytest.importorskip("pymupdf")
    doc = pymupdf.open()
    page = doc.new_page()
    for i, line in enumerate(PDF_LINES):
        page.insert_text((50, 100 + 30 * i), line)
    doc.save(dest)
    doc.close()


def real_pdf_fetcher(url, dest, timeout_s=120, limit_bytes=None):
    write_real_pdf(dest)
    return Path(dest).stat().st_size


def sized_fetcher(sizes):
    """Fake fetcher writing %-PDF payloads of a per-url byte size."""
    def fetch(url, dest, timeout_s=120, limit_bytes=None):
        n = sizes[url]
        data = b"%PDF-" + b"x" * max(0, n - 5)
        Path(dest).write_bytes(data[:n])
        return Path(dest).stat().st_size
    return fetch


def dir_bytes(d):
    return sum(p.stat().st_size for p in Path(d).glob("*.pdf"))


def store_text_sources(tmp_path, shards_dir):
    row_shards, man_shards = ext.discover_shards(shards_dir)
    out = tmp_path / "store.db"
    ext.build_extract_store(out, row_shards, man_shards, notes="pdf stream test")
    con = sqlite3.connect(out)
    try:
        return con.execute(
            "SELECT doc_id, text_source FROM extracted_rows ORDER BY doc_id").fetchall()
    finally:
        con.close()


# ------------------------------------------------------------------ cache --

def test_cache_cap_respected_and_oldest_evicted(tmp_path):
    docs = [make_doc(f"50001{i}|2019|50001{i}0319") for i in range(5)]
    sizes = {d["pdf_url"]: 400 for d in docs}
    sizes[docs[4]["pdf_url"]] = 1500  # single file larger than the cap
    cache = ember.StreamingPdfCache(
        tmp_path / "cache", max_bytes=1000, fetcher=sized_fetcher(sizes),
        rate_limit_s=0, retries=1)
    for doc in docs[:4]:
        res = cache.ensure(doc)
        assert res["status"] == "downloaded"
        assert cache.bytes_used() <= 1000
        assert dir_bytes(tmp_path / "cache") <= 1000
    # A+B+C would be 1200 > cap: A (oldest unpinned) was evicted.
    assert cache.bytes_used() == 800
    assert cache.present_doc_ids() == {docs[2]["doc_id"], docs[3]["doc_id"]}
    assert cache.stats()["peak_bytes"] <= 1000
    assert cache.stats()["evicted"] >= 1
    # A file that can never fit the cap is rejected, cache unchanged.
    res = cache.ensure(docs[4])
    assert res["status"] == "failed" and "cache cap" in res["error"]
    assert cache.bytes_used() <= 1000
    assert dir_bytes(tmp_path / "cache") <= 1000
    cache.close()


def test_cache_sha_mismatch_rejected(tmp_path):
    good = b"%PDF-1.4 expected-bytes"
    doc = make_doc(pdf_sha256=hashlib.sha256(good).hexdigest())

    def bad_fetcher(url, dest, timeout_s=120, limit_bytes=None):
        Path(dest).write_bytes(b"%PDF-1.4 different-bytes!")
        return Path(dest).stat().st_size

    cache = ember.StreamingPdfCache(
        tmp_path / "cache", max_bytes=10_000, fetcher=bad_fetcher,
        rate_limit_s=0, retries=3)
    res = cache.ensure(doc)
    assert res["status"] == "sha_mismatch"
    assert res["actual_sha256"] != res["expected_sha256"]
    assert list((tmp_path / "cache").glob("*.pdf")) == []  # rejected file gone
    assert cache.bytes_used() == 0
    assert cache.stats()["sha_mismatch"] == 1
    cache.close()

    # And the matching bytes are accepted (verified, not just present).
    def good_fetcher(url, dest, timeout_s=120, limit_bytes=None):
        Path(dest).write_bytes(good)
        return len(good)

    cache2 = ember.StreamingPdfCache(
        tmp_path / "cache2", max_bytes=10_000, fetcher=good_fetcher,
        rate_limit_s=0, retries=1)
    res2 = cache2.ensure(doc)
    assert res2["status"] == "downloaded"
    assert res2["actual_sha256"] == res2["expected_sha256"]
    cache2.close()


def test_cache_retries_transient_failures_with_backoff(tmp_path):
    sleeps = []
    calls = []
    doc = make_doc()

    def flaky(url, dest, timeout_s=120, limit_bytes=None):
        calls.append(url)
        if len(calls) < 3:
            raise RuntimeError("transient boom")
        Path(dest).write_bytes(b"%PDF-1.4 ok")
        return 11

    cache = ember.StreamingPdfCache(
        tmp_path / "cache", max_bytes=10_000, fetcher=flaky, retries=3,
        backoff_s=2.0, rate_limit_s=0, sleeper=sleeps.append)
    res = cache.ensure(doc)
    assert res["status"] == "downloaded"
    assert len(calls) == 3
    assert sleeps == [2.0, 4.0]  # exponential backoff, cache-internal
    cache.close()


def test_cache_rate_limit_spaces_fetch_starts(tmp_path):
    docs = [make_doc(f"50002{i}|2019|50002{i}0319") for i in range(2)]
    sizes = {d["pdf_url"]: 100 for d in docs}
    cache = ember.StreamingPdfCache(
        tmp_path / "cache", max_bytes=10_000, fetcher=sized_fetcher(sizes),
        rate_limit_s=0.05, retries=1)
    t0 = time.monotonic()
    for doc in docs:
        assert cache.ensure(doc)["status"] == "downloaded"
    assert time.monotonic() - t0 >= 0.04
    cache.close()


def test_prefetch_window_k_ahead_and_release_deletes(tmp_path):
    docs = [make_doc(f"50003{i}|2019|50003{i}0319") for i in range(4)]
    sizes = {d["pdf_url"]: 100 for d in docs}
    fetched = []

    def recording(url, dest, timeout_s=120, limit_bytes=None):
        fetched.append(url)
        return sized_fetcher(sizes)(url, dest, timeout_s=timeout_s,
                                     limit_bytes=limit_bytes)

    cache = ember.StreamingPdfCache(
        tmp_path / "cache", max_bytes=100_000, fetcher=recording,
        rate_limit_s=0, retries=1, prefetch_ahead=2)
    cache.start_prefetch(docs)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if cache.present_doc_ids() >= {docs[0]["doc_id"], docs[1]["doc_id"]}:
            break
        time.sleep(0.02)
    # Window K=2: the first two are resident, the third is not fetched yet.
    assert fetched == [docs[0]["pdf_url"], docs[1]["pdf_url"]]
    cache.get(docs[0])  # consuming doc 0 slides the window
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and docs[2]["pdf_url"] not in fetched:
        time.sleep(0.02)
    assert docs[2]["pdf_url"] in fetched
    assert cache.release(docs[0]["doc_id"]) is True
    assert not cache.path_for(docs[0]).exists()
    cache.release_all()
    cache.close()
    assert list((tmp_path / "cache").glob("*.pdf")) == []


# ------------------------------------------------------------------ runner --

def test_runner_deletes_pdf_after_shard_and_marks_pdf_layout(tmp_path):
    docs = [make_doc(f"50004{i}|2019|50004{i}0319", pages={1: "scrambled stored"})
            for i in range(3)]
    cache = ember.StreamingPdfCache(
        tmp_path / "cache", max_bytes=10_000_000, fetcher=real_pdf_fetcher,
        rate_limit_s=0, retries=1)
    stats = ember.run_ember_extraction(
        docs, shards_dir=tmp_path / "shards",
        transports={lane.name: fake_transport for lane in ember.LANES},
        workers=1, per_lane_ceiling=1, extract_run_id="ember-r5-del",
        chunk_docs=1, pdf_cache=cache)
    assert stats["outcomes"] == {"ok": 3}
    assert stats["rows"] == 3
    # Every PDF deleted once its shard was written; cache empty at rest.
    assert list((tmp_path / "cache").glob("*.pdf")) == []
    assert stats["pdf_stream"]["deleted_after_shard"] == 3
    assert stats["pdf_stream"]["fallback_fraction"] == 0
    rows = store_text_sources(tmp_path, tmp_path / "shards")
    assert [src for _doc, src in rows] == [LAYOUT_METHOD] * 3
    assert not (tmp_path / "shards" / "needs_layout_redo.jsonl").exists()


def test_runner_fallback_marked_stored_text_and_redo_list(tmp_path):
    ok_doc = make_doc("500051|2019|5000510319", pages={1: "scrambled"})
    bad_doc = make_doc("500052|2019|5000520319")  # page-10 stored doc

    def fetcher(url, dest, timeout_s=120, limit_bytes=None):
        if "5000510319" in url:
            return real_pdf_fetcher(url, dest)
        raise RuntimeError("network down")

    cache = ember.StreamingPdfCache(
        tmp_path / "cache", max_bytes=10_000_000, fetcher=fetcher,
        rate_limit_s=0, retries=1)
    stats = ember.run_ember_extraction(
        [ok_doc, bad_doc], shards_dir=tmp_path / "shards",
        transports={lane.name: fake_transport for lane in ember.LANES},
        workers=1, per_lane_ceiling=1, extract_run_id="ember-r5-fb",
        chunk_docs=1, pdf_cache=cache)
    assert stats["rows"] == 2
    assert stats["pdf_stream"]["fallback_docs"] == 1
    assert stats["pdf_stream"]["fallback_fraction"] == 0.5
    assert stats["pdf_stream"]["text_source_docs"] == {
        LAYOUT_METHOD: 1, STORED_TEXT_METHOD: 1}
    rows = dict(store_text_sources(tmp_path, tmp_path / "shards"))
    assert rows[ok_doc["doc_id"]] == LAYOUT_METHOD
    assert rows[bad_doc["doc_id"]] == STORED_TEXT_METHOD
    redo = (tmp_path / "shards" / "needs_layout_redo.jsonl").read_text(
        encoding="utf-8")
    entries = [json.loads(line) for line in redo.splitlines()]
    assert [e["doc_id"] for e in entries] == [bad_doc["doc_id"]]
    assert "network down" in entries[0]["reason"]
    assert list((tmp_path / "cache").glob("*.pdf")) == []


def test_runner_sha_mismatch_falls_back_marked(tmp_path):
    doc = make_doc(pdf_sha256=hashlib.sha256(b"%PDF-1.4 expected").hexdigest())

    def wrong_fetcher(url, dest, timeout_s=120, limit_bytes=None):
        Path(dest).write_bytes(b"%PDF-1.4 something-else-entirely")
        return Path(dest).stat().st_size

    cache = ember.StreamingPdfCache(
        tmp_path / "cache", max_bytes=10_000_000, fetcher=wrong_fetcher,
        rate_limit_s=0, retries=1)
    stats = ember.run_ember_extraction(
        [doc], shards_dir=tmp_path / "shards",
        transports={lane.name: fake_transport for lane in ember.LANES},
        workers=1, per_lane_ceiling=1, extract_run_id="ember-r5-sha",
        chunk_docs=1, pdf_cache=cache)
    assert stats["rows"] == 1
    assert stats["pdf_stream"]["sha_mismatch"] == 1
    rows = dict(store_text_sources(tmp_path, tmp_path / "shards"))
    assert rows[doc["doc_id"]] == STORED_TEXT_METHOD
    redo = json.loads(
        (tmp_path / "shards" / "needs_layout_redo.jsonl").read_text(
            encoding="utf-8").splitlines()[0])
    assert redo["doc_id"] == doc["doc_id"]
    assert "sha_mismatch" in redo["reason"]


def test_runner_rebuilds_pages_for_worklist_only_doc(tmp_path):
    # No stored pages at all: the fetched PDF supplies every page.
    doc = make_doc("500061|2010|5000610310", pages={}, page_methods={})
    cache = ember.StreamingPdfCache(
        tmp_path / "cache", max_bytes=10_000_000, fetcher=real_pdf_fetcher,
        rate_limit_s=0, retries=1)
    stats = ember.run_ember_extraction(
        [doc], shards_dir=tmp_path / "shards",
        transports={lane.name: fake_transport for lane in ember.LANES},
        workers=1, per_lane_ceiling=1, extract_run_id="ember-r5-wl",
        pdf_cache=cache)
    assert stats["outcomes"] == {"ok": 1}
    rows = dict(store_text_sources(tmp_path, tmp_path / "shards"))
    assert rows[doc["doc_id"]] == LAYOUT_METHOD


def test_static_layout_dir_missing_pdf_marked_stored(tmp_path):
    doc = make_doc()
    out = ember.layout_rebuilt_doc(doc, tmp_path / "nope")
    assert out["pages"] == doc["pages"]  # stored text kept...
    assert out["page_methods"] == {10: STORED_TEXT_METHOD}  # ...but marked
    assert out["text_source"] == STORED_TEXT_METHOD
    assert out["needs_layout_redo"] is True


# ------------------------------------------------------- dash-nil (check-2) --

def _dash_reply(dash):
    return [{
        "measure": "other_income", "printed_label": "Other income",
        "value_text": dash, "page": 10,
        "snippet": f"Other income {dash} 12.00",
        "unit": "Rs Lakhs", "scale": "in lakhs",
        "period": "Year ended 31-03-2019", "period_kind": "current_year",
        "basis": "standalone", "basis_source": "Standalone Statement of Profit and Loss",
        "segment": "", "entity_scope": "company", "statement": "pnl",
        "period_end_date": "2019-03-31", "period_end_date_reason": "",
        "fiscal_year_end": "03-31", "table_or_text": "table",
    }]


def test_dash_nil_rows_kept_value_none_kind_nil_dash():
    # Orchestrator decision (check-2): a printed dash/nil is kept with
    # value NULL (never 0, never dropped) and value_kind='nil_dash'.
    for dash in ("-", "–", "Nil", "—", "--"):
        text = P_PNL + f"Other income {dash} 12.00\n"
        doc = make_doc(pages={10: text})
        rows, dropped = ext.validate_rows(
            _dash_reply(dash), doc, model_version="t", extract_run_id="r",
            extracted_at="2026-12-11T00:00:00Z")
        assert dropped == {}, (dash, dropped)
        assert len(rows) == 1
        r = rows[0]
        assert r["value"] is None and r["value"] != 0
        assert r["value_kind"] == "nil_dash"
        assert r["value_inr"] is None
        assert ext.is_nil_dash_value(dash)
    # Numeric control keeps its stock/flow kind, and arithmetic flags
    # skip the NULL dash row instead of crashing.
    doc = make_doc(pages={10: P_PNL + "Other income - 12.00\n"})
    rows, dropped = ext.validate_rows(
        _dash_reply("-") + json.loads(reply(10)), doc, model_version="t",
        extract_run_id="r", extracted_at="2026-12-11T00:00:00Z")
    assert dropped == {}
    by_measure = {r["measure"]: r for r in rows}
    assert by_measure["other_income"]["value_kind"] == "nil_dash"
    assert by_measure["profit_after_tax"]["value"] == 75.0
    assert by_measure["profit_after_tax"]["value_kind"] != "nil_dash"
    assert isinstance(ext.apply_arithmetic_flags(rows), int)


def test_dash_nil_row_loads_with_null_value(tmp_path):
    doc = make_doc(pages={10: P_PNL + "Other income - 12.00\n"})

    def transport(lane, messages, d):
        return json.dumps(_dash_reply("-"))

    stats = ember.run_ember_extraction(
        [doc], shards_dir=tmp_path / "shards",
        transports={lane.name: transport for lane in ember.LANES},
        workers=1, per_lane_ceiling=1, extract_run_id="ember-r5-dash")
    assert stats["rows"] == 1
    row_shards, man_shards = ext.discover_shards(tmp_path / "shards")
    out = tmp_path / "dash_store.db"
    ext.build_extract_store(out, row_shards, man_shards, notes="dash test")
    con = sqlite3.connect(out)
    try:
        value, kind = con.execute(
            "SELECT value, value_kind FROM extracted_rows").fetchone()
        assert value is None and kind == "nil_dash"
    finally:
        con.close()


# ------------------------------------------------------------- redo-stored --

def test_redo_stored_text_rereads_in_same_shards_dir(tmp_path):
    doc = make_doc(pages={1: P_PNL})

    def failing(url, dest, timeout_s=120, limit_bytes=None):
        raise RuntimeError("network down")

    shards = tmp_path / "shards"
    cache1 = ember.StreamingPdfCache(
        tmp_path / "cache1", max_bytes=10_000_000, fetcher=failing,
        rate_limit_s=0, retries=1)
    stats1 = ember.run_ember_extraction(
        [doc], shards_dir=shards,
        transports={lane.name: fake_transport for lane in ember.LANES},
        workers=1, per_lane_ceiling=1, extract_run_id="ember-r5-redo1",
        chunk_docs=1, pdf_cache=cache1)
    assert stats1["rows"] == 1
    assert dict(store_text_sources(tmp_path, shards))[doc["doc_id"]] == STORED_TEXT_METHOD

    cache2 = ember.StreamingPdfCache(
        tmp_path / "cache2", max_bytes=10_000_000, fetcher=real_pdf_fetcher,
        rate_limit_s=0, retries=1)
    # Plain rerun: terminal stored-text doc is skipped (old behaviour).
    stats2 = ember.run_ember_extraction(
        [doc], shards_dir=shards,
        transports={lane.name: fake_transport for lane in ember.LANES},
        workers=1, per_lane_ceiling=1, extract_run_id="ember-r5-redo2",
        chunk_docs=1, pdf_cache=cache2)
    assert stats2["docs_processed"] == 0

    cache3 = ember.StreamingPdfCache(
        tmp_path / "cache3", max_bytes=10_000_000, fetcher=real_pdf_fetcher,
        rate_limit_s=0, retries=1)
    # With the flag the same shards dir re-reads it from its PDF; the
    # loader then keeps the pdf_layout row for the identical key.
    stats3 = ember.run_ember_extraction(
        [doc], shards_dir=shards,
        transports={lane.name: fake_transport for lane in ember.LANES},
        workers=1, per_lane_ceiling=1, extract_run_id="ember-r5-redo3",
        chunk_docs=1, pdf_cache=cache3, redo_stored_text=True)
    assert stats3["docs_processed"] == 1
    assert stats3["redo_eligible_docs"] == 1
    assert dict(store_text_sources(tmp_path, shards))[doc["doc_id"]] == LAYOUT_METHOD
