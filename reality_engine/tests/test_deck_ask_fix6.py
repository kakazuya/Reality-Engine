"""Regression tests for the six second-review repairs on the question tools (T-258)."""

import gzip
import json
import sqlite3
import subprocess
import sys
import zlib
from pathlib import Path

import pymupdf
import pytest

from reality_engine.scripts import deck_ask as da
from reality_engine.scripts import deck_store as ds


def _row(page, metric, amount, period="", basis="", entity="", unit="Rs crore", series="", region="Table",
         reader_status="printed", uncertainty=""):
    return [str(page), region, metric, amount, unit, "INR", period, basis, entity, series, "", reader_status,
            uncertainty, "", ""]


def _reply(folder, sha, first, last, rows):
    d = folder / "valid"
    d.mkdir(parents=True, exist_ok=True)
    event = {"response": {"output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(rows)}]}]}}
    with gzip.open(d / f"{sha[:8]}_{first}.gz", "at", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "record_id": f"{sha[:8]}-{first}", "doc": {"sha256": sha},
            "pages": {"first": first, "last": last}, "completed_at": "2026-12-22T15:00:00+05:30",
            "model": {"route": "go/reader-1"}, "prompt": {"template_sha256": "p1"},
            "raw_final_event": json.dumps(event),
        }) + "\n")


def _make_pdf(path, pages):
    pdf = pymupdf.open()
    for heading, body in pages:
        p = pdf.new_page()
        p.insert_text((50, 80), heading, fontsize=24)
        p.insert_text((50, 300), body, fontsize=8)
    pdf.save(path)


def _build(tmp_path, decks, companies, catalogue=None, fiscal=None, before=None):
    trial = tmp_path / "trial"
    (trial / "pdf").mkdir(parents=True, exist_ok=True)
    (trial / "arc/msi/capture/archive/valid").mkdir(parents=True, exist_ok=True)
    meta, comp_rows = [], [x.split(",") for x in companies if x.strip()]
    for d in decks:
        sha = d["sha"]
        _make_pdf(trial / "pdf" / d["pdf"], d["pages"])
        sym = d.get("symbol", "")
        comp = next((c for c in comp_rows if sym and len(c) > 1 and c[1].strip() == sym), comp_rows[0])
        meta.append({
            "sha256": sha, "drive": d["pdf"], "isin": d.get("isin") or comp[0], "symbol": sym or comp[1],
            "company_name": d.get("company_name") or comp[3], "exchange": "BSE",
            "known_at": d.get("known_at", "2025-05-01T12:00:00"), "title": d.get("title", "Investor Presentation"),
        })
        if d.get("rows") is not None:
            _reply(trial / "arc/msi/capture/archive", sha, 1, len(d["pages"]), d["rows"])
    (trial / "all.json").write_text(json.dumps(meta), encoding="utf-8")
    (tmp_path / "company_list.csv").write_text(
        "isin,nse_symbol,bse_code,company_name,former_symbols\n" + "\n".join(companies) + "\n", encoding="utf-8"
    )
    cat_path = None
    if catalogue:
        cat_path = tmp_path / "catalogue.csv"
        header = "sha256,isin,company_name,symbol,quarter,quarter_certain,known_at" + (",fiscal_calendar" if fiscal else "")
        rows = [c + (f",{fiscal[i]}" if fiscal and i < len(fiscal) and fiscal[i] else "") for i, c in enumerate(catalogue)]
        cat_path.write_text(header + "\n" + "\n".join(rows) + "\n", encoding="utf-8")
    out = tmp_path / "decks.db"
    if before:
        before(out)
    # Planted filler rows are on no deck list; a named selection adds beside them, a full build refuses (shorter list).
    ds.build(trial, out, catalogue_csv=cat_path, only={d["sha256"] for d in meta} if before else None)
    return out


def _compact(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def test_point1_compare_is_removed_from_tools_code_and_cli():
    assert "compare" not in da.TOOLS
    assert not hasattr(da, "compare")
    assert not hasattr(da, "_metric_rank")
    p = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", "-m", "reality_engine.scripts.deck_ask", "compare", "{}"],
        cwd=str(Path(__file__).resolve().parents[2]), capture_output=True, text=True,
    )
    assert p.returncode == 2 and "compare" not in p.stdout.split("TOOLS:")[-1]
    assert "find_company, list_slides, search_slides, read_slides" in p.stdout


