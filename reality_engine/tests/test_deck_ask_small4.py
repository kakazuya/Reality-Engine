"""Round-4 repairs (T-258): caller words never overwritten, settled bare-year ends,
heading words widen only unconfirmed. (other_values was removed in round 4.)"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from reality_engine.scripts import deck_ask as da
from reality_engine.scripts import deck_ask_store as st
from test_deck_ask_small import _build, _row


def test_r4_vbl_shape_settled_end_matches_own_year_only():
    f = {"period": "2025", "period_type": None, "period_end": "2025-12-31",
         "period_reason": "point or unknown", "period_status": "settled", "hint_period_end": None,
         "basis_value": None, "scope_value": None, "scope_name": None}
    assert st.fact_matches_period(f, st.period_spec("CY25", 12), 12)
    assert not st.fact_matches_period(f, st.period_spec("FY25", 3), 3)
    assert not st.fact_matches_period(f, st.period_spec("Q3CY25", 12), 12)
    assert not st.fact_matches_period(f, st.period_spec("Q1CY25", 12), 12)
    assert not st.matching_hints(f, st.period_spec("CY25", 12), None, None, 12)
    assert not st.matching_hints(f, st.period_spec("FY25", 3), None, None, 3)
    # CASTROLIND shape stays a bare-year lead, never an answer
    castro = {**f, "period": "2022", "period_type": "year_label", "period_end": "2022-12-31",
              "period_reason": None}
    for label, ye in (("CY22", 12), ("FY22", 3)):
        t = st.period_spec(label, ye)
        assert not st.fact_matches_period(castro, t, ye), label
        assert st.matching_hints(castro, t, None, None, ye).get("bare_year") == 2022, label
    # no settled end at all: still only a lead
    naked = {**f, "period_end": None}
    assert not st.fact_matches_period(naked, st.period_spec("CY25", 12), 12)
    assert st.matching_hints(naked, st.period_spec("CY25", 12), None, None, 12).get("bare_year") == 2025


def _words_deck(tmp_path):
    sha = "1" * 64
    pages = [
        ("Revenue performance (Rs crore)", "Revenue grew strongly this quarter with enough words on this slide.\n100 Q1 FY27"),
        ("Other costs summary", "Revenue words appear in this body text with enough words on this slide here.\n200 Q1 FY27"),
    ]
    rows = [
        _row(1, "Revenue", "100", "Q1 FY27", unit="", region="Lower panel in Rs crore"),
        _row(2, "Costs", "50", "Q1 FY27", unit="", region="Cost panel"),
        _row(2, "Revenue", "200", "Q1 FY27", unit="", region="Revenue panel"),
    ]
    db = _build(tmp_path, [{"sha": sha, "pdf": "a.pdf", "pages": pages, "rows": rows, "known_at": "2026-08-01T12:00:00",
                            "isin": "INE999Z02001", "symbol": "ZZWORDS", "company_name": "Words Test Limited"}],
                ["INE999Z02001,ZZWORDS,502001,Words Test Limited,"])
    return sha, db


def test_r4_search_reports_only_caller_words_and_empty_unit_words_suppress_nothing(tmp_path):
    sha, db = _words_deck(tmp_path)
    ss = da.search_slides("ZZWORDS", ["revenue"], period="Q1FY27", limit=20, db=db)
    assert ss["found"] is True, ss.get("message")
    slides = {h["slide"] for h in ss["hits"]}
    assert slides == {1, 2}, ss["hits"]
    for h in ss["hits"]:
        assert (h.get("matched") or []) == ["revenue"], h


def test_r4_compact_reads_keep_filtering_by_caller_words(tmp_path):
    sha, db = _words_deck(tmp_path)
    rd = da.read_slides(sha, [1, 2], compact=True, words=["revenue"], db=db)
    assert rd["found"] is True
    by_slide = {s["slide"]: [f.get("metric") for f in s.get("facts", [])] for s in rd["slides"]}
    assert by_slide[2] == ["Revenue"], by_slide


def test_r4_heading_words_widen_only_unconfirmed_india_europe(tmp_path):
    sha = "2" * 64
    pages = [("India and Europe performance", "India and Europe performance summary with enough words on this slide here.\n100 FY23\n200 FY24")]
    rows = [
        _row(1, "Revenue", "100", "FY23", unit="Rs crore", entity="India", region="India panel"),
        _row(1, "Revenue", "200", "FY24", unit="Rs crore", entity="Europe", region="Europe panel"),
    ]
    db = _build(tmp_path, [{"sha": sha, "pdf": "a.pdf", "pages": pages, "rows": rows, "known_at": "2026-08-01T12:00:00",
                            "isin": "INE999Z02002", "symbol": "ZZINDEU", "company_name": "India Europe Limited"}],
                ["INE999Z02002,ZZINDEU,502002,India Europe Limited,"])
    ss = da.search_slides("ZZINDEU", ["India"], period="FY24", limit=20, db=db)
    assert not [h for h in ss.get("hits", []) if h.get("slide") == 1], ss
    assert any(u.get("amount") == "200" for u in ss.get("unconfirmed", [])), ss.get("unconfirmed")
    ok = da.search_slides("ZZINDEU", ["Europe"], period="FY24", limit=20, db=db)
    assert [h for h in ok.get("hits", []) if h.get("slide") == 1], ok


def test_period_not_from_own_label_is_a_lead_never_an_answer():
    f = {"period": "FY26", "period_end": "2026-03-31", "period_type": None,
         "period_reason": "period not from the row's own label"}
    fy26 = st.period_spec("FY26", 3)
    assert not st.fact_matches_period(f, fy26, 3)
    assert st.matching_hints(f, fy26, None, None, 3) == {"period_end": "2026-03-31", "period_rule": "not_own_label"}
    assert not st.matching_hints(f, st.period_spec("FY25", 3), None, None, 3)
    assert not st.matching_hints({**f, "period": "Q4 FY26"}, fy26, None, None, 3)
    assert not st.matching_hints({**f, "period_status": "unsettled"}, fy26, None, None, 3)
    for reason in ("event year, not a reporting period", "target or guidance, not a reported period", "deadline"):
        assert not st.matching_hints({**f, "period_reason": reason}, fy26, None, None, 3), reason
