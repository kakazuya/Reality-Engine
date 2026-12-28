"""Revision links and same-deck printed conflicts (deck_revisions brief)."""

import gzip
import json
import re
import sqlite3
from pathlib import Path

import pytest
import pymupdf

from reality_engine.scripts import deck_ask as da
from reality_engine.scripts import deck_ask_store as st
from reality_engine.scripts import deck_store as ds


def _frow(page, region, metric, amount, unit="Rs crore", currency="INR", period="", basis="",
          entity="", series="", qualifiers="", reader_status="printed", uncertainty="", evidence="", other=""):
    return [str(page), region, metric, amount, unit, currency, period, basis, entity, series, qualifiers,
            reader_status, uncertainty, evidence, other]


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
    meta, comp_rows = [], [x.split(",") for x in companies if x.strip()]
    for d in decks:
        sha = d["sha"]
        _make_pdf(trial / "pdf" / d["pdf"], d["pages"], d.get("rows") or (), d.get("unprinted") or ())
        sym = d.get("symbol", "")
        comp = next((c for c in comp_rows if sym and len(c) > 1 and c[1].strip() == sym), comp_rows[0])
        meta.append({
            "sha256": sha, "drive": d["pdf"], "isin": d.get("isin") or comp[0], "symbol": sym or comp[1],
            "company_name": d.get("company_name") or comp[3], "exchange": "BSE",
            "known_at": d.get("known_at", "2025-07-20T10:00:00"), "title": d.get("title", "Investor Presentation"),
        })
        folder = trial / "arc/msi/capture/archive/valid"
        rows = d.get("rows", [])
        event = {"response": {"output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(rows)}]}]}}
        with gzip.open(folder / f"{sha[:8]}_1.gz", "at", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "record_id": f"{sha[:8]}-1", "doc": {"sha256": sha},
                "pages": {"first": 1, "last": len(d["pages"])},
                "completed_at": "2026-12-22T15:00:00+05:30",
                "model": {"route": "go/reader-1"}, "prompt": {"template_sha256": "p1"},
                "raw_final_event": json.dumps(event),
            }) + "\n")
    (trial / "all.json").write_text(json.dumps(meta), encoding="utf-8")
    (tmp_path / "company_list.csv").write_text(
        "isin,nse_symbol,bse_code,company_name,former_symbols\n" + "\n".join(companies) + "\n", encoding="utf-8"
    )
    cat_path = None
    if catalogue is not None:
        cat_path = tmp_path / "catalogue.csv"
        lines = ["sha256,isin,quarter,quarter_certain,duplicate,kind,known_at,title"]
        for d, quarter, title in catalogue:
            lines.append(
                f"{d['sha']},{d.get('isin') or 'INE111A01011'},{quarter},yes,no,"
                f"{d.get('kind', 'results_presentation')},{d['known_at']},{title}"
            )
        cat_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    out = tmp_path / "decks.db"
    ds.build(trial, out, catalogue_csv=cat_path, only={d["sha"] for d in decks})
    return out


COMPANY = "INE111A01011,ALPHA,500111,Alpha Limited,"
FIG_PAD = " Costs 11 EBITDA 22 Margin 33 PAT 44 EPS 55 Debt 66"


def _pad_pages(pages, extra=FIG_PAD):
    out = [tuple(p) for p in pages]
    out[0] = (out[0][0], out[0][1] + extra)
    return out


def test_revision_link_date_value_note_both_files_and_cutoff(tmp_path):
    a, b = "1" * 64, "2" * 64
    decks = [
        {"sha": a, "pdf": "a.pdf", "known_at": "2025-07-20T10:00:00", "title": "Investor Presentation Q1 FY26",
         "pages": _pad_pages([("Financial highlights", "Revenue 100 Q1 FY26 enough words"), ("Cash flow", "Other income 50")]),
         "rows": [_frow(1, "Headline tile", "Revenue", "100", period="Q1 FY26", evidence="Revenue 100"),
                  _frow(2, "Table", "Other income", "50", period="Q1 FY26", evidence="Other income 50")]},
        {"sha": b, "pdf": "b.pdf", "known_at": "2025-07-22T10:00:00", "title": "Revised Presentation Q1 FY26",
         "pages": _pad_pages([("Financial highlights", "Revenue 120 Q1 FY26 enough words"), ("Cash flow", "Other income 50")]),
         "rows": [_frow(1, "Headline tile", "Revenue", "120", period="Q1 FY26", evidence="Revenue 120"),
                  _frow(2, "Table", "Other income", "50", period="Q1 FY26", evidence="Other income 50")]},
    ]
    db = _build(tmp_path, decks, [COMPANY])
    rd_a = da.read_slides(a, [1], db=db)
    assert rd_a["found"] and rd_a.get("revision_value_changes"), rd_a
    assert rd_a["replaced_by"] == b and rd_a["revision_group"] and len(rd_a["revision_group"]) == 2
    note = rd_a["revision_note"]
    assert "100" in note and "120" in note and a in note and b in note
    assert "2025-07-20" in note and "2025-07-22" in note and "neither value is called wrong" in note.lower()
    assert note.index("2025-07-22") < note.index("2025-07-20")
    assert rd_a["revision_group"][0]["sha256"] == b and rd_a["revision_group"][1]["sha256"] == a
    fact_a = rd_a["slides"][0]["facts"][0]
    assert fact_a.get("revision_note") == note
    assert all(x in fact_a["say"] for x in ("100", "120", "2025-07-20", "2025-07-22", "slide 1"))
    rd_b = da.read_slides(b, [1], db=db)
    assert rd_b["revised_from"] == a
    assert {rd_b["revision_value_changes"][0]["older"]["amount"],
            rd_b["revision_value_changes"][0]["newer"]["amount"]} == {"100", "120"}
    assert "100" in rd_b["revision_note"] and "120" in rd_b["revision_note"]
    fact_b = rd_b["slides"][0]["facts"][0]
    assert all(x in fact_b["say"] for x in ("100", "120", "2025-07-20", "2025-07-22", "slide 1"))
    # unchanged figure in the revised deck: no per-fact note, only the one short deck pointer
    rd_other = da.read_slides(a, [2], db=db)
    assert "revision_value_changes" not in rd_other and "revision_notes" not in rd_other
    assert rd_other["revision_note"] == rd_other["revision_pointer"]
    assert "a revised version was filed on 2025-07-22; 1 figures changed" == rd_other["revision_note"]
    assert "revision_note" not in rd_other["slides"][0]["facts"][0]
    ss_other = da.search_slides("ALPHA", ["income"], db=db)
    assert ss_other["found"]
    assert all("revision_note" not in h for h in ss_other["hits"])
    assert ss_other["revision_note"] == ss_other["revision_pointer"]
    assert "revision_value_changes" not in ss_other
    # before the later filing there is no revision link or note
    before = da.read_slides(a, [1], as_of="2025-07-21", db=db)
    assert "revision_note" not in before and "revision_group" not in before
    # explicit old hash opens through list_slides and carries links plus the short deck pointer
    ls_old = da.list_slides("ALPHA", presentation=a, db=db)
    assert ls_old["found"] and ls_old["sha256"] == a and ls_old["replaced_by"] == b
    assert ls_old["revision_note"] == ls_old["revision_pointer"]
    assert "a revised version was filed on 2025-07-22; 1 figures changed" in ls_old["revision_note"]
    assert "revision_value_changes" not in ls_old
    ls_new = da.list_slides("ALPHA", presentation=b[:12], db=db)
    assert ls_new["found"] and ls_new["revised_from"] == a and "revision_note" in ls_new
    fc = da.find_company("ALPHA", db=db)
    assert fc["found"] and fc["candidates"][0]["presentations"][0].get("revised_from") == a
    assert fc["candidates"][0]["presentations"][0].get("revision") is True
    assert fc["candidates"][0]["presentations"][0].get("revision_pointer")
    # search through the company carries details on the changed hit and the reply
    ss = da.search_slides("ALPHA", ["revenue"], db=db)
    assert ss["found"] and any("revision_note" in h for h in ss["hits"])
    assert ss.get("revision_note") and "100" in ss["revision_note"] and "120" in ss["revision_note"]
    rev_hit = next(h for h in ss["hits"] if "revision_note" in h)
    assert all(x in rev_hit["say"] for x in ("100", "120", "2025-07-20", "2025-07-22"))