def test_point2_facts_printed_with_kind_scope_period_source_printed_sure(tmp_path):
    sha = "1" * 64
    pages = [
        ("Q1 FY27 Consolidated Profit & Loss Statement",
         "Revenue was 1234 crore and PAT 210 crore with enough words on this slide here."),
        ("Notes and operational highlights Q1 FY27", "Reserve 7, sales volume 370 with enough words on this slide here."),
    ]
    rows = [
        _row(1, "Revenue", "1234", "Q1 FY27", region="Financial results"),
        _row(1, "PAT", "210", "Q1 FY27", region="Financial results"),
        _row(1, "EBITDA margin", "12.6", "Q1 FY27", unit="%", region="Financial results"),
        _row(1, "Revenue growth", "15", "Q1 FY27", unit="%", region="Financial results"),
        _row(1, "EPS", "12.5", "Q1 FY27", unit="Rs/share", region="Financial results"),
        _row(1, "Net debt to EBITDA ratio", "1.5", "Q1 FY27", unit="x", region="Financial results"),
        _row(1, "Revenue", "500", "Q1 FY27", series="Aerospace", region="Segment results"),
        _row(2, "Sales Volume", "370", "Q1 FY27", unit="K Ton", region="Operational highlights"),
        _row(2, "Special reserve", "7", "", unit="", region="Notes"),
    ]
    db = _build(
        tmp_path,
        [{"sha": sha, "pdf": "a.pdf", "pages": pages, "rows": rows, "isin": "INE999Z01101", "symbol": "ZZKIND",
          "company_name": "Kind Test Limited"}],
        ["INE999Z01101,ZZKIND,501101,Kind Test Limited,"],
    )
    rd = da.read_slides(sha, [1, 2], db=db)
    facts = [f for s in rd["slides"] for f in s["facts"]]
    assert len(facts) == len(rows)
    for f in facts:
        assert "kind" not in f
        assert "scope" in f and "period" in f and "period_source" in f
        assert "printed_sure" in f and "sure" not in f
        if f["printed_sure"] is False:
            assert f.get("printed_sure_reason")
    by_metric = {}
    for f in facts:
        by_metric.setdefault(f["metric"], []).append(f)
    rev = [f for f in by_metric["Revenue"] if f["scope"] == "company" and f["metric"] == "Revenue"]
    rev = [f for f in rev if f.get("part") is None]
    assert rev and rev[0]["amount"] == "1234" and rev[0]["unit"] == "Rs crore"
    assert rev[0]["period_source"] == "row" and rev[0]["printed_sure"] is True
    assert by_metric["EBITDA margin"][0]["amount"] == "12.6" and by_metric["EBITDA margin"][0]["unit"] == "%"
    assert by_metric["Revenue growth"][0]["amount"] == "15" and by_metric["Revenue growth"][0]["unit"] == "%"
    assert by_metric["EPS"][0]["amount"] == "12.5" and by_metric["EPS"][0]["unit"] == "Rs/share"
    assert by_metric["Sales Volume"][0]["amount"] == "370" and by_metric["Sales Volume"][0]["unit"] == "K Ton"
    assert by_metric["Net debt to EBITDA ratio"][0]["amount"] == "1.5" and by_metric["Net debt to EBITDA ratio"][0]["unit"] == "x"
    assert by_metric["Special reserve"][0]["scope"] == "not stated"
    seg = [f for f in by_metric["Revenue"] if f.get("series") == "Aerospace"]
    assert seg and seg[0]["scope"] == "not stated" and "part" not in seg[0]
    hint = da.read_slides(sha, [1], part="Aerospace", db=db)["unconfirmed"][0]
    assert hint["hints"]["part"] == "Aerospace" and hint["hints"]["scope"] == "segment"
    assert by_metric["Sales Volume"][0]["scope"] == "not stated"


