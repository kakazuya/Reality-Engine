"""Typed model tools over the presentation store: periods, basis/part, as_of, ranking, CLI."""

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


def _row(
    page,
    metric,
    amount,
    period="",
    basis="",
    entity="",
    unit="Rs crore",
    series="",
    region="Table",
    qualifiers="",
    reader_status="printed",
    uncertainty="",
    evidence="",
    other="",
):
    return [
        str(page),
        region,
        metric,
        amount,
        unit,
        "INR",
        period,
        basis,
        entity,
        series,
        qualifiers,
        reader_status,
        uncertainty,
        evidence,
        other,
    ]


def _reply(folder, sha, first, last, rows):
    d = folder / "valid"
    d.mkdir(parents=True, exist_ok=True)
    event = {
        "response": {"output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(rows)}]}]}
    }
    with gzip.open(d / f"{sha[:8]}_{first}.gz", "at", encoding="utf-8") as f:
        f.write(
            json.dumps(
                {
                    "record_id": f"{sha[:8]}-{first}",
                    "doc": {"sha256": sha},
                    "pages": {"first": first, "last": last},
                    "completed_at": "2026-12-22T15:00:00+05:30",
                    "model": {"route": "go/reader-1"},
                    "prompt": {"template_sha256": "p1"},
                    "raw_final_event": json.dumps(event),
                }
            )
            + "\n"
        )


def _own_labels(p, number, rows, unprinted):
    """The figure's own period label beside its amount, as a slide prints it."""
    for i, r in enumerate(x for x in rows or () if str(x[0]) == str(number) and x[6] and x[3]
                          and x[3] not in unprinted):
        p.insert_text((50, 500 + 14 * i), f"{r[6]} {r[3]}", fontsize=8)


def _make_pdf(path, pages, rows=(), unprinted=()):
    pdf = pymupdf.open()
    for number, (heading, body) in enumerate(pages, 1):
        p = pdf.new_page()
        p.insert_text((50, 80), heading, fontsize=30)
        p.insert_text((50, 400), body, fontsize=9)
        _own_labels(p, number, rows, unprinted)
    pdf.save(path)


def _build(tmp_path, decks, companies, namechange=None, symbolchange=None, before=None):
    trial = tmp_path / "trial"
    (trial / "pdf").mkdir(parents=True)
    (trial / "arc/msi/capture/archive/valid").mkdir(parents=True)
    meta = []
    comp_rows = [x.split(",") for x in companies if x.strip()]
    for d in decks:
        sha = d["sha"]
        _make_pdf(trial / "pdf" / d["pdf"], d["pages"], d.get("rows") or (), d.get("unprinted") or ())
        sym = d.get("symbol", "")
        comp = next(
            (c for c in comp_rows if sym and len(c) > 1 and c[1].strip() == sym),
            comp_rows[0] if comp_rows else ["", "", "", ""],
        )
        meta.append(
            {
                "sha256": sha,
                "drive": d["pdf"],
                "isin": d.get("isin") or (comp[0] if comp else ""),
                "symbol": sym or (comp[1] if len(comp) > 1 else ""),
                "company_name": d.get("company_name") or (comp[3] if len(comp) > 3 else ""),
                "exchange": "BSE",
                "known_at": d.get("known_at", "2025-05-01T12:00:00"),
                "title": d.get("title", "Investor Presentation"),
            }
        )
        rows = d.get("rows")
        if rows is not None:
            _reply(trial / "arc/msi/capture/archive", sha, 1, len(d["pages"]), rows)
    (trial / "all.json").write_text(json.dumps(meta), encoding="utf-8")
    csv_path = tmp_path / "company_list.csv"
    csv_path.write_text(
        "isin,nse_symbol,bse_code,company_name,former_symbols\n" + "\n".join(companies) + "\n", encoding="utf-8"
    )
    if namechange:
        (tmp_path / "namechange.csv").write_text(
            "SYMBOL,OLD NAME OF THE COMPANY,NEW NAME OF THE COMPANY,EFFECTIVE DATE\n" + "\n".join(namechange) + "\n",
            encoding="utf-8",
        )
    if symbolchange:
        (tmp_path / "symbolchange.csv").write_text(
            "NAME OF THE COMPANY,OLD SYMBOL,NEW SYMBOL,EFFECTIVE DATE\n" + "\n".join(symbolchange) + "\n",
            encoding="utf-8",
        )
    out = tmp_path / "decks.db"
    if before:
        before(out)
    # Planted filler rows are on no deck list; a named selection adds beside them, a full build refuses (shorter list).
    ds.build(trial, out, only={d["sha256"] for d in meta} if before else None)
    return out


def _period_store(tmp_path):
    sha = "a" * 64
    pages = [
        ("Quarter results Q4 FY24", "Revenue was 2258 crore this quarter with enough words on this slide."),
        ("Annual results FY24", "Revenue was 7718 crore this year with enough words on this slide."),
    ]
    rows = [_row(1, "Revenue", "2258", "Q4 FY24"), _row(2, "Revenue", "7718", "FY24")]
    return _build(
        tmp_path,
        [{"sha": sha, "pdf": "a.pdf", "pages": pages, "rows": rows, "known_at": "2024-05-28T12:00:00"}],
        ["INE999Z01001,ZZTEST,500001,Testco Limited,"],
    )


def test_quarter_against_year_and_period_length(tmp_path):
    db = _period_store(tmp_path)
    out = da.search_slides("ZZTEST", ["revenue"], period="FY24", as_of="2025-01-01", db=db)
    assert out["found"] and [(h["slide"], h["period"]) for h in out["hits"]] == [(2, "Q4FY24")]
    rd = da.read_slides("a" * 64, [1, 2], period="FY24", as_of="2025-01-01", db=db)
    assert [s["slide"] for s in rd["slides"]] == [2] and rd.get("no_period_slide") == [1]
    facts = rd["slides"][0]["facts"]
    assert [f["amount"] for f in facts] == ["7718"] and facts[0]["period_len"] == "year"
    q = da.read_slides("a" * 64, [1], period="Q4FY24", as_of="2025-01-01", db=db)
    assert [x["amount"] for x in q["slides"][0]["facts"]] == ["2258"]
    assert q["slides"][0]["facts"][0]["period_len"] == "quarter"
    with pytest.raises(ValueError):
        da.search_slides("ZZTEST", ["revenue"], period="Q1", db=db)
    with pytest.raises(ValueError):
        da.search_slides("ZZTEST", ["revenue"], period="Q1 2024", db=db)


def _basis_store(tmp_path):
    sha = "b" * 64
    pages = [
        ("Quarter results Q4 FY25", "Revenue was reported for this quarter with enough words here."),
        ("Segment results Q4 FY25", "Aerospace and Plastics segment revenue with enough words here."),
    ]
    rows = [
        _row(1, "Revenue", "100", "Q4 FY25", basis="Standalone"),
        _row(1, "Revenue", "200", "Q4 FY25", basis="Consolidated"),
        _row(2, "Revenue", "500", "Q4 FY25", basis="Consolidated", series="Aerospace", region="Segment Results"),
        _row(2, "Revenue", "600", "Q4 FY25", basis="Consolidated", series="Plastics", region="Segment Results"),
    ]
    # A settled part needs independent issuer figures on two other pages.
    for no in (3, 4):
        pages.append(("Segment results", "Aerospace 21 Plastics 42"))
        for name, value in (("Aerospace", "21"), ("Plastics", "42")):
            rows.append(_row(no, "Sales", value, "FY24", series=name, region="Segment results"))
    return _build(
        tmp_path,
        [{"sha": sha, "pdf": "b.pdf", "pages": pages, "rows": rows}],
        ["INE999Z01002,ZZBASIS,500002,Basis Test Limited,"],
    )


def test_basis_and_part_filters_and_nearest_marked(tmp_path):
    db = _basis_store(tmp_path)
    sha = "b" * 64
    a = da.read_slides(sha, [1], period="Q4FY25", basis="standalone", db=db)
    assert [f["amount"] for f in a["slides"][0]["facts"]] == ["100"]
    assert all(f["basis"] == "standalone" for f in a["slides"][0]["facts"])
    c = da.read_slides(sha, [1], period="Q4FY25", basis="consolidated", db=db)
    assert [f["amount"] for f in c["slides"][0]["facts"]] == ["200"]
    p = da.read_slides(sha, [2], period="Q4FY25", part="aerospace", db=db)
    assert [f["amount"] for f in p["slides"][0]["facts"]] == ["500"]
    assert p["slides"][0]["facts"][0]["part"] == "Aerospace"
    bad = da.read_slides(sha, [2], period="Q4FY25", basis="standalone", part="aerospace", db=db)
    assert bad["found"] is False and "not found" in bad["message"]
    assert any("another_basis" in x or "another_part" in x for x in bad["nearest"])
    s = da.search_slides("ZZBASIS", ["revenue"], period="Q4FY25", basis="standalone", part="aerospace", db=db)
    assert s["found"] is False and "not found" in s["message"]
    assert any("another_basis" in x or "another_part" in x for x in s["nearest_other"])
    ok = da.search_slides("ZZBASIS", ["revenue"], period="Q4FY25", basis="consolidated", part="plastics", db=db)
    assert ok["found"] and any(h["slide"] == 2 for h in ok["hits"])
    assert da.search_slides("ZZBASIS", ["revenue"], period="Q4FY25", basis="standalone", db=db)["found"]


def test_slide_without_date_not_served_for_period_and_bad_q1_rejected(tmp_path):
    sha = "c" * 64
    pages = [
        ("Q4 FY24 results", "Revenue for the quarter with enough words on the slide."),
        ("Notes", "Revenue outlook commentary without any dated chart or table on this slide."),
    ]
    rows = [_row(1, "Revenue", "2258", "Q4 FY24")]
    db = _build(
        tmp_path,
        [{"sha": sha, "pdf": "c.pdf", "pages": pages, "rows": rows, "known_at": "2024-05-28T12:00:00"}],
        ["INE999Z01001,ZZTEST,500001,Testco Limited,"],
    )
    out = da.search_slides("ZZTEST", ["revenue"], period="Q4FY24", as_of="2025-01-01", db=db)
    assert out["found"] and {h["slide"] for h in out["hits"]} == {1}
    rd = da.read_slides(sha, [2], period="Q4FY24", db=db)
    assert rd["found"] is False and rd.get("no_period_slide") == [2]
    with pytest.raises(ValueError):
        da.search_slides("ZZTEST", ["revenue"], period="Q1 2024", db=db)


def test_as_of_timezone_and_dated_name_change(tmp_path):
    sha = "d" * 64
    pages = [("Quarter results Q4 FY24", "Revenue was 100 crore with enough words on this slide.")]
    rows = [_row(1, "Revenue", "100", "Q4 FY24")]
    db = _build(
        tmp_path,
        [
            {
                "sha": sha,
                "pdf": "d.pdf",
                "pages": pages,
                "rows": rows,
                "known_at": "2025-01-01T00:00:00+05:30",
                "company_name": "New Name Limited",
                "symbol": "NEW",
            }
        ],
        ["INE999Z01005,NEW,500005,New Name Limited,"],
        ["NEW,Old Name Limited,New Name Limited,27-JUL-2026"],
        ["New Name Limited,OLD,NEW,27-JUL-2026"],
    )
    before = da.find_company("Old Name", as_of="2026-07-26T23:00:00+05:30", db=db)
    assert before["candidates"][0]["company"] == "Old Name Limited" and before["candidates"][0]["symbol"] == "OLD"
    assert da.find_company("New Name", as_of="2026-07-26T23:00:00+05:30", db=db)["found"] is False
    after = da.find_company("Old Name", as_of="2026-12-22", db=db)
    c = after["candidates"][0]
    assert c["company"] == "New Name Limited" and c["symbol"] == "NEW" and "Old Name Limited" in c["former_names"]
    # timezone-aware cutoff includes 2025-01-01T00:00:00+05:30 = 2024-12-31T18:30Z
    tz = da.list_slides("Old Name", as_of="2024-12-31T20:00:00+00:00", db=db)
    assert tz["found"] is True and tz["company"]["company"] == "Old Name Limited"
    assert da.list_slides("Old Name", as_of="2024-12-31T18:00:00+00:00", db=db)["found"] is False
    rd = da.read_slides(sha, [1], as_of="2024-12-31T20:00:00+00:00", db=db)
    assert rd["found"] and rd["company"] == "Old Name Limited"
    assert da.read_slides(sha, [1], as_of="2024-12-31T18:00:00+00:00", db=db)["found"] is False


def test_former_name_later_owned_by_another_company_not_linked_wrong(tmp_path):
    b, k = "e" * 64, "f" * 64
    pages = [("Q4 FY26 results", "Revenue 10 crore with enough words on this slide.")]
    rows = [_row(1, "Revenue", "10", "Q4 FY26")]
    db = _build(
        tmp_path,
        [
            {
                "sha": b,
                "pdf": "b.pdf",
                "pages": pages,
                "rows": rows,
                "isin": "INE836A01035",
                "symbol": "BSOFT",
                "company_name": "BIRLASOFT LIMITED",
            },
            {
                "sha": k,
                "pdf": "k.pdf",
                "pages": pages,
                "rows": rows,
                "isin": "INE04I401011",
                "symbol": "KPITTECH",
                "company_name": "KPIT Technologies Limited",
            },
        ],
        ["INE836A01035,BSOFT,532400,BIRLASOFT LIMITED,", "INE04I401011,KPITTECH,542651,KPIT Technologies Limited,"],
        ["BSOFT,KPIT Technologies Limited,BIRLASOFT LIMITED,26-FEB-2019"],
        ["BIRLASOFT LIMITED,KPIT,BSOFT,26-FEB-2019"],
    )
    no_ident = str(tmp_path / "no_identity.duckdb")
    out = da.find_company("KPIT Technologies", db=db, identity_db=no_ident)
    names = [c["company"] for c in out["candidates"]]
    assert names and all("BIRLA" not in x for x in names) and any("KPIT" in x for x in names)
    out2 = da.find_company("KPIT", db=db, identity_db=no_ident)
    assert all("BIRLA" not in c["company"] for c in out2.get("candidates", []))


def test_global_search_uses_ranking_not_first_400_pages(tmp_path):
    target = "g" * 64
    pages = [("Unique target", "alpha beta rare target words with enough text on this slide.")]
    rows = [_row(1, "Revenue", "10", "Q4 FY24")]

    def before(out):
        con = sqlite3.connect(out, isolation_level=None)
        con.executescript(ds.SCHEMA)
        con.executescript(ds.INDEXES)
        for i in range(450):
            sha = f"{i:064x}"
            deck_id = con.execute(
                "INSERT INTO deck(sha256,known_at,title,isin,symbol,company_name,quarter) VALUES(?,?,?,?,?,?,?)",
                (
                    sha,
                    "2020-01-01T00:00:00",
                    "Old filler presentation",
                    f"INE{i:09d}",
                    f"OLD{i}",
                    "Old Filler Limited",
                    "unknown",
                ),
            ).lastrowid
            txt = "alpha filler text"
            pid = con.execute(
                "INSERT INTO page(deck_id,page,source,heading,text) VALUES(?,?,?,?,?)",
                (deck_id, 1, "reader", "Filler", zlib.compress(txt.encode(), 6)),
            ).lastrowid
            con.execute("INSERT INTO page_fts(rowid,body) VALUES(?,?)", (pid, txt))
        con.commit()
        con.close()

    trial_deck = [
        {
            "sha": target,
            "pdf": "g.pdf",
            "pages": pages,
            "rows": rows,
            "known_at": "2026-05-01T12:00:00",
            "isin": "INE999Z01001",
            "symbol": "ZZTEST",
            "company_name": "Testco Limited",
        }
    ]
    # build the synthetic store first, then add the target deck through main build
    tmp = tmp_path
    dss = _build(tmp, trial_deck, ["INE999Z01001,ZZTEST,500001,Testco Limited,"], before=before)
    out = da.search_slides(None, ["alpha", "beta"], as_of="2026-12-22", limit=3, db=dss)
    assert out["found"] and any(h["sha256"] == target for h in out["hits"]), out


def test_weak_flag_and_as_of_hides_later_file(tmp_path):
    old, new = "1" * 64, "2" * 64
    pages = [("Quarter results Q4 FY24", "Revenue was 100 crore with enough words on this slide.")]
    rows = [_row(1, "Revenue", "100", "Q4 FY24")]
    db = _build(
        tmp_path,
        [
            {
                "sha": old,
                "pdf": "o.pdf",
                "pages": pages,
                "rows": rows,
                "known_at": "2024-05-01T12:00:00",
                "isin": "INE999Z01001",
                "symbol": "ZZTEST",
                "company_name": "Testco Limited",
            },
            {
                "sha": new,
                "pdf": "n.pdf",
                "pages": pages,
                "rows": rows,
                "known_at": "2025-05-01T12:00:00",
                "isin": "INE999Z01001",
                "symbol": "ZZTEST",
                "company_name": "Testco Limited",
            },
        ],
        ["INE999Z01001,ZZTEST,500001,Testco Limited,"],
    )
    got = da.search_slides("ZZTEST", ["revenue"], as_of="2024-12-31", db=db)
    assert got["found"] and all(h["sha256"] == old for h in got["hits"]) and got["weak"] is False
    assert da.read_slides(new, [1], as_of="2024-12-31", db=db)["found"] is False
    w = da.search_slides("ZZTEST", ["zebraword"], as_of="2026-01-01", db=db)
    assert w["found"] is False and w["weak"] is True and "not found" in w["message"]


def test_list_slides_compact_for_sixty_slides_and_cli(tmp_path):
    sha = "3" * 64
    pages = [
        (f"Slide {i} heading", f"Body words for slide {i} with enough words to count as page text.")
        for i in range(1, 61)
    ]
    db = _build(
        tmp_path,
        [
            {
                "sha": sha,
                "pdf": "s.pdf",
                "pages": pages,
                "rows": [],
                "known_at": "2024-05-01T12:00:00",
                "isin": "INE999Z01001",
                "symbol": "ZZTEST",
                "company_name": "Testco Limited",
            }
        ],
        ["INE999Z01001,ZZTEST,500001,Testco Limited,"],
    )
    out = da.list_slides("ZZTEST", db=db)
    assert len(out["slides"]) == 60
    assert len(json.dumps(out, ensure_ascii=False, separators=(",", ":"))) < 16000
    p = subprocess.run(
        [
            sys.executable,
            "-B",
            "-X",
            "utf8",
            "-m",
            "reality_engine.scripts.deck_ask",
            "find_company",
            json.dumps({"text": "ZZTEST", "db": str(db)}),
        ],
        cwd=str(Path(__file__).resolve().parents[2]),
        capture_output=True,
        text=True,
    )
    assert p.returncode == 0 and json.loads(p.stdout)["candidates"][0]["symbol"] == "ZZTEST"


def test_reuses_lookup_and_has_no_absolute_paths():
    root = Path(__file__).resolve().parents[2] / "reality_engine" / "scripts"
    src = (root / "deck_ask_store.py").read_text(encoding="utf-8") + (root / "deck_ask.py").read_text(encoding="utf-8")
    assert "D:/Eastern" not in src and "D:\\Eastern" not in src
    assert "connect_ro" in src and "lookup.evidence" in src


def test_reader_status_uncertainty_and_chart_readings(tmp_path):
    sha = "4" * 64
    pages = [
        (
            "Quarter results Q1 FY27",
            "Normalized EBITDA bar chart with no printed value, Revenue 100 crore and enough words here.",
        ),
        ("Annual estimates FY26", "Est. CAGR 10.8% for FY26 with enough words on this slide here."),
    ]
    rows = [
        _row(
            1,
            "Normalized EBITDA",
            "~25",
            "Q1 FY27",
            reader_status="estimate",
            uncertainty="range about 24-26; visual comparison of bar height",
            evidence="light blue bar, no printed value",
        ),
        _row(1, "Revenue", "100", "Q1 FY27"),
        _row(1, "PAT", "~10", "Q1 FY27", reader_status="estimate", uncertainty="bar height about 9-11"),
        _row(1, "PAT", "20", "Q1 FY27"),
        _row(
            2,
            "Est. CAGR",
            "10.8",
            "FY26",
            unit="%",
            reader_status="estimate",
            uncertainty="Company estimate printed as Est. CAGR",
        ),
        _row(2, "Small mark", "1/1", "FY26", unit="", reader_status="unreadable", uncertainty="too small to read"),
        _row(2, "Missing figure", "5", "FY26", unit="", reader_status="none", uncertainty="not readable"),
    ]
    db = _build(
        tmp_path,
        [{"sha": sha, "pdf": "r.pdf", "pages": pages, "unprinted": {"~25", "~10"}, "rows": rows, "known_at": "2026-08-01T12:00:00"}],
        ["INE999Z01010,ZZSTAT,500010,Status Test Limited,"],
    )
    rd = da.read_slides(sha, [1, 2], db=db)
    facts = {f["metric"]: f for s in rd["slides"] for f in s["facts"]}
    chart = facts["Normalized EBITDA"]
    assert chart["reader_status"] == "estimate"
    assert "24-26" in chart["uncertainty"]
    assert chart["printed_sure"] is False and "figure_seen" in chart and chart["figure_seen"] in ("picture", "no_text")
    assert "read from the height of a bar, not printed" in json.dumps(chart)
    rev = facts["Revenue"]
    assert rev["reader_status"] == "printed" and rev["figure_seen"] == "text" and rev["uncertainty"] == ""
    assert rev["printed_sure"] is True and "printed_sure_reason" not in rev
    printed_est = facts["Est. CAGR"]
    assert printed_est["reader_status"] == "estimate" and "10.8" in printed_est["amount"]
    assert printed_est["printed_sure"] is False and "uncertainty" in printed_est
    assert "read from the height of a bar, not printed" not in json.dumps(printed_est)
    assert facts["Small mark"]["reader_status"] == "unreadable" and "too small" in facts["Small mark"]["uncertainty"]
    assert facts["Small mark"]["printed_sure"] is False and facts["Small mark"]["printed_sure_reason"]
    assert (
        facts["Missing figure"]["reader_status"] == "none" and "not readable" in facts["Missing figure"]["uncertainty"]
    )
    assert facts["Missing figure"]["printed_sure"] is False and facts["Missing figure"]["printed_sure_reason"]


def test_one_reader_only_adds_note_without_changing_confidence(tmp_path):
    sha = "b" * 64
    pages = [("Results", "Revenue 100 EBITDA 50 PAT 25 Margin 12%")]
    rows = [
        _row(1, "Revenue", "100", "FY26", unit="Rs crore", other="read_by=paddle; agreed=one reader only"),
        _row(1, "EBITDA", "50", "FY26", unit="Rs crore", other="read_by=gemma; agreed=yes"),
        _row(1, "PAT", "25", "FY26", unit="Rs crore", other=""),
        _row(1, "Margin", "12%", "FY26", unit="%", reader_status="estimate",
             uncertainty="Company estimate", other="read_by=gemma; agreed=one reader only"),
    ]
    db = _build(
        tmp_path,
        [{"sha": sha, "pdf": "o.pdf", "pages": pages, "rows": rows, "known_at": "2026-08-01T12:00:00"}],
        ["INE999Z01011,ZZONE,500011,One Reader Limited,"],
    )
    rd = da.read_slides(sha, [1], db=db)
    facts = {f["metric"]: f for s in rd["slides"] for f in s["facts"]}
    assert facts["Revenue"]["printed_sure"] is True
    assert facts["Revenue"]["reader_note"] == "read by one reader, not confirmed by the second"
    assert facts["EBITDA"]["printed_sure"] is True and "reader_note" not in facts["EBITDA"]
    assert facts["PAT"]["printed_sure"] is True and "reader_note" not in facts["PAT"]
    assert facts["Margin"]["printed_sure"] is False
    assert "marked as an estimate by the reader" in facts["Margin"]["reader_note"]
    assert "read by one reader, not confirmed by the second" in facts["Margin"]["reader_note"]


def test_period_spelling_variants_in_one_shared_parser():
    from reality_engine.scripts import deck_ask_store as st

    cases = {
        "9MFY22": ("9MFY22", "nine_months", "2021-12-31"),
        "9M FY22": ("9MFY22", "nine_months", "2021-12-31"),
        "9m fy 2022": ("9MFY22", "nine_months", "2021-12-31"),
        "H1 FY22": ("H1FY22", "half", "2021-09-30"),
        "1HFY22": ("H1FY22", "half", "2021-09-30"),
        "Q1 FY22": ("Q1FY22", "quarter", "2021-06-30"),
        "1QFY22": ("Q1FY22", "quarter", "2021-06-30"),
        "q1-fy22": ("Q1FY22", "quarter", "2021-06-30"),
        "FY22": ("FY22", "year", "2022-03-31"),
        "FY 2021-22": ("FY22", "year", "2022-03-31"),
        "FY2022": ("FY22", "year", "2022-03-31"),
    }
    for text, (label, kind, end) in cases.items():
        got = st.period_spec(text)
        assert (got["label"], got["kind"], got["end"]) == (label, kind, end), text


def test_exact_symbol_isin_and_former_symbol_win_and_ambiguous_lists_isins(tmp_path):
    sha = "5" * 64
    pages = [("Quarter results Q4 FY25", "Revenue was 100 crore with enough words on this slide.")]
    rows = [_row(1, "Revenue", "100", "Q4 FY25")]
    db = _build(
        tmp_path,
        [
            {
                "sha": sha,
                "pdf": "s.pdf",
                "pages": pages,
                "rows": rows,
                "isin": "INE999Z01011",
                "symbol": "VISHNU",
                "company_name": "Vishnu Chemicals Limited",
                "known_at": "2025-05-01T12:00:00",
            },
            {
                "sha": "6" * 64,
                "pdf": "t.pdf",
                "pages": pages,
                "rows": rows,
                "isin": "INE999Z01012",
                "symbol": "VPRPL",
                "company_name": "Vishnu Prakash R Punglia Limited",
                "known_at": "2025-05-01T12:00:00",
            },
            {
                "sha": "7" * 64,
                "pdf": "u.pdf",
                "pages": pages,
                "rows": rows,
                "isin": "INE999Z01013",
                "symbol": "AEROFLEX",
                "company_name": "Aeroflex Industries Limited",
                "known_at": "2025-05-01T12:00:00",
            },
            {
                "sha": "8" * 64,
                "pdf": "v.pdf",
                "pages": pages,
                "rows": rows,
                "isin": "INE999Z01014",
                "symbol": "AERONEU",
                "company_name": "Aeroflex Neu Limited",
                "known_at": "2025-05-01T12:00:00",
            },
        ],
        [
            "INE999Z01011,VISHNU,500011,Vishnu Chemicals Limited,",
            "INE999Z01012,VPRPL,500012,Vishnu Prakash R Punglia Limited,",
            "INE999Z01013,AEROFLEX,500013,Aeroflex Industries Limited,",
            "INE999Z01014,AERONEU,500014,Aeroflex Neu Limited,",
        ],
        ["VISHNU,Old Vishnu Limited,Vishnu Chemicals Limited,01-JAN-2020"],
        ["Vishnu Chemicals Limited,OLDVISH,VISHNU,01-JAN-2020"],
    )
    # an exact symbol must not hide another distinct ISIN whose name holds that word
    for company, want_isins in (
        ("VISHNU", {"INE999Z01011", "INE999Z01012"}),
        ("AEROFLEX", {"INE999Z01013", "INE999Z01014"}),
    ):
        got = da.list_slides(company, db=db)
        assert got["found"] is False and got.get("ambiguous") is True, (company, got)
        assert {c["isin"] for c in got["candidates"]} == want_isins
    for company, want in (
        ("VPRPL", "VPRPL"),
        ("AERONEU", "AERONEU"),
        ("INE999Z01012", "VPRPL"),
        ("OLDVISH", "VISHNU"),
    ):
        got = da.list_slides(company, db=db)
        assert got["found"] is True, (company, got)
        assert got["company"]["symbol"] == want


def test_near_spelling_british_american_and_typos(tmp_path):
    sha = "9" * 64
    pages = [("Quarter results Q4 FY25", "Revenue was 100 crore with enough words on this slide.")]
    rows = [_row(1, "Revenue", "100", "Q4 FY25")]
    db = _build(
        tmp_path,
        [
            {
                "sha": sha,
                "pdf": "s.pdf",
                "pages": pages,
                "rows": rows,
                "isin": "INE999Z01021",
                "symbol": "DEEPAKFERT",
                "company_name": "Deepak Fertilizers and Petrochemicals Corporation Limited",
            },
            {
                "sha": "a" * 64,
                "pdf": "t.pdf",
                "pages": pages,
                "rows": rows,
                "isin": "INE999Z01022",
                "symbol": "DEEPAKNIT",
                "company_name": "Deepak Nitrite Limited",
            },
            {
                "sha": "b" * 64,
                "pdf": "u.pdf",
                "pages": pages,
                "rows": rows,
                "isin": "INE999Z01023",
                "symbol": "POLYPLEX",
                "company_name": "Polyplex Corporation Limited",
            },
        ],
        [
            "INE999Z01021,DEEPAKFERT,500021,Deepak Fertilizers and Petrochemicals Corporation Limited,",
            "INE999Z01022,DEEPAKNIT,500022,Deepak Nitrite Limited,",
            "INE999Z01023,POLYPLEX,500023,Polyplex Corporation Limited,",
        ],
    )
    for text in ("deepak fertiliser", "deepak fertilizer"):
        got = da.find_company(text, db=db)
        assert got["found"] and got["candidates"][0]["symbol"] == "DEEPAKFERT", (text, got)
    for typo, want in (("deepak fertlizer", "DEEPAKFERT"), ("polyplx", "POLYPLEX")):
        got = da.find_company(typo, db=db)
        assert got["found"] is False and not got["candidates"]
        assert got["did_you_mean"][0]["symbol"] == want and "did you mean" in got["message"]
        assert "presentations" not in got["did_you_mean"][0]
    assert da.list_slides("polyplx", db=db)["found"] is False
    assert da.list_slides("POLYPLEX", db=db)["found"] is True
    multi = da.find_company("deepak", db=db)
    assert len({c["symbol"] for c in multi["candidates"]}) >= 2
    amb = da.search_slides("deepak", ["revenue"], db=db)
    assert amb["found"] is False and amb.get("ambiguous") is True
    assert all(c.get("isin") for c in amb["candidates"])


def test_search_slides_period_text_and_month_slides_not_dropped(tmp_path):
    a, b = "c" * 64, "d" * 64
    pages_a = [
        (
            "New units added in FY 2022-23",
            "New units opened at Rourkela Delhi Chennai and Bangalore with enough words.",
        ),
        ("Quarter results Q1 FY24", "Revenue was 30 crore this quarter with enough words on this slide."),
    ]
    rows_a = [_row(2, "Revenue", "30", "Q1FY24", entity="APOLLO SINDOORI")]
    pages_b = [
        ("Quarter results Q3 FY26", "Revenue was 100 crore this quarter with enough words on this slide."),
        (
            "Ready To Take-Off",
            "Capacity Utilization: ~89%. Dec'25 Sales Volume: ~370 K Ton. Current Annual Capacity: 5 Mn Ton.",
        ),
    ]
    rows_b = [
        _row(1, "Revenue", "100", "Q3FY26"),
        _row(2, "Capacity Utilization", "~89", "Dec'25", unit="%", reader_status="printed"),
        _row(2, "Dec'25 Sales Volume", "~370", "Dec'25", unit="K Ton", reader_status="printed"),
    ]
    db = _build(
        tmp_path,
        [
            {
                "sha": a,
                "pdf": "a.pdf",
                "pages": pages_a,
                "rows": rows_a,
                "known_at": "2023-09-28T12:00:00",
                "isin": "INE999Z01031",
                "symbol": "APOLSIN",
                "company_name": "Apollo Sindoori Hotels Limited",
            },
            {
                "sha": b,
                "pdf": "b.pdf",
                "pages": pages_b,
                "rows": rows_b,
                "known_at": "2026-01-22T12:00:00",
                "isin": "INE999Z01032",
                "symbol": "APLAPOLLO",
                "company_name": "APL Apollo Tubes Limited",
            },
        ],
        [
            "INE999Z01031,APOLSIN,500031,Apollo Sindoori Hotels Limited,",
            "INE999Z01032,APLAPOLLO,500032,APL Apollo Tubes Limited,",
        ],
    )
    s = da.search_slides("APOLSIN", ["new", "units"], period="FY23", db=db)
    assert s["found"] and any(h["slide"] == 1 for h in s["hits"])
    s2 = da.search_slides("APLAPOLLO", ["capacity", "utilization"], period="2025-12-31", db=db)
    assert s2["found"] and any(h["slide"] == 2 for h in s2["hits"])
    s3 = da.search_slides("APLAPOLLO", ["capacity", "utilization"], period="Q3FY26", db=db)
    assert s3["found"] and any(h["slide"] == 2 for h in s3["hits"])


def _identity_sample(path):
    import duckdb

    con = duckdb.connect(str(path))
    con.execute(
        "CREATE TABLE security(security_id VARCHAR, primary_isin VARCHAR, isin_current VARCHAR, "
        "name_current VARCHAR, nse_symbol_current VARCHAR)"
    )
    con.execute(
        "CREATE TABLE security_name(security_id VARCHAR, attr VARCHAR, value VARCHAR, valid_from DATE, "
        "valid_to DATE, observed_from DATE, observed_to DATE, exchange VARCHAR, source VARCHAR)"
    )
    securities = [
        (
            "SEC_INE999Z01041",
            "INE999Z01041",
            "Primo Chemicals Limited",
            "PRIMO",
            [
                ("Punjab Alkalies and Chemicals Limited", "2010-01-01", "2020-12-31", "NSE namechange.csv"),
                ("Primo Chemicals Limited", "2021-01-01", None, "px_nse"),
            ],
        ),
        (
            "SEC_INE999Z01042",
            "INE999Z01042",
            "VARVEE GLOBAL LIMITED",
            "VGL",
            [
                ("Aarvee Denims Limited", "2010-01-01", "2020-12-31", "NSE namechange.csv"),
                ("VARVEE GLOBAL LIMITED", "2021-01-01", None, "px_nse"),
            ],
        ),
        (
            "SEC_INE999Z01043",
            "INE999Z01043",
            "Bharat Coking Coal Limited",
            "BHARATCOAL",
            [("BCCL", "2010-01-01", None, "px_nse"), ("Bharat Coking Coal Limited", "2010-01-01", None, "px_nse")],
        ),
    ]
    for sid, isin, name, sym, names in securities:
        con.execute("INSERT INTO security VALUES(?,?,?,?,?)", [sid, isin, isin, name, sym])
        con.execute(
            "INSERT INTO security_name VALUES(?,?,?,?,?,?,?,?,?)",
            [sid, "isin", isin, None, None, "2010-01-01", "2026-12-05", None, "ISIN_SINGLE"],
        )
        con.execute(
            "INSERT INTO security_name VALUES(?,?,?,?,?,?,?,?,?)",
            [sid, "nse_symbol", sym, "2010-01-01", None, "2010-01-01", "2026-12-05", "NSE", "px_nse"],
        )
        for nm, vf, vt, src in names:
            con.execute(
                "INSERT INTO security_name VALUES(?,?,?,?,?,?,?,?,?)", [sid, "name", nm, vf, vt, vf, vt, "NSE", src]
            )
    con.close()


def test_identity_former_short_names_and_brand_on_slides(tmp_path):
    sha = "e" * 64
    pages = [
        ("Quarter results Q4 FY25", "Revenue was 100 crore. Phoenix and TradeUNO products with enough words here.")
    ]
    rows = [_row(1, "Revenue", "100", "Q4 FY25")]
    db = _build(
        tmp_path,
        [
            {
                "sha": sha,
                "pdf": "p.pdf",
                "pages": pages,
                "rows": rows,
                "isin": "INE999Z01041",
                "symbol": "PRIMO",
                "company_name": "Primo Chemicals Limited",
            },
            {
                "sha": "f" * 64,
                "pdf": "q.pdf",
                "pages": pages,
                "rows": rows,
                "isin": "INE999Z01042",
                "symbol": "VGL",
                "company_name": "VARVEE GLOBAL LIMITED",
            },
            {
                "sha": "1" * 64,
                "pdf": "r.pdf",
                "pages": pages,
                "rows": rows,
                "isin": "INE999Z01043",
                "symbol": "BHARATCOAL",
                "company_name": "Bharat Coking Coal Limited",
            },
            {
                "sha": "2" * 64,
                "pdf": "s.pdf",
                "pages": pages,
                "rows": rows,
                "isin": "INE999Z01044",
                "symbol": "NITIRAJ",
                "company_name": "Nitiraj Engineers Limited",
            },
        ],
        [
            "INE999Z01041,PRIMO,500041,Primo Chemicals Limited,",
            "INE999Z01042,VGL,500042,VARVEE GLOBAL LIMITED,",
            "INE999Z01043,BHARATCOAL,500043,Bharat Coking Coal Limited,",
            "INE999Z01044,NITIRAJ,500044,Nitiraj Engineers Limited,",
        ],
    )
    ident = tmp_path / "identity.db"
    _identity_sample(ident)
    for text, sym in (("Punjab Alkalies", "PRIMO"), ("Aarvee Denims", "VGL"), ("BCCL", "BHARATCOAL")):
        got = da.find_company(text, db=db, identity_db=ident)
        assert got["found"] and got["candidates"][0]["symbol"] == sym, (text, got)
    brand = da.dispatch("find_company", {"text": "Phoenix", "db": str(db), "identity_db": str(ident)})
    assert brand["found"] and any(c["symbol"] == "NITIRAJ" for c in brand.get("candidates", []))
    assert all("found on slides, not a company name" in (c.get("matched") or "") for c in brand["candidates"])
    assert all(c.get("isin") for c in brand["candidates"])
