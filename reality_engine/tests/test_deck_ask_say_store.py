"""End-to-end checks that every returned figure has `say`, currency is used only when
the store ties it to that figure, and two currencies on one slide never mix."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from reality_engine.scripts import deck_ask as da
from test_deck_ask_small import _build, _row


def test_heading_or_slide_unit_is_not_tied_to_a_figure_in_say(tmp_path):
    sha = "b" * 64
    pages = [
        ("All values in Rs. crore", "Revenue from operations 1,317 and PAT 500 with enough words on this slide here."),
    ]
    rows = [
        _row(1, "Revenue from operations", "1,317", "Q1 FY27", unit="Crore", currency=""),
        _row(1, "PAT", "500", "Q1 FY27", unit="Crore", currency="INR"),
        _row(1, "Other income", "50", "Q1 FY27", unit="", currency=""),
    ]
    db = _build(tmp_path, [{"sha": sha, "pdf": "a.pdf", "pages": pages, "rows": rows,
                            "isin": "INE999Z02101", "symbol": "ZZSAY", "company_name": "Say Test Limited"}],
                ["INE999Z02101,ZZSAY,502101,Say Test Limited,"])
    rd = da.read_slides(sha, [1], db=db)
    facts = {f["metric"]: f for f in rd["slides"][0]["facts"]}
    # heading prints Rs. crore but the store ties neither currency nor slide unit to this row
    assert facts["Revenue from operations"]["say"] == "1,317 Crore (currency not stored)"
    assert "₹" not in facts["Revenue from operations"]["say"]
    # the store ties INR to this row
    assert facts["PAT"]["say"] == "INR 500 Crore"
    # no unit stored: number only, with the note, never the heading's ₹ Mn
    assert facts["Other income"]["say"] == "50 (unit not stored)"
    # slide-level unit words are still reported separately, not merged into say
    assert rd["slides"][0].get("unit_words_on_slide")


def test_two_currencies_one_slide_and_unassigned_figure(tmp_path):
    sha = "c" * 64
    pages = [
        ("Results: INR Crore and USD Mn",
         "India Revenue 1,000 INR Crore; US Revenue 120 USD Mn; other Revenue 50 enough words here."),
    ]
    rows = [
        _row(1, "India Revenue", "1,000", "Q1 FY27", unit="Crore", currency="INR", entity="India"),
        _row(1, "US Revenue", "120", "Q1 FY27", unit="Mn", currency="USD", entity="US"),
        _row(1, "Other Revenue", "50", "Q1 FY27", unit="Mn", currency="", entity="Other"),
        _row(1, "Europe Revenue", "75", "Q1 FY27", unit="Mn", currency="€", entity="Europe"),
    ]
    db = _build(tmp_path, [{"sha": sha, "pdf": "a.pdf", "pages": pages, "rows": rows,
                            "isin": "INE999Z02102", "symbol": "ZZCUR", "company_name": "Currency Test Limited"}],
                ["INE999Z02102,ZZCUR,502102,Currency Test Limited,"])
    rd = da.read_slides(sha, [1], db=db)
    facts = {f["metric"]: f for f in rd["slides"][0]["facts"]}
    assert all("say" in f for f in facts.values())
    assert facts["India Revenue"]["say"] == "INR 1,000 Crore"
    assert facts["US Revenue"]["say"] == "USD 120 Mn"
    assert facts["Other Revenue"]["say"] == "50 Mn (currency not stored)"
    assert facts["Europe Revenue"]["say"] == "€75 Mn"
    # compact reads keep say too
    got = da.read_slides(sha, [1], compact=True, db=db)
    slim = {f["metric"]: f for f in got["slides"][0]["facts"]}
    assert slim["India Revenue"]["say"] == "INR 1,000 Crore"
    assert slim["Other Revenue"]["say"] == "50 Mn (currency not stored)"


def test_review_cases_through_the_store(tmp_path):
    sha = "e" * 64
    pages = [
        ("Energy and returns",
         "Realisation 27 per MWh, EPS 8.65 in crore, and a current ratio 1.20 enough words here."),
    ]
    rows = [
        _row(1, "Natural Gas price", "27", "Q1 FY27", unit="€/MWh", currency="€"),
        _row(1, "EPS", "8.65", "Q1 FY27", unit="INR Crs", currency="INR"),
        _row(1, "Current Ratio", "1.20", "Q1 FY27", unit="", currency=""),
        _row(1, "Margin change", "-85 bps", "Q1 FY27", unit="bps", currency=""),
    ]
    db = _build(tmp_path, [{"sha": sha, "pdf": "a.pdf", "pages": pages, "rows": rows,
                            "isin": "INE999Z02104", "symbol": "ZZREV", "company_name": "Review Test Limited"}],
                ["INE999Z02104,ZZREV,502104,Review Test Limited,"])
    rd = da.read_slides(sha, [1], db=db)
    facts = {f["metric"]: f for f in rd["slides"][0]["facts"]}
    assert facts["Natural Gas price"]["say"] == "27 €/MWh"
    assert facts["EPS"]["say"] == "INR 8.65 (scale of the table heading not applied)"
    assert facts["Current Ratio"]["say"] == "1.20 (unit not stored)"
    assert facts["Margin change"]["say"] == "-85 bps"


def test_search_unconfirmed_slim_leads_and_nearest_carry_say(tmp_path):
    sha = "d" * 64
    pages = [
        ("Dalco-GFT EBITDA margin update",
         "Dalco-GFT margin improved this quarter with enough words on this slide here."),
        ("Revenue and EBITDA update",
         "Revenue 123 Consolidated FY24 and EBITDA 50% with enough words on this slide here."),
    ]
    rows = [
        _row(1, "EBITDA %", "16.3%", "Q1 FY27", unit="%", currency=None, entity="Dalco-GFT",
             region="Dalco-GFT table"),
        _row(2, "Revenue", "123", "FY24", unit="Crore", currency="INR", basis="Consolidated",
             region="Financial results"),
        _row(2, "EBITDA", "50", "FY24", unit="%", currency=None, basis="Consolidated",
             entity="Dalco-GFT", region="Financial results"),
    ]
    db = _build(tmp_path, [{"sha": sha, "pdf": "a.pdf", "pages": pages, "rows": rows,
                            "known_at": "2026-08-01T12:00:00",
                            "isin": "INE999Z02103", "symbol": "ZZSAY3", "company_name": "Say Store Limited"}],
                ["INE999Z02103,ZZSAY3,502103,Say Store Limited,"])
    ss = da.search_slides("ZZSAY3", ["margin"], period="Q1FY27", part="Dalco-GFT", db=db)
    leads = ss.get("unconfirmed") or []
    assert leads, ss.get("message")
    lead = next(x for x in leads if x.get("amount") == "16.3%")
    assert lead.get("say") == "16.3%", lead
    rd = da.read_slides(sha, [1], period="Q1FY27", part="Dalco-GFT", db=db)
    assert all("say" in x for x in rd.get("unconfirmed", [])), rd
    # nearest offer (another basis) also carries say
    wrong = da.read_slides(sha, [2], basis="Standalone", db=db)
    assert wrong["found"] is False
    near = wrong.get("nearest") or []
    assert near and all("say" in x for x in near), wrong
    rev = next(x for x in near if x.get("amount") == "123")
    assert rev["say"] == "INR 123 Crore"
    # compact read with words filter still keeps say
    comp = da.read_slides(sha, [2], compact=True, words=["Revenue"], db=db)
    assert all("say" in f for f in comp["slides"][0]["facts"]), comp