def test_same_day_different_company_period_and_rounded_scale_rules(tmp_path):
    # same day, same company and period: never linked as revised
    same_day = [
        {"sha": "3" * 64, "pdf": "c.pdf", "known_at": "2025-10-22T10:00:00", "title": "Investor Presentation Q2 FY26",
         "pages": [("Results", "Revenue 200 Q2 FY26 enough words")],
         "rows": [_frow(1, "Table", "Revenue", "200", period="Q2 FY26", evidence="Revenue 200")]},
        {"sha": "4" * 64, "pdf": "d.pdf", "known_at": "2025-10-22T15:00:00", "title": "Subsidiary Presentation Q2 FY26",
         "pages": [("Results", "Revenue 210 Q2 FY26 enough words")],
         "rows": [_frow(1, "Table", "Revenue", "210", period="Q2 FY26", evidence="Revenue 210")]},
    ]
    # rounded-equal numbers are not a value change
    rounded = [
        {"sha": "5" * 64, "pdf": "e.pdf", "known_at": "2025-07-20T10:00:00", "title": "Investor Presentation Q1 FY26",
         "pages": _pad_pages([("Results", "Revenue 100 Other income 50 Q1 FY26 enough words")]),
         "rows": [_frow(1, "Table", "Revenue", "100", period="Q1 FY26", evidence="Revenue 100"),
                  _frow(1, "Table", "Other income", "50", period="Q1 FY26", evidence="Other income 50")]},
        {"sha": "6" * 64, "pdf": "f.pdf", "known_at": "2025-07-23T10:00:00", "title": "Revised Presentation Q1 FY26",
         "pages": _pad_pages([("Results", "Revenue 100.4 Other income 50 Q1 FY26 enough words")]),
         "rows": [_frow(1, "Table", "Revenue", "100.4", period="Q1 FY26", evidence="Revenue 100.4"),
                  _frow(1, "Table", "Other income", "50", period="Q1 FY26", evidence="Other income 50")]},
    ]
    # unit scale is converted before comparing: 100 crore == 1,000 million, 1,200 million == 120 crore
    scaled = [
        {"sha": "7" * 64, "pdf": "g.pdf", "known_at": "2026-01-20T10:00:00", "title": "Investor Presentation Q3 FY26",
         "pages": _pad_pages([("Results", "Revenue 100 Other income 50 Q3 FY26 enough words")]),
         "rows": [_frow(1, "Table", "Revenue", "100", unit="Rs crore", period="Q3 FY26", evidence="Revenue 100"),
                  _frow(1, "Table", "Other income", "50", unit="Rs crore", period="Q3 FY26", evidence="Other income 50")]},
        {"sha": "8" * 64, "pdf": "h.pdf", "known_at": "2026-01-23T10:00:00", "title": "Revised Presentation Q3 FY26",
         "pages": _pad_pages([("Results", "Revenue 1,200 Other income 50 Q3 FY26 enough words")]),
         "rows": [_frow(1, "Table", "Revenue", "1,200", unit="Rs million", period="Q3 FY26", evidence="Revenue 1,200"),
                  _frow(1, "Table", "Other income", "50", unit="Rs crore", period="Q3 FY26", evidence="Other income 50")]},
    ]
    # different basis is not the same measure basis and scope
    basis = [
        {"sha": "9" * 64, "pdf": "i.pdf", "known_at": "2026-04-20T10:00:00", "title": "Investor Presentation Q4 FY26",
         "pages": _pad_pages([("Results", "Revenue 100 Other income 50 Q4 FY26 enough words")]),
         "rows": [_frow(1, "Table", "Revenue", "100", period="Q4 FY26", basis="consolidated", evidence="Revenue 100"),
                  _frow(1, "Table", "Other income", "50", period="Q4 FY26", evidence="Other income 50")]},
        {"sha": "b" * 64, "pdf": "j.pdf", "known_at": "2026-04-23T10:00:00", "title": "Revised Presentation Q4 FY26",
         "pages": _pad_pages([("Results", "Revenue 120 Other income 50 Q4 FY26 enough words")]),
         "rows": [_frow(1, "Table", "Revenue", "120", period="Q4 FY26", basis="standalone", evidence="Revenue 120"),
                  _frow(1, "Table", "Other income", "50", period="Q4 FY26", evidence="Other income 50")]},
    ]
    for deck in rounded:
        deck["unprinted"] = {"100", "100.4", "50"}  # the body line already prints period and figure
    db = _build(tmp_path, same_day + rounded + scaled + basis, [COMPANY])
    for sha in ("3" * 64, "4" * 64):
        rd = da.read_slides(sha, [1], db=db)
        assert "revision_group" not in rd and "revision_note" not in rd, rd
    rd_r = da.read_slides("6" * 64, [1], db=db)
    assert rd_r.get("revised_from") == "5" * 64
    assert "revision_value_changes" not in rd_r and "revision_note" not in rd_r
    rd_s = da.read_slides("8" * 64, [1], db=db)
    assert rd_s.get("revision_value_changes"), rd_s
    ch = rd_s["revision_value_changes"][0]
    assert ch["older"]["amount"] == "100" and ch["newer"]["amount"] == "1,200"
    assert "100" in rd_s["revision_note"] and "1,200" in rd_s["revision_note"]
    rd_b = da.read_slides("b" * 64, [1], db=db)
    assert rd_b.get("revised_from") == "9" * 64
    assert "revision_value_changes" not in rd_b and "revision_note" not in rd_b


