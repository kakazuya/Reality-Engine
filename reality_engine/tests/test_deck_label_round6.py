"""Evidence that can only demote a label, and how filters expose it."""
import pytest

from reality_engine.scripts import deck_ask as ask
from reality_engine.scripts import deck_ask_store as st
from reality_engine.tests.test_deck_ask_fix6 import _build, _row
from reality_engine.tests.test_deck_label_round4 import row, run


@pytest.mark.parametrize("note", [
    "Includes only for the month of Jun 26", "From the acquisition date",
    "Returns annualised", "Excludes overseas operations until 1 June",
])
def test_limited_period_survives_only_as_a_hint(tmp_path, note):
    f = run(tmp_path, [("Financial results", "Adjusted PAT 103. " + note)],
            [row(1, "Adjusted PAT", "103", "Q1 FY27")])["Adjusted PAT", "103", ""]
    assert f["period_status"] == "unsettled" and f["period_end"] is None
    assert f["hint_period_end"] == "2026-06-30" and f["hint_period_rule"] == "row_period"


def test_foreign_calendar_and_statement_controls(tmp_path):
    rows = [row(1, "Banking sector NPAs", "7.5", "FY21"),
            row(1, "Revenue", "21", "FY21", "Consolidated income statement"),
            row(1, "Ind AS standard", "108", "", "Consolidated financial results notes"),
            row(1, "EBITDA margin", "22", "", "Consolidated income statement"),
            row(1, "Experience", "26", entity="Sam Brook"),
            row(1, "Stores", "7", entity="Brook Retail Limited")]
    got = run(tmp_path, [("Financial results", "EPS not annualised")], rows,
              fiscal_calendar="Dec", company_name="Brook Retail Limited", symbol="BROOK")
    external = got["Banking sector NPAs", "7.5", ""]
    assert external["period_end"] is None and external["hint_period_end"] == "2021-12-31"
    revenue = got["Revenue", "21", ""]
    assert revenue["period_end"] == "2021-12-31" and revenue["basis_value"] == "consolidated"
    # An explicit Consolidated income statement without a core profit total line stays unsettled for scope.
    assert revenue["scope_value"] is None and revenue["hint_scope_value"] == "company"
    assert revenue["scope_reason"] == "an account line that names no part: probably the whole company, not stated"
    for key in [("Ind AS standard", "108", ""), ("EBITDA margin", "22", "")]:
        assert got[key]["basis_value"] is None and got[key]["hint_basis"] == "consolidated"
    for key in [("Experience", "26", "Sam Brook"), ("Stores", "7", "Brook Retail Limited")]:
        assert got[key]["scope_value"] is None and got[key]["hint_scope_value"] == "company"


def test_exact_fiscal_year_with_a_governing_quarter_stays_unsettled(tmp_path):
    got = run(tmp_path, [("Consumer Q4 CY25", "Revenue 8784")],
              [row(1, "Revenue", "8784", "FY 2025")], fiscal_calendar="Dec")
    assert got["Revenue", "8784", ""]["period_end"] is None


def test_end_only_matching_never_claims_a_duration():
    f = dict(metric="Revenue", period="Q2 FY25", period_end="2024-09-30",
             period_status="settled", period_reason="point or unknown")
    assert st.fact_matches_period(f, st.period_spec("Q2FY25"))
    assert not st.fact_matches_period(f, st.period_spec("Q1FY25"))
    assert not st.fact_matches_period(dict(f, period_status="unsettled"), st.period_spec("Q2FY25"))
    assert not st.fact_matches_period(dict(f, period_reason="deadline"), st.period_spec("Q2FY25"))
    out = ask._fact_out(f)
    assert out["period_end"] == "2024-09-30" and out["period_len"] == "not confirmed"
    assert out["cautious"] and out["period_note"] == "length of the period not proven"
    assert not ask._fact_out(dict(f, metric="Total equity", period_type="point")).get("cautious")
    assert ask._fact_out(dict(f, metric="Revenue", period_type="point"))["cautious"]


def test_hints_and_unfiltered_counts_are_separate_in_both_tools(tmp_path):
    sha = "5" * 64
    db = _build(tmp_path, [{"sha": sha, "pdf": "a.pdf", "symbol": "ZZDECK",
        "pages": [("Segment results", "Q4 FY25 Aerospace revenue 500 Net profit 80 Revenue is shown in crore")],
        "rows": [_row(1, "Revenue", "500", "Q4 FY25", "Consolidated", series="Aerospace", region="Segment results"),
                 _row(1, "Net profit", "80", "Q4 FY25", "Standalone")]}],
        ["INE999Z01101,ZZDECK,501101,Example Limited,"])
    for fun, args, key in [(ask.read_slides, (sha, [1]), "slides"),
                           (ask.search_slides, ("ZZDECK", ["revenue"]), "hits")]:
        got = fun(*args, period="Q4FY25", part="Aerospace", basis="consolidated", db=db)
        assert got[key] == [] and not got["found"]
        assert all(f.get("amount") != "500" for f in got.get("nearest_other", []) + got.get("nearest", []))
        hint, = got["unconfirmed"]
        assert hint["amount"] == "500" and hint["hints"]["part"] == "Aerospace"
        assert hint["cautious"] and "500" in hint["slide_words"]
        assert got["without_filters"]["rows"] == (2 if key == "slides" else 1)
        assert got["without_filters"]["slides"][0]["slide"] == 1
        conflict = fun(*args, period="Q4FY25", part="Aerospace", basis="standalone", db=db)
        assert not conflict["found"] and not conflict.get("unconfirmed")


def test_hint_combination_cannot_override_a_settled_field():
    f = dict(hint_period_end="2025-03-31", hint_period_type="quarter", hint_basis="standalone",
             hint_scope_name="Consumer", hint_scope_value="segment")
    t = st.period_spec("Q4FY25")
    hints = st.matching_hints(f, t, "standalone", "Consumer")
    assert hints["period_end"] == "2025-03-31" and hints["basis"] == "standalone"
    assert not st.matching_hints(f, st.period_spec("FY25"), "standalone", "Consumer")
    assert not st.matching_hints(dict(f, basis_value="consolidated"), t, "standalone", "Consumer")
    assert not st.matching_hints(dict(f, scope_value="company"), t, "standalone", "Consumer")
    raw = st.matching_hints({"entity": "North Company"}, None, None, "North")
    assert raw["scope_rule"] == "reader_entity" and raw["scope"] is None


def test_same_word_on_settled_and_limited_pages_is_not_ranked_together(tmp_path):
    sha = "7" * 64
    db = _build(tmp_path, [{"sha": sha, "pdf": "mixed.pdf", "symbol": "ZZMIX",
        "pages": [("Results", "Revenue 500 for the full year FY25"),
                  ("Results", "Revenue 45 from acquisition date FY25")],
        "rows": [_row(1, "Revenue", "500", "FY25"), _row(2, "Revenue", "45", "FY25")]}],
        ["INE999Z01101,ZZMIX,501101,Example Limited,"])
    for result, key in [(ask.read_slides(sha, [1, 2], period="FY25", db=db), "slides"),
                        (ask.search_slides("ZZMIX", ["revenue"], period="FY25", db=db), "hits")]:
        assert result["found"] and [x["slide"] for x in result[key]] == [1]
        assert [x["amount"] for x in result["unconfirmed"]] == ["45"]
        assert result["unconfirmed"][0]["hints"]["period_end"] == "2025-03-31"
        assert "without_filters" not in result
