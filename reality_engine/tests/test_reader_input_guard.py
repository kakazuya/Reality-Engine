"""Red-first tests for empty/marker-only/blank-picture input refusal across active readers."""
from __future__ import annotations

import base64
import json
import sqlite3
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from reality_engine import reader_input_guard as guard


def _make_png(rgb: tuple[int, int, int], *, mark: bool = False) -> bytes:
    """Create a tiny solid PNG (optionally with one dark pixel mark) using pymupdf."""
    import pymupdf

    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 20, 20), False)
    pix.clear_with(rgb[0])
    if rgb != (rgb[0], rgb[0], rgb[0]):
        pix.set_rect(pix.irect, rgb)
    if mark:
        pix.set_pixel(10, 10, (0, 0, 0) if rgb[0] > 128 else (255, 255, 255))
    return pix.tobytes("png")


def _make_pdf_bytes(*, blank: bool = True, text: str = "") -> bytes:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page(width=200, height=200)
    if not blank and text:
        page.insert_text((20, 40), text, fontsize=12)
    data = doc.tobytes()
    doc.close()
    return data


def _boom(*_a, **_kw):
    raise AssertionError("gateway must not be called on empty input")


# ------------------------------------------------------------------ shared helper
@pytest.mark.parametrize(
    "text",
    [
        "",
        None,
        "   \n\t\r\n  ",
        "=== PAGE 1 ===\n=== PAGE 2 ===\n",
        "=== PAGE 5 (CONTEXT ONLY: emit nothing from this page) ===\nLots of words on the previous page.\n=== PAGE 6 ===\n   \n",
        "--- PAGE 3 ---\nPage 3 of 20\n",
        "[Page 4]\n[Metadata: foo=bar]\n---\n",
        "Confidential",
        "Thank you",
    ],
)
def test_helper_refuses_empty_and_marker_only(text):
    ok, state = guard.check_text_input(text)
    assert not ok
    assert state == guard.NO_TEXT_STATE


@pytest.mark.parametrize(
    "text",
    [
        "1,234.5",
        "42%",
        "₹450",
        "12",
        "=== PAGE 7 ===\n1,234.5\n",
        "Q1 100\nQ2 120",
        "FY25 10\nFY26 12",
        "Revenue rose strongly.",
        "वित्तीय वर्ष की आय",
    ],
)
def test_helper_allows_number_short_table_and_real_words(text):
    ok, state = guard.check_text_input(text)
    assert ok
    assert state is None


def test_helper_prompt_marker_extracts_body():
    prompt = "You are a reader.\nIgnore headers and extract JSON.\nTRANSCRIPT:\n=== PAGE 1 ===\n   \n"
    ok, state = guard.check_prompt_input(prompt)
    assert not ok and state == guard.NO_TEXT_STATE

    ok2, state2 = guard.check_prompt_input("Instructions here.\nTEXT:\n=== PAGE 2 ===\n420.5\n")
    assert ok2 and state2 is None


def test_helper_blank_picture_check():
    white = _make_png((255, 255, 255), mark=False)
    ok, state = guard.check_image_input(white)
    assert not ok and state == guard.BLANK_IMAGE_STATE

    marked = _make_png((255, 255, 255), mark=True)
    ok2, state2 = guard.check_image_input(marked)
    assert ok2 and state2 is None

    ok3, state3 = guard.check_image_input(b"")
    assert not ok3 and state3 == guard.BLANK_IMAGE_STATE


# ------------------------------------------------------------------ annual report readers
def test_ar_queue_refuses_empty_prompt_without_calling_gateway(tmp_path, monkeypatch):
    from reality_engine.scripts import ar_queue as aq

    prompt = tmp_path / "0001.prompt.txt"
    prompt.write_text("Long instructions.\nTEXT:\n=== PAGE 1 ===\n\nPage 1 of 10\n", encoding="utf-8")

    import requests
    import subprocess

    monkeypatch.setattr(subprocess, "run", _boom)
    monkeypatch.setattr(requests, "post", _boom)

    out, rc, err = aq.read_piece("opencode", "m", prompt)
    assert out == "" and err == guard.NO_TEXT_STATE

    out2, rc2, err2 = aq.read_piece_kilo("m", prompt)
    assert out2 == "" and err2 == guard.NO_TEXT_STATE

    out3, rc3, err3 = aq.read_piece_gemini("m", prompt, "GEMINI_API_KEY")
    assert out3 == "" and err3 == guard.NO_TEXT_STATE


