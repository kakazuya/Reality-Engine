"""Round 5: local period proof, printed day ranges, QoQ/YoY comparison periods (24 Dec)."""
import json

import pymupdf
import pytest

from reality_engine.scripts import deck_label_evidence as evidence
from reality_engine.scripts import deck_labels as labels
from reality_engine.scripts import deck_store

SHA = "a" * 64


def row(page, metric, amount, period="", region="", entity="", series="", basis="", qualifiers="", evidence_text=""):
    return [str(page), region, metric, amount, "Rs crore", "INR", period, basis, entity, series, qualifiers,
            "printed", "", evidence_text, ""]


def run_pages(tmp_path, draws, rows, **deck_extra):
    (tmp_path / "pdf").mkdir(parents=True, exist_ok=True)
    pdf = pymupdf.open()
    for draw in draws:
        pg = pdf.new_page()
        draw(pg)
    pdf.save(tmp_path / "pdf" / "a.pdf")
    deck = {"sha256": SHA, "drive": "a.pdf", "title": "Investor Presentation", "known_at": "2026-08-01T18:00:00",
            "company_name": "", "symbol": ""}
    deck.update(deck_extra)
    out = deck_store.rows_of(SHA, tmp_path, deck,
                             [{"kind": "valid", "first": 1, "last": len(draws), "rows": rows, "record_id": "r1"}])
    return {(f["metric"], f["amount"], f.get("entity") or ""): f for f in out["facts"]}


def fact(**kw):
    return dict({"metric": "Cost", "amount": "12", "period": "", "check_result": "passed",
                 "page": 1, "period_end": None, "period_type": None, "scope_value": None}, **kw)


def word(x, y, text, line=0):
    return (x - 10, y - 5, x + 10, y + 5, text, 0, line, 0)


@pytest.mark.parametrize("text", [
    "15 Jan 2025 to 28 Mar 2025", "15.01.2025 to 28.03.2025",
    "Jan 15, 2025 to Mar 28, 2025", "15 Jan 2025 - 28 Mar 2025",
    "1 Jan 2025 to 30 Mar 2025",
])
def test_partial_day_range_is_not_a_quarter(text):
    got = labels.parse_period(text, "fy")
    assert got["type"] is None
    assert (got["start"], got["end"]) == ("2025-01-15", "2025-03-28") if "15" in text[:6] or "Jan 15" in text else (
        got["start"], got["end"]) == ("2025-01-01", "2025-03-30")
    assert got["reason"]


@pytest.mark.parametrize("text", [
    "01.01.2025 to 31.03.2025", "1 Jan 2025 to 31 Mar 2025", "Jan 1, 2025 to Mar 31, 2025",
])
def test_first_to_last_day_range_is_a_full_quarter(text):
    got = labels.parse_period(text, "fy")
    assert (got["type"], got["start"], got["end"]) == ("quarter", "2025-01-01", "2025-03-31")


@pytest.mark.parametrize("text", [
    "15.13.2025 to 28.03.2025", "15.01.2025 to 28.13.2025",
    "31.02.2025 to 30.04.2025", "31 Feb 2025 to 30 Apr 2025",
])
def test_invalid_range_dates_are_refused(text):
    got = labels.parse_period(text, "fy")
    assert got["type"] is None and got["end"] is None and got["reason"]


def test_partial_day_range_does_not_settle_a_flow_length():
    out = labels.label_row({"metric": "Revenue", "amount": "100", "period": "15 Jan 2025 to 28 Mar 2025",
                            "page": 1, "filed": "2026-01-01"}, {}, "fy")
    r = out["labels"]["period"]
    assert r["type"] is None and r["reason"]
    assert (r["start"], r["end"]) == ("2025-01-15", "2025-03-28")


def test_partial_day_range_in_store_keeps_printed_days(tmp_path):
    def draw(pg):
        pg.insert_text((50, 70), "Financial Performance", fontsize=20)
        pg.insert_text((70, 240), "Revenue 15 Jan 2025 to 28 Mar 2025", fontsize=12)
        pg.insert_text((110, 270), "100", fontsize=16)
    got = run_pages(tmp_path, [draw], [row(1, "Revenue", "100", "15 Jan 2025 to 28 Mar 2025", "Revenue line")])
    f = got[("Revenue", "100", "")]
    assert f["period_type"] is None and f["period_reason"]
    assert (f["period_start"], f["period_end"]) == ("2025-01-15", "2025-03-28")