def test_conflict_heading_table_chart_text_rounded_and_exclusions(tmp_path):
    sha = "c" * 64
    pages = [
        ("Key Financial Highlights", "Revenue 100 120 Q1 FY26 enough words"),
        ("Operational Performance", "EBITDA 200 Q1 FY26 chart words"),
        ("Management Commentary", "EBITDA 220 Q1 FY26 bullet words"),
        ("Rounded Slide", "Revenue 300 300.4 Q1 FY26 enough words"),
        ("Basis Slide", "Revenue 400 401 Q1 FY26 enough words"),
        ("Parent Slide", "Assets 500 501 Q1 FY26 enough words"),
        ("Duplicate Slide", "Revenue 600 601 Q1 FY26 enough words"),
    ]
    rows = [
        _frow(1, "Headline tile", "Revenue", "100", period="Q1 FY26", evidence="Headline: Revenue 100"),
        _frow(1, "Particulars table", "Revenue", "120", period="Q1 FY26", evidence="Table row Revenue Q1 FY26: 120"),
        _frow(2, "EBITDA chart", "EBITDA", "200", period="Q1 FY26", evidence="Bar label 200"),
        _frow(3, "Management commentary bullet", "EBITDA", "220", period="Q1 FY26", evidence="Bullet: EBITDA 220"),
        _frow(4, "Headline tile", "Revenue", "300", period="Q1 FY26", evidence="Headline: Revenue 300"),
        _frow(4, "Particulars table", "Revenue", "300.4", period="Q1 FY26", evidence="Table row Revenue Q1 FY26: 300.4"),
        _frow(5, "Headline tile", "Revenue", "400", period="Q1 FY26", basis="consolidated", evidence="Headline: Revenue 400"),
        _frow(5, "Particulars table", "Revenue", "401", period="Q1 FY26", basis="standalone", evidence="Table row Revenue Q1 FY26: 401"),
        _frow(6, "Headline tile", "Assets", "500", period="Q1 FY26", other="parent=Current Assets", evidence="Headline: Assets 500"),
        _frow(6, "Particulars table", "Assets", "501", period="Q1 FY26", other="parent=Non-Current Assets", evidence="Table row Assets Q1 FY26: 501"),
        _frow(7, "Headline tile", "Revenue", "600", period="Q1 FY26", evidence="Same line: Revenue 600"),
        _frow(7, "Particulars table", "Revenue", "601", period="Q1 FY26", evidence="Same line: Revenue 600"),
    ]
    db = _build(tmp_path, [{"sha": sha, "pdf": "k.pdf", "known_at": "2025-07-22T10:00:00",
                           "title": "Investor Presentation Q1 FY26", "pages": pages, "rows": rows}], [COMPANY])
    rd = da.read_slides(sha, [1], db=db)
    assert rd["found"] and rd.get("cautious") is True and rd.get("conflicts")
    cl = rd["conflicts"][0]
    assert {f["slide"] for f in cl["facts"]} == {1}
    assert {f["amount"] for f in cl["facts"]} == {"100", "120"}
    facts = rd["slides"][0]["facts"]
    assert all(f.get("conflict") and f.get("cautious") and f.get("conflict_with") for f in facts)
    assert {f["conflict_with"][0]["amount"] for f in facts} == {"120", "100"}
    assert all(all(x in f["say"] for x in ("100", "120", "slide 1", "2025-07-22")) for f in facts)
    ls_conf = da.list_slides("ALPHA", presentation=sha, db=db)
    assert ls_conf.get("conflict") is True and ls_conf.get("cautious") is True
    assert any(c["metric"] == "Revenue" for c in ls_conf.get("conflicts") or [])
    assert next(s for s in ls_conf["slides"] if s["slide"] == 1).get("conflict") is True
    # chart against text on another slide is returned with both slides and values
    rd2 = da.read_slides(sha, [2], db=db)
    cl2 = rd2["conflicts"][0]
    assert {f["slide"] for f in cl2["facts"]} == {2, 3}
    assert {f["amount"] for f in cl2["facts"]} == {"200", "220"}
    f2 = rd2["slides"][0]["facts"][0]
    assert f2["cautious"] and f2["conflict"] and f2["conflict_with"][0]["slide"] == 3
    # search returns the reply-level conflict and both slide numbers
    ss = da.search_slides("ALPHA", ["revenue"], db=db)
    assert ss.get("cautious") is True and ss.get("conflicts")
    rev_cl = next(c for c in ss["conflicts"] if c["metric"] == "Revenue")
    assert {f["slide"] for f in rev_cl["facts"]} == {1}
    assert {f["amount"] for f in rev_cl["facts"]} == {"100", "120"}
    conf_hit = next(h for h in ss["hits"] if h.get("conflict"))
    assert all(x in conf_hit["say"] for x in ("100", "120", "slide 1", "2025-07-22"))
    # rounded-equal, different basis, different parent and duplicate same-line readings are not conflicts
    for slide_no in (4, 5, 6, 7):
        r = da.read_slides(sha, [slide_no], db=db)
        assert "conflicts" not in r and "conflict" not in r, (slide_no, r.get("conflicts"))
        assert all(not f.get("conflict") for f in r["slides"][0]["facts"])


def test_growth_comparison_periods_are_not_conflicts(tmp_path):
    sha = "e" * 64
    pages = [("Highlights", "EBITDA growth 374 Q2 FY26 vs Q2 FY25 enough words"),
             ("Performance", "EBITDA growth 45.1 Q1 FY26 vs Q2 FY26 enough words")]
    rows = [
        _frow(1, "Headline tile", "EBITDA growth", "374%", unit="%", period="Q2 FY26 vs Q2 FY25",
              qualifiers="YoY", evidence="EBITDA grew 374% YoY"),
        _frow(2, "EBITDA chart", "EBITDA growth", "45.1%", unit="%", period="Q1 FY26 vs Q2 FY26",
              qualifiers="Growth", evidence="Arrow 45.1% from Q1 to Q2"),
    ]
    db = _build(tmp_path, [{"sha": sha, "pdf": "m.pdf", "known_at": "2025-10-25T10:00:00",
                           "title": "Investor Presentation Q2 FY26", "pages": pages, "rows": rows}], [COMPANY])
    con = sqlite3.connect(db)
    con.execute("UPDATE fact SET period_type='quarter', period_end='2025-09-30', period_reason=NULL, "
                "period_status='settled' WHERE deck_id=(SELECT id FROM deck WHERE sha256=?)", (sha,))
    con.commit()
    con.close()
    # facts changed after the build: the one command refreshes the stored conflicts on this store
    assert ds.main(["refresh-links", "--db", str(db), "--write"]) == 0
    rd = da.read_slides(sha, [1, 2], db=db)
    assert "conflicts" not in rd and "cautious" not in rd, rd