def test_ingest_annual_reports_refuses_empty_prompt_without_calling_gateway():
    from reality_engine.scripts import ingest_annual_reports as ar

    fake_http = SimpleNamespace(post=_boom)
    r = {"kind": "chat", "protocol": "chat", "url": "https://example.invalid", "model": "m", "key": "k"}
    with pytest.raises(guard.EmptyInputError) as exc:
        ar.call(r, "Instructions.\nTEXT:\n=== PAGE 4 ===\n   \n", fake_http)
    assert exc.value.state == guard.NO_TEXT_STATE


# ------------------------------------------------------------------ call readers
def test_concall_pilot_refuses_empty_transcript_without_calling_gateway(monkeypatch):
    from reality_engine.scripts import ar_queue as aq
    from reality_engine.scripts import concall_pilot as cp

    import requests

    monkeypatch.setattr(requests, "post", _boom)
    monkeypatch.setattr(aq, "opencode_exe", _boom)

    empty_prompt = "Extract guidance from this transcript.\nTRANSCRIPT:\n=== PAGE 1 ===\n   \n"
    for fn in (cp.call_go, cp.call_google, cp.call_zen):
        with pytest.raises(guard.EmptyInputError) as exc:
            fn("m", empty_prompt, "k")
        assert exc.value.state == guard.NO_TEXT_STATE


def test_concall_deepseek_records_no_text_state_without_calling_gateway(tmp_path, monkeypatch):
    from reality_engine.scripts import concall_deepseek as cd

    db = tmp_path / "cc.db"
    con = sqlite3.connect(db)
    con.executescript(cd.DDL)
    con.close()

    monkeypatch.setattr(cd, "text_of", lambda _p: "=== PAGE 1 ===\nPage 1 of 5\n  \n")
    monkeypatch.setattr(cd, "call_go", _boom)

    item = ((101, "INE000A01001", "ACME", "2026-01-10T10:00:00", "fake.pdf", "sha"), False, 0)
    st = cd.work(item, ["OPENCODE_GO_API_KEY_2"], db)
    assert st == "skip_no_text"

    con = sqlite3.connect(db)
    row = con.execute("SELECT status, error FROM cc_docs WHERE doc_id=101").fetchone()
    con.close()
    assert row == ("skip_no_text", guard.NO_TEXT_STATE)


# ------------------------------------------------------------------ deck readers
def test_extract_deck_figures_skips_blank_image_without_calling_gateway():
    from reality_engine.scripts import extract_deck_figures as x

    blank_b64 = base64.b64encode(_make_png((255, 255, 255), mark=False)).decode("ascii")
    client = SimpleNamespace(read=_boom)
    task = {"symbol": "ACME", "text": "   ", "truth": set()}
    res = x.process(task, blank_b64, client, use_second=False)
    assert res["status"] == guard.NO_TEXT_STATE
    assert res["n_facts"] == 0
    assert res["readings"] == {}


# ------------------------------------------------------------------ observations (deck, AR, call)
def test_observations_process_window_refuses_empty_transcript_without_calling_reader(monkeypatch):
    from reality_engine.v2 import observations as obs

    monkeypatch.setattr(obs, "page_meta", lambda _s, _d: {"symbol": "ACME", "doc_type": "transcript", "known_at": "2026-01-10T10:00:00"})
    monkeypatch.setattr(obs, "page_text_of", lambda _s, _d, pg: "Previous page with lots of words." if pg == 5 else "Page 6 of 10\n   ")
    monkeypatch.setattr(obs, "_store_company_name", lambda _s, _sym: "Acme Ltd")
    monkeypatch.setattr(obs, "call_reader", _boom)

    results = obs.process_window("s.db", "call.pdf", own=[6], context=[5], companies={})
    assert len(results) == 1
    assert results[0]["skip"] == guard.NO_TEXT_STATE
    assert results[0]["rows"] == []


def test_observations_process_page_refuses_marker_only_and_blank_image(monkeypatch):
    from reality_engine.v2 import observations as obs

    monkeypatch.setattr(obs, "page_meta", lambda _s, _d: {"symbol": "ACME", "doc_type": "transcript", "known_at": "2026-01-10T10:00:00"})
    monkeypatch.setattr(obs, "page_text_of", lambda _s, _d, _pg: "=== PAGE 1 ===\nPage 1 of 12\n")
    monkeypatch.setattr(obs.page_words, "words_for", lambda _s, _d, _pg: None)
    monkeypatch.setattr(obs, "call_reader", _boom)

    res = obs.process_page("s.db", "call.pdf", 1, text_only=True)
    assert res["skip"] == guard.NO_TEXT_STATE

    blank_png = _make_png((255, 255, 255), mark=False)
    monkeypatch.setattr(obs, "page_meta", lambda _s, _d: {"symbol": "ACME", "doc_type": "deck", "known_at": "2026-01-10T10:00:00"})
    monkeypatch.setattr(obs, "page_text_of", lambda _s, _d, _pg: "   ")
    monkeypatch.setattr(obs.page_reader, "_page_image", lambda _s, _d, _pg: (blank_png, 1.0))

    res2 = obs.process_page("s.db", "deck.pdf", 1, text_only=False)
    assert res2["skip"] == guard.NO_TEXT_STATE