def test_point3_conflicting_fiscal_date_withheld_and_mapped_fy_shown(tmp_path):
    dec = "2" * 64
    pages = [("Sanofi Consumer annual results", "Revenue from operations was 8784 Mn with enough words on this slide.\n8784 FY 2025")]
    rows = [_row(1, "Revenue from operations", "8784", "FY 2025", unit="Mn")]
    db = _build(
        tmp_path / "up",
        [{"sha": dec, "pdf": "a.pdf", "pages": pages, "rows": rows, "isin": "INE0UOS01011", "symbol": "SANOFICONR",
          "company_name": "Sanofi Consumer Healthcare India Limited", "known_at": "2026-03-24T15:37:08"}],
        ["INE0UOS01011,SANOFICONR,544100,Sanofi Consumer Healthcare India Limited,"],
        catalogue=[f"{dec},INE0UOS01011,Sanofi Consumer Healthcare India Limited,SANOFICONR,Q4CY25,no,2026-03-24T15:37:08"],
        fiscal=["Dec"],
    )
    con = sqlite3.connect(db)
    pe = con.execute("SELECT period_end,period_start FROM fact WHERE metric='Revenue from operations'").fetchone()
    con.close()
    assert pe == ("2025-12-31", "2025-01-01"), pe
    # a store written before the fiscal mapping repair still has the March end; the tool withholds it
    stale = _build(
        tmp_path / "stale",
        [{"sha": dec, "pdf": "a.pdf", "pages": pages, "rows": rows, "isin": "INE0UOS01011", "symbol": "SANOFICONR",
          "company_name": "Sanofi Consumer Healthcare India Limited", "known_at": "2026-03-24T15:37:08"}],
        ["INE0UOS01011,SANOFICONR,544100,Sanofi Consumer Healthcare India Limited,"],
        catalogue=[f"{dec},INE0UOS01011,Sanofi Consumer Healthcare India Limited,SANOFICONR,Q4CY25,no,2026-03-24T15:37:08"],
    )
    con = sqlite3.connect(stale)
    stored = con.execute("SELECT period_end FROM fact WHERE metric='Revenue from operations'").fetchone()[0]
    con.close()
    assert stored == "2025-03-31"
    rd = da.read_slides(dec, [1], db=stale)
    assert rd.get("year_end") == "Dec"
    rev = rd["slides"][0]["facts"][0]
    assert rev["period"] == "FY 2025" and "period_end" not in rev
    assert rev.get("date_not_settled") is True and "date not settled" in rev["period_note"]
    for label in ("FY25", "CY25"):
        got = da.read_slides(dec, [1], period=label, db=stale)
        assert got["found"] is True, label
        f = got["slides"][0]["facts"][0]
        assert f["amount"] == "8784" and f.get("date_not_settled") is True
        assert "date not settled" in f["period_note"]
        assert "period_end" not in f
    s = da.search_slides("SANOFICONR", ["revenue"], period="FY25", db=stale)
    assert s["found"] is True
    # an end date printed on the slide itself is never overridden
    printed = "3" * 64
    p_rows = [_row(1, "Revenue", "100", "Year ended March 31, 2025")]
    p_pages = [(pages[0][0], "Revenue 100 with enough words on this slide here.\n100 Year ended March 31, 2025")]
    db2 = _build(
        tmp_path / "printed",
        [{"sha": printed, "pdf": "p.pdf", "pages": p_pages, "rows": p_rows, "isin": "INE0UOS01011",
          "symbol": "SANOFICONR", "company_name": "Sanofi Consumer Healthcare India Limited"},
         {"sha": dec, "pdf": "b.pdf", "pages": pages, "rows": rows, "isin": "INE0UOS01011",
          "symbol": "SANOFICONR", "company_name": "Sanofi Consumer Healthcare India Limited",
          "known_at": "2026-03-24T15:37:08"}],
        ["INE0UOS01011,SANOFICONR,544100,Sanofi Consumer Healthcare India Limited,"],
        catalogue=[f"{printed},INE0UOS01011,Sanofi Consumer Healthcare India Limited,SANOFICONR,Q4FY25,no,2025-05-01T12:00:00",
                   f"{dec},INE0UOS01011,Sanofi Consumer Healthcare India Limited,SANOFICONR,Q4CY25,no,2026-03-24T15:37:08"],
    )
    got = da.read_slides(printed, [1], db=db2)
    fact = got["slides"][0]["facts"][0]
    assert fact["period_end"] == "2025-03-31" and not fact.get("date_not_settled")


