"""Regression tests for the nine review repairs on the question tools (T-258)."""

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
from reality_engine.scripts import deck_ask_store as st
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


def _reply(folder, sha, first, last, rows, kind="valid"):
    d = folder / kind
    d.mkdir(parents=True, exist_ok=True)
    event = {
        "response": {"output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(rows)}]}]}
    }
    with gzip.open(d / f"{sha[:8]}_{first}.gz", "at", encoding="utf-8") as fh:
        fh.write(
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
        p.insert_text((50, 80), heading, fontsize=24)
        p.insert_text((50, 300), body, fontsize=8)
        _own_labels(p, number, rows, unprinted)
    pdf.save(path)


def _build(tmp_path, decks, companies, catalogue=None):
    trial = tmp_path / "trial"
    (trial / "pdf").mkdir(parents=True, exist_ok=True)
    (trial / "arc/msi/capture/archive/valid").mkdir(parents=True, exist_ok=True)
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
        if d.get("quarantine_rows") is not None:
            _reply(trial / "arc/msi/capture/archive", sha, 1, 1, d["quarantine_rows"], kind="quarantine")
    (trial / "all.json").write_text(json.dumps(meta), encoding="utf-8")
    (tmp_path / "company_list.csv").write_text(
        "isin,nse_symbol,bse_code,company_name,former_symbols\n" + "\n".join(companies) + "\n", encoding="utf-8"
    )
    out = tmp_path / "decks.db"
    cat_path = None
    if catalogue:
        cat_path = tmp_path / "catalogue.csv"
        cat_path.write_text(
            "sha256,isin,company_name,symbol,quarter,quarter_certain,known_at\n" + "\n".join(catalogue) + "\n",
            encoding="utf-8",
        )
    ds.build(trial, out, catalogue_csv=cat_path)
    return out


def _compact(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def test_point1_trust_rule_carries_view_fields_and_marks_unsure(tmp_path):
    sha = "1" * 64
    pages = [
        (
            "Quarter results Q1 FY27",
            "Revenue was 987 crore. PAT 50 crore. EBITDA chart shown. Extra words fill this slide text here.",
        ),
    ]
    rows = [
        _row(1, "Revenue", "987", "Q1 FY27", basis="Consolidated", reader_status="printed", uncertainty="blurred scan"),
        _row(1, "Cost", "888", "Q1 FY27", basis="Consolidated", reader_status="printed"),
        _row(1, "PAT", "50", "Q1 FY27", basis="Consolidated", reader_status="printed"),
        _row(
            1,
            "EBITDA",
            "~25",
            "Q1 FY27",
            basis="Consolidated",
            reader_status="estimate",
            uncertainty="bar height about 24-26",
            evidence="no printed value",
        ),
    ]
    db = _build(
        tmp_path,
        [{"sha": sha, "pdf": "a.pdf", "pages": pages, "unprinted": {"888", "~25"}, "rows": rows, "known_at": "2026-07-01T12:00:00"}],
        ["INE999Z01001,ZZTRUST,500001,Trust Test Limited,"],
    )
    rd = da.read_slides(sha, [1], db=db)
    facts = {f["metric"]: f for f in rd["slides"][0]["facts"]}
    for f in facts.values():
        for key in ("figure_seen", "reader_status", "uncertainty", "printed_sure"):
            assert key in f, (key, f)
    rev = facts["Revenue"]
    assert rev["reader_status"] == "printed" and rev["figure_seen"] == "text"
    assert rev["uncertainty"] == "blurred scan" and rev["printed_sure"] is False
    assert "blurred scan" in rev["printed_sure_reason"]
    cost = facts["Cost"]
    assert cost["figure_seen"] == "picture" and cost["printed_sure"] is False
    assert "not found in the slide's text" in cost["printed_sure_reason"]
    assert facts["PAT"]["printed_sure"] is True and facts["PAT"]["uncertainty"] == ""
    assert facts["EBITDA"]["printed_sure"] is False and facts["EBITDA"].get("chart_read") is True
    # nearest offers carry the same trust fields and their own reasons
    near = da.read_slides(sha, [1], period="Q1FY27", basis="standalone", db=db)
    assert near["found"] is False and near.get("nearest")
    for item in near["nearest"]:
        for key in ("figure_seen", "reader_status", "uncertainty", "printed_sure"):
            assert key in item
        if not item["printed_sure"]:
            assert item.get("printed_sure_reason")
    near_rev = next(x for x in near["nearest"] if x.get("metric") == "Revenue")
    assert near_rev["printed_sure"] is False and "blurred scan" in near_rev["printed_sure_reason"]
    near_cost = next(x for x in near["nearest"] if x.get("metric") == "Cost")
    assert near_cost["printed_sure"] is False and near_cost["figure_seen"] == "picture" and near_cost["printed_sure_reason"]


def test_point2_store_periods_calendar_queries_and_refusals(tmp_path):
    may = "a" * 64
    octo = "b" * 64
    pages_may = [("Quarter results", "Sanofi India investor call for the quarter with enough words here.")]
    pages_oct = [("Quarter results", "Revenue was 123 crore this quarter with enough words on this slide.")]
    rows_may = [_row(1, "Revenue", "100", "Q4 FY24")]
    rows_oct = [_row(1, "Revenue", "123", "Q2 FY26")]
    db = _build(
        tmp_path,
        [
            {
                "sha": may,
                "pdf": "may.pdf",
                "pages": pages_may,
                "rows": rows_may,
                "known_at": "2024-05-16T17:26:05",
                "title": "Announcement investor call",
            },
            {
                "sha": octo,
                "pdf": "oct.pdf",
                "pages": pages_oct,
                "rows": rows_oct,
                "known_at": "2025-10-29T15:55:53",
                "title": "Announcement investor call",
            },
        ],
        ["INE058A01010,SANOFI,500674,Sanofi India Limited,"],
        catalogue=[
            f"{may},INE058A01010,Sanofi India Limited,SANOFI,Q1CY24,no,2024-05-16T17:26:05",
            f"{octo},INE058A01010,Sanofi India Limited,SANOFI,Q3CY25,no,2025-10-29T15:55:53",
        ],
    )
    con, _p = st.connect(db)
    assert st.report_period(con, {"id": None, "quarter": "Q3CY25", "known_at": "2025-10-29T15:55:53"}) == "Q3CY25"
    assert st.report_period(con, {"id": None, "quarter": "Q1CY24", "known_at": "2024-05-16T17:26:05"}) == "Q1CY24"
    con.close()
    fc = da.find_company("SANOFI", db=db)
    cand = fc["candidates"][0]
    periods = {p["period"] for p in cand["presentations"]}
    assert periods == {"Q1CY24", "Q3CY25"}
    assert "Q4FY24" not in periods and "Q2FY26" not in periods
    assert cand["year_end"] == "Dec" and cand["period_note"] == "FY24 = Jan-Dec 2024"
    ls = da.list_slides("SANOFI", period="Q3 CY25", db=db)
    assert ls["found"] and ls["period"] == "Q3CY25"
    assert ls["period_note"] == "FY24 = Jan-Dec 2024" and ls.get("period_certain") is False
    # calendar form mapped by dates
    rd = da.read_slides(octo, [1], period="quarter ended Sep 30, 2025", db=db)
    assert rd["found"] and [f["amount"] for f in rd["slides"][0]["facts"]] == ["123"]
    assert rd["period_note"] == "FY24 = Jan-Dec 2024"
    assert da.read_slides(octo, [1], period="Q3 CY25", db=db)["found"] is True
    assert da.read_slides(octo, [1], period="2025-09-30", db=db)["found"] is True
    # typed probes and compound periods mapped by dates
    assert st.period_spec("Q3 CY25", 12)["end"] == "2025-09-30"
    assert st.period_spec("quarter ended Sep 30, 2025", 12)["end"] == "2025-09-30"
    assert st.period_spec("Mar'24", 12) == {
        "label": "Mar'24",
        "kind": "month",
        "end": "2024-03-31",
        "date": "2024-03-31",
        "fy": None,
    }
    q4fy = st.period_spec("Q4 & FY24", 12)
    assert [t["end"] for t in q4fy["targets"]] == ["2024-12-31", "2024-12-31"]
    assert st.period_spec("FY24", 12)["end"] == "2024-12-31"
    assert st.period_spec("Q1FY24", 12)["end"] == "2024-03-31"
    with pytest.raises(ValueError) as ei:
        da.search_slides("SANOFI", ["revenue"], period="H1", db=db)
    assert "H1" in str(ei.value) and "accepted forms" in str(ei.value)
    with pytest.raises(ValueError):
        st.period_spec("Q1 2024", 12)


def test_point3_facts_carry_source_slide_and_printed_scope(tmp_path):
    a, b, seg, onlyseg = "1" * 64, "2" * 64, "3" * 64, "4" * 64
    pages_a = [("Cost and revenue commentary FY24", "Cost and revenue commentary with enough words on this slide.")]
    pages_b = [
        ("Annual results FY24 slide one", "Operating costs and finance costs with enough words on this slide."),
        ("Annual results FY24 slide two", "Revenue was 123 crore this year with enough words on this slide."),
    ]
    shared = [
        ("Q4 FY25 Segment results", "Aerospace segment revenue with enough words on this slide here."),
        ("Q4 FY25 Consolidated Profit & Loss Statement",
         "Company revenue was 200 crore and PAT 50 crore with enough words on this slide here."),
    ]
    pages_only = [("Q4 FY25 Segment results", "Aerospace segment revenue with enough words on this slide here.")]
    db = _build(
        tmp_path,
        [
            {
                "sha": a,
                "pdf": "a.pdf",
                "pages": pages_a,
                "known_at": "2025-05-01T12:00:00",
                "isin": "INE999Z01030",
                "symbol": "ZZCMP",
                "company_name": "Cmp Test Limited",
                "rows": [_row(1, "Cost", "999", "FY24")],
            },
            {
                "sha": b,
                "pdf": "b.pdf",
                "pages": pages_b,
                "known_at": "2024-05-01T12:00:00",
                "isin": "INE999Z01030",
                "symbol": "ZZCMP",
                "company_name": "Cmp Test Limited",
                "rows": [_row(1, "Finance Cost", "40", "FY24"), _row(2, "Revenue", "123", "FY24")],
            },
            {
                "sha": seg,
                "pdf": "s.pdf",
                "pages": shared,
                "known_at": "2025-05-01T12:00:00",
                "isin": "INE999Z01031",
                "symbol": "ZZSEG",
                "company_name": "Segment Test Limited",
                "rows": [
                    _row(1, "Revenue", "500", "Q4 FY25", series="Aerospace", region="Segment Results"),
                    _row(2, "Revenue", "200", "Q4 FY25", region="Table"),
                    _row(2, "PAT", "50", "Q4 FY25", region="Table"),
                ],
            },
            {
                "sha": onlyseg,
                "pdf": "o.pdf",
                "pages": pages_only,
                "known_at": "2025-05-01T12:00:00",
                "isin": "INE999Z01032",
                "symbol": "ZZONLY",
                "company_name": "Only Segment Limited",
                "rows": [_row(1, "Revenue", "500", "Q4 FY25", series="Aerospace", region="Segment Results")],
            },
        ],
        [
            "INE999Z01030,ZZCMP,500030,Cmp Test Limited,",
            "INE999Z01031,ZZSEG,500031,Segment Test Limited,",
            "INE999Z01032,ZZONLY,500032,Only Segment Limited,",
        ],
    )
    rd = da.read_slides(b, [2], db=db)
    rev = rd["slides"][0]["facts"][0]
    assert rev["amount"] == "123" and rev["metric"] == "Revenue"
    assert rd["sha256"] == b and rd["date"] == "2024-05-01" and rd["slides"][0]["slide"] == 2
    whole = da.read_slides(seg, [2], period="Q4FY25", db=db)
    assert [f["amount"] for f in whole["slides"][0]["facts"]] == ["200", "50"]
    assert all(f["scope"] == "company" for f in whole["slides"][0]["facts"])
    part = da.read_slides(seg, [1], period="Q4FY25", part="aerospace", db=db)
    assert not part["found"] and not part["slides"]
    assert [f["amount"] for f in part["unconfirmed"]] == ["500"]
    assert part["unconfirmed"][0]["hints"]["part"] == "Aerospace"
    assert part["unconfirmed"][0]["hints"]["scope"] == "segment"
    only = da.read_slides(onlyseg, [1], period="Q4FY25", db=db)
    assert only["slides"][0]["facts"][0]["scope"] == "not stated"
    assert only["slides"][0]["facts"][0]["series"] == "Aerospace"


def test_point4_same_name_two_isins_are_candidates_not_a_choice(tmp_path):
    sha1, sha2 = "5" * 64, "6" * 64
    pages = [("Quarter results Q4 FY25", "Revenue was 10 crore with enough words on this slide.")]
    rows = [_row(1, "Revenue", "10", "Q4 FY25")]
    db = _build(
        tmp_path,
        [
            {
                "sha": sha1,
                "pdf": "a.pdf",
                "pages": pages,
                "rows": rows,
                "isin": "INE111A01010",
                "symbol": "",
                "company_name": "Twin Limited",
            },
            {
                "sha": sha2,
                "pdf": "b.pdf",
                "pages": pages,
                "rows": rows,
                "isin": "INE222A01010",
                "symbol": "",
                "company_name": "Twin Limited",
            },
        ],
        ["INE111A01010,,,Twin Limited,", "INE222A01010,,,Twin Limited,"],
    )
    fc = da.find_company("Twin", db=db)
    assert fc["found"] and len(fc["candidates"]) == 2
    assert {c["isin"] for c in fc["candidates"]} == {"INE111A01010", "INE222A01010"}
    amb = da.search_slides("Twin", ["revenue"], db=db)
    assert amb["found"] is False and amb.get("ambiguous") is True
    assert {c["isin"] for c in amb["candidates"]} == {"INE111A01010", "INE222A01010"}
    ls = da.list_slides("Twin", db=db)
    assert ls["found"] is False and ls.get("ambiguous") is True


def test_point5_identity_duckdb_dated_name_windows_and_no_file_note(tmp_path):
    import duckdb

    sha = "7" * 64
    sanofi = "8" * 64
    pages = [("Quarter results Q4 FY25", "Revenue was 100 crore with enough words on this slide.")]
    rows = [_row(1, "Revenue", "100", "Q4 FY25")]
    db = _build(
        tmp_path,
        [
            {
                "sha": sha,
                "pdf": "a.pdf",
                "pages": pages,
                "rows": rows,
                "isin": "INE999Z01051",
                "symbol": "NEW",
                "company_name": "New Name Limited",
            },
            {
                "sha": sanofi,
                "pdf": "s.pdf",
                "pages": pages,
                "rows": rows,
                "isin": "INE058A01010",
                "symbol": "SANOFI",
                "company_name": "Sanofi India Limited",
            },
        ],
        ["INE999Z01051,NEW,500051,New Name Limited,", "INE058A01010,SANOFI,500674,Sanofi India Limited,"],
    )
    # the final identity database on this machine is the tools' default
    real = da.find_company("Aventis Pharma", db=db)
    assert real["found"] and real["former_names_searched"] is True
    rc = real["candidates"][0]
    assert rc["symbol"] == "SANOFI" and "Aventis Pharma Limited" in rc["former_names"]
    ident = tmp_path / "identity.duckdb"
    con = duckdb.connect(str(ident))
    con.execute(
        "CREATE TABLE security(security_id VARCHAR, primary_isin VARCHAR, isin_current VARCHAR, "
        "name_current VARCHAR, nse_symbol_current VARCHAR)"
    )
    con.execute(
        "CREATE TABLE security_name(security_id VARCHAR, attr VARCHAR, value VARCHAR, valid_from DATE, "
        "valid_to DATE, observed_from DATE, observed_to DATE, exchange VARCHAR, source VARCHAR)"
    )
    con.execute(
        "INSERT INTO security VALUES('SEC_INE999Z01051','INE999Z01051','INE999Z01051','New Name Limited','NEW')"
    )
    for attr, val, vf, vt, src in [
        ("isin", "INE999Z01051", None, None, "ISIN_SINGLE"),
        ("name", "Old Name Limited", "2010-01-01", "2020-12-31", "NSE namechange.csv"),
        ("name", "New Name Limited", "2021-01-01", None, "px_nse"),
        ("nse_symbol", "OLD", "2010-01-01", "2020-12-31", "px_nse"),
        ("nse_symbol", "NEW", "2021-01-01", None, "px_nse"),
    ]:
        con.execute(
            "INSERT INTO security_name VALUES(?,?,?,?,?,?,?,?,?)",
            ["SEC_INE999Z01051", attr, val, vf, vt, vf, vt, "NSE", src],
        )
    con.close()
    now = da.find_company("Old Name", db=db, identity_db=ident)
    assert now["found"] and now["former_names_searched"] is True
    cand = now["candidates"][0]
    assert cand["company"] == "New Name Limited" and cand["symbol"] == "NEW"
    assert "Old Name Limited" in cand["former_names"]
    inside = da.find_company("Old Name", as_of="2015-06-01", db=db, identity_db=ident)
    assert inside["found"]
    assert inside["candidates"][0]["company"] == "Old Name Limited"
    assert inside["candidates"][0]["symbol"] == "OLD"
    before = da.find_company("Old Name", as_of="2005-01-01", db=db, identity_db=ident)
    assert before["found"] is False
    future = da.find_company("New Name", as_of="2015-06-01", db=db, identity_db=ident)
    assert future["found"] is False
    after = da.find_company("Old Name", as_of="2026-12-22", db=db, identity_db=ident)
    assert after["found"] and after["candidates"][0]["company"] == "New Name Limited"
    assert "Old Name Limited" in after["candidates"][0]["former_names"]
    missing = da.find_company("New Name", db=db, identity_db=str(tmp_path / "absent.duckdb"))
    assert missing["found"] and missing["former_names_searched"] is False
    assert "former names were not searched" in missing["former_names_note"].lower()


def test_point6_hex_id_as_of_before_limit_and_literal_fts(tmp_path):
    sha1 = "abcdef12" + "0" * 56
    sha2 = "abcdef12" + "1" * 56
    sha3 = "12345678" + "2" * 56
    pages1 = [("Quarter results Q4 FY25", "O'Reilly order book strong demand with enough words on this slide.")]
    pages2 = [("Quarter results Q4 FY25", "o something between reilly is not a phrase and enough words here.")]
    pages3 = [("Quarter results Q4 FY25", "double quote common words or star with enough words on this slide.")]
    db = _build(
        tmp_path,
        [
            {
                "sha": sha1,
                "pdf": "a.pdf",
                "pages": pages1,
                "known_at": "2024-05-01T12:00:00",
                "isin": "INE999Z01061",
                "symbol": "ZZFTS",
                "company_name": "Fts Test Limited",
            },
            {
                "sha": sha2,
                "pdf": "b.pdf",
                "pages": pages2,
                "known_at": "2026-05-01T12:00:00",
                "isin": "INE999Z01061",
                "symbol": "ZZFTS",
                "company_name": "Fts Test Limited",
            },
            {
                "sha": sha3,
                "pdf": "c.pdf",
                "pages": pages3,
                "known_at": "2025-05-01T12:00:00",
                "isin": "INE999Z01062",
                "symbol": "ZZOTHER",
                "company_name": "Other Text Limited",
            },
        ],
        ["INE999Z01061,ZZFTS,500061,Fts Test Limited,", "INE999Z01062,ZZOTHER,500062,Other Text Limited,"],
    )
    bad = da.read_slides("%", [1], db=db)
    assert bad["found"] is False and bad.get("invalid_input") is True
    assert da.read_slides("abc", [1], db=db)["found"] is False
    got = da.read_slides("abcdef12", [1], as_of="2025-05-01", db=db)
    assert got["found"] is True and got["sha256"] == sha1
    # no as_of: both same-prefix presentations are eligible candidates
    amb = da.read_slides("abcdef12", [1], db=db)
    assert amb["found"] is False and amb.get("ambiguous") and len(amb["candidates"]) == 2
    ls = da.list_slides("ZZFTS", presentation="%", db=db)
    assert ls["found"] is False and ls.get("invalid_input") is True
    con, _p = st.connect(db)
    try:
        only = da._fts_decks(con, ["O'Reilly"], None)
        shas = {d["sha256"] for d in only}
        assert sha1 in shas and sha2 not in shas
        weird = da._fts_decks(con, ['double quote " OR *'], None)
        assert sha3 not in {d["sha256"] for d in weird}
        assert da._fts_decks(con, ["%"], None) == []
    finally:
        con.close()


def test_point7_coverage_named_before_no_facts_and_cli_errors(tmp_path):
    unread = "8" * 64
    refused = "9" * 64
    read = "a" * 64
    pages = [
        (
            "Quarter results Q1 FY27",
            "Revenue was 10 crore in this quarter with enough words on this slide to check figures and keep the page readable.",
        )
    ]
    pages_ref = [
        (
            "Quarter results Q1 FY27",
            "Revenue 10 crore. Other figures: 101 355 990 82 19 47 610 233 78 904 12 555 301 743 with enough "
            "words on this slide to see many printed numbers.",
        )
    ]
    db = _build(
        tmp_path,
        [
            {
                "sha": unread,
                "pdf": "u.pdf",
                "pages": pages,
                "rows": None,
                "isin": "INE999Z01071",
                "symbol": "ZZUNR",
                "company_name": "Unread Test Limited",
            },
            {
                "sha": refused,
                "pdf": "r.pdf",
                "pages": pages_ref,
                "quarantine_rows": [_row(1, "Revenue", "999", "Q1 FY27")],
                "isin": "INE999Z01072",
                "symbol": "ZZREF",
                "company_name": "Refused Test Limited",
            },
            {
                "sha": read,
                "pdf": "g.pdf",
                "pages": pages,
                "rows": [_row(1, "Revenue", "10", "Q1 FY27")],
                "isin": "INE999Z01073",
                "symbol": "ZZREAD",
                "company_name": "Read Test Limited",
            },
        ],
        [
            "INE999Z01071,ZZUNR,500071,Unread Test Limited,",
            "INE999Z01072,ZZREF,500072,Refused Test Limited,",
            "INE999Z01073,ZZREAD,500073,Read Test Limited,",
        ],
    )
    u = da.read_slides(unread, [1], period="FY24", db=db)
    assert u["found"] is False and u.get("unread_slides") and u["unread_slides"][0]["slide"] == 1
    assert "unread" in u["message"].lower() and u["message"].lower().index("unread") < u["message"].lower().index(
        "no slide carries facts"
    )
    r = da.read_slides(refused, [1], period="FY24", db=db)
    assert r["found"] is False and r.get("refused_slides")
    assert "reader reply rejected" in r["refused_slides"][0]["reason"]
    assert "refused" in r["message"].lower()
    pr = da.read_slides(read, [1], period="FY24", db=db)
    assert pr["found"] is False and pr.get("partly_read_slides")
    assert "coverage before no facts" in pr["message"]
    s = da.search_slides("ZZUNR", ["zebraword"], db=db)
    assert s["found"] is False and s.get("unread_slides")
    assert "unread" in s["message"].lower()
    bad_db = tmp_path / "corrupt.db"
    bad_db.write_text("this is not a sqlite store", encoding="utf-8")
    p = subprocess.run(
        [
            sys.executable,
            "-B",
            "-X",
            "utf8",
            "-m",
            "reality_engine.scripts.deck_ask",
            "find_company",
            json.dumps({"text": "ZZUNR", "db": str(bad_db)}),
        ],
        cwd=str(Path(__file__).resolve().parents[2]),
        capture_output=True,
        text=True,
    )
    assert p.returncode != 0
    assert "not found" not in p.stdout.lower()
    assert "error" in p.stdout.lower()


def test_point8_reply_budget_truncation_counts_and_continuation(tmp_path):
    big = "b" * 64
    two = "c" * 64
    six = "d" * 64
    page_big = ("Quarter results Q4 FY25", " ".join(f"fillerword{i}" for i in range(6000)))
    rows_big = [_row(1, f"Line {i}", str(i), "Q4 FY25") for i in range(1, 301)]
    pages_two = [
        ("Quarter results Q4 FY25 first", "Revenue was 10 crore in the first matching slide with words."),
        ("Quarter results Q4 FY25 second", "Revenue was 20 crore in the second matching slide with words."),
    ]
    rows_two = [_row(1, "Revenue", "10", "Q4 FY25"), _row(2, "Revenue", "20", "Q4 FY25")]
    pages_six = [("Annual results Q4 FY25", "Revenue line items six of them with enough words on this slide.")]
    rows_six = [_row(1, "Revenue", str(x), "Q4 FY25") for x in range(1, 7)]
    pages_nine = [("Orderbook update", "Orderbook is strong and varied with enough words on this slide here.")]
    decks = [
        {
            "sha": big,
            "pdf": "big.pdf",
            "pages": [page_big],
            "rows": rows_big,
            "isin": "INE999Z01081",
            "symbol": "ZZBIG",
            "company_name": "Big Reply Limited",
        },
        {
            "sha": two,
            "pdf": "two.pdf",
            "pages": pages_two,
            "rows": rows_two,
            "isin": "INE999Z01082",
            "symbol": "ZZTWO",
            "company_name": "Two Hit Limited",
        },
        {
            "sha": six,
            "pdf": "six.pdf",
            "pages": pages_six,
            "rows": rows_six,
            "isin": "INE999Z01083",
            "symbol": "ZZSIX",
            "company_name": "Six Fact Limited",
        },
    ]
    for i in range(9):
        sha = f"{i + 1:x}" * 64
        decks.append(
            {
                "sha": sha[:64],
                "pdf": f"nine{i}.pdf",
                "pages": pages_nine,
                "rows": None,
                "known_at": f"2025-{i + 1:02d}-01T12:00:00",
                "isin": "INE999Z01084",
                "symbol": "ZZNINE",
                "company_name": "Nine Deck Limited",
            }
        )
    db = _build(
        tmp_path,
        decks,
        [
            "INE999Z01081,ZZBIG,500081,Big Reply Limited,",
            "INE999Z01082,ZZTWO,500082,Two Hit Limited,",
            "INE999Z01083,ZZSIX,500083,Six Fact Limited,",
            "INE999Z01084,ZZNINE,500084,Nine Deck Limited,",
        ],
    )
    con = sqlite3.connect(db)
    long_text = " ".join(f"fillerword{i}" for i in range(6000))
    con.execute(
        "UPDATE page SET text=? WHERE deck_id=(SELECT id FROM deck WHERE sha256=?) AND page=1",
        (zlib.compress(long_text.encode(), 6), big),
    )
    con.commit()
    con.close()
    req = [1, 1, 1]
    rd = da.read_slides(big, req, db=db)
    assert rd.get("duplicate_slides_removed") == [1]
    assert len(_compact(rd)) / 4 <= 6000 and len(_compact(rd)) <= da.MAX_CHARS
    slide = rd["slides"][0]
    assert slide.get("text_truncated") is True and slide.get("text_remaining_chars", 0) > 0
    assert slide.get("facts_truncated") and slide["facts_truncated"]["remaining"] > 0
    assert "text_from" in slide["facts_truncated"]["how"] + slide["text_how"] or slide["text_how"]
    nxt = slide["text_next_from"]
    cont = da.read_slides(big, [1], text_from=nxt, db=db)
    assert cont["slides"][0].get("text_from") == nxt and cont["slides"][0]["text"]
    # search limit=1 announces the remaining hit
    s = da.search_slides("ZZTWO", ["revenue"], limit=1, db=db)
    assert len(s["hits"]) == 1 and s.get("hits_truncated") and s["hits_truncated"]["remaining"] >= 1
    assert "limit" in s["hits_truncated"]["how"]
    # ninth eligible presentation is announced
    nine = da.search_slides("ZZNINE", ["orderbook"], limit=20, db=db)
    assert nine.get("presentations_truncated") and nine["presentations_truncated"]["remaining"] >= 1
    assert nine["presentations_truncated"]["how"]
    # whole reply of a huge list_slides stays bounded and says how to continue
    db_big_list = _build(
        tmp_path / "list",
        [
            {
                "sha": "e" * 64,
                "pdf": "e.pdf",
                "pages": [
                    (f"Slide {i} heading " + "x" * 55, f"Body words for slide {i} with enough words here.")
                    for i in range(1, 201)
                ],
                "rows": None,
                "isin": "INE999Z01085",
                "symbol": "ZZLIST",
                "company_name": "List Test Limited",
            }
        ],
        ["INE999Z01085,ZZLIST,500085,List Test Limited,"],
    )
    ls = da.list_slides("ZZLIST", db=db_big_list)
    assert len(_compact(ls)) <= da.MAX_CHARS
    assert len(ls["slides"]) < 200 and ls.get("slides_truncated")
    nxt_slide = ls["slides_truncated"]["next_from"]
    assert nxt_slide and "slide_from" in ls["slides_truncated"]["how"]
    more = da.list_slides("ZZLIST", slide_from=nxt_slide, db=db_big_list)
    assert more["found"] and more["slides"][0]["slide"] == nxt_slide


def test_point9_single_period_rule_and_both_periods_shown(tmp_path):
    sha = "f" * 64
    pages = [
        (
            "Annual results Q4 FY24",
            "Revenue FY24 was 500 crore and FY23 was 123 crore with enough words on this slide.",
        )
    ]
    rows = [
        _row(1, "Revenue", "500", "Q4 FY24", basis="Consolidated"),
        _row(1, "Revenue", "123", "FY23", basis="Consolidated"),
        _row(1, "Revenue", "777", "FY24", basis="Standalone"),
    ]
    db = _build(
        tmp_path,
        [
            {
                "sha": sha,
                "pdf": "a.pdf",
                "pages": pages,
                "rows": rows,
                "known_at": "2024-05-01T12:00:00",
                "isin": "INE999Z01091",
                "symbol": "ZZPER",
                "company_name": "Period Test Limited",
            }
        ],
        ["INE999Z01091,ZZPER,500091,Period Test Limited,"],
    )
    rd = da.read_slides(sha, [1], db=db)
    facts = rd["slides"][0]["facts"]
    comp = next(f for f in facts if f.get("amount") == "123")
    assert comp["period"] == "FY23"
    assert comp.get("presentation_period") and comp["presentation_period"] != comp["period"]
    # nearest offers report the fact's own period and the presentation's period
    near = da.read_slides(sha, [1], part="aerospace", db=db)
    assert near["found"] is False and near.get("nearest")
    for item in near["nearest"]:
        assert item.get("presentation_period")
        assert "period" in item and item["period"] != "not confirmed"
    comp_near = next(x for x in near["nearest"] if x.get("amount") == "123")
    assert comp_near["period"] == "FY23"
    assert comp_near["presentation_period"] == rd["period"]
    assert comp_near["printed_sure"] is True
    # one period rule: a fact with period_reason set cannot pass through a date fallback
    con = sqlite3.connect(db)
    con.execute(
        "UPDATE fact SET period_reason='unsettled test reason', period_end='2024-03-31', "
        "period_type='quarter' WHERE amount='777'"
    )
    con.commit()
    con.close()
    dated = da.read_slides(sha, [1], period="2024-03-31", db=db)
    assert not any(f.get("amount") == "777" for s in dated.get("slides", []) for f in s.get("facts", []))
    assert not any(x.get("amount") == "777" for x in dated.get("nearest", []))