def test_revision_requires_same_presentation_evidence(tmp_path):
    # False replacements: same quarter/close date but a different presentation.
    a, sub, site, same_day = "a1" * 32, "b2" * 32, "c3" * 32, "d4" * 32
    decks = [
        {"sha": a, "pdf": "a.pdf", "known_at": "2025-07-21T10:00:00", "title": "Investor Presentation Q1 FY26",
         "pages": [("Financial highlights", "Revenue 100 Q1 FY26 enough words"),
                   ("Cash flow", "Other income 50 Q1 FY26 enough words")],
         "rows": [_frow(1, "Headline tile", "Revenue", "100", period="Q1 FY26", evidence="Revenue 100"),
                  _frow(2, "Table", "Other income", "50", period="Q1 FY26", evidence="Other income 50")]},
        {"sha": sub, "pdf": "sub.pdf", "known_at": "2025-07-22T10:00:00",
         "title": "Subsidiary strategy briefing Q1 FY26",
         "pages": [("Subsidiary roadmap", "Synergy plan details enough words here"),
                   ("Capital allocation", "Subsidiary cash plan enough words here")],
         "rows": [_frow(1, "Table", "Revenue", "156", period="Q1 FY26", evidence="Revenue 156")]},
        {"sha": site, "pdf": "site.pdf", "known_at": "2025-07-23T10:00:00",
         "title": "Operations site visit Q1 FY26",
         "pages": [("Plant tour", "Safety briefing and plant layout enough words"),
                   ("Site utilities", "Water power utilities enough words")],
         "rows": [_frow(1, "Table", "Revenue", "177", period="Q1 FY26", evidence="Revenue 177")]},
        {"sha": same_day, "pdf": "same.pdf", "known_at": "2025-07-21T15:00:00",
         "title": "Investor Presentation Q1 FY26",
         "pages": [("Financial highlights", "Revenue 140 Q1 FY26 enough words"),
                   ("Cash flow", "Other income 50 Q1 FY26 enough words")],
         "rows": [_frow(1, "Headline tile", "Revenue", "140", period="Q1 FY26", evidence="Revenue 140")]},
    ]
    db = _build(tmp_path, decks, [COMPANY])
    for sha in (a, sub, site, same_day):
        rd = da.read_slides(sha, [1], db=db)
        assert rd["found"] and "replaced_by" not in rd and "revised_from" not in rd, (sha, rd)
        assert "revision_group" not in rd and "revision_note" not in rd, (sha, rd)
    fc = da.find_company("ALPHA", db=db)
    pres = fc["candidates"][0]["presentations"]
    assert len(pres) == 4 and all(not p.get("replaced_by") and not p.get("revised_from") for p in pres)


def test_revision_slides_alike_and_dated_continuation_evidence(tmp_path):
    old = "e5" * 32
    base_pages = [("Financial highlights", "Revenue 100 Q1 FY26 enough words"),
                  ("Cash flow", "Other income 50 Q1 FY26 enough words"),
                  ("Outlook", "Growth plan details enough words")]
    revised_pages = [("Financial highlights", "Revenue 140 Q1 FY26 enough words"),
                     ("Cash flow", "Other income 50 Q1 FY26 enough words"),
                     ("Outlook", "Growth plan details enough words")]
    alike, different = "f6" * 32, "07" * 32
    decks = [
        {"sha": old, "pdf": "old.pdf", "known_at": "2025-07-21T10:00:00",
         "title": "Investor Presentation Q1 FY26", "pages": base_pages,
         "rows": [_frow(1, "Table", "Revenue", "100", period="Q1 FY26", evidence="Revenue 100")]},
        {"sha": alike, "pdf": "alike.pdf", "known_at": "2025-07-22T10:00:00",
         "title": "Management Update Q1 FY26", "pages": revised_pages,
         "rows": [_frow(1, "Table", "Revenue", "140", period="Q1 FY26", evidence="Revenue 140")]},
        {"sha": different, "pdf": "diff.pdf", "known_at": "2025-07-23T10:00:00",
         "title": "Management Update Q1 FY26",
         "pages": [("Different alpha section", "Unrelated alpha content enough words here"),
                   ("Another alpha section", "More alpha unrelated text enough words")],
         "rows": [_frow(1, "Table", "Revenue", "150", period="Q1 FY26", evidence="Revenue 150")]},
    ]
    db = _build(tmp_path, decks, [COMPANY])
    # without revision words alike slides are never a replacement (80% alike + 80% figures is only possible)
    assert "replaced_by" not in da.read_slides(old, [1], db=db)
    assert "revised_from" not in da.read_slides(alike, [1], db=db)
    assert "possible_revision" not in da.read_slides(alike, [1], db=db)
    assert "replaced_by" not in da.read_slides(different, [1], db=db)
    assert "revised_from" not in da.read_slides(different, [1], db=db)

    base2 = tmp_path / "ptr"
    base2.mkdir()
    old2, pointer, wrong_date = "e7" * 32, "18" * 32, "29" * 32
    similar_pages = [("Financial highlights", "Revenue 160 Q1 FY26 enough words"),
                     ("Cash flow", "Other income 50 Q1 FY26 enough words"),
                     ("Unrelated plant tour", "Different content enough words here")]
    wrong_pages = [("Financial highlights", "Revised filing; Revenue 170 Q1 FY26 enough words"),
                   ("Cash flow", "Other income 50 Q1 FY26 enough words"),
                   ("Wrong gamma section", "More gamma unrelated text enough words")]
    decks2 = [
        {"sha": old2, "pdf": "old2.pdf", "known_at": "2025-07-21T10:00:00",
         "title": "Investor Presentation Q1 FY26", "pages": _pad_pages(base_pages),
         "rows": [_frow(1, "Table", "Revenue", "100", period="Q1 FY26", evidence="Revenue 100")]},
        {"sha": pointer, "pdf": "ptr.pdf", "known_at": "2025-07-24T10:00:00",
         "title": "In continuation of our letter dated 21 July 2025 Q1 FY26",
         "pages": _pad_pages([("Financial highlights", "Revised filing; Revenue 160 Q1 FY26 enough words"), *similar_pages[1:]]),
         "rows": [_frow(1, "Table", "Revenue", "160", period="Q1 FY26", evidence="Revenue 160")]},
        {"sha": wrong_date, "pdf": "wrong.pdf", "known_at": "2025-07-25T10:00:00",
         "title": "In continuation of our letter dated 20 July 2025 Q1 FY26",
         "pages": wrong_pages,
         "rows": [_frow(1, "Table", "Revenue", "170", period="Q1 FY26", evidence="Revenue 170")]},
    ]
    db2 = _build(base2, decks2, [COMPANY])
    rd_ptr = da.read_slides(pointer, [1], db=db2)
    assert rd_ptr.get("revised_from") == old2
    assert da.read_slides(old2, [1], db=db2)["replaced_by"] == pointer
    rd_wrong = da.read_slides(wrong_date, [1], db=db2)
    assert "replaced_by" not in rd_wrong and "revised_from" not in rd_wrong
    assert "possible_revision" not in rd_wrong


def test_updated_title_different_period_or_slides_is_not_a_revision(tmp_path):
    # Same words in title/letter ("Updated Investor Presentation") without same slides or period: no link.
    old = "a1" * 32
    diff_slides, same_slides = "b2" * 32, "c3" * 32
    base_pages = [("Financial highlights", "Revenue 100 Q1 FY26 enough words"),
                  ("Cash flow", "Other income 50 Q1 FY26 enough words"),
                  ("Outlook", "Growth plan details enough words")]
    same_pages = [("Financial highlights", "Revenue 140 Q1 FY26 enough words"),
                  ("Cash flow", "Other income 50 Q1 FY26 enough words"),
                  ("Outlook", "Growth plan details enough words")]
    decks = [
        {"sha": old, "pdf": "old.pdf", "known_at": "2025-07-21T10:00:00",
         "title": "Investor Presentation Q1 FY26", "pages": _pad_pages(base_pages),
         "rows": [_frow(1, "Table", "Revenue", "100", period="Q1 FY26", evidence="Revenue 100")]},
        {"sha": diff_slides, "pdf": "diff.pdf", "known_at": "2025-07-22T10:00:00",
         "title": "Updated Investor Presentation Q1 FY26",
         "pages": [("Plant tour", "Safety briefing and plant layout enough words"),
                   ("Site utilities", "Water power utilities enough words"),
                   ("New quarter slides", "Different content enough words here")],
         "rows": [_frow(1, "Table", "Revenue", "156", period="Q1 FY26", evidence="Revenue 156")]},
        {"sha": same_slides, "pdf": "same.pdf", "known_at": "2025-07-23T10:00:00",
         "title": "Updated Investor Presentation Q1 FY26", "pages": _pad_pages(same_pages),
         "rows": [_frow(1, "Table", "Revenue", "140", period="Q1 FY26", evidence="Revenue 140")]},
    ]
    db = _build(tmp_path, decks, [COMPANY])
    rd_diff = da.read_slides(diff_slides, [1], db=db)
    assert "replaced_by" not in rd_diff and "revised_from" not in rd_diff
    assert "another version may have been filed on 2025-07-21" in rd_diff.get("possible_revision", "")
    assert da.read_slides(old, [1], db=db)["replaced_by"] == same_slides
    assert "another version may have been filed on 2025-07-22" in da.read_slides(old, [1], db=db).get(
        "possible_revision", "")