def test_point4_counts_offsets_and_fts_limit_after_cutoff(tmp_path):
    decks, companies = [], []
    for i in range(10):
        sha = f"{i + 10:x}" * 64
        decks.append({
            "sha": sha, "pdf": f"d{i}.pdf", "pages": [("Quarter results Q4 FY25", f"Revenue was {i + 1} crore with enough words on this slide {i}.")],
            "rows": [_row(1, "Revenue", str(i + 1), "Q4 FY25")], "known_at": f"2025-{i + 1:02d}-01T12:00:00",
            "isin": f"INE999Z012{i:02d}", "symbol": f"ZZOFF{i}", "company_name": f"Universal Offset {i} Limited",
        })
        companies.append(f"INE999Z012{i:02d},ZZOFF{i},5021{i:02d},Universal Offset {i} Limited,")
    db = _build(tmp_path, decks, companies)
    s = da.search_slides(None, ["revenue"], limit=1, db=db)
    assert len(s["hits"]) == 1 and s["hits_total"] == 8 and s["presentations_total"] == 10
    assert s["presentations_shown"] == 8 and s["presentations_truncated"]["remaining"] == 2
    assert s["presentations_truncated"]["next_presentation_offset"] == 8
    assert s["hits_truncated"]["remaining"] == 7 and s["hits_truncated"]["next_offset"] == 1
    s2 = da.search_slides(None, ["revenue"], limit=1, offset=1, db=db)
    assert s2["hits_offset"] == 1 and s2["hits"][0]["sha256"] != s["hits"][0]["sha256"]
    s3 = da.search_slides(None, ["revenue"], limit=5, presentation_offset=8, db=db)
    assert s3["presentations_shown"] == 2 and "presentations_truncated" not in s3
    assert s3["hits_total"] == 2
    fc = da.find_company("Universal", db=db)
    assert fc["candidates_total"] == 10 and len(fc["candidates"]) == 8
    assert fc["candidates_truncated"]["remaining"] == 2 and fc["candidates_truncated"]["next_offset"] == 8
    fc2 = da.find_company("Universal", offset=8, db=db)
    assert len(fc2["candidates"]) == 2 and "candidates_truncated" not in fc2
    # one dense slide: facts can be fetched with fact_from
    big = "e" * 64
    rows = [_row(1, f"Line {i}", str(i), "Q4 FY25") for i in range(1, 121)]
    db2 = _build(
        tmp_path / "dense",
        [{"sha": big, "pdf": "big.pdf", "pages": [("Quarter results Q4 FY25", "Revenue words here enough for the slide.")],
          "rows": rows, "isin": "INE999Z01133", "symbol": "ZZDENSE", "company_name": "Dense Slide Limited"}],
        ["INE999Z01133,ZZDENSE,501133,Dense Slide Limited,"],
    )
    con = sqlite3.connect(db2)
    long_text = " ".join(f"fillerword{i}" for i in range(6000))
    con.execute("UPDATE page SET text=? WHERE page=1", (zlib.compress(long_text.encode(), 6),))
    con.commit()
    con.close()
    rd = da.read_slides(big, [1], db=db2)
    assert len(_compact(rd)) <= da.MAX_CHARS
    sl = rd["slides"][0]
    assert sl["facts_total"] == 120 and sl["facts_truncated"]["remaining"] > 0
    nxt = sl["facts_truncated"]["next_fact_from"]
    assert nxt == sl["facts_shown"] and f"fact_from={nxt}" in sl["facts_truncated"]["how"]
    first_amounts = {f["amount"] for f in sl["facts"]}
    rd2 = da.read_slides(big, [1], fact_from=nxt, db=db2)
    sl2 = rd2["slides"][0]
    assert sl2["facts_from"] == nxt and sl2["facts"] and not ({f["amount"] for f in sl2["facts"]} & first_amounts)
    # the FTS limit applies after the date cut-off and says when it was reached
    limit = "f" * 64

    def before(out):
        con = sqlite3.connect(out, isolation_level=None)
        con.executescript(ds.SCHEMA)
        con.executescript(ds.INDEXES)
        for i in range(520):
            sha = f"{i + 1:064x}"
            if sha == limit:
                continue
            did = con.execute(
                "INSERT INTO deck(sha256,known_at,title,isin,symbol,company_name,quarter) VALUES(?,?,?,?,?,?,?)",
                (sha, "2026-06-01T00:00:00", "Future filler", f"INE{i:09d}", f"F{i}", "Future Filler Ltd", "unknown"),
            ).lastrowid
            txt = "targetword future filler text"
            pid = con.execute(
                "INSERT INTO page(deck_id,page,source,heading,text) VALUES(?,?,?,?,?)",
                (did, 1, "reader", "Filler", zlib.compress(txt.encode(), 6)),
            ).lastrowid
            con.execute("INSERT INTO page_fts(rowid,body) VALUES(?,?)", (pid, txt))
        con.commit()
        con.close()

    db3 = _build(
        tmp_path / "limit",
        [{"sha": limit, "pdf": "f.pdf", "pages": [("Old result Q4 FY20", "targetword old result with enough words here.")],
          "rows": [_row(1, "Revenue", "10", "Q4 FY20")], "known_at": "2020-01-01T12:00:00", "isin": "INE999Z01144",
          "symbol": "ZZLIMIT", "company_name": "Limit Test Limited"}],
        ["INE999Z01144,ZZLIMIT,501144,Limit Test Limited,"],
        before=before,
    )
    old = da.search_slides(None, ["targetword"], as_of="2021-01-01", limit=5, db=db3)
    assert old["found"] and any(h["sha256"] == limit for h in old["hits"])
    full = da.search_slides(None, ["targetword"], limit=1, db=db3)
    assert full.get("fts_limit_reached") and full["fts_limit_reached"]["limit"] == 500
    assert "how" in full["fts_limit_reached"]


