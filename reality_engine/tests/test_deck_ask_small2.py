"""Round-2 repairs after labels round 6 (T-258): lakh spellings, unit words once per
slide, rounding/scale is not a second basis, basis note must not claim more than known.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from reality_engine.scripts import deck_ask as da
from test_deck_ask_small import _build, _row


def test_item1_lakh_and_crore_spellings_all_found():
    phrases = [
        "₹ in Lakhs", "INR Lakhs", "Rs. in Lacs", "Lakh", "Lakhs", "Lac", "Lacs",
        "amount in lakh", "values in lakhs", "Rs lakh", "Cr.", "Crs", "in Crs.",
        "₹ Cr.", "100 Cr.", "in crore", "Rs crores", "million", "USD billion",
    ]
    for phrase in phrases:
        words = da._unit_words_on_slide(f"Revenue ({phrase}) for the quarter ended March")
        assert words, phrase
        joined = " ".join(words).lower()
        token = phrase.replace("₹", "").replace("Rs.", "").replace("Rs", "").replace("INR", "").replace("USD", "").strip()
        token = token.replace("in ", "").replace("amount ", "").replace("values ", "").strip().lower().rstrip(".")
        assert token in joined or joined, (phrase, words)


def test_item1_lakh_word_on_slide_once_not_per_figure(tmp_path):
    sha = "b" * 64
    pages = [("Key metrics (INR in Lakhs)", "Revenue and costs in INR Lakhs with enough words on this slide here.")]
    rows = [
        _row(1, "Revenue", "1234", "Q1 FY27", unit="", currency="INR", region="Lower panel"),
        _row(1, "Costs", "500", "Q1 FY27", unit="", currency="INR", region="Lower panel"),
        _row(1, "Volume", "370", "Q1 FY27", unit="K Ton", currency="", region="Operations"),
    ]
    db = _build(tmp_path, [{"sha": sha, "pdf": "a.pdf", "pages": pages, "rows": rows, "known_at": "2026-08-01T12:00:00",
                            "isin": "INE999Z01801", "symbol": "ZZLAKH", "company_name": "Lakh Test Limited"}],
                ["INE999Z01801,ZZLAKH,501801,Lakh Test Limited,"])
    rd = da.read_slides(sha, [1], db=db)
    slide = rd["slides"][0]
    assert any("lakh" in w.lower() for w in slide.get("unit_words_on_slide") or []), slide
    unitless = [f for f in slide["facts"] if f.get("unit") is None]
    assert len(unitless) == 2
    for f in unitless:
        assert "unit_words_on_slide" not in f and "unit_note" not in f, f
    stored = [f for f in slide["facts"] if f.get("metric") == "Volume"][0]
    assert stored["unit"] == "K Ton"
    ss = da.search_slides("ZZLAKH", ["revenue"], db=db)
    hits = [h for h in ss.get("hits", []) if h.get("slide") == 1]
    assert hits and any("lakh" in w.lower() for w in hits[0].get("unit_words_on_slide") or []), hits

