def test_compact_exposes_conflict_and_revision_warnings(tmp_path):
    sha = "d4" * 32
    pages = [("Key Financial Highlights", "Revenue 100 125 Q1 FY26 enough words"),
             ("Other Income", "Other income 50 Q1 FY26 enough words")]
    rows = [
        _frow(1, "Headline tile", "Revenue", "100", period="Q1 FY26", evidence="Headline: Revenue 100"),
        _frow(1, "Particulars table", "Revenue", "125", period="Q1 FY26", evidence="Table row Revenue: 125"),
        _frow(2, "Table", "Other income", "50", period="Q1 FY26", evidence="Other income 50"),
    ]
    db = _build(tmp_path, [{"sha": sha, "pdf": "c.pdf", "known_at": "2025-07-22T10:00:00",
                            "title": "Investor Presentation Q1 FY26", "pages": pages, "rows": rows}], [COMPANY])
    rd = da.read_slides(sha, [1], compact=True, words=["revenue"], db=db)
    assert rd["found"] and rd.get("conflict") is True and rd.get("conflict_notes")
    facts = rd["slides"][0]["facts"]
    assert facts and all(f.get("conflict") for f in facts)
    assert all(all(x in f["say"] for x in ("100", "125", "slide 1", "2025-07-22")) for f in facts)
    old, new = "e1" * 32, "f2" * 32
    base = tmp_path / "rev"
    base.mkdir()
    decks = [
        {"sha": old, "pdf": "old.pdf", "known_at": "2025-07-20T10:00:00",
         "title": "Investor Presentation Q1 FY26",
         "pages": _pad_pages([("Financial highlights", "Revenue 100 Q1 FY26 enough words"),
                              ("Other Income", "Other income 50 Q1 FY26 enough words")]),
         "rows": [_frow(1, "Table", "Revenue", "100", period="Q1 FY26", evidence="Revenue 100"),
                  _frow(2, "Table", "Other income", "50", period="Q1 FY26", evidence="Other income 50")]},
        {"sha": new, "pdf": "new.pdf", "known_at": "2025-07-22T10:00:00",
         "title": "Revised Presentation Q1 FY26",
         "pages": _pad_pages([("Financial highlights", "Revenue 176 Q1 FY26 enough words"),
                              ("Other Income", "Other income 50 Q1 FY26 enough words")]),
         "rows": [_frow(1, "Table", "Revenue", "176", period="Q1 FY26", evidence="Revenue 176"),
                  _frow(2, "Table", "Other income", "50", period="Q1 FY26", evidence="Other income 50")]},
    ]
    db2 = _build(base, decks, [COMPANY])
    rd2 = da.read_slides(old, [1], compact=True, words=["revenue"], db=db2)
    assert rd2["found"] and rd2.get("revision_note") and "176" in rd2["revision_note"]
    f2 = rd2["slides"][0]["facts"][0]
    assert all(x in f2["say"] for x in ("100", "176", "2025-07-20", "2025-07-22", "slide 1"))
    unchanged = da.read_slides(new, [2], compact=True, words=["income"], db=db2)
    assert unchanged["found"]
    assert "revision_note" not in unchanged["slides"][0]["facts"][0]
    assert unchanged["revision_note"] == unchanged["revision_pointer"]
    assert "revision_value_changes" not in unchanged


def _settle_all_facts(db, period_end="2025-06-30"):
    con = sqlite3.connect(db)
    cols = {r[1] for r in con.execute("PRAGMA table_info(fact)")}
    sets = {
        "period_type": "quarter", "period_end": period_end, "period_reason": None,
        "period_source": "row", "basis_value": "consolidated", "basis_source": "row",
        "scope_value": "company", "scope_source": "row", "scope_status": "settled", "nature": "actual",
        "reader_status": "printed", "uncertainty": None, "figure_seen": "text",
        "not_a_fact": None, "doubt": None,
    }
    assignments = ", ".join(f"{k}=?" for k in sets if k in cols)
    con.execute(f"UPDATE fact SET {assignments}", [v for k, v in sets.items() if k in cols])
    con.commit()
    con.close()