def test_observations_process_window_allows_number_only_page(monkeypatch):
    from reality_engine.v2 import observations as obs

    called = []
    monkeypatch.setattr(obs, "page_meta", lambda _s, _d: {"symbol": "ACME", "doc_type": "transcript", "known_at": "2026-01-10T10:00:00"})
    monkeypatch.setattr(obs, "page_text_of", lambda _s, _d, _pg: "1,234.5")
    monkeypatch.setattr(obs, "_store_company_name", lambda _s, _sym: "Acme Ltd")
    monkeypatch.setattr(obs, "doc_speakers", lambda _s, _d: ([], []))
    monkeypatch.setattr(obs.obs_speaker, "load_pages", lambda _s, _d: [])

    def _fake_call(prompt, image_b64, doc_key, page):
        called.append((doc_key, page))
        return {"output": "", "seconds": 0.1, "in_tok": 1, "out_tok": 1, "error": ""}

    monkeypatch.setattr(obs, "call_reader", _fake_call)
    results = obs.process_window("s.db", "call.pdf", own=[1], context=[], companies={})
    assert called == [("call.pdf", 1)]
    assert "skip" not in results[0]


# ------------------------------------------------------------------ material events & driver claims


def test_filing_events_refuses_empty_text_without_calling_gateway(monkeypatch):
    from reality_engine.research import filing_events as fe

    client = SimpleNamespace(chat=_boom)
    monkeypatch.setattr(fe, "Client", lambda *_a, **_kw: client)
    doc = {"doc_key": "d1", "symbol": "ACME", "title": "Notice", "text": "=== PAGE 1 ===\n  \n", "head": ""}
    assert fe.ask(client, doc, ["order_win"]) == ""

    rows, stats = fe.run_model([doc], workers=1)
    assert rows == []
    assert stats["requests"] == 0
    assert stats["skips"] and stats["skips"][0]["reason"] == guard.NO_TEXT_STATE


def test_driver_claims_process_batch_skips_empty_items_without_calling_gateway():
    from reality_engine.research import driver_claims as dc

    client = SimpleNamespace(chat=_boom)
    writer = MagicMock()
    limiter = MagicMock()
    batch = [{"id": 1, "store": "c01", "text": "=== PAGE 1 ===\nPage 1 of 4\n   "}]
    stats = dc.process_batch(batch, client, writer, limiter, "run-1")
    assert stats.requests == 0
    assert stats.drops[guard.NO_TEXT_STATE] == 1


# ------------------------------------------------------------------ policy register
def test_policy_register_refuses_empty_text_without_calling_gateway(monkeypatch):
    from reality_engine.scripts import policy_register as pr

    monkeypatch.setattr(pr, "call_go", _boom)
    doc, rows = pr.run_one(("doc", "99", 0, "2026-01-01", "Empty Doc", "Page 1 of 2\n  \n"), "m", "k", "db")
    assert rows == []
    assert doc[3] == guard.NO_TEXT_STATE


