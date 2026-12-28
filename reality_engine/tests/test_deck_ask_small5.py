"""Round-5 repairs (T-258): a bare year is not a quarter; unconfirmed paging selects
before counting and slicing."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from reality_engine.scripts import deck_ask as da
from reality_engine.scripts import deck_ask_store as st
from test_deck_ask_small import _build, _row


def test_r5_bare_year_answers_only_year_or_exact_date():
    vbl = {"period": "2025", "period_type": None, "period_end": "2025-12-31",
           "period_reason": "point or unknown", "period_status": "settled", "hint_period_end": None,
           "basis_value": None, "scope_value": None, "scope_name": None}
    assert st.fact_matches_period(vbl, st.period_spec("CY25", 12), 12)
    assert st.fact_matches_period(vbl, st.period_spec("2025-12-31", 12), 12)
    for label, ye in (("Q4CY25", 12), ("H2CY25", 12), ("9MCY25", 12), ("Q4FY25", 3), ("H2FY25", 3)):
        assert not st.fact_matches_period(vbl, st.period_spec(label, ye), ye), label
    dec = st.period_spec("Dec 2025", 12)
    assert dec["kind"] == "month"
    assert not st.fact_matches_period(vbl, dec, 12)
    assert not st.fact_matches_period(vbl, st.period_spec("FY25", 3), 3)
    # no hint either: the settled end simply does not prove a shorter period
    assert not st.matching_hints(vbl, st.period_spec("Q4CY25", 12), None, None, 12)
    # settled typed bare-year rows keep the same length rule
    typed = {**vbl, "period_type": "year", "period_reason": None}
    assert st.fact_matches_period(typed, st.period_spec("CY25", 12), 12)
    assert not st.fact_matches_period(typed, st.period_spec("Q4CY25", 12), 12)


def _walk_unconfirmed(db, company, words, period, limit=1):
    seen, amounts, offset, totals = [], [], 0, set()
    for _ in range(12):
        ss = da.search_slides(company, words, period=period, limit=limit, offset=offset, db=db)
        total = ss.get("unconfirmed_total", 0)
        if total:
            totals.add(total)
        page_items = ss.get("unconfirmed", []) or []
        for u in page_items:
            seen.append(u.get("fact_id"))
            amounts.append(u.get("amount"))
        offset += len(page_items)
        if not page_items or (total and offset >= total):
            break
    return seen, amounts, totals


def test_r5_paging_walks_every_selected_lead_exactly_once(tmp_path):
    sha = "3" * 64
    pages = [
        (f"Performance update slide {i}", f"Performance summary on slide {i} with enough words on this slide here.")
        for i in (1, 2, 3)
    ]
    rows = [
        _row(i, "Revenue", amt, "FY24", unit="Rs crore", entity="Europe", region="Europe panel")
        for i, amt in ((1, "42"), (2, "43"), (3, "44"))
    ]
    db = _build(tmp_path, [{"sha": sha, "pdf": "a.pdf", "pages": pages, "rows": rows, "known_at": "2026-08-01T12:00:00",
                            "isin": "INE999Z02101", "symbol": "ZZPAGE", "company_name": "Paging Test Limited"}],
                ["INE999Z02101,ZZPAGE,502101,Paging Test Limited,"])
    seen, amounts, totals = _walk_unconfirmed(db, "ZZPAGE", ["performance"], "FY24")
    assert amounts == ["42", "43", "44"], amounts
    assert len(seen) == len(set(seen)) == 3, seen
    assert totals == {3}, totals


def test_r5_paging_india_europe_single_lead_not_repeated(tmp_path):
    sha = "4" * 64
    pages = [
        ("India and Europe performance", "India and Europe performance summary with enough words on this slide here."),
        ("Performance in Europe", "Performance in Europe with enough words on this slide here for text."),
    ]
    rows = [
        _row(1, "Revenue", "100", "FY23", unit="Rs crore", entity="India", region="India panel"),
        _row(1, "Revenue", "200", "FY24", unit="Rs crore", entity="Europe", region="Europe panel"),
        _row(2, "Revenue", "300", "FY24", unit="Rs crore", entity="Europe", region="Europe panel"),
    ]
    db = _build(tmp_path, [{"sha": sha, "pdf": "a.pdf", "pages": pages, "rows": rows, "known_at": "2026-08-01T12:00:00",
                            "isin": "INE999Z02102", "symbol": "ZZPAGE2", "company_name": "Paging Two Limited"}],
                ["INE999Z02102,ZZPAGE2,502102,Paging Two Limited,"])
    seen, amounts, totals = _walk_unconfirmed(db, "ZZPAGE2", ["India"], "FY24")
    # slide 1 Europe row is the heading-only lead; slide 2 has no India anywhere
    assert amounts == ["200"], amounts
    assert len(seen) == len(set(seen)), seen
    assert totals == {1}, totals
