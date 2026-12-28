"""Regression tests for the five last review repairs on the question tools (T-258)."""

import json
import sqlite3
import subprocess
import sys
import zlib
from pathlib import Path

import pytest

from reality_engine.scripts import deck_ask as da
from reality_engine.scripts import deck_store as ds
from reality_engine.tests.test_deck_ask_fix6 import _build, _row

ROOT = Path(__file__).resolve().parents[2]


def _cli(tool, args):
    return subprocess.run(
        [sys.executable, "-B", "-X", "utf8", "-m", "reality_engine.scripts.deck_ask", tool, json.dumps(args)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )


def test_no_derived_kind_shows_printed_number_unit_label(tmp_path):
    sha = "a" * 64
    pages = [("Quarter results Q1 FY26", "Energy charge was 4.41 Rs/kwh with enough words on this slide here.")]
    rows = [
        _row(1, "Energy charge", "4.41", "Q1 FY26", unit="Rs/kwh"),
        _row(1, "Sales realisation", "3096.41", "Q1 FY26", unit="₹/te"),
        _row(1, "Sugar price", "41,735", "Q1 FY26", unit="₹/Ton"),
        _row(1, "Revenue per device", "7,843", "Q1 FY26", unit="Rs/unit"),
        _row(1, "EPS", "12.5", "Q1 FY26", unit="Rs/share"),
        _row(1, "EBITDA margin", "12.6", "Q1 FY26", unit="%"),
        _row(1, "Production", "17.26", "Q1 FY26", unit="Mn BL"),
    ]
    db = _build(
        tmp_path,
        [
            {
                "sha": sha,
                "pdf": "a.pdf",
                "pages": pages,
                "rows": rows,
                "isin": "INE999Z07001",
                "symbol": "ZZRATE",
                "company_name": "Rate Test Limited",
            }
        ],
        ["INE999Z07001,ZZRATE,507001,Rate Test Limited,"],
    )
    rd = da.read_slides(sha, [1], db=db)
    facts = rd["slides"][0]["facts"]
    assert len(facts) == len(rows)
    for f in facts:
        assert "kind" not in f
    printed = {f["metric"]: (f["amount"], f["unit"]) for f in facts}
    assert printed["Energy charge"] == ("4.41", "Rs/kwh")
    assert printed["Sales realisation"] == ("3096.41", "₹/te")
    assert printed["Sugar price"] == ("41,735", "₹/Ton")
    assert printed["Revenue per device"] == ("7,843", "Rs/unit")
    assert printed["EPS"] == ("12.5", "Rs/share")
    assert printed["EBITDA margin"] == ("12.6", "%")
    assert printed["Production"] == ("17.26", "Mn BL")
    assert not hasattr(da, "_fact_kind")
    src = (ROOT / "reality_engine" / "scripts" / "deck_ask.py").read_text(encoding="utf-8")
    assert "_fact_kind" not in src and "_KIND_WORDS" not in src


def test_near_spelling_is_did_you_mean_no_slides(tmp_path):
    page = [("Quarter results Q4 FY25", "Revenue was 100 crore with enough words on this slide.")]
    rows = [_row(1, "Revenue", "100", "Q4 FY25")]
    db = _build(
        tmp_path,
        [
            {
                "sha": "1" * 64,
                "pdf": "a.pdf",
                "pages": page,
                "rows": rows,
                "isin": "INE999Z07011",
                "symbol": "NAUKRI",
                "company_name": "INFO EDGE (I) LTD",
            },
            {
                "sha": "2" * 64,
                "pdf": "b.pdf",
                "pages": page,
                "rows": rows,
                "isin": "INE999Z07012",
                "symbol": "POLYPLEX",
                "company_name": "Polyplex Corporation Limited",
            },
            {
                "sha": "3" * 64,
                "pdf": "c.pdf",
                "pages": page,
                "rows": rows,
                "isin": "INE999Z07013",
                "symbol": "DEEPAKFERT",
                "company_name": "Deepak Fertilisers and Petrochemicals Limited",
            },
        ],
        [
            "INE999Z07011,NAUKRI,507011,INFO EDGE (I) LTD,",
            "INE999Z07012,POLYPLEX,507012,Polyplex Corporation Limited,",
            "INE999Z07013,DEEPAKFERT,507013,Deepak Fertilisers and Petrochemicals Limited,",
        ],
    )
    fc = da.find_company("INFY", db=db)
    assert fc["found"] is False and fc["candidates"] == [] and fc["candidates_total"] == 0
    assert fc["did_you_mean"][0]["symbol"] == "NAUKRI"
    assert "did you mean" in fc["message"] and "presentations" not in fc["did_you_mean"][0]
    ls = da.list_slides("INFY", db=db)
    assert ls["found"] is False and "slides" not in ls and "sha256" not in ls
    assert ls["did_you_mean"][0]["symbol"] == "NAUKRI"
    ss = da.search_slides("INFY", ["revenue"], db=db)
    assert ss["found"] is False and not ss.get("hits") and ss["did_you_mean"][0]["symbol"] == "NAUKRI"
    for query, want in (("polyplx", "POLYPLEX"), ("deepak fertlizer", "DEEPAKFERT")):
        got = da.find_company(query, db=db)
        assert got["found"] is False and got["did_you_mean"][0]["symbol"] == want
        assert da.list_slides(query, db=db)["found"] is False
    assert da.find_company("Infosys Limited", db=db)["found"] is False
    assert da.find_company("INE009A01021", db=db)["found"] is False
    # negative control: an exact candidate chosen from the suggestion opens normally
    assert da.list_slides("NAUKRI", db=db)["found"] is True
    assert da.find_company("POLYPLEX", db=db)["found"] is True
    assert da.list_slides("INE999Z07012", db=db)["found"] is True


def _control_pair(tmp_path):
    a, b = "d" * 64, "e" * 64
    isin, sym = "INE999Z07021", "ZZPEN"
    pages_a = [("Q2 FY25 Results", "EBITDA was 81.18 crore in Q2 FY25 with enough words on this slide.")]
    pages_b = [("Q4 FY25 Results", "Comparative Q2 FY25 EBITDA was 10 crore with enough words on this slide.")]
    rows_a = [_row(1, "EBITDA", "81.18", "Q2FY25")]
    rows_b = [_row(1, "EBITDA", "10", "Q2FY25"), _row(1, "Revenue", "500", "Q4FY25")]
    cat = [
        f"{a},{isin},Control Limited,{sym},Q2FY25,yes,2024-11-13T10:00:00",
        f"{b},{isin},Control Limited,{sym},Q4FY25,yes,2025-05-27T10:00:00",
    ]
    db = _build(
        tmp_path,
        [
            {
                "sha": a,
                "pdf": "a.pdf",
                "pages": pages_a,
                "rows": rows_a,
                "known_at": "2024-11-13T10:00:00",
                "isin": isin,
                "symbol": sym,
                "company_name": "Control Limited",
            },
            {
                "sha": b,
                "pdf": "b.pdf",
                "pages": pages_b,
                "rows": rows_b,
                "known_at": "2025-05-27T10:00:00",
                "isin": isin,
                "symbol": sym,
                "company_name": "Control Limited",
            },
        ],
        [f"{isin},{sym},507021,Control Limited,"],
        catalogue=cat,
    )
    return db, a, b


def test_later_presentation_with_same_period_figure_listed_with_own_date(tmp_path):
    db, a, b = _control_pair(tmp_path)
    later = da.search_slides("ZZPEN", ["EBITDA"], period="Q2FY25", limit=20, as_of="2025-06-01", db=db)
    assert later["found"] is True and later["hits_total"] == 2 and later["presentations_total"] == 2
    assert {(h["sha256"], h["slide"], h["date"]) for h in later["hits"]} == {(a, 1, "2024-11-13"), (b, 1, "2025-05-27")}
    earlier = da.search_slides("ZZPEN", ["EBITDA"], period="Q2FY25", limit=20, as_of="2024-11-20", db=db)
    assert earlier["hits_total"] == 1 and [h["sha256"] for h in earlier["hits"]] == [a]
    assert earlier["presentations_total"] == 1
    # negative control: a period nobody reports keeps the honest period_not_held path with counts
    missing = da.search_slides("ZZPEN", ["EBITDA"], period="Q3FY25", limit=20, db=db)
    assert missing["found"] is False and missing["period_not_held"] is True
    assert missing["nearest_total"] == 2 and missing["nearest_shown"] == 2
    assert missing["speaking_total"] == 0 and missing["speaking_shown"] == 0


def test_one_count_search_hits_stable_across_limit_and_offset(tmp_path):
    sha = "f" * 64
    pages = [
        (f"Order book Q4 FY25 slide {i}", f"Order book was strong on slide {i} with enough words here.")
        for i in range(1, 14)
    ]
    rows = [_row(i, "Order book", str(100 + i), "Q4FY25") for i in range(1, 14)]
    db = _build(
        tmp_path,
        [
            {
                "sha": sha,
                "pdf": "a.pdf",
                "pages": pages,
                "rows": rows,
                "isin": "INE999Z07031",
                "symbol": "ZZBOOK",
                "company_name": "Order Book Limited",
            }
        ],
        ["INE999Z07031,ZZBOOK,507031,Order Book Limited,"],
    )
    one = da.search_slides("ZZBOOK", ["order", "book"], limit=1, db=db)
    full = da.search_slides("ZZBOOK", ["order", "book"], limit=20, db=db)
    assert one["hits_total"] == full["hits_total"] == 13
    assert len(one["hits"]) == 1 and len(full["hits"]) == 13
    assert one["hits_truncated"]["total"] == 13 and one["hits_truncated"]["remaining"] == 12
    assert one["hits_truncated"]["next_offset"] == 1
    off1 = da.search_slides("ZZBOOK", ["order", "book"], limit=1, offset=1, db=db)
    off2 = da.search_slides("ZZBOOK", ["order", "book"], limit=20, offset=2, db=db)
    assert off1["hits_total"] == 13 and off1["hits"] == [full["hits"][1]]
    assert off2["hits_total"] == 13 and off2["hits"] == full["hits"][2:]
    past = da.search_slides("ZZBOOK", ["order", "book"], limit=5, offset=20, db=db)
    assert past["found"] is False and past["hits_total"] == 13 and "offset 20" in past["message"]


def test_brand_fallback_pages_counts_caps_and_applies_cutoff_before_limit(tmp_path):
    decks, comps = [], []
    for i in range(10):
        sha = f"{i + 1:02x}" * 32
        decks.append(
            {
                "sha": sha,
                "pdf": f"d{i}.pdf",
                "pages": [("Quarter results Q4 FY25", "revenue was ten crore with enough words on this slide.")],
                "rows": None,
                "isin": f"INE999Z071{i:02d}",
                "symbol": f"ZBR{i}",
                "company_name": f"Brand Page {i} Limited",
            }
        )
        comps.append(f"INE999Z071{i:02d},ZBR{i},5071{i:02d},Brand Page {i} Limited,")
    db = _build(tmp_path, decks, comps)
    first = da.find_company("revenue", db=db)
    assert first["found"] is True and first["on_slides_only"] is True
    assert first["candidates_total"] == 10 and len(first["candidates"]) == 8 and first["candidates_shown"] == 8
    assert first["candidates_truncated"]["remaining"] == 2 and first["candidates_truncated"]["next_offset"] == 8
    off8 = da.find_company("revenue", offset=8, limit=8, db=db)
    assert off8["candidates_total"] == 10 and len(off8["candidates"]) == 2 and "candidates_truncated" not in off8
    off5 = da.find_company("revenue", offset=5, limit=3, db=db)
    assert off5["candidates_total"] == 10 and off5["candidates_offset"] == 5 and len(off5["candidates"]) == 3
    assert off5["candidates_truncated"]["remaining"] == 2
    past = da.find_company("revenue", offset=20, db=db)
    assert past["found"] is False and past["candidates_total"] == 10 and "offset 20" in past["message"]
    # ten-page cap per company is disclosed
    big = "b" * 64
    pages = [("Quarter results", f"revenue line on page {i} with enough words on this slide.") for i in range(1, 13)]
    db2 = _build(
        tmp_path / "cap",
        [
            {
                "sha": big,
                "pdf": "b.pdf",
                "pages": pages,
                "rows": None,
                "isin": "INE999Z07199",
                "symbol": "ZCAP",
                "company_name": "Cap Test Limited",
            }
        ],
        ["INE999Z07199,ZCAP,507199,Cap Test Limited,"],
    )
    cap = da.find_company("revenue", db=db2)
    item = cap["candidates"][0]
    assert len(item["found_on_slides"]) == 10 and item["found_on_slides_total"] == 12
    assert item["found_on_slides_truncated"]["remaining"] == 2 and "10" in item["found_on_slides_truncated"]["how"]
    # date cutoff is applied before the 300-page LIMIT
    old = "c" * 64

    def before(out):
        con = sqlite3.connect(out, isolation_level=None)
        con.executescript(ds.SCHEMA)
        con.executescript(ds.INDEXES)
        for i in range(301):
            sha = f"{i + 1:064x}"
            did = con.execute(
                "INSERT INTO deck(sha256,known_at,title,isin,symbol,company_name,quarter) VALUES(?,?,?,?,?,?,?)",
                (sha, "2026-06-01T00:00:00", "Future", f"INE{i:09d}", f"F{i}", "Future Filler Ltd", "unknown"),
            ).lastrowid
            txt = "zyword future filler"
            pid = con.execute(
                "INSERT INTO page(deck_id,page,source,heading,text) VALUES(?,?,?,?,?)",
                (did, 1, "reader", "Filler", zlib.compress(txt.encode(), 6)),
            ).lastrowid
            con.execute("INSERT INTO page_fts(rowid,body) VALUES(?,?)", (pid, txt))
        con.commit()
        con.close()

    db3 = _build(
        tmp_path / "cut",
        [
            {
                "sha": old,
                "pdf": "o.pdf",
                "pages": [("Old results", "zyword old result with enough words on this slide.")],
                "rows": None,
                "known_at": "2020-01-01T12:00:00",
                "isin": "INE999Z07198",
                "symbol": "ZOLD",
                "company_name": "Old Cutoff Limited",
            }
        ],
        ["INE999Z07198,ZOLD,507198,Old Cutoff Limited,"],
        before=before,
    )
    got = da.find_company("zyword", as_of="2021-01-01", db=db3)
    assert got["found"] is True and [c["symbol"] for c in got["candidates"]] == ["ZOLD"]


def test_ambiguity_held_and_sample_lists_disclose_counts(tmp_path):
    decks, comps = [], []
    for i in range(10):
        sha = f"{i + 0x20:02x}" * 32
        decks.append(
            {
                "sha": sha,
                "pdf": f"u{i}.pdf",
                "pages": [("Quarter results Q4 FY25", "revenue was ten crore with enough words on this slide.")],
                "rows": [_row(1, "Revenue", str(10 + i), "Q4FY25")],
                "known_at": f"2025-{i + 1:02d}-01T12:00:00",
                "isin": f"INE999Z072{i:02d}",
                "symbol": f"UOFF{i}",
                "company_name": "Universal Offset Limited",
            }
        )
        comps.append(f"INE999Z072{i:02d},UOFF{i},5072{i:02d},Universal Offset Limited,")
    db = _build(tmp_path, decks, comps)
    ls = da.list_slides("Universal", db=db)
    assert ls["found"] is False and ls["ambiguous"] is True
    assert ls["candidates_total"] == 10 and ls["candidates_shown"] == 8 and len(ls["candidates"]) == 8
    assert ls["candidates_truncated"]["remaining"] == 2
    ss = da.search_slides("Universal", ["revenue"], db=db)
    assert ss["ambiguous"] is True and ss["candidates_total"] == 10 and len(ss["candidates"]) == 8
    # held list cut at 8 says how many exist; company and global samples carry full counts
    held_decks, held_comps = [], []
    for i in range(10):
        sha = f"{i + 0x40:02x}" * 32
        period = "Q4FY25" if i < 9 else "Q4FY25"
        held_decks.append(
            {
                "sha": sha,
                "pdf": f"h{i}.pdf",
                "pages": [("Quarter results Q4 FY25", "revenue was ten crore with enough words on this slide.")],
                "rows": [_row(1, "Revenue", "10", "Q2FY25") if i == 0 else _row(1, "Revenue", "10", period)],
                "known_at": f"2025-{i + 1:02d}-01T12:00:00",
                "isin": "INE999Z07299",
                "symbol": "ZHELD",
                "company_name": "Held Test Limited",
            }
        )
    held_comps.append("INE999Z07299,ZHELD,507299,Held Test Limited,")
    db2 = _build(
        tmp_path / "held",
        held_decks,
        held_comps,
        catalogue=[
            f"{d['sha']},INE999Z07299,Held Test Limited,ZHELD,{'Q4FY25' if i else 'Q4FY25'},yes,{d['known_at']}"
            for i, d in enumerate(held_decks)
        ],
    )
    no_period = da.list_slides("ZHELD", period="Q1FY99", db=db2)
    assert no_period["held_total"] == 10 and no_period["held_shown"] == 8 and len(no_period["held"]) == 8
    assert no_period["held_truncated"]["remaining"] == 2
    no_date = da.list_slides("ZHELD", date_from="2030-01-01", db=db2)
    assert no_date["held_total"] == 10 and no_date["held_truncated"]["remaining"] == 2
    no_date2 = da.search_slides("ZHELD", ["revenue"], date_from="2030-01-01", db=db2)
    assert no_date2["held_total"] == 10 and no_date2["held_truncated"]["remaining"] == 2
    sample = da.search_slides("ZHELD", ["revenue"], period="Q1FY99", limit=20, db=db2)
    assert sample["period_not_held"] is True
    assert sample["nearest_total"] == 10 and sample["nearest_shown"] == 3 and len(sample["nearest"]) == 3
    assert sample["nearest_truncated"]["remaining"] == 7
    assert "speaking_total" in sample and "speaking_shown" in sample
    glob = da.search_slides(None, ["revenue"], period="Q1FY99", as_of="2025-04-15", limit=2, db=db2)
    assert glob["period_not_held"] is True
    assert glob["nearest_total"] == 4 and glob["nearest_shown"] == 4 and len(glob["nearest"]) == 4
    assert "speaking_total" in glob and "speaking_shown" in glob


def test_cli_database_missing_and_bad_input_promised_messages(tmp_path):
    sha = "9" * 64
    db = _build(
        tmp_path,
        [
            {
                "sha": sha,
                "pdf": "a.pdf",
                "pages": [("Quarter results Q4 FY25", "Revenue was 100 crore with enough words on this slide.")],
                "rows": [_row(1, "Revenue", "100", "Q4FY25")],
                "isin": "INE999Z07300",
                "symbol": "ZZCLI",
                "company_name": "Cli Test Limited",
            }
        ],
        ["INE999Z07300,ZZCLI,507300,Cli Test Limited,"],
    )
    missing = _cli("find_company", {"text": "Cli", "db": str(tmp_path / "absent.db")})
    assert missing.returncode == 1
    body = json.loads(missing.stdout)
    assert body["found"] is False and body["error"].startswith("database error:")
    assert "FileNotFoundError" not in missing.stdout and "not found" not in missing.stdout.lower()
    bad_db = tmp_path / "corrupt.db"
    bad_db.write_text("not a sqlite store", encoding="utf-8")
    corrupt = _cli("find_company", {"text": "Cli", "db": str(bad_db)})
    assert corrupt.returncode == 1 and json.loads(corrupt.stdout)["error"].startswith("database error:")
    for tool, args in (
        ("read_slides", {"sha256": "%", "slides": [1], "db": str(db)}),
        ("read_slides", {"sha256": sha, "slides": [], "db": str(db)}),
        ("list_slides", {"company": "ZZCLI", "presentation": "%", "db": str(db)}),
        ("list_slides", {"company": "ZZCLI", "from": "notadate", "db": str(db)}),
        ("search_slides", {"company": "ZZCLI", "words": [], "db": str(db)}),
    ):
        p = _cli(tool, args)
        assert p.returncode == 2, (tool, args, p.stdout)
        body = json.loads(p.stdout)
        assert body["found"] is False and body["refused"] is True and body.get("error"), (tool, args, body)
    # negative controls: valid call exits 0, direct read_slides keeps invalid_input for callers
    ok = _cli("find_company", {"text": "ZZCLI", "db": str(db)})
    assert ok.returncode == 0 and json.loads(ok.stdout)["found"] is True
    assert da.read_slides("%", [1], db=db)["invalid_input"] is True