def test_calculator_carries_conflict_and_revision_notes_and_alternatives(tmp_path):
    csha = "c9" * 32
    cpages = [("Key Financial Highlights", "Revenue 100 125 Q1 FY26 enough words"),
              ("Key Financial Highlights", "Other income 50 Q1 FY26 enough words")]
    crows = [
        _frow(1, "Headline", "Revenue", "100", unit="INR Cr", period="Q1 FY26",
              basis="consolidated", evidence="Headline: Revenue 100"),
        _frow(1, "Particulars table", "Revenue", "125", unit="INR Cr", period="Q1 FY26",
              basis="consolidated", evidence="Table row Revenue Q1 FY26: 125"),
        _frow(2, "Table", "Other income", "50", unit="INR Cr", period="Q1 FY26",
              basis="consolidated", evidence="Other income 50"),
    ]
    base1 = tmp_path / "conf"
    base1.mkdir()
    db1 = _build(base1, [{"sha": csha, "pdf": "conf.pdf", "known_at": "2025-07-22T10:00:00",
                          "title": "Investor Presentation Q1 FY26", "pages": cpages, "rows": crows}], [COMPANY])
    _settle_all_facts(db1)
    rd1 = da.read_slides(csha, [1, 2], db=db1)
    f_rev = next(x for s in rd1["slides"] for x in s["facts"] if x["metric"] == "Revenue" and x["amount"] == "100")
    f_inc = next(x for s in rd1["slides"] for x in s["facts"] if x["metric"] == "Other income")
    calc_conf = da.calculate("ratio", [{"fact_id": f_rev["fact_id"]}, {"fact_id": f_inc["fact_id"]}],
                             as_of="2025-07-23T00:00:00", db=str(db1))
    assert calc_conf.get("comparable") is True and calc_conf.get("refused") is False, calc_conf
    assert abs(calc_conf["value"] - 2.0) < 1e-9
    alts = calc_conf.get("alternatives") or []
    assert len(alts) == 1 and abs(alts[0]["value"] - 2.5) < 1e-9, calc_conf
    diffs = "\n".join(calc_conf.get("differences") or [])
    say = calc_conf.get("say") or ""
    for text in (diffs, say):
        for token in ("100", "125", "slide 1", "2025-07-22", "2.5", "2"):
            assert token in text, (token, text)
    assert calc_conf.get("conflict") is True and calc_conf.get("conflict_notes")
    assert calc_conf.get("max_confidence") == "cautious"

    old_sha, new_sha = "1a" * 32, "2b" * 32
    def rev_decks():
        return [
            {"sha": old_sha, "pdf": "old.pdf", "known_at": "2025-07-20T10:00:00",
             "title": "Investor Presentation Q1 FY26",
             "pages": _pad_pages([("Financial highlights", "Revenue 100 Q1 FY26 enough words"),
                                  ("Financial highlights", "Other income 50 Q1 FY26 enough words")]),
             "rows": [_frow(1, "Table", "Revenue", "100", unit="INR Cr", period="Q1 FY26",
                            basis="consolidated", evidence="Revenue 100"),
                      _frow(2, "Table", "Other income", "50", unit="INR Cr", period="Q1 FY26",
                            basis="consolidated", evidence="Other income 50")]},
            {"sha": new_sha, "pdf": "new.pdf", "known_at": "2025-07-22T10:00:00",
             "title": "Revised Presentation Q1 FY26",
             "pages": _pad_pages([("Financial highlights", "Revenue 176 Q1 FY26 enough words"),
                                  ("Financial highlights", "Other income 50 Q1 FY26 enough words")]),
             "rows": [_frow(1, "Table", "Revenue", "176", unit="INR Cr", period="Q1 FY26",
                            basis="consolidated", evidence="Revenue 176"),
                      _frow(2, "Table", "Other income", "50", unit="INR Cr", period="Q1 FY26",
                            basis="consolidated", evidence="Other income 50")]},
        ]
    base2 = tmp_path / "rev"
    base2.mkdir()
    db2 = _build(base2, rev_decks(), [COMPANY])
    _settle_all_facts(db2)
    rd2 = da.read_slides(new_sha, [1, 2], db=db2)
    f_rev2 = next(x for s in rd2["slides"] for x in s["facts"] if x["metric"] == "Revenue")
    f_inc2 = next(x for s in rd2["slides"] for x in s["facts"] if x["metric"] == "Other income")
    calc_rev = da.calculate("ratio", [{"fact_id": f_rev2["fact_id"]}, {"fact_id": f_inc2["fact_id"]}],
                            as_of="2025-07-23T00:00:00", db=str(db2))
    assert calc_rev.get("comparable") is True and calc_rev.get("refused") is False, calc_rev
    assert abs(calc_rev["value"] - 3.52) < 1e-9
    diffs2 = "\n".join(calc_rev.get("differences") or [])
    say2 = calc_rev.get("say") or ""
    for text in (diffs2, say2):
        for token in ("100", "176", "2025-07-20", "2025-07-22", "slide 1"):
            assert token in text, (token, text)
    assert "3.52" in say2
    assert calc_rev.get("revision") is True and calc_rev.get("revision_notes")
    assert "100" not in calc_rev["formula"]


def test_cross_slide_text_table_unstated_scope_is_not_a_conflict(tmp_path):
    # segment highlights versus a group table: same words but different scope, so not returned as conflict
    sha = "d" * 64
    pages = [("Key Highlights", "EBITDA 100 FY26 enough words"),
             ("Financial Performance", "EBITDA 200 FY26 enough words")]
    rows = [
        _frow(1, "Body, second main bullet", "EBITDA", "100", period="FY26", evidence="Bullet: FY26 EBITDA 100"),
        _frow(2, "Left table Particulars", "EBITDA", "200", period="FY26", evidence="Table row EBITDA, column FY26: 200"),
    ]
    db = _build(tmp_path, [{"sha": sha, "pdf": "l.pdf", "known_at": "2025-07-22T10:00:00",
                           "title": "Investor Presentation Q1 FY26", "pages": pages, "rows": rows}], [COMPANY])
    rd = da.read_slides(sha, [1, 2], db=db)
    assert "conflicts" not in rd and "cautious" not in rd, rd
    con, _path = st.connect(db)
    try:
        assert not st.same_deck_conflicts(con, sha)
    finally:
        con.close()


def _pair_decks(idx, new_title="Subsidiary visit Q1 FY26", new_pages=None, new_period="Q1 FY26",
                old_period="Q1 FY26", old_date="2025-07-20T10:00:00", new_date="2025-07-22T10:00:00",
                old_title="Investor Presentation Q1 FY26"):
    old = (f"{idx:04x}" * 16)[:64]
    new = (f"{idx + 100:04x}" * 16)[:64]
    isin = f"ZZZ{100 + idx:03d}A01011"
    symbol = f"CASE{chr(65 + idx)}"
    company = f"Case {idx} Ltd"
    old_pages = [("Financial highlights", "Revenue 100 Q1 FY26 enough words"),
                 ("Cash flow", "Other income 50 Q1 FY26 enough words")]
    new_pages = new_pages if new_pages is not None else [
        ("Subsidiary strategy", "Synergy plan details enough words here"),
        ("Capital allocation", "Subsidiary cash plan enough words here"),
    ]
    old_d = {"sha": old, "pdf": f"{old}.pdf", "known_at": old_date, "title": old_title,
             "isin": isin, "symbol": symbol, "company_name": company, "pages": old_pages,
             "rows": [_frow(1, "Headline tile", "Revenue", "100", period=old_period, evidence="Revenue 100")]}
    new_d = {"sha": new, "pdf": f"{new}.pdf", "known_at": new_date, "title": new_title,
             "isin": isin, "symbol": symbol, "company_name": company, "pages": new_pages,
             "rows": [_frow(1, "Table", "Revenue", "156", period=new_period, evidence="Revenue 156")]}
    return old_d, new_d, symbol


def test_false_revision_words_and_as_amended_never_link(tmp_path):
    cases = [
        ("title", "Announcement under Regulation 30 (LODR)-Investor Presentation | In terms of "
                  "Regulations, 2015, as amended, we submit a copy"),
        ("page1", "Revenue 156 Q1 FY26 enough words; revised guidance for the year"),
        ("page1", "Revenue 156 Q1 FY26 enough words; price correction notice"),
        ("page1", "Revenue 156 Q1 FY26 enough words; amended mining rules apply"),
        ("page1", "Revenue 156 Q1 FY26 enough words; rectified spirit plant"),
        ("page2", "Water power utilities enough words; our revised presentation of our capital policy"),
        ("title", "In continuation of our letter dated 20 July 2025 Q1 FY26"),
        ("title", "In continuation of our letter dated 19 July 2025 Q1 FY26"),
        ("title", "Superseded the circular dated 20 July 2025 Q1 FY26"),
        ("page1", "Revenue 156 Q1 FY26 enough words; amended from time to time"),
    ]
    decks, pairs = [], []
    for idx, (where, trigger) in enumerate(cases):
        if where == "title":
            new_title, pages = trigger, None
        else:
            new_title = "Subsidiary visit Q1 FY26"
            common = [("Subsidiary strategy", "Revenue 156 Q1 FY26 enough words"),
                      ("Site utilities", "Water power utilities enough words")]
            pos = 0 if where == "page1" else 1
            common[pos] = (common[pos][0], f"{common[pos][1]}; {trigger}")
            pages = common
        od, nd, sym = _pair_decks(idx, new_title=new_title, new_pages=pages)
        decks += [od, nd]
        pairs.append((od["sha"], nd["sha"], sym))
    db = _build(tmp_path, decks, [COMPANY])
    for old, new, sym in pairs:
        fc = da.find_company(sym, db=db)
        assert fc["found"] and len(fc["candidates"][0]["presentations"]) == 2, fc
        for sha in (old, new):
            rd = da.read_slides(sha, [1], db=db)
            assert rd["found"], rd
            for bad in ("replaced_by", "revised_from", "revision_group", "revision_note",
                        "possible_revision"):
                assert bad not in rd, (sym, sha, bad, rd)
            ls = da.list_slides(sym, presentation=sha, db=db)
            assert ls["found"] and not ls.get("replaced_by") and not ls.get("possible_revision")
        assert da.find_company(sym, db=db)["candidates"][0]["presentations"][0].get("possible_revision") is None