def test_a_two_period_label_beats_a_qoq_heading():
    r = fact(metric="Total Income", amount="14.38", period="Q4FY25 vs Q4FY24",
             period_type="quarter", period_start="2025-01-01", period_end="2025-03-31",
             period_rule="row_period", qualifiers="column heading QoQ Change%",
             region="Profit & Loss Summary table – column QoQ Change%",
             evidence="P&L table row 'Total Income', column 'QoQ Change%' prints 14.38", figure_kind="growth",
             period_base=json.dumps({"type": "quarter", "start": "2024-01-01", "end": "2024-03-31"}))
    words = [word(120, 10, "YoY", 2), word(170, 10, "QoQ", 2), word(100, 50, "Q4FY25", 3), word(100, 80, "14.38", 4)]
    evidence.reconcile([r], words, "", "fy")
    base = json.loads(r["period_base"])
    assert (base["type"], base["start"], base["end"]) == ("quarter", "2024-01-01", "2024-03-31")


def test_a_two_period_label_beats_a_yoy_heading():
    r = fact(metric="Total Income", amount="14.38", period="Q4FY25 vs Q3FY25",
             period_type="quarter", period_start="2025-01-01", period_end="2025-03-31",
             period_rule="row_period", qualifiers="column heading YoY Change%",
             region="Profit & Loss Summary table – column YoY Change%",
             evidence="P&L table row 'Total Income', column 'YoY Change%' prints 14.38", figure_kind="growth",
             period_base=json.dumps({"type": "quarter", "start": "2024-10-01", "end": "2024-12-31"}))
    words = [word(120, 10, "QoQ", 2), word(170, 10, "YoY", 2), word(100, 50, "Q4FY25", 3), word(100, 80, "14.38", 4)]
    evidence.reconcile([r], words, "", "fy")
    base = json.loads(r["period_base"])
    assert (base["type"], base["start"], base["end"]) == ("quarter", "2024-10-01", "2024-12-31")


def test_explicit_pair_without_qoq_or_yoy_keeps_its_base():
    r = fact(metric="Revenue", amount="10%", period="Q4FY25 vs Q4FY24",
             period_type="quarter", period_start="2025-01-01", period_end="2025-03-31",
             period_rule="row_period", qualifiers="Change %", figure_kind="growth",
             period_base=json.dumps({"type": "quarter", "start": "2024-01-01", "end": "2024-03-31"}))
    words = [word(100, 50, "Q4FY25", 3), word(100, 80, "10%", 4)]
    evidence.reconcile([r], words, "", "fy")
    assert json.loads(r["period_base"])["end"] == "2024-03-31"
    assert r["period_end"] == "2025-03-31"


def test_comparison_without_printed_qoq_or_yoy_has_no_base():
    r = fact(metric="Total Income", amount="14.38", period="Q4FY25",
             period_type="quarter", period_start="2025-01-01", period_end="2025-03-31",
             period_rule="row_period", qualifiers="growth", figure_kind="growth")
    evidence.reconcile([r], [word(120, 10, "Change%")], "", "fy")
    assert r["period_base"] is None


def test_title_only_page_ignores_neighbouring_chart_period(tmp_path):
    def draw(pg):
        # Slide title names Q3 FY26; the target value (x=300) has no label in its own panel.
        pg.insert_text((50, 70), "Q3 FY26 Financial Performance", fontsize=20)
        # A separate panel to the left prints its own period header on the target value's own line.
        pg.insert_text((70, 270), "Q3 FY26", fontsize=12)
        pg.insert_text((70, 310), "22%", fontsize=16)
        pg.insert_text((300, 275), "48%", fontsize=16)
        pg.insert_text((300, 245), "Revenue share", fontsize=10)
    got = run_pages(tmp_path, [draw], [row(1, "Revenue share", "48%", "Q3 FY26", "Right panel pie chart")])
    f = got[("Revenue share", "48%", "")]
    assert f["period_type"] is None and f["period_reason"]


def test_split_slide_title_is_not_local_panel_proof(tmp_path):
    def draw(pg):
        # NMDC style: year and bare quarter sit in the slide title; no row or panel prints Q3 FY26.
        pg.insert_text((50, 70), "Financial Performance in FY26 (Q3 v/s Q3 CPLY)", fontsize=18)
        pg.insert_text((70, 230), "Revenue from operation donut", fontsize=10)
        pg.insert_text((110, 270), "7,486", fontsize=16)
        pg.insert_text((360, 230), "Other panel", fontsize=10)
        pg.insert_text((360, 270), "999", fontsize=16)
    got = run_pages(tmp_path, [draw], [row(1, "Revenue from operation", "7,486", "Q3 FY26", "Revenue donut")])
    f = got[("Revenue from operation", "7,486", "")]
    assert f["period_type"] is None and f["period_reason"]