# ------------------------------------------------------------------ ocr_fill, deck_local_read, extract_news_prices
def test_ocr_fill_skips_blank_page_without_calling_gateway(tmp_path, monkeypatch):
    from reality_engine.scripts import ocr_fill as of

    store_dir = tmp_path / "u" / "c01"
    store_dir.mkdir(parents=True)
    con = sqlite3.connect(store_dir / "c01.db")
    con.executescript("CREATE TABLE doc (doc_key TEXT PRIMARY KEY, symbol TEXT, doc_type TEXT, "
                      "known_at TEXT, source_key TEXT);")
    con.execute("INSERT INTO doc VALUES ('a.pdf', 'AAA', 'deck', '2026-01-01', 'fake.pdf')")
    con.commit()
    con.close()
    (store_dir / "routes.csv").write_text(
        "doc_key,page,doc_type,route,reason,word_source,quality\n"
        "a.pdf,1,deck,needs_ocr,text layer none: blank,script_text,none\n"
        "a.pdf,2,deck,needs_ocr,text layer none: scan,script_text,none\n",
        encoding="utf-8",
    )

    blank_png = _make_png((255, 255, 255), mark=False)
    real_png = _make_png((255, 255, 255), mark=True)
    monkeypatch.setattr(of, "render_page", lambda _pdf, pg: blank_png if pg == 1 else real_png)
    asked = []

    def fake_ask(route, png, timeout=420, model=None, prompt=of.PROMPT):
        if png == blank_png:
            raise AssertionError("model must not be called on blank image")
        asked.append((route, prompt))
        return "Revenue 1,234" if prompt == of.PROMPT else '{"kind": "data_table"}'

    monkeypatch.setattr(of, "ask", fake_ask)

    pages = of.select(tmp_path / "u")
    out_dir = tmp_path / "out"
    stats = of.run(pages, ["kilo"], out_dir=out_dir, enabled={"kilo": True}, start_workers=1, max_workers=1)
    assert stats["written"] == 1
    assert stats["skipped"] == 1
    assert stats["skipped_empty"] == 1
    assert len(asked) == 1

    # Direct classify_slide refuses blank image + marker-only OCR text.
    with pytest.raises(guard.EmptyInputError) as exc:
        of.classify_slide(blank_png, "=== PAGE 1 ===\n   \n", route="kilo")
    assert exc.value.state == guard.NO_TEXT_STATE

    # Non-blank image with empty OCR text still classifies (image carries the slide).
    res = of.classify_slide(real_png, "   ", route="kilo")
    assert res["kind"] == "data_table"

    # Batch classify skips blank image + blank text while classifying the real slide.
    con = sqlite3.connect(out_dir / "c01_ocr.db")
    con.execute("INSERT INTO ocr_page VALUES ('AAA','a.pdf',1,'deck','2026-01-01','   ','[]',NULL,0,150,0.0,'ocr_nemotron_vl')")
    con.commit()
    con.close()
    c_pages = of.select_classified(out_dir, tmp_path / "u")
    c_stats = of.run(c_pages, ["kilo"], out_dir=out_dir, enabled={"kilo": True}, start_workers=1, max_workers=1, classify=True)
    assert c_stats["written"] == 1
    assert c_stats["skipped"] == 1
    assert c_stats["skipped_empty"] == 1


def test_deck_local_read_refuses_empty_payload_without_calling_gateway(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from reality_engine.scripts import deck_local_read as dlr

    monkeypatch.setattr(dlr.urllib.request, "urlopen", _boom)
    stats = []
    assert dlr.ask("http://127.0.0.1:9", "sys", "Page title: Q1\nItems:\n=== PAGE 1 ===\n   \n", {}, 1, stats) == []
    assert stats == [{"skip": guard.NO_TEXT_STATE, "items": 1}]

    stats2 = []
    blank_items = [{"v": "–", "box": None, "row": None, "near": None, "col": None, "sect": None,
                    "panel": None, "below": None, "tile": None, "title": "Summary", "period_hint": None,
                    "kind": "num"}]
    blank_texts = [{"text": "   "}, {"text": "Page 1 of 5"}]
    with ThreadPoolExecutor(1) as pool:
        dlr.label_page("http://127.0.0.1:9", 1, blank_items, blank_texts, stats2, pool)
    assert len(stats2) == 2
    assert all(row.get("skip") == guard.NO_TEXT_STATE for row in stats2)


def test_extract_news_prices_refuses_empty_residue_without_calling_gateway(monkeypatch):
    import requests
    from reality_engine.scripts import extract_news_prices as news

    monkeypatch.setattr(requests, "post", _boom)
    assert news.deepseek_points(["", "   \n", "=== PAGE 1 ===\n", "Page 2 of 5"], "k") == []

    monkeypatch.setattr(news, "extract_points", lambda *_a, **_kw: ([], ["   ", "Page 1 of 2"]))
    stats = {"requests": 0, "feeds": [], "sitemaps": [], "articles_failed": [],
             "articles_no_known_at": [], "articles_parsed": 0, "deepseek_skipped": 0}
    cands = [{"url": "https://example.invalid/a", "outlet": "et", "published": "2026-01-10T10:00:00+05:30", "title": "t"}]
    rows, stats = news.harvest(cands, stats, max_articles=1, deepseek_key="k",
                               fetcher=lambda _u, timeout=60: b"<html><title>T</title><body>hi</body></html>")
    assert rows == []
    assert stats["deepseek_skipped"] == 2
    assert stats["articles_parsed"] == 1