def test_possible_revision_line_both_decks_open_and_cutoff(tmp_path):
    decks, keys = [], {}
    # pair 1: words without enough content -> possible only
    p1_old, p1_new, _ = _pair_decks(1, new_title="Updated Investor Presentation Q1 FY26")
    # pair 2: no words, 100% body alike and 100% figures the same -> possible only
    same_pages = [("Financial highlights", "Revenue 100 Q1 FY26 enough words"),
                  ("Cash flow", "Other income 50 Q1 FY26 enough words")]
    p2_old, p2_new, _ = _pair_decks(2, new_title="Management Update Q1 FY26", new_pages=same_pages)
    # pair 3: words + 2 of 3 body alike and 50% figures same -> linked
    alike_pages = [("Financial highlights", "Revenue 140 Q1 FY26 enough words"),
                   ("Cash flow", "Other income 50 Q1 FY26 enough words"),
                   ("Unrelated plant", "Different content enough words here")]
    p3_old, p3_new, _ = _pair_decks(3, new_title="Corrected Presentation Q1 FY26", new_pages=alike_pages)
    p3_old["pages"] = _pad_pages(p3_old["pages"])
    p3_new["pages"] = _pad_pages(p3_new["pages"])
    # pair 4: no words, body alike but only 50% figures same -> nothing (never a link without words)
    same_pages = [("Financial highlights", "Revenue 140 Q1 FY26 enough words"),
                  ("Cash flow", "Other income 50 Q1 FY26 enough words")]
    p4_old, p4_new, _ = _pair_decks(4, new_title="Management Update Q1 FY26", new_pages=same_pages)
    # pair 5: image-only newer deck (no page text) even with revision words -> possible only
    p5_old, p5_new, _ = _pair_decks(5, new_title="Revised Presentation Q1 FY26", new_pages=[("", ""), ("", "")])
    for idx, (od, nd) in enumerate([(p1_old, p1_new), (p2_old, p2_new), (p3_old, p3_new),
                                    (p4_old, p4_new), (p5_old, p5_new)], 1):
        decks += [od, nd]
        keys[idx] = (od["sha"], nd["sha"], od["symbol"])
    db = _build(tmp_path, decks, [COMPANY])
    for idx in (1, 2, 5):
        old, new, sym = keys[idx]
        fc = da.find_company(sym, db=db)
        assert fc["found"] and len(fc["candidates"][0]["presentations"]) == 2
        pres = {p["sha256"]: p for p in fc["candidates"][0]["presentations"]}
        assert pres[old].get("possible_revision") == "another version may have been filed on 2025-07-22"
        assert pres[new].get("possible_revision") == "another version may have been filed on 2025-07-20"
        rd_old = da.read_slides(old, [1], db=db)
        rd_new = da.read_slides(new, [1], db=db)
        assert rd_old["found"] and rd_new["found"]
        assert "replaced_by" not in rd_old and "revised_from" not in rd_old
        assert "replaced_by" not in rd_new and "revised_from" not in rd_new
        assert "revision_group" not in rd_old and "revision_group" not in rd_new
        assert rd_old["possible_revision"] == "another version may have been filed on 2025-07-22"
        assert rd_new["possible_revision"] == "another version may have been filed on 2025-07-20"
        ls = da.list_slides(sym, db=db)
        assert ls["found"] and len(ls["slides"]) >= 1
        assert all("date" in p for p in da.find_company(sym, db=db)["candidates"][0]["presentations"])
    old1, new1, _ = keys[1]
    before = da.read_slides(old1, [1], as_of="2025-07-21", db=db)
    assert "possible_revision" not in before
    after = da.read_slides(old1, [1], as_of="2025-07-23", db=db)
    assert after["possible_revision"] == "another version may have been filed on 2025-07-22"
    for idx in (3,):
        old, new, sym = keys[idx]
        rd_old = da.read_slides(old, [1], db=db)
        rd_new = da.read_slides(new, [1], db=db)
        assert rd_old.get("replaced_by") == new and rd_new.get("revised_from") == old
        assert "possible_revision" not in rd_old
    old4, new4, _ = keys[4]
    for sha in (old4, new4):
        rd = da.read_slides(sha, [1], db=db)
        assert "replaced_by" not in rd and "revised_from" not in rd and "possible_revision" not in rd


def test_catalogue_links_also_need_same_period_and_presentation_words(tmp_path):
    cat = []
    decks = []
    # X: catalogue says same quarter, but decks report different periods, title only "as amended"
    x_old, x_new, _ = _pair_decks(11, old_period="Q4 FY22", new_period="Q1 FY27",
                                  old_title="Investor Presentation Q4 FY22",
                                  new_title="Investor Presentation Q1 FY27 as amended")
    # Y: same period, catalogue row, only "as amended" wording, unlike slides -> not even possible
    y_old, y_new, _ = _pair_decks(12, new_title="Investor Presentation as amended")
    for od, nd in ((x_old, x_new), (y_old, y_new)):
        decks += [od, nd]
        for d, quarter in ((od, "Q4FY22" if od is x_old else "Q1FY26"),
                           (nd, "Q4FY22" if nd is x_new else "Q1FY26")):
            cat.append((d, quarter, d["title"]))
    db = _build(tmp_path, decks, [COMPANY], catalogue=cat)
    for od, nd in ((x_old, x_new), (y_old, y_new)):
        for sha in (od["sha"], nd["sha"]):
            rd = da.read_slides(sha, [1], db=db)
            assert rd["found"]
            assert "replaced_by" not in rd and "revised_from" not in rd
            assert "possible_revision" not in rd, (sha, rd)