def test_panel_title_above_its_own_pie_is_local_proof(tmp_path):
    def draw(pg):
        pg.insert_text((50, 70), "Key Highlights (Cont.)", fontsize=20)
        pg.insert_text((330, 130), "Q3 FY26 Revenue Breakdown", fontsize=12)
        pg.insert_text((380, 230), "48%", fontsize=16)
        # Another chart on the page does not belong to the pie panel.
        pg.insert_text((60, 150), "Q3 FY26", fontsize=12)
        pg.insert_text((60, 190), "22%", fontsize=16)
    got = run_pages(tmp_path, [draw], [row(1, "Revenue share", "48%", "Q3 FY26", "Right panel pie chart")])
    f = got[("Revenue share", "48%", "")]
    assert f["period_type"] == "quarter"
    assert (f["period_start"], f["period_end"]) == ("2025-10-01", "2025-12-31")


def growth(amount, period, metric="Total Income", qualifiers="column heading QoQ Change%", **kw):
    return fact(metric=metric, amount=amount, period=period, period_type="quarter", period_start="2025-01-01",
                period_end="2025-03-31", period_rule="row_period", qualifiers=qualifiers, figure_kind="growth", **kw)


def value(amount, start, end, metric="Total Income"):
    return fact(metric=metric, amount=amount, period_type="quarter", period_start=start, period_end=end)


def base_of(r):
    got = json.loads(r["period_base"])
    return got["end"], got.get("reading")  # an unproven length has no start


def test_arithmetic_beats_a_mislabelled_qoq_heading():
    r = growth("13.67", "Q4FY25")
    rows = [r, value("1845.48", "2025-01-01", "2025-03-31"), value("1623.51", "2024-01-01", "2024-03-31"),
            value("1700", "2024-10-01", "2024-12-31")]
    evidence.reconcile(rows, [word(120, 10, "QoQ")], "", "fy")
    assert base_of(r) == ("2024-03-31", "arithmetic")


@pytest.mark.parametrize("heading", ["QoQ", "Q-o-Q", "QnQ"])
def test_heading_alone_is_a_marked_reading(heading):
    r = growth("13%", "Q4FY25", qualifiers=f"{heading} %")
    evidence.reconcile([r], [word(120, 10, heading)], "", "fy")
    assert base_of(r) == ("2024-12-31", "heading")
    assert json.loads(r["period_base"])["sure"] is False


def test_reversed_pair_label_keeps_the_earlier_period():
    r = growth("+139.6%", "Jan-Mar '24 vs Jan-Mar '25", qualifiers="Q-o-Q")
    evidence.reconcile([r], [word(120, 10, "Q-o-Q")], "", "fy")
    assert base_of(r)[0] == "2024-03-31"


def test_nothing_printed_leaves_the_comparison_empty():
    r = growth("13%", "Q4FY25", qualifiers="Change %")
    evidence.reconcile([r], [word(120, 10, "Change%")], "", "fy")
    assert r["period_base"] is None


def test_month_before_a_year_range_belongs_to_the_april_march_year():
    from reality_engine.scripts import deck_labels as labels

    def end(text, kind=None):
        return labels.parse_period(text, kind)["end"]

    assert end("Feb 2020-21") == "2021-02-28" and end("Jan 2019-20") == "2020-01-31"
    assert end("May 2020-21") == "2020-05-31" and end("Dec 2020-21") == "2020-12-31"
    pair = labels.parse_period("Feb 2019-20 vs Feb 2020-21")
    assert pair["end"] == "2021-02-28" and pair["base"]["end"] == "2020-02-29"
    assert end("Feb 2020-21", "cy") == "2021-02-28"  # one CY mention elsewhere in the deck changes nothing
    assert end("Revenue - Jan 2020-21") == "2021-01-31"
    assert end("Jan 2020 - 21% YoY") == end("Jan 2020 - 21.5% YoY") == "2020-01-31"  # a percentage, not a year
    for text in ("Jan -Mar 2020-21", "Jan - Mar 2020-21", "Jan to Mar 2020-21", "Jan-Mar 2020-21"):
        assert end(text) == "2021-03-31", text
    assert end("Mar 2020-22") == "2020-03-31" and end("MAY 2024-2025") is None
    assert labels.parse_period("April to March 2020-21")["start"] == "2020-04-01"
