"""Locked tests for the Ember call-transcript reader (concall_ember).

Written to D:/RealityEngine/blueprints/concall_ember/locked_tests.md BEFORE
the reader code (worker brief step 2); LOCKED thereafter (SHA-256 recorded
in the blueprint folder). All tests are offline and model-free: fixtures
live in tmp_path (tiny SQLite corporate_documents, pymupdf PDFs, fake
transports/fetchers/clocks). No test reads reality_engine/data/,
D:/RealityEngine/ stores, the network or any key.
"""
import csv
import hashlib
import json
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from reality_engine.ingestion import ar_extract_ember as ae
from reality_engine.ingestion import ar_extract_vllm as ext
from reality_engine.ingestion import call_extract_ember as cx

pytest.importorskip("pyarrow")
fitz = pytest.importorskip("fitz")

ACCEPT_PYTEST = (
    "python -m pytest reality_engine/tests/test_call_extract_ember.py "
    "reality_engine/tests/test_ar_extract_ember.py "
    "reality_engine/tests/test_ar_extract_vllm.py "
    "reality_engine/tests/test_ar_layout_text.py "
    "reality_engine/tests/test_ar_pdf_stream.py -q")


# ------------------------------------------------------------------ helpers #

def write_assignment(path, rows):
    """rows: list of (isin, priority). Minimal AR-assignment shape."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["doc_id", "scripcode", "year", "file_key", "isin",
                    "symbol", "priority", "assigned_to", "order_index"])
        for i, (isin, prio) in enumerate(rows):
            w.writerow([f"1|2023|f{i}", "1", "2023", f"f{i}", isin, "SYM",
                        prio, "ember", i])


def make_db(path, rows):
    """Tiny corporate_documents. Row keys: id, isin, symbol, bse_dissem_ts,
    publication_date, call_date, source_url, local_file_path, sha256_hash."""
    con = sqlite3.connect(path)
    try:
        con.execute(
            "CREATE TABLE corporate_documents (id INTEGER PRIMARY KEY, isin TEXT,"
            " symbol TEXT, doc_type TEXT, bse_dissem_ts TEXT,"
            " publication_date TEXT, call_date TEXT, source_url TEXT,"
            " local_file_path TEXT, sha256_hash TEXT)")
        for r in rows:
            con.execute(
                "INSERT INTO corporate_documents VALUES (?,?,?,?,?,?,?,?,?,?)",
                (r["id"], r.get("isin") or "", r.get("symbol") or "SYM",
                 "CONCALL_TRANSCRIPT", r.get("bse_dissem_ts") or "",
                 r.get("publication_date") or "", r.get("call_date") or "",
                 r.get("source_url") or "https://example.invalid/x.pdf",
                 r.get("local_file_path") or "", r.get("sha256_hash") or ""))
        con.commit()
    finally:
        con.close()
    return path


def read_csv(path):
    with open(path, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def make_pdf(path, page_texts):
    """One PDF with the given per-page texts (verbatim, case kept)."""
    doc = fitz.open()
    for text in page_texts:
        page = doc.new_page(width=612, height=792)
        page.insert_textbox(fitz.Rect(36, 36, 576, 756), text, fontsize=10)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path)
    doc.close()
    return path


QA_PAGE = (
    "Moderator: Welcome everyone to the earnings call today.\n"
    "Ankit Shah: What happened to margins in the quarter just ended?\n"
    "Sanjiv Puri: Our EBITDA margin was 18.5% in the quarter just ended.\n"
    "Sanjiv Puri: Demand from rural markets remained strong through the "
    "festive season this year.\n")
STMT_OBJ = {
    "kind": "statement", "page": 2, "speaker": "Sanjiv Puri",
    "section": "qa",
    "question_context": "What happened to margins in the quarter just ended?",
    "analyst": "Ankit Shah",
    "statement": "Our EBITDA margin was 18.5% in the quarter just ended.",
    "topic": "margin_cost", "direction": "up", "period_discussed": "",
}
NUM_OBJ = {
    "kind": "number", "page": 2, "speaker": "Sanjiv Puri",
    "label": "EBITDA margin", "value_text": "18.5%", "value": 18.5,
    "unit": "%", "scale": "", "period": "Q2FY24", "basis": "consolidated",
    "segment": "",
    "snippet": "Our EBITDA margin was 18.5% in the quarter just ended.",
}
GUID_OBJ = {
    "kind": "guidance", "page": 2, "speaker": "Sanjiv Puri",
    "metric": "ebitda_margin", "target_period": "FY 26", "low": 15,
    "high": 18, "unit": "%", "direction": "increase", "firmness": "target",
    "quote": "Our EBITDA margin was 18.5% in the quarter just ended.",
}


def make_call_doc(pages=None, doc_id="cc:1", **kw):
    doc = {
        "doc_id": doc_id, "corporate_doc_id": 1, "scripcode": "1",
        "year": "2023", "isin": "INE00000101010", "symbol": "AAA",
        "priority": 0, "band": "A", "source_url": "https://example.invalid/x.pdf",
        "local_file_path": "", "sha256_hash": "", "pdf_sha256": "x" * 64,
        "known_at": "2023-11-11", "known_at_source": "bse_dissem_ts",
        "filed_at": "2023-11-10T16:43:19", "call_date": "",
        "pages": pages if pages is not None else {2: QA_PAGE},
        "page_methods": {}, "text_source": "pdf_text", "part": 1,
    }
    doc.update(kw)
    return doc


def validate(raw, doc):
    return cx.validate_rows(
        raw, doc, model_version="ember-cli", extract_run_id="test-run",
        extracted_at="2026-12-11T00:00:00Z", reader=cx.READER,
        read_gateway="muse-code", read_harness="muse",
        model_name="muse-ember-1.1")


def shard_rows(shards_dir):
    rows, _mans = cx.discover_shards(shards_dir)
    out = []
    import pyarrow.parquet as pq
    for p in rows:
        out.extend(pq.read_table(p).to_pylist())
    return out


def good_call_reply():
    return json.dumps([STMT_OBJ, NUM_OBJ, GUID_OBJ])


# ------------------------------------------------------------ A. worklist #

def test_worklist_known_at_uses_bse_dissem_and_1530_rule(tmp_path):
    db = make_db(tmp_path / "fx.db", [
        {"id": 1, "isin": "INE00000101010", "bse_dissem_ts": "2023-11-10T16:43:19.6"},
        {"id": 2, "isin": "INE00000201020", "bse_dissem_ts": "2023-11-10T10:05:00"},
    ])
    asg = tmp_path / "asg.csv"
    write_assignment(asg, [("INE00000101010", 0), ("INE00000201020", 0)])
    out = tmp_path / "out"
    cx.build_worklist(db, asg, out)
    rows = {r["corporate_doc_id"]: r for r in read_csv(out / "worklist.csv")}
    assert rows["1"]["known_at"] == "2023-11-11"  # after 15:30 IST: next day
    assert rows["2"]["known_at"] == "2023-11-10"
    assert rows["1"]["known_at_source"] == "bse_dissem_ts"
    assert rows["1"]["filed_at"] == "2023-11-10T16:43:19.6"  # raw stamp kept
    assert rows["1"]["doc_id"] == "cc:1"


def test_worklist_excludes_unprovable_time_with_reason(tmp_path):
    db = make_db(tmp_path / "fx.db", [
        {"id": 1, "isin": "INE00000101010", "call_date": "2023-11-09"},
        {"id": 2, "isin": "INE00000201020", "publication_date": "2023-11-10"},
        {"id": 3, "isin": "INE00000301030"},
        {"id": 4, "isin": "INE00000401040", "bse_dissem_ts": "2023-11-10T10:00:00"},
    ])
    asg = tmp_path / "asg.csv"
    write_assignment(asg, [])
    out = tmp_path / "out"
    cx.build_worklist(db, asg, out)
    work = read_csv(out / "worklist.csv")
    excl = {r["corporate_doc_id"]: r for r in read_csv(out / "excluded.csv")}
    assert [r["corporate_doc_id"] for r in work] == ["4"]
    assert set(excl) == {"1", "2", "3"}
    assert all(r["reason"] == "no_bse_dissem_ts" for r in excl.values())
    # call_date is never used as known_at anywhere.
    assert all(r["known_at"] != "2023-11-09" for r in work)
    assert all(r.get("known_at_source") == "bse_dissem_ts" for r in work)


def test_worklist_duplicates_keep_earliest(tmp_path):
    db = make_db(tmp_path / "fx.db", [
        {"id": 1, "isin": "INE00000101010", "bse_dissem_ts": "2023-11-10T10:00:00",
         "sha256_hash": "samehash"},
        {"id": 2, "isin": "INE00000901090", "bse_dissem_ts": "2023-11-12T10:00:00",
         "sha256_hash": "samehash"},
        {"id": 3, "isin": "INE00000201020", "bse_dissem_ts": "2023-11-10T09:00:00"},
        {"id": 4, "isin": "INE00000201020", "bse_dissem_ts": "2023-11-10T15:00:00"},
    ])
    asg = tmp_path / "asg.csv"
    write_assignment(asg, [])
    out = tmp_path / "out"
    cx.build_worklist(db, asg, out)
    work = {r["corporate_doc_id"] for r in read_csv(out / "worklist.csv")}
    excl = {r["corporate_doc_id"]: r["reason"] for r in read_csv(out / "excluded.csv")}
    assert work == {"1", "3"}
    assert excl["2"] == "duplicate_of:1"
    assert excl["4"] == "duplicate_of:3"


def test_worklist_band_order_and_determinism(tmp_path):
    P0, P1, P2 = "INE00000101010", "INE00000201020", "INE00000301030"
    db = make_db(tmp_path / "fx.db", [
        {"id": 1, "isin": P0, "bse_dissem_ts": "2025-03-10T10:00:00"},   # A
        {"id": 2, "isin": P0, "bse_dissem_ts": "2021-03-10T10:00:00"},   # A older
        {"id": 3, "isin": P0, "bse_dissem_ts": "2019-03-10T10:00:00"},   # B
        {"id": 4, "isin": P1, "bse_dissem_ts": "2024-03-10T10:00:00"},   # C
        {"id": 5, "isin": P1, "bse_dissem_ts": "2018-03-10T10:00:00"},   # D
        {"id": 6, "isin": P2, "bse_dissem_ts": "2022-03-10T10:00:00"},   # E
        {"id": 7, "isin": P0, "bse_dissem_ts": "2026-03-10T10:00:00"},   # F
    ])
    asg = tmp_path / "asg.csv"
    write_assignment(asg, [(P0, 0), (P1, 1)])
    out1, out2 = tmp_path / "o1", tmp_path / "o2"
    cx.build_worklist(db, asg, out1)
    cx.build_worklist(db, asg, out2)
    rows = read_csv(out1 / "worklist.csv")
    assert [r["band"] for r in rows] == ["A", "A", "B", "C", "D", "E", "F"]
    assert [r["corporate_doc_id"] for r in rows] == ["1", "2", "3", "4", "5", "6", "7"]
    for name in ("worklist.csv", "excluded.csv"):
        assert (out1 / name).read_bytes() == (out2 / name).read_bytes()


# ------------------------------------------------------------------- B. lanes #

def test_call_runner_uses_ar_lanes_and_no_zen():
    assert [lane.name for lane in ae.LANES] == ["go", "muse-code"]
    for lane in ae.LANES:
        assert not lane.cli_model.startswith("opencode/")
        assert lane.gateway != "opencode-zen"
    assert [l.name for l in ae.resolve_lanes(None)] == ["go", "muse-code"]
    assert set(ae.default_transports()) == {"go", "muse-code"}


def test_lanes_filter(tmp_path):
    doc = make_call_doc()
    calls = []

    def fake(name):
        def _f(lane, messages, d):
            calls.append(name)
            return "[]"
        return _f
    stats = ae.run_ember_extraction(
        [doc], shards_dir=tmp_path / "s1", reader_kind=cx,
        transports={"go": fake("go"), "muse-code": fake("muse-code")},
        workers=1, per_lane_ceiling=1, extract_run_id="lanes-1",
        lanes=["muse-code"], clock=lambda: "2026-12-11T00:00:00Z")
    assert calls == ["muse-code"]
    assert stats["outcomes"] == {"no_rows": 1}
    for bad in ("zen", "opencode", "opencode/muse-ember-1.1", "bogus"):
        with pytest.raises(ValueError):
            ae.resolve_lanes([bad])
    with pytest.raises(SystemExit) as exc:
        ae.main(["--lanes", "zen", "--shards-dir", str(tmp_path / "s2"),
                 "--doc-ids", "cc:1"])
    assert exc.value.code != 0
    with pytest.raises(SystemExit) as exc2:
        cx.main(["--bulk", "--lanes", "bogus", "--shards-dir", str(tmp_path / "s3")])
    assert exc2.value.code != 0


# ------------------------------------------- C. prompt, fingerprint, marker #

def test_prompt_version_and_fingerprint_inputs():
    assert cx.PROMPT_VERSION == "call_extract_v1.2026-12-11"
    base = cx.prompt_fingerprint()
    assert cx.prompt_fingerprint() == base  # stable
    assert cx.prompt_fingerprint(prompt_text=cx.PROMPT_V1,
                                 model_id=cx.DEFAULT_MODEL_ID,
                                 part_cap=cx.PART_CAP_CHARS,
                                 gates_version=cx.GATES_VERSION) == base
    assert cx.prompt_fingerprint(prompt_text=cx.PROMPT_V1 + "\n") != base
    assert cx.prompt_fingerprint(model_id="other-model") != base
    assert cx.prompt_fingerprint(part_cap=100_000) != base
    assert cx.prompt_fingerprint(gates_version="call_gates_v2") != base
    assert cx.PART_CAP_CHARS == 110_000
    assert cx.prompt_fp() == base


def _write_marker(tmp_path, name, counts, recall_num=(9, 10),
                  recall_stmt=(8, 10), verdict="pass", fingerprint=None):
    marker = {
        "doc_type": "concall_transcript",
        "fingerprint": fingerprint or cx.prompt_fingerprint(),
        "prompt_fp": cx.prompt_fp(), "prompt_version": cx.PROMPT_VERSION,
        "model_name": cx.DEFAULT_MODEL_ID, "verdict": verdict,
        "counts_RPWJ": "/".join(str(int(x)) for x in counts),
        "rows_graded": sum(counts), "grader": "grader-x", "author": "",
        "recall_num_found": recall_num[0], "recall_num_total": recall_num[1],
        "recall_stmt_found": recall_stmt[0],
        "recall_stmt_total": recall_stmt[1],
        "graded_at": "2026-12-11T00:00:00Z",
    }
    p = tmp_path / name
    p.write_text(json.dumps(marker), encoding="utf-8")
    return p


def test_bulk_refuses_without_passing_marker(tmp_path):
    doc = make_call_doc()
    calls = []

    def fake(lane, messages, d):
        calls.append(d["doc_id"])
        return "[]"

    def bulk(marker):
        return cx.run_call_extraction(
            [doc], shards_dir=tmp_path / ("s_" + marker.name),
            transports={"muse-code": fake}, marker=marker, lanes=["muse-code"],
            workers=1, per_lane_ceiling=1, extract_run_id="bulk-test",
            clock=lambda: "2026-12-11T00:00:00Z")

    with pytest.raises((ValueError, SystemExit)):
        bulk(tmp_path / "missing.json")
    assert calls == []
    for name, counts, kw in [
            ("badfp.json", (50, 8, 2, 0), {"fingerprint": "0" * 12}),
            ("lowr.json", (41, 17, 2, 0), {}),          # R < 42 of 60
            ("highwj.json", (45, 11, 4, 0), {}),        # W+J = 4 > 3
            ("lownum.json", (50, 8, 2, 0), {"recall_num": (8, 10)}),
            ("lowstmt.json", (50, 8, 2, 0), {"recall_stmt": (7, 10)})]:
        with pytest.raises((ValueError, SystemExit)):
            bulk(_write_marker(tmp_path, name, counts, **kw))
        assert calls == []
    ok = _write_marker(tmp_path, "ok.json", (45, 12, 3, 0))
    stats = bulk(ok)
    assert calls == ["cc:1"]
    assert stats["outcomes"] == {"no_rows": 1}


# ------------------------------------------------------------- D. PDF text #

def test_pdf_pages_keep_case_and_page_numbers(tmp_path):
    pdf = make_pdf(tmp_path / "t.pdf", [
        "Welcome to the call.",
        "Sanjiv Puri: Our EBITDA margin was 18.5%.",
        "Thank you all for joining.",
    ])
    pages = cx.pdf_pages(pdf)
    assert set(pages) == {1, 2, 3}
    assert "Sanjiv Puri: Our EBITDA margin was 18.5%." in pages[2]
    doc, ok, reason = cx.pdf_to_doc(make_call_doc(pages={}), pdf)
    assert ok and reason == ""
    assert doc["text_source"] == "pdf_text"
    assert doc["pages"][2] == pages[2]


def _run_one_pdf(tmp_path, pdf, name):
    """Runner over one doc whose PDF (via a stub cache) is `pdf`."""
    calls = []

    def fake(lane, messages, d):
        calls.append(d["doc_id"])
        return "[]"

    class StubCache:
        prefetch_ahead = 1

        def get(self, doc):
            return {"status": "downloaded", "path": str(pdf), "bytes": 1,
                    "seconds": 0.0, "error": "", "actual_sha256": "",
                    "expected_sha256": ""}

        def start_prefetch(self, docs, ahead=1):
            return None

        def release(self, doc_id):
            return None

        def release_all(self):
            return None

        def close(self):
            return None

        def stats(self):
            return {"enabled": True}
    shards = tmp_path / name
    stats = ae.run_ember_extraction(
        [make_call_doc(pages={})], shards_dir=shards, reader_kind=cx,
        transports={"muse-code": fake}, workers=1, per_lane_ceiling=1,
        extract_run_id="pdf-test", lanes=["muse-code"], pdf_cache=StubCache(),
        clock=lambda: "2026-12-11T00:00:00Z")
    needs = (shards / "needs_text.jsonl").read_text(encoding="utf-8")
    return stats, calls, [json.loads(x) for x in needs.splitlines() if x.strip()]


def test_no_text_layer_and_cover_letter_outcomes(tmp_path):
    img = tmp_path / "img.pdf"
    d = fitz.open()
    page = d.new_page(width=612, height=792)
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 100, 40), False)
    page.insert_image(fitz.Rect(36, 36, 200, 100), pixmap=pix)
    d.save(img)
    d.close()
    stats, calls, needs = _run_one_pdf(tmp_path, img, "s_img")
    assert stats["outcomes"] == {"no_text_layer": 1}
    assert calls == []
    assert any(n["doc_id"] == "cc:1" and n["reason"] == "no_text_layer"
               for n in needs)
    cover = make_pdf(tmp_path / "cover.pdf", ["Dear sir, please see linked file."])
    stats, calls, needs = _run_one_pdf(tmp_path, cover, "s_cover")
    assert stats["outcomes"] == {"skip_cover_letter": 1}
    assert calls == []
    assert any(n["reason"] == "skip_cover_letter" for n in needs)


def test_bse_then_drive_fetch(tmp_path):
    good = make_pdf(tmp_path / "good.pdf", ["Sanjiv Puri: margins improved."])
    good_bytes = good.read_bytes()
    sha = hashlib.sha256(good_bytes).hexdigest()
    doc = make_call_doc(pages={}, symbol="COSMOFIRST", sha256_hash=sha,
                        source_url="https://bse.invalid/AnnPdfOpen.aspx?Pname=x.pdf",
                        local_file_path="C:/elsewhere/COSMOFIRST_transcript.pdf")
    seen = {}

    def bse404(url, dest):
        raise ae.PdfFetchError(f"HTTP 404 fetching {url}", status=404,
                               transient=False)

    def drive_ok(path, dest):
        seen["drive_path"] = path
        Path(dest).write_bytes(good_bytes)
        return len(good_bytes)
    fetcher = cx.CallPdfFetcher(bse_fetcher=bse404, drive_fetcher=drive_ok)
    assert fetcher.drive_path_for(doc) == (
        "gdrive:InfoDiffusion_archive/pdfs/COSMOFIRST/CONCALL_TRANSCRIPT/"
        "COSMOFIRST_transcript.pdf")
    out = fetcher.fetch(doc, tmp_path / "cache")
    assert out.read_bytes() == good_bytes
    assert seen["drive_path"] == fetcher.drive_path_for(doc)
    # BSE bytes with the wrong sha are rejected; Drive bytes are used.
    def bse_bad(url, dest):
        Path(dest).write_bytes(b"not the filed pdf")
        return 17
    fetcher2 = cx.CallPdfFetcher(bse_fetcher=bse_bad, drive_fetcher=drive_ok)
    out2 = fetcher2.fetch(doc, tmp_path / "cache2")
    assert out2.read_bytes() == good_bytes
    # Both failing (or both sha-wrong) gives pdf_unavailable.
    def drive_bad(path, dest):
        Path(dest).write_bytes(b"wrong bytes here")
        return 16
    fetcher3 = cx.CallPdfFetcher(bse_fetcher=bse404, drive_fetcher=drive_bad)
    with pytest.raises(ae.PdfFetchError):
        fetcher3.fetch(doc, tmp_path / "cache3")


def test_long_transcript_split():
    pages = {i: ("word " * 2000) for i in range(1, 27)}  # 10,000 chars/page
    doc = make_call_doc(pages=pages)
    parts = cx.split_parts(doc)
    assert len(parts) == 3
    for part in parts:
        assert part["doc_id"] == "cc:1"
    assert [p["part"] for p in parts] == [1, 2, 3]
    # Part 1 covers pages 1..11 (110,000 chars); parts 2-3 start with the
    # roster pages 1-2 plus one overlap page; content stays within the cap.
    assert sorted(parts[0]["pages"]) == list(range(1, 12))
    assert 1 in parts[1]["pages"] and 2 in parts[1]["pages"]
    assert 11 in parts[1]["pages"]  # overlap page
    assert 1 in parts[2]["pages"] and 2 in parts[2]["pages"]
    for part in parts[1:]:
        roster = {1, 2}
        content = sum(len(t) for n, t in part["pages"].items() if n not in roster)
        assert content <= cx.PART_CAP_CHARS
    # A row returned identically by two parts is stored once.
    rows, _ = validate([NUM_OBJ], make_call_doc(pages={2: QA_PAGE}))
    dup = [dict(rows[0]), dict(rows[0])]
    assert len(cx.dedupe_rows(dup)) == 1


# ------------------------------------------------------------------ E. gates #

def test_statement_verbatim_and_page():
    doc = make_call_doc(pages={1: "Cover page.", 2: QA_PAGE})
    rows, dropped = validate([STMT_OBJ], doc)
    assert dropped == {} and len(rows) == 1
    r = rows[0]
    assert QA_PAGE[r["char_start"]:r["char_end"]] == STMT_OBJ["statement"]
    changed = dict(STMT_OBJ, statement="Our EBITDA margin was 19.5% in the "
                                        "quarter just ended.")
    rows, dropped = validate([changed], doc)
    assert rows == [] and dropped.get("not_verbatim") == 1
    wrong_page = dict(STMT_OBJ, page=1)
    rows, dropped = validate([wrong_page], doc)
    assert rows == [] and dropped.get("wrong_page") == 1
    spaced = dict(STMT_OBJ, statement="Our EBITDA margin was 18.5%  in the\n"
                                      "quarter just ended.")
    rows, dropped = validate([spaced], doc)
    assert len(rows) == 1 and dropped == {}
    lowered = dict(STMT_OBJ, statement="our ebitda margin was 18.5% in the "
                                        "quarter just ended.")
    rows, dropped = validate([lowered], doc)
    assert rows == [] and dropped.get("not_verbatim") == 1


def test_speaker_must_match_last_turn_label():
    rows, dropped = validate([STMT_OBJ], make_call_doc())
    assert dropped == {} and rows[0]["status"] == "verified"
    as_analyst = dict(STMT_OBJ, speaker="Ankit Shah")
    rows, dropped = validate([as_analyst], make_call_doc())
    assert rows == [] and dropped.get("speaker_mismatch") == 1
    as_mgmt = dict(STMT_OBJ, speaker="Management")
    rows, dropped = validate([as_mgmt], make_call_doc())
    assert rows == [] and dropped.get("not_management") == 1
    # Label on the previous page when this page starts mid-answer.
    pages = {
        1: "Moderator: Welcome.\nSanjiv Puri: Our margins improved because "
           "input costs fell sharply this quarter across all plants.",
        2: "Demand from rural markets remained strong through the festive "
           "season this year in every region we serve.",
    }
    obj = dict(STMT_OBJ, page=2, speaker="Sanjiv Puri",
               statement="Demand from rural markets remained strong through "
                         "the festive season this year in every region we serve.",
               question_context="", analyst="")
    rows, dropped = validate([obj], make_call_doc(pages=pages))
    assert dropped == {} and len(rows) == 1
    # No turn labels anywhere: row kept, unverified speaker_unchecked.
    plain = {1: "Demand from rural markets remained strong through the "
                "festive season this year in every region we serve."}
    obj2 = dict(obj, page=1)
    rows, dropped = validate([obj2], make_call_doc(pages=plain))
    assert len(rows) == 1
    assert rows[0]["status"] == "unverified"
    assert rows[0]["status_reason"] == "speaker_unchecked"


def test_junk_and_closed_lists():
    page = (QA_PAGE + "Thank you.\n"
            "Good morning everyone and welcome to the call.\n")
    doc = make_call_doc(pages={2: page})
    for text in ("Thank you.", "Good morning everyone and welcome to the call."):
        rows, dropped = validate([dict(STMT_OBJ, statement=text)], doc)
        assert rows == [] and dropped.get("junk") == 1, text
    for mut in ({"topic": "weather"}, {"section": "intro"},
                {"direction": "sideways"}):
        rows, dropped = validate([dict(STMT_OBJ, **mut)], doc)
        assert rows == [] and dropped.get("off_list") == 1, mut
    rows, dropped = validate([dict(GUID_OBJ, firmness="maybe")], doc)
    assert rows == [] and dropped.get("off_list") == 1
    rows, dropped = validate([dict(GUID_OBJ, metric="other")], doc)
    assert rows == [] and dropped.get("off_list") == 1
    rows, dropped = validate(
        [dict(GUID_OBJ, metric="NEW:order inflow from exports")], doc)
    assert dropped == {} and len(rows) == 1


def test_number_rows_are_unverified_and_checked():
    doc = make_call_doc()
    rows, dropped = validate([NUM_OBJ], doc)
    assert dropped == {} and len(rows) == 1
    r = rows[0]
    assert r["status"] == "unverified" and "R-0015" in r["status_reason"]
    assert r["value"] == 18.5
    bad_snippet = dict(NUM_OBJ, snippet="Our EBITDA margin was strong.")
    rows, dropped = validate([bad_snippet], doc)
    assert rows == [] and dropped.get("bad_number") == 1
    disagree = dict(NUM_OBJ, value=19.5)
    rows, dropped = validate([disagree], doc)
    assert rows == [] and dropped.get("bad_number") == 1
    page = ("Sanjiv Puri: Revenue was Rs. 1,240 crores in the quarter "
            "just ended this year.\n")
    doc2 = make_call_doc(pages={1: page})
    inr = {"kind": "number", "page": 1, "speaker": "Sanjiv Puri",
           "label": "Revenue", "value_text": "Rs. 1,240 crores",
           "value": 1240, "unit": "INR", "scale": "crore", "period": "",
           "basis": "", "segment": "",
           "snippet": "Revenue was Rs. 1,240 crores in the quarter just "
                      "ended this year."}
    rows, dropped = validate([inr], doc2)
    assert dropped == {} and len(rows) == 1
    assert rows[0]["value_inr"] == 12_400_000_000
    # Even when the model claims verified, numbers stay unverified (R-0015).
    rows, dropped = validate([dict(NUM_OBJ, status="verified")], doc)
    assert rows[0]["status"] == "unverified"
    assert "R-0015" in rows[0]["status_reason"]


def test_guidance_rows():
    doc = make_call_doc()
    rows, dropped = validate([dict(GUID_OBJ, low=20, high=18)], doc)
    assert rows == [] and dropped.get("bad_guidance") == 1
    rows, dropped = validate([dict(GUID_OBJ, target_period="")], doc)
    assert rows == [] and dropped.get("bad_guidance") == 1
    obj = dict(GUID_OBJ, revision_of="cc:999|ebitda_margin|FY25")
    rows, dropped = validate([obj], doc)
    assert dropped == {} and len(rows) == 1
    r = rows[0]
    assert r["status"] == "unverified" and "R-0015" in r["status_reason"]
    assert r["revision_key"] == "INE00000101010|ebitda_margin|FY26"
    assert not r.get("revision_of")  # model field ignored; loader links


def test_model_cannot_set_time_or_status():
    obj = dict(STMT_OBJ, known_at="1999-01-01", status="verified",
               confidence=0.01, read_model="evil/model")
    rows, dropped = validate([obj], make_call_doc())
    assert dropped == {} and len(rows) == 1
    r = rows[0]
    assert r["known_at"] == "2023-11-11"          # script value from the doc
    assert r["known_at_source"] == "bse_dissem_ts"
    assert r["read_model"] == "muse-code/muse-ember-1.1"
    assert r["status"] == "verified"              # gated statement, script-set
    assert "confidence" not in r


# ------------------------------------------------------- F. provenance rows #

def test_every_row_carries_provenance_and_time(tmp_path):
    calls = []

    def fake(lane, messages, d):
        calls.append(lane.name)
        return good_call_reply()
    stats = ae.run_ember_extraction(
        [make_call_doc()], shards_dir=tmp_path / "s", reader_kind=cx,
        transports={"muse-code": fake}, workers=1, per_lane_ceiling=1,
        extract_run_id="prov-1", lanes=["muse-code"],
        clock=lambda: "2026-12-11T00:00:00Z")
    assert calls == ["muse-code"]
    assert stats["outcomes"] == {"ok": 1}
    rows = shard_rows(tmp_path / "s")
    assert len(rows) == 3
    for r in rows:
        assert r["reader"] == "call-extract-ember"
        assert r["read_model"] == "muse-code/muse-ember-1.1"
        for f in ("read_gateway", "read_harness", "model_name",
                  "prompt_version", "prompt_fp", "read_at", "extracted_at",
                  "extract_run_id", "known_at", "known_at_source", "doc_id",
                  "isin", "symbol", "page", "text_source", "record_type",
                  "status"):
            assert r[f] not in (None, ""), (f, r)


# ------------------------------------------------------------- G. runner #

AR_PNL = ("Standalone Statement of Profit and Loss for the year ended "
          "31-03-2019\n(Rs in Lakhs)\nYear ended 31-03-2019 "
          "Year ended 31-03-2018\nRevenue from operations 1,234.56 987.65\n"
          "Profit after tax 75.00 45.00\n")


def make_ar_doc():
    return {
        "doc_id": "500001|2019|5000010319", "scripcode": "500001",
        "year": "2019", "file_key": "5000010319", "isin": "INE500001A01010",
        "symbol": "AAA", "published_date": "2019-07-01",
        "published_at": "2019-07-01T10:15:00",
        "pdf_url": "https://example.invalid/x.pdf", "priority": 1,
        "pages": {10: AR_PNL}, "page_methods": {10: "text_layer"},
    }


def ar_good_reply():
    return json.dumps([{
        "measure": "profit_after_tax", "printed_label": "Profit after tax",
        "value_text": "75.00", "page": 10,
        "snippet": "Profit after tax 75.00 45.00", "unit": "Rs Lakhs",
        "scale": "in lakhs", "period": "Year ended 31-03-2019",
        "period_kind": "current_year", "basis": "standalone",
        "basis_source": "Standalone Statement of Profit and Loss",
        "segment": "", "entity_scope": "company", "statement": "pnl",
        "period_end_date": "2019-03-31", "period_end_date_reason": "",
        "fiscal_year_end": "03-31", "table_or_text": "table"}])


def test_reader_kind_injection_leaves_ar_default(tmp_path):
    clock = lambda: "2026-12-10T00:00:00Z"  # noqa: E731 - same fake clock
    outs = {}
    for name, kind in (("none", None), ("ext", ext)):
        shards = tmp_path / name
        stats = ae.run_ember_extraction(
            [make_ar_doc()], shards_dir=shards, reader_kind=kind,
            transports={n: (lambda lane, m, d: ar_good_reply())
                        for n in ("go", "muse-code")},
            workers=1, per_lane_ceiling=2, extract_run_id="g1",
            clock=clock)
        assert stats["outcomes"] == {"ok": 1}
        rows_p, mans_p = ext.discover_shards(shards)
        import pyarrow.parquet as pq
        outs[name] = ([pq.read_table(p).to_pylist() for p in rows_p],
                      [pq.read_table(p).to_pylist() for p in mans_p])
    assert outs["none"] == outs["ext"]
    # The call reader writes call shards with its own columns.
    shards = tmp_path / "call"
    ae.run_ember_extraction(
        [make_call_doc()], shards_dir=shards, reader_kind=cx,
        transports={"muse-code": (lambda lane, m, d: good_call_reply())},
        workers=1, per_lane_ceiling=1, extract_run_id="g1c",
        lanes=["muse-code"], clock=clock)
    rows = shard_rows(shards)
    assert rows and all(r["reader"] == "call-extract-ember" for r in rows)
    assert "statement" in rows[0] and "measure" not in rows[0]


def test_resume_skips_terminal_docs(tmp_path):
    docs = [make_call_doc(doc_id=f"cc:{i}", corporate_doc_id=i)
            for i in (1, 2, 3)]
    shards = tmp_path / "s"

    def first(lane, messages, d):
        if d["doc_id"] == "cc:2":
            return "not json at all"
        if d["doc_id"] == "cc:3":
            raise RuntimeError("boom")
        return good_call_reply()
    stats = ae.run_ember_extraction(
        docs, shards_dir=shards, reader_kind=cx,
        transports={"muse-code": first}, workers=1, per_lane_ceiling=1,
        extract_run_id="resume-1", lanes=["muse-code"],
        clock=lambda: "2026-12-11T00:00:00Z")
    assert stats["outcomes"] == {"ok": 1, "parse_error": 1, "model_error": 1}
    calls = []

    def second(lane, messages, d):
        calls.append(d["doc_id"])
        return good_call_reply()
    stats2 = ae.run_ember_extraction(
        docs, shards_dir=shards, reader_kind=cx,
        transports={"muse-code": second}, workers=1, per_lane_ceiling=1,
        extract_run_id="resume-2", lanes=["muse-code"],
        clock=lambda: "2026-12-11T01:00:00Z")
    assert sorted(calls) == ["cc:2", "cc:3"]  # only retryable outcomes rerun
    assert stats2["docs_processed"] == 2
    assert stats2["docs_skipped_done"] == 1


def test_stop_file(tmp_path):
    docs = [make_call_doc(doc_id=f"cc:{i}", corporate_doc_id=i)
            for i in range(1, 11)]
    stop = tmp_path / "STOP"
    lock = threading.Lock()
    started = []

    def fake(lane, messages, d):
        with lock:
            started.append(d["doc_id"])
            n = len(started)
        if n == 2:
            stop.write_text("stop please\n", encoding="utf-8")
        time.sleep(0.15)
        return "[]"
    stats = ae.run_ember_extraction(
        docs, shards_dir=tmp_path / "s", reader_kind=cx,
        transports={"muse-code": fake}, workers=2, per_lane_ceiling=2,
        extract_run_id="stop-1", lanes=["muse-code"], stop_file=stop,
        clock=lambda: "2026-12-11T00:00:00Z")
    assert len(started) == 2             # no new doc starts after the file
    assert stats["docs_processed"] == 2  # in-flight docs finish and flush
    assert stats["stopped"] is True
    mans = cx.read_manifest_rows(tmp_path / "s")
    assert len(mans) == 2


def test_slots_limit_concurrency(tmp_path):
    docs = [make_call_doc(doc_id=f"cc:{i}", corporate_doc_id=i)
            for i in range(1, 9)]
    lock = threading.Lock()
    state = {"now": 0, "peak": 0}

    def fake(lane, messages, d):
        with lock:
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
        try:
            time.sleep(0.05)
            return "[]"
        finally:
            with lock:
                state["now"] -= 1
    stats = ae.run_ember_extraction(
        docs, shards_dir=tmp_path / "s", reader_kind=cx,
        transports={"muse-code": fake}, workers=6, per_lane_ceiling=6,
        extract_run_id="slots-1", lanes=["muse-code"],
        slots=threading.Semaphore(2),
        clock=lambda: "2026-12-11T00:00:00Z")
    assert state["peak"] <= 2
    assert stats["docs_processed"] == 8


def test_shards_dir_guard(tmp_path, monkeypatch):
    calls = []

    def fake(lane, messages, d):
        calls.append(1)
        return "[]"
    data_shards = Path("reality_engine/data/call_test_shards")
    with pytest.raises(ValueError):
        ae.run_ember_extraction(
            [make_call_doc()], shards_dir=data_shards, reader_kind=cx,
            transports={"muse-code": fake}, workers=1, per_lane_ceiling=1,
            extract_run_id="guard-1", lanes=["muse-code"])
    assert calls == []
    # A path listed in a fixture stores.json is refused too.
    listed = tmp_path / "listed_shards"
    stores = tmp_path / "stores.json"
    stores.write_text(json.dumps(
        {"stores": [{"name": "fixture", "path": str(listed)}]}),
        encoding="utf-8")
    monkeypatch.setenv("REALITY_STORES_JSON", str(stores))
    with pytest.raises(ValueError):
        ae.run_ember_extraction(
            [make_call_doc()], shards_dir=listed, reader_kind=cx,
            transports={"muse-code": fake}, workers=1, per_lane_ceiling=1,
            extract_run_id="guard-2", lanes=["muse-code"])
    assert calls == []


# ------------------------------------------------------- H. lane-share watcher #

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)


def _ar_log(path, n, hours_ago=1.0):
    path.parent.mkdir(parents=True, exist_ok=True)
    t = NOW - timedelta(hours=hours_ago)
    with open(path, "w", encoding="utf-8") as fh:
        for i in range(n):
            ts = t + timedelta(seconds=i)
            fh.write(json.dumps({
                "doc_id": f"ar:{i}", "outcome": "ok", "lane": "muse-code",
                "logged_at": ts.strftime("%Y-%m-%dT%H:%M:%SZ")}) + "\n")


def _mans_shards(path, manifests):
    cx.write_shard_pair([], manifests, path, 1)


def _man(doc_id, outcome="ok", rows_extracted=10, rows_dropped=0,
         speaker_unchecked=0, when=None):
    dropped = {}
    if speaker_unchecked:
        dropped["speaker_unchecked_rows"] = speaker_unchecked
    return {
        "doc_id": doc_id, "scripcode": "1", "year": "2023", "isin": "INE1",
        "symbol": "AAA", "priority": 0, "outcome": outcome,
        "rows_extracted": rows_extracted, "rows_dropped": rows_dropped,
        "drop_reasons": json.dumps(dropped), "pages_total": 10,
        "pages_selected": 10, "prompt_chars": 100, "completion_chars": 10,
        "arithmetic_flags": 0, "extract_run_id": "w",
        "extracted_at": (when or NOW).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "model_name": "muse-ember-1.1", "model_version": "ember-cli",
        "prompt_version": cx.PROMPT_VERSION, "prompt_fp": cx.prompt_fp(),
        "notebook_version": "", "error": ""}


def _tick(tmp_path, ar_n, mans, limiter, state=None, now=None,
          hours_ago=1.0):
    now = now or NOW
    ar_log = tmp_path / "ar_log.jsonl"
    _ar_log(ar_log, ar_n, hours_ago=hours_ago)
    # Re-anchor the fake log to the tick's clock.
    t = now - timedelta(hours=hours_ago)
    with open(ar_log, "w", encoding="utf-8") as fh:
        for i in range(ar_n):
            ts = t + timedelta(seconds=i)
            fh.write(json.dumps({
                "doc_id": f"ar:{i}", "outcome": "ok", "lane": "muse-code",
                "logged_at": ts.strftime("%Y-%m-%dT%H:%M:%SZ")}) + "\n")
    shards = tmp_path / "shards"
    shards.mkdir(parents=True, exist_ok=True)
    if mans:
        _mans_shards(shards, mans)
    stop = tmp_path / "STOP"
    share = tmp_path / "lane_share.jsonl"
    action = cx.watcher_tick(
        ar_log_path=ar_log, shards_dir=shards, limiter=limiter,
        state=state if state is not None else {}, now=now or NOW,
        stop_file=stop, lane_share_path=share,
        max_workers=limiter.max_workers)
    lines = [json.loads(x) for x in
             share.read_text(encoding="utf-8").splitlines() if x.strip()]
    return action, stop, lines


def test_watcher_throttles_on_ar_drop(tmp_path):
    lim = cx.SlotLimiter(4, 6)
    action, stop, lines = _tick(tmp_path / "c1", 230, [], lim)
    assert action == "throttle"
    assert lim.limit == 2
    assert lines[-1]["action"] == "throttle" and lines[-1]["ar_docs_2h"] == 230
    assert not stop.exists()
    # Second consecutive breach while at 1 slot writes the stop file.
    lim2 = cx.SlotLimiter(2, 6)
    state = {}
    _tick(tmp_path / "c2", 230, [], lim2, state=state)
    assert lim2.limit == 1
    action, stop, lines = _tick(tmp_path / "c2", 230, [], lim2, state=state,
                                now=NOW + timedelta(minutes=15))
    assert action == "stop:ar_starved"
    assert stop.exists() and "ar_starved" in stop.read_text(encoding="utf-8")
    assert lines[-1]["action"] == "stop:ar_starved"


def test_watcher_grows_only_with_headroom(tmp_path):
    mans = [_man(f"cc:{i}") for i in range(49)] + [_man("cc:x", outcome="model_error")]
    lim = cx.SlotLimiter(3, 6)
    state = {}
    action, _, _ = _tick(tmp_path / "c1", 300, mans, lim, state=state)
    assert action == "grow" and lim.limit == 4  # 2% lane errors over 50
    action, _, _ = _tick(tmp_path / "c1", 300, mans, lim, state=state,
                         now=NOW + timedelta(hours=1))
    assert action == "hold" and lim.limit == 4  # no second add inside 2 h
    action, _, _ = _tick(tmp_path / "c1", 300, mans, lim, state=state,
                         now=NOW + timedelta(hours=2, minutes=1))
    assert action == "grow" and lim.limit == 5
    lim_max = cx.SlotLimiter(6, 6)
    action, _, _ = _tick(tmp_path / "c2", 300, mans, lim_max)
    assert action == "hold" and lim_max.limit == 6  # never above max
    bad = [_man(f"cc:{i}") for i in range(45)] + [
        _man(f"cc:e{i}", outcome="model_error") for i in range(5)]
    lim3 = cx.SlotLimiter(3, 6)
    action, _, _ = _tick(tmp_path / "c3", 300, bad, lim3)
    assert action == "hold" and lim3.limit == 3  # 10% lane errors: no add


def test_watcher_holds_on_stale_ar_log(tmp_path):
    lim = cx.SlotLimiter(3, 6)
    action, stop, lines = _tick(tmp_path / "c1", 300, [], lim, hours_ago=3.0)
    assert action == "ar_log_stale"
    assert lim.limit == 3 and not stop.exists()
    assert lines[-1]["action"] == "ar_log_stale"


def test_watcher_quality_trips(tmp_path):
    def case(name, mans, reason):
        lim = cx.SlotLimiter(3, 6)
        action, stop, lines = _tick(tmp_path / name, 300, mans, lim)
        assert action == f"stop:{reason}", (name, action)
        assert stop.exists() and reason in stop.read_text(encoding="utf-8")
        assert lines[-1]["action"] == f"stop:{reason}"
    case("parse", [_man(f"cc:{i}", outcome="parse_error" if i < 6 else "ok")
                   for i in range(100)], "parse_error")          # 6% > 5%
    case("model", [_man(f"cc:{i}", outcome="model_error" if i < 11 else "ok")
                   for i in range(100)], "model_error")          # 11% > 10%
    case("drops", [_man(f"cc:{i}", rows_extracted=5, rows_dropped=5)
                   for i in range(60)], "gate_drops")            # 50% of emitted
    case("pdf", [_man(f"cc:{i}", outcome="pdf_unavailable" if i < 26 else "ok")
                 for i in range(100)], "pdf_unavailable")        # 26% > 25%
    case("speaker", [_man(f"cc:{i}", speaker_unchecked=2 if i < 16 else 0)
                     for i in range(100)], "speaker_unchecked")  # 16% > 15%
    # Under every bar: nothing is written.
    lim = cx.SlotLimiter(3, 6)
    mans = [_man(f"cc:{i}", outcome="parse_error" if i < 2 else "ok",
                 rows_extracted=9, rows_dropped=1) for i in range(100)]
    action, stop, _ = _tick(tmp_path / "ok", 300, mans, lim)
    assert not stop.exists() and not action.startswith("stop:")
    # Fewer than 30 docs: the bars do not apply yet.
    lim = cx.SlotLimiter(3, 6)
    mans = [_man(f"cc:{i}", outcome="parse_error") for i in range(20)]
    action, stop, _ = _tick(tmp_path / "few", 300, mans, lim)
    assert not stop.exists() and not action.startswith("stop:")


# ------------------------------------------------- I. trial, pack, loader #

def _worklist_rows():
    rows = []
    for i in range(17):
        rows.append({"doc_id": f"cc:a{i}", "isin": f"INEA{i:08d}01010",
                     "band": "A", "year": 2021 + (i % 5)})
    for i in range(5):
        rows.append({"doc_id": f"cc:b{i}", "isin": f"INEB{i:08d}01010",
                     "band": "B", "year": 2016 + i})
    rows.append({"doc_id": "cc:a0dup", "isin": rows[0]["isin"],
                 "band": "A", "year": 2024})
    rows.append({"doc_id": "cc:c0", "isin": "INEC0000001010",
                 "band": "C", "year": 2023})
    return rows


def test_trial_picker():
    rows = _worklist_rows()
    picked = cx.pick_trial_docs(rows, seed=326, n=20)
    assert len(picked) == 20
    assert len({r["isin"] for r in picked}) == 20
    assert sum(1 for r in picked if int(r["year"]) <= 2020) >= 3
    assert {r["band"] for r in picked} <= {"A", "B"}
    again = cx.pick_trial_docs(rows, seed=326, n=20)
    assert [r["doc_id"] for r in picked] == [r["doc_id"] for r in again]


def _pack_fixture(tmp_path, n_docs=40):
    shards = tmp_path / "shards"
    rows = []
    for d in range(n_docs):
        doc = make_call_doc(doc_id=f"cc:{d}", corporate_doc_id=d + 1,
                            isin=f"INE{d:09d}010")
        for obj in (STMT_OBJ, NUM_OBJ, GUID_OBJ):
            r, dropped = validate([obj], doc)
            assert dropped == {}
            rows.extend(r)
    cx.write_shard_pair(rows, [_man(f"cc:{d}") for d in range(n_docs)],
                        shards, 1)
    pages_dir = shards / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
    for d in range(n_docs):
        (pages_dir / f"cc_{d}.json").write_text(
            json.dumps({"2": QA_PAGE}), encoding="utf-8")
    return shards


def test_grade_pack_mix(tmp_path):
    shards = _pack_fixture(tmp_path)
    meta = cx.build_grade_pack(shards, tmp_path / "pack", seed=326)
    lines = [json.loads(x) for x in
             (tmp_path / "pack" / "grade_pack.jsonl").read_text(
                 encoding="utf-8").splitlines() if x.strip()]
    from collections import Counter
    kinds = Counter(x["record_type"] for x in lines)
    assert kinds == {"statement": 30, "number": 20, "guidance": 10}
    per_doc_kind = Counter((x["row"]["doc_id"], x["record_type"]) for x in lines)
    assert max(per_doc_kind.values()) <= 2
    assert all(x["page_text"] == QA_PAGE for x in lines)
    assert meta["seed"] == 326 and meta["shortfall"] == {}
    # Deterministic: same seed, byte-identical pack.
    cx.build_grade_pack(shards, tmp_path / "pack2", seed=326)
    assert (tmp_path / "pack" / "grade_pack.jsonl").read_bytes() == (
        tmp_path / "pack2" / "grade_pack.jsonl").read_bytes()
    # Too few of a kind: the pack says so instead of padding.
    few = tmp_path / "few"
    cx.write_shard_pair([], [_man("cc:1")], few, 1)
    meta2 = cx.build_grade_pack(few, tmp_path / "pack3", seed=326)
    assert meta2["selected"]["total"] == 0
    assert meta2["shortfall"]["statement"] and meta2["shortfall"]["guidance"]


def test_loader_writes_new_store_only(tmp_path):
    shards = _pack_fixture(tmp_path)
    out = tmp_path / "call_reads.db"
    stats = cx.load_call_store(shards, out)
    assert stats["call_statement"] == 40
    assert stats["call_number"] == 40
    assert stats["call_guidance"] == 40
    con = sqlite3.connect(out)
    try:
        tables = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"call_statement", "call_number", "call_guidance", "call_doc",
                "build_run"} <= tables
        for t in ("call_statement", "call_number", "call_guidance"):
            assert con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] == 40
            assert con.execute(
                f"SELECT COUNT(*) FROM {t} WHERE known_at='' OR known_at IS NULL"
            ).fetchone()[0] == 0
        assert con.execute("SELECT COUNT(*) FROM call_doc").fetchone()[0] == 40
        assert con.execute("SELECT COUNT(*) FROM build_run").fetchone()[0] == 1
    finally:
        con.close()
    # Existing target: refused without writing (function and CLI alike).
    before = out.read_bytes()
    with pytest.raises((ValueError, FileExistsError)):
        cx.load_call_store(shards, out)
    assert out.read_bytes() == before
    rc = cx.main(["--load", "--shards-dir", str(shards), "--out", str(out)])
    assert rc != 0
    assert out.read_bytes() == before


def test_loader_links_guidance_revisions(tmp_path):
    # Two FY26 ebitda_margin guidances for one ISIN, later known_at revises.
    rows = []
    for i, (cid, known) in enumerate((("cc:1", "2025-11-11"),
                                       ("cc:2", "2026-02-11"))):
        doc = make_call_doc(doc_id=cid, corporate_doc_id=i + 1,
                            isin="INE00000101010", known_at=known)
        r, dropped = validate([GUID_OBJ], doc)
        assert dropped == {}
        rows.extend(r)
    shards = tmp_path / "shards"
    cx.write_shard_pair(rows, [_man("cc:1"), _man("cc:2")], shards, 1)
    out = tmp_path / "loads.db"
    cx.load_call_store(shards, out)
    con = sqlite3.connect(out)
    try:
        got = con.execute(
            "SELECT id, known_at, revision_of FROM call_guidance"
            " ORDER BY known_at").fetchall()
        assert len(got) == 2
        assert got[0][2] in (None, "")
        assert got[1][2] == got[0][0]  # later row points at the earlier one
    finally:
        con.close()