def test_question_time_reads_no_page_table_rows_to_derive_links(tmp_path, monkeypatch):
    od, nd, sym = _pair_decks(21, new_title="Revised Presentation Q1 FY26", new_pages=[
        ("Financial highlights", "Revenue 120 Q1 FY26 enough words"),
        ("Cash flow", "Other income 50 Q1 FY26 enough words")])
    od["pages"] = _pad_pages(od["pages"])
    nd["pages"] = _pad_pages(nd["pages"])
    db = _build(tmp_path, [od, nd], [COMPANY])
    page_calls, sqls = [], []
    orig_pages = st._deck_pages
    orig_connect = st.connect

    def counting_pages(con, deck, cache=None):
        page_calls.append(str(deck.get("sha256")))
        return orig_pages(con, deck, cache)

    def traced_connect(dbarg=None):
        con, path = orig_connect(dbarg)
        con.set_trace_callback(lambda sql: sqls.append(sql))
        return con, path

    monkeypatch.setattr(st, "_deck_pages", counting_pages)
    monkeypatch.setattr(st, "connect", traced_connect)

    def one(label, fn):
        page_calls.clear()
        sqls.clear()
        fn()
        assert page_calls == [], (label, page_calls)
        page_sql = [s for s in sqls if re.search(r"\b(?:FROM|JOIN)\s+page\b", s, re.I)]
        text_sql = [s for s in page_sql
                    if re.search(r"\bselect\b.*\b(text|heading|slide_heading)\b", s, re.I)]
        return len(page_sql), len(text_sql)

    fc = da.find_company(sym, db=db)
    assert fc["found"]
    assert one("find", lambda: da.find_company(sym, db=db)) == (1, 0)
    ls = da.list_slides(sym, db=db)
    assert ls["found"]
    assert one("list", lambda: da.list_slides(sym, db=db)) == (2, 1)
    ss = da.search_slides(sym, ["revenue"], db=db)
    assert ss["found"]
    assert one("search", lambda: da.search_slides(sym, ["revenue"], db=db)) == (5, 4)
    rd = da.read_slides(nd["sha"], [1], db=db)
    assert rd["found"]
    assert one("read", lambda: da.read_slides(nd["sha"], [1], db=db)) == (2, 2)


def test_refresh_links_dry_run_writes_only_given_store_and_refuses_live(tmp_path, capsys):
    od, nd, _ = _pair_decks(31, new_title="Revised Presentation Q1 FY26", new_pages=[
        ("Financial highlights", "Revenue 120 Q1 FY26 enough words"),
        ("Cash flow", "Other income 50 Q1 FY26 enough words")])
    od["pages"] = _pad_pages(od["pages"])
    nd["pages"] = _pad_pages(nd["pages"])
    base = tmp_path / "base"
    base.mkdir()
    db = _build(base, [od, nd], [COMPANY])
    con = sqlite3.connect(db)
    con.execute("DELETE FROM replaced_by")
    con.execute("DELETE FROM possible_revision")
    con.execute("DELETE FROM revision_change")
    con.execute("DELETE FROM deck_conflict")
    con.commit()
    con.close()
    other = tmp_path / "other.db"
    other.write_bytes(db.read_bytes())
    before = db.read_bytes()
    assert ds.main(["refresh-links", "--db", str(db)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["write"] is False and out["links_added"] == 1
    assert db.read_bytes() == before
    assert ds.main(["refresh-links", "--db", str(db), "--write"]) == 0
    json.loads(capsys.readouterr().out)
    con = sqlite3.connect(db)
    assert con.execute("SELECT new_sha256 FROM replaced_by WHERE sha256=?", (od["sha"],)).fetchone() == (nd["sha"],)
    con.close()
    assert other.read_bytes() == before
    fake_live = tmp_path / "exam.db"
    fake_live.write_bytes(db.read_bytes())
    live_before = fake_live.read_bytes()
    assert ds.main(["refresh-links", "--db", str(fake_live), "--write"]) == 2
    assert "refusing to write a live store" in capsys.readouterr().out
    assert fake_live.read_bytes() == live_before


def test_two_conflicting_operands_show_all_four_combinations(tmp_path):
    sha = "f9" * 32
    pages = [("Key Financial Highlights", "Revenue 100 125 Q1 FY26 enough words"),
             ("Key Financial Highlights", "Other income 50 60 Q1 FY26 enough words")]
    rows = [
        _frow(1, "Headline", "Revenue", "100", unit="INR Cr", period="Q1 FY26",
              basis="consolidated", evidence="Headline: Revenue 100"),
        _frow(1, "Particulars table", "Revenue", "125", unit="INR Cr", period="Q1 FY26",
              basis="consolidated", evidence="Table row Revenue Q1 FY26: 125"),
        _frow(2, "Headline", "Other income", "50", unit="INR Cr", period="Q1 FY26",
              basis="consolidated", evidence="Headline: Other income 50"),
        _frow(2, "Particulars table", "Other income", "60", unit="INR Cr", period="Q1 FY26",
              basis="consolidated", evidence="Table row Other income Q1 FY26: 60"),
    ]
    db = _build(tmp_path, [{"sha": sha, "pdf": "combo.pdf", "known_at": "2025-07-22T10:00:00",
                            "title": "Investor Presentation Q1 FY26", "pages": pages, "rows": rows}], [COMPANY])
    _settle_all_facts(db)
    rd = da.read_slides(sha, [1, 2], db=db)
    f_rev = next(x for s in rd["slides"] for x in s["facts"] if x["metric"] == "Revenue" and x["amount"] == "100")
    f_inc = next(x for s in rd["slides"] for x in s["facts"] if x["metric"] == "Other income" and x["amount"] == "50")
    calc = da.calculate("ratio", [{"fact_id": f_rev["fact_id"]}, {"fact_id": f_inc["fact_id"]}],
                        as_of="2025-07-23T00:00:00", db=str(db))
    assert calc.get("comparable") is True and calc.get("refused") is False, calc
    assert abs(calc["value"] - 2.0) < 1e-9
    alts = calc.get("alternatives") or []
    assert len(alts) == 3, alts
    values = sorted(float(a["value"]) for a in alts)
    expected = sorted([125 / 50, 100 / 60, 125 / 60])
    assert all(abs(a - b) < 1e-4 for a, b in zip(values, expected)), values
    combos = {tuple(a["operands"]) for a in alts}
    assert combos == {(1,), (2,), (1, 2)}, combos
    text = "\n".join(calc.get("differences") or []) + "\n" + (calc.get("say") or "")
    for token in ("100", "125", "50", "60"):
        assert token in text
    assert calc.get("conflict") is True and calc.get("max_confidence") == "cautious"


def test_exam_db_true_pairs_stay_linked_or_possible_and_ramkrishna_is_not():
    db = Path(r"D:/RealityEngine/experiments/deck_trial_20261222/exam_run/exam.db")
    if not db.exists():
        pytest.skip("exam.db not on this PC")
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        decks = {str(r["sha256"]).lower(): dict(r) for r in con.execute("SELECT * FROM deck")}
        pairs = [
            ("Shalibhadra", "1d2935f8", "04d86f78"),
            ("Cyient", "52406d05", "de8c8226"),
            ("Iris", "2414c031", "56a66f10"),
            ("IGI", "1179d1b5", "c56a124d"),
            ("ABB", "02c56a0c", "3c610114"),
            ("Netweb", "57ef8c60", "f6eee9f1"),
            ("Latent View", "54b29407", "20036331"),
            ("Mitsu", "3ce7b3fb", "6e8a294c"),
        ]
        for name, old_p, new_p in pairs:
            old = next(k for k in decks if k.startswith(old_p))
            new = next(k for k in decks if k.startswith(new_p))
            ev = st._revision_evidence(con, decks[old], decks[new], {})
            assert isinstance(ev, tuple) and ev[0] in ("link", "possible"), (name, ev)
        rk_old = next(k for k in decks if k.startswith("d9cb70dc"))
        rk_new = next(k for k in decks if k.startswith("137e4151"))
        assert st._revision_evidence(con, decks[rk_old], decks[rk_new], {}) is None
    finally:
        con.close()