def test_point5_literal_words_refused_and_database_errors_raised(tmp_path):
    sha = "4" * 64
    pages = [("Quarter results Q4 FY25", "double quote common words or star with enough words on this slide.")]
    db = _build(
        tmp_path,
        [{"sha": sha, "pdf": "a.pdf", "pages": pages, "rows": None, "isin": "INE999Z01155", "symbol": "ZZLIT",
          "company_name": "Literal Test Limited"}],
        ["INE999Z01155,ZZLIT,501155,Literal Test Limited,"],
    )
    for bad in (['" OR *'], ["%"], [" , "], ["OR"], ["and", "not"]):
        with pytest.raises(ValueError) as ei:
            da.search_slides(None, bad, db=db)
        assert "refused" in str(ei.value)
    p = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", "-m", "reality_engine.scripts.deck_ask", "search_slides",
         json.dumps({"words": ['" OR *'], "db": str(db)})],
        cwd=str(Path(__file__).resolve().parents[2]), capture_output=True, text=True,
    )
    assert p.returncode == 2 and json.loads(p.stdout).get("refused") is True
    con = sqlite3.connect(db)
    con.execute("DROP TABLE page_fts")
    con.commit()
    con.close()
    with pytest.raises(sqlite3.Error):
        da.search_slides(None, ["revenue"], db=db)
    p2 = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", "-m", "reality_engine.scripts.deck_ask", "search_slides",
         json.dumps({"words": ["revenue"], "db": str(db)})],
        cwd=str(Path(__file__).resolve().parents[2]), capture_output=True, text=True,
    )
    assert p2.returncode == 1 and "error" in p2.stdout.lower() and "not found" not in p2.stdout.lower()


def test_point6_unseen_figure_reason_says_not_found_in_slide_text(tmp_path):
    sha = "5" * 64
    pages = [
        ("Short", "EBITDA words only"),
        ("Long quarter results Q1 FY27", "Revenue was 987 crore with enough words on this slide to have a text layer."),
    ]
    rows = [
        _row(1, "EBITDA", "999", "Q1 FY27"),
        _row(2, "EBITDA", "500", "Q1 FY27"),
    ]
    db = _build(
        tmp_path,
        [{"sha": sha, "pdf": "a.pdf", "pages": pages, "rows": rows, "isin": "INE999Z01166", "symbol": "ZZREASON",
          "company_name": "Reason Test Limited"}],
        ["INE999Z01166,ZZREASON,501166,Reason Test Limited,"],
    )
    rd = da.read_slides(sha, [1, 2], db=db)
    for slide in rd["slides"]:
        assert slide["text"].strip()
        fact = slide["facts"][0]
        assert fact["printed_sure"] is False
        assert "not found in the slide's text" in fact["printed_sure_reason"]
        assert "no text" not in fact["printed_sure_reason"].lower()
