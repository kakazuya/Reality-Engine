"""Five small repairs after labels round 6 (T-258): bare year, search unconfirmed
heading match, two bases one label, unit not stored, stdin UTF-8."""

import gzip
import io
import json
import subprocess
import sys
import zlib
from pathlib import Path

import pymupdf

from reality_engine.scripts import deck_ask as da
from reality_engine.scripts import deck_ask_store as st
from reality_engine.scripts import deck_store as ds


def _row(page, metric, amount, period="", basis="", entity="", unit="Rs crore", series="", region="Table",
         reader_status="printed", uncertainty="", currency="INR"):
    return [str(page), region, metric, amount, unit, currency, period, basis, entity, series, "", reader_status,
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
    ds.build(trial, out, catalogue_csv=cat_path, only={d["sha256"] for d in meta} if before else None)
    return out


def test_item1_bare_year_unit_hints_for_cy_and_fy_never_answer():
    f = {"period": "2022", "period_type": "year_label", "period_end": "2022-12-31",
         "period_reason": None, "period_status": "settled", "hint_period_end": None,
         "basis_value": None, "scope_value": None, "scope_name": None}
    for label in ("CY22", "FY22"):
        target = st.period_spec(label, 3)
        assert not st.fact_matches_period(f, target, 3), label
        hints = st.matching_hints(f, target, None, None, 3)
        assert hints and hints.get("bare_year") == 2022, (label, hints)
    other = st.period_spec("CY23", 3)
    assert not st.matching_hints(f, other, None, None, 3)
    # a settled year row (period_type year) is never turned into a hint for the other calendar
    settled = {**f, "period_type": "year", "period_end": "2022-03-31"}
    assert st.fact_matches_period(settled, st.period_spec("FY22", 3), 3)
    assert not st.fact_matches_period(settled, st.period_spec("CY22", 3), 3)
    assert not st.matching_hints(settled, st.period_spec("CY22", 3), None, None, 3)


def test_item1_bare_year_in_unconfirmed_never_in_facts(tmp_path):
    sha = "6" * 64
    pages = [("Yearly trend (Jan - Dec)", "Revenue from operations 4,774 crore in 2022 with enough words on this slide.")]
    rows = [_row(1, "Revenue from operations", "4,774", "2022", unit="In Crore", currency="",
                 region="Yearly trend (Jan - Dec) - Revenue from operations line chart")]
    db = _build(tmp_path, [{"sha": sha, "pdf": "a.pdf", "pages": pages, "rows": rows,
                            "isin": "INE999Z01701", "symbol": "ZZBARE", "company_name": "Bare Year Limited"}],
                ["INE999Z01701,ZZBARE,501701,Bare Year Limited,"])
    for label in ("CY22", "FY22"):
        rd = da.read_slides(sha, [1], period=label, db=db)
        assert rd["found"] is False, (label, rd)
        assert not rd.get("slides"), label
        unc = [u for u in rd.get("unconfirmed", []) if u.get("amount") == "4,774"]
        assert unc, (label, rd.get("message"), rd.get("unconfirmed_total"))
        assert unc[0].get("cautious") is True
        assert unc[0]["hints"].get("bare_year") == 2022
    rd = da.read_slides(sha, [1], period="CY23", db=db)
    assert not [u for u in rd.get("unconfirmed", []) if u.get("amount") == "4,774"]


def test_item2_search_unconfirmed_matches_heading_region_and_row(tmp_path):
    sha = "7" * 64
    pages = [("Dalco-GFT EBITDA margin update", "Dalco-GFT margin improved this quarter with enough words on this slide here.")]
    rows = [_row(1, "EBITDA %", "16.3%", "Q1 FY27", unit="%", entity="Dalco-GFT", region="Dalco-GFT table")]
    db = _build(tmp_path, [{"sha": sha, "pdf": "a.pdf", "pages": pages, "rows": rows, "known_at": "2026-08-01T12:00:00",
                            "isin": "INE999Z01702", "symbol": "ZZHEAD", "company_name": "Heading Test Limited"}],
                ["INE999Z01702,ZZHEAD,501702,Heading Test Limited,"])
    rd = da.read_slides(sha, [1], part="Dalco-GFT", period="Q1FY27", db=db)
    assert any(u.get("amount") == "16.3%" for u in rd.get("unconfirmed", [])), rd.get("message")
    ss = da.search_slides("ZZHEAD", ["margin"], period="Q1FY27", part="Dalco-GFT", db=db)
    assert any(u.get("amount") == "16.3%" and u.get("slide") == 1 for u in ss.get("unconfirmed", [])), ss




def test_item5_unit_not_stored_and_stored_unit_currency_everywhere(tmp_path):
    sha = "9" * 64
    pages = [("Volumes (in Rs lakh crore)", "Revenue (Rs crore) and volume in million units with enough words on this slide.")]
    rows = [
        _row(1, "Volume", "370", "Q1 FY27", unit="", currency="INR", region="Lower panel header in Rs lakh crore"),
        _row(1, "Revenue", "1234", "Q1 FY27", unit="Rs crore", currency="INR", region="Financial results"),
    ]
    db = _build(tmp_path, [{"sha": sha, "pdf": "a.pdf", "pages": pages, "rows": rows,
                            "isin": "INE999Z01704", "symbol": "ZZUNIT", "company_name": "Unit Test Limited"}],
                ["INE999Z01704,ZZUNIT,501704,Unit Test Limited,"])
    rd = da.read_slides(sha, [1], db=db)
    facts = {f["metric"]: f for f in rd["slides"][0]["facts"]}
    vol = facts["Volume"]
    # Round 2: the figure keeps only unit: null; unit words live once on the slide.
    assert vol["unit"] is None and "unit_note" not in vol and "unit_words_on_slide" not in vol, vol
    slide_words = rd["slides"][0].get("unit_words_on_slide") or []
    assert any("crore" in w.lower() or "lakh" in w.lower() for w in slide_words), rd["slides"][0]
    assert vol.get("currency") == "INR", vol
    rev = facts["Revenue"]
    assert rev["unit"] == "Rs crore" and rev["currency"] == "INR", rev
    ss = da.search_slides("ZZUNIT", ["revenue"], db=db)
    hits = [h for h in ss.get("hits", []) if h.get("slide") == 1]
    assert hits, ss
    assert "Rs crore" in (hits[0].get("units") or []), hits[0]
    assert "INR" in (hits[0].get("currencies") or []), hits[0]


def test_item6_stdin_utf8_rupee_and_apostrophe_same_as_argument(tmp_path):
    sha = "a" * 64
    pages = [("Quarter results", "Revenue ₹500 crore, company's growth with enough words on this slide here.")]
    rows = [_row(1, "Revenue", "500", "Q1 FY27")]
    db = _build(tmp_path, [{"sha": sha, "pdf": "a.pdf", "pages": pages, "rows": rows,
                            "isin": "INE999Z01705", "symbol": "ZZSTDIN", "company_name": "Stdin Test Limited"}],
                ["INE999Z01705,ZZSTDIN,501705,Stdin Test Limited,"])
    args = {"company": "ZZSTDIN", "words": ["revenue", "company's"], "db": str(db)}
    payload = json.dumps(args, ensure_ascii=False)
    root = str(Path(__file__).resolve().parents[2])
    via_arg = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", "-m", "reality_engine.scripts.deck_ask", "search_slides", payload],
        cwd=root, capture_output=True, timeout=60,
    )
    assert via_arg.returncode == 0, via_arg.stderr.decode("utf-8", "replace")
    via_stdin = subprocess.run(
        [sys.executable, "-B", "-m", "reality_engine.scripts.deck_ask", "search_slides", "-"],
        cwd=root, input=payload.encode("utf-8"), capture_output=True, timeout=60,
    )
    assert via_stdin.returncode == 0, via_stdin.stderr.decode("utf-8", "replace")
    assert json.loads(via_stdin.stdout.decode("utf-8")) == json.loads(via_arg.stdout.decode("utf-8"))
    # rupee sign inside the JSON itself must survive stdin decoding
    args2 = {"company": "ZZSTDIN", "words": ["₹500 crore"], "db": str(db)}
    p2 = subprocess.run(
        [sys.executable, "-B", "-m", "reality_engine.scripts.deck_ask", "search_slides", "-"],
        cwd=root, input=json.dumps(args2, ensure_ascii=False).encode("utf-8"), capture_output=True, timeout=60,
    )
    assert p2.returncode == 0, p2.stderr.decode("utf-8", "replace")
    json.loads(p2.stdout.decode("utf-8"))
