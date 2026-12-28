"""Refusals cured on 24 Dec (part 4), each with its nearest dangerous neighbour still refused."""
import sqlite3
from decimal import Decimal

import pytest

from reality_engine.scripts.deck_second_order import calculate_tool as t
from reality_engine.scripts.deck_second_order import units


def _db(pages=(), facts=()):
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE deck(id INTEGER PRIMARY KEY, sha256 TEXT, quarter TEXT)")
    c.execute("CREATE TABLE page(deck_id INT, page INT, text TEXT, heading TEXT, slide_heading TEXT)")
    c.execute("CREATE TABLE fact(id INTEGER PRIMARY KEY, deck_id INT, page INT, region TEXT, metric TEXT, amount TEXT, "
              "unit TEXT, currency TEXT, scale TEXT, period TEXT, period_end TEXT, entity TEXT, series TEXT, "
              "basis_value TEXT, not_a_fact TEXT, doubt TEXT)")
    c.execute("INSERT INTO deck(id, sha256) VALUES(1,'ab')")
    c.executemany("INSERT INTO page(deck_id, page, text) VALUES(1,?,?)", pages)
    for f in facts:
        c.execute(f"INSERT INTO fact(deck_id,{','.join(f)}) VALUES(1,{','.join('?' * len(f))})", list(f.values()))
    return c


HINT = {"hint_period_type": "quarter", "hint_period_start": "2026-04-01", "hint_period_end": "2026-06-30"}
ROW = {"period_status": "unsettled", "period_reason": "year without FY or CY", "period": "Q2 2026",
       "sha256": "ab", "known_at": "2026-07-28T10:00:00"}


@pytest.mark.parametrize("page, row, proven", [
    ("Sales grew in Q2 CY2026", ROW, True),
    ("Sales grew in Q2 2026", ROW, False),                                    # the deck never says which calendar
    ("Q2 CY2026 sales; Q2 FY2026 orders", ROW, False),                        # it uses both
    ("Sales grew in Q1 CY2026", ROW, False),                                  # another quarter proves nothing
    ("Sales grew in Q2 CY2026", {**ROW, "period": "Q2 FY2027"}, False),
    ("Sales grew in Q2 CY2026", {**ROW, "known_at": "2026-05-01"}, False),    # filed before the quarter ended
])
def test_calendar_quarter(page, row, proven):
    got = t._calendar_quarter(_db([(1, page)]), row, HINT)
    assert got == (("2026-04-01", "2026-06-30") if proven else None)


@pytest.mark.parametrize("raw, ends", [("10%-15%", (10, 15)), ("+12-15", (12, 15)), ("8.8% - 9.0%", (8.8, 9.0)),
                                       ("+12%-15%", (12, 15))])
def test_printed_ranges(raw, ends):
    rb = units.parse_range_bound(raw)
    assert (float(rb["low"]), float(rb["high"])) == ends


@pytest.mark.parametrize("raw", ["10%-15 bps", "+91-22-3555 5000", "2025-26", "12%"])
def test_not_ranges(raw):
    assert units.parse_range_bound(raw) is None


@pytest.mark.parametrize("label, said", [("FY26", ("fy", 2026)), ("Revised Guidance FY26E", ("fy", 2026)),
                                         ("QoQ", None), ("Quarter", None), ("FY20-FY23", ("fy", 2020)), (None, None)])
def test_label_period(label, said):
    got = t._label_period({"period_raw": label})
    assert got == said or (label == "FY20-FY23" and got != ("fy", 2023))


def test_margin_amount_follows_the_printed_unit():
    assert t._margin_as_amount("Gross Margin", "5,290", "Mn", "INR") == "Gross profit"
    assert t._margin_as_amount("EBITDA margin", "120", "Cr", None) == "EBITDA"
    for metric, amount, unit, cur in (("Gross Margin", "55%", "%", None), ("Gross Margin", "55", None, None),
                                      ("Gross Margin change", "77", "Mn", "INR")):
        assert t._margin_as_amount(metric, amount, unit, cur) is None


def test_margin_row_printed_twice_is_not_settled():
    row = {"page": 1, "metric": "Gross Margin", "period": "FY24", "unit": "Mn", "currency": "INR"}
    assert t._printed_twice(_db(facts=[{**row, "amount": "1"}, {**row, "amount": "2"}]), 1)
    assert not t._printed_twice(_db(facts=[{**row, "amount": "1"}, {**row, "amount": "2", "entity": "Other"}]), 1)


def test_margin_beside_vs():
    c = _db([(1, "14.27% PRS EBIT margin vs 8.27% / 3.02%; EBIT margin up 1.10%")])
    assert t._margin_beside_vs(c, "PRS EBIT margin", "3.02%", "ab", 1)
    assert not t._margin_beside_vs(c, "PRS EBIT margin", "1.10%", "ab", 1)
    assert not t._margin_beside_vs(c, "PRS EBIT margin growth", "3.02%", "ab", 1)


def _table(other_units=("Mn", "Mn"), page_text="P&L", amounts=("374", "76")):
    lines = [{"page": 1, "region": "T", "metric": m, "amount": a, "period": "Q1FY27"}
             for m, a in (("Revenue from Operations", "374"), ("EBITDA", "76"), ("PAT (after NCI)", "52"))]
    lines.append({"page": 1, "region": "T", "metric": "EBITDA", "amount": "3.7%", "unit": "%", "period": "Q1FY27"})
    other = [{"page": 2, "metric": m, "amount": a, "unit": u, "currency": "INR", "period": "Q1 FY27"}
             for (m, a), u in zip(zip(("Total Revenue from Operations", "EBITDA"), amounts), other_units) if u]
    return _db([(1, page_text), (2, "x")], lines + other)


def test_unit_of_a_table_from_the_same_figures():
    assert t._unit_from_same_table(_table(), 3) == ("Mn", "INR")


@pytest.mark.parametrize("kw", [{"other_units": ("Mn", None)}, {"other_units": ("Mn", "Cr")},
                                {"page_text": "Rs crore"}, {"amounts": ("374", "77")}])
def test_unit_of_a_table_stays_unknown(kw):
    assert t._unit_from_same_table(_table(**kw), 3) is None


def test_row_reference_is_not_a_part():
    row = {"company_name": "LTM Limited", "metric": "Net profit after tax (5-6)", "scope": "company",
           "_stored": {"qualifiers": "Unaudited; basis (5-6)"}}
    assert t._whole_or_part(row)[0] == {}
    assert t._whole_or_part({**row, "_stored": {"qualifiers": "basis (7-8)"}})[0]


def test_printed_percent_beats_a_money_heading():
    note = {"qualifiers_text": "row label prints '(in ₹ crore)'", "unit_raw": "%", "amount_raw": "9.0%"}
    assert not t._note_unit_conflict(note)
    assert t._note_unit_conflict({**note, "unit_raw": "USD mn", "amount_raw": "9.0", "currency_raw": "USD"})


def test_gross_profit_is_a_measure_name_only_for_one_entity():
    card = [{"metric": "Gross profit", "entity": "Gross Margin"}, {"metric": "Revenue from Operations", "entity": "Revenue"}]
    assert t._qualifier_gate("margin_pct", card) == []
    pair = [{"metric": "Gross profit", "entity": None}, {"metric": "Revenue from Operations", "entity": None}]
    assert t._qualifier_gate("margin_pct", pair) == []
    assert t._qualifier_gate("margin_pct", [{**pair[0], "entity": "Sub A"}, pair[1]])
    assert t._qualifier_gate("margin_pct", [pair[0], {**pair[1], "series": "General Merchandise"}])


@pytest.mark.parametrize("kw", [{"op": "pct_change"}, {"op": "delta", "across_companies": True}])
def test_revised_filing_flag_is_only_for_a_plain_delta(kw):
    with pytest.raises(ValueError):
        t.calculate(_db(), inputs_spec=[{}, {}], revised_filing=True, **kw)


E = "D:/RealityEngine/experiments/deck_exam2_answers/run/"


@pytest.mark.parametrize("op, ids, kw, value", [
    ("delta", (140067, 39589), {"across_companies": True}, -2957.43),
    ("delta", (36211, 140127), {"across_companies": True}, 1411.3),
    ("guidance_vs_actual", (160203, 51517), {}, 320.0),
    ("delta", (151066, 151065), {}, -144.3),
    ("margin_pct", (28835, 28830), {}, 55.9966),
    ("delta", (16698, 6671), {"revised_filing": True}, -1.1),
    ("delta", (6671, 16698), {"revised_filing": True}, None),   # later given first
    ("delta", (16698, 6671), {}, None),                          # no flag: the old filing stays superseded
    ("delta", (23314, 35871), {"across_companies": True}, None),
    ("margin_pct", (97556, 97550), {}, None),    # gross profit over one segment's revenue
    ("margin_pct", (18703, 18684), {}, None),    # that revenue line is printed twice: one is a store count
])
def test_real_cases(op, ids, kw, value):
    from pathlib import Path
    if not Path(E + "decks.db").exists():
        pytest.skip("exam store not on this machine")
    got = t.calculate(E + "decks.db", op, [{"fact_id": i} for i in ids], basis_db=E + "basis_match.db", **kw)
    assert (got.get("value") if got["status"] == "answered" else None) == pytest.approx(value)


# --- review round 1: wrong pairings, each with real stored values -----------------------------------------

def _row(metric, amount, **kw):
    return {"metric": metric, "amount_raw": amount, "deck_sha256": "ab", "page": 7, "_page_text": "", **kw}


def _gates(op, rows, values=None, monkeypatch=None):
    normed = [{"value": Decimal(str(v)), "currency": "inr", "dimension": "money"} for v in values or [1] * len(rows)]
    return t._method_gates(_db(), op, rows, normed)


TARGET = {"period_raw": "FY26", "period_end": "2026-03-31", "filed_date": "2025-05-20"}
RESULT = {"period_raw": "FY26", "period_end": "2026-03-31", "filed_date": "2026-05-20", "region": "Consolidated P&L table"}


def _proof(target, result, **kw):
    return t._guidance_proof([{**_row("Revenue", "1"), **TARGET, **target}, {**_row("Revenue", "2"), **RESULT, **result}],
                             False, kw.get("progress", False), [])


@pytest.mark.parametrize("target, proved", [
    ({}, True),                                                              # a period still to come
    ({"filed_date": "2026-05-20"}, False),                                   # ended, nothing says it was a target
    ({"filed_date": "2026-05-20", "evidence": "column 'FY26 Guidance'"}, True),
    ({"filed_date": "2026-05-20", "region": "FY26 Guidance table", "evidence": "FY26 Guidance table row 'Revenue'"}, False),
    ({"period_raw": "Actual FY26"}, False),
    ({"evidence": "REVENUE row, FY26 Actual column"}, False),
    ({"qualifiers": "guidance achieved"}, False),
    ({"filed_date": "2026-05-20", "qualifiers": "target; expected to achieve"}, True),
    ({"qualifiers": "as against guidance"}, False),
    ({"qualifiers": "expected; current financial year"}, True),
])
def test_slot_one_must_be_proved_guidance(target, proved):
    assert ("first_operand_not_proved_to_be_guidance" not in _proof(target, {})) is proved


@pytest.mark.parametrize("target, result, code", [
    ({}, {"filed_date": "2026-01-01"}, "second_operand_not_proved_to_be_a_result_of_an_ended_period"),
    ({}, {"qualifiers": "target"}, "second_operand_not_proved_to_be_a_result_of_an_ended_period"),
    ({}, {"metric": "Net revenue reduction"}, "guidance_and_result_not_proved_the_same_measure"),
    ({}, {"entity": "Europe"}, "guidance_and_result_name_different_entities"),
    ({}, {"period_raw": "FY25", "period_end": "2025-03-31"}, "guidance_and_result_periods_differ"),
])
def test_slot_two_and_the_match(target, result, code):
    assert code in _proof(target, result)


@pytest.mark.parametrize("words, proved", [
    ("opening level", False), ("starting balance", False), ("initial value", False), ("FY25 comparator", False),
    ("prior-year baseline", False), ("FY2024-25", False), ("year-ago quarter", False), ("consolidated; opening", False),
    ("PY", False), ("LY", False), ("last fiscal", False), ("comparable year", False), ("at the start of the year", False),
    ("FY26", True), ("FY2025-26", True), ("consolidated", True), ("base business", True), ("growth vs PY", True),
    ("against same period in previous year", True), ("before exceptional items", True), ("Profit before tax", True),
    ("return on equity base", True), ("variance vs PY", True),
    ("last quarter of the period", True), ("Last quarter average", True), ("pertaining to prior year", True),
])
def test_a_label_that_names_a_start_or_another_year_is_no_result(words, proved):
    code = "second_operand_not_proved_to_be_a_result_of_an_ended_period"
    assert (code not in _proof({}, {"qualifiers": words})) is proved
    if words in ("PY", "LY"):
        assert code in _proof({}, {"series": words}) and code in _proof({}, {"evidence": f"bar 'Revenue {words}'"})


@pytest.mark.parametrize("period, end, label, away", [
    ("9MFY25", "2024-12-31", "9MFY25", False), ("Q3-FY26", "2025-12-31", "Q3-FY26", False),
    ("Dec 2024", "2024-12-31", "Q3FY25", False), ("CY24", "2024-12-31", "CY24", False),
    ("FY25", "2025-03-31", "FY26", True), ("Q3FY26", "2025-12-31", "Q3FY25", True), ("Mar 2025", "2025-03-31", "FY26", True),
])
def test_a_year_label_is_held_against_the_printed_period(period, end, label, away):
    assert t._qualified_away({"period_raw": period, "period_end": end, "series": label}) is away


def test_progress_is_only_on_request_and_only_from_before():
    earlier = {"period_raw": "FY25", "period_end": "2025-03-31"}
    assert not _proof({}, earlier, progress=True)
    assert "guidance_and_result_periods_differ" in _proof({}, {"period_raw": "FY27", "period_end": "2027-03-31",
                                                                "filed_date": "2027-05-20"}, progress=True)


def test_two_margins_may_be_contrasted_across_lengths():
    rows = [_row("PAT margin", "4.4%", period_raw="Q4FY21"), _row("PAT margin", "8.7%", period_raw="FY21")]
    assert not any(c.startswith("different_period") for c in _gates("delta", rows))
    assert any(c.startswith("different_period") for c in _gates("pct_change", rows))


@pytest.mark.parametrize("a, b, refused", [
    ("Q4 FY26", "FY26", True), ("Q3 FY26", "FY25", True), ("2025-26 (Q4)", "2025-26 (12M)", True),
    ("Q3 2025", "9M 2025", True), ("2025", "Q2 2026", True), ("Q4 FY26", "Q4 FY25", False), ("FY25", "FY26", False),
])
def test_growth_needs_one_period_length(a, b, refused):
    got = _gates("delta", [_row("Revenue from Operations", "1", period_raw=a), _row("Revenue from Operations", "2", period_raw=b)])
    assert any(c.startswith("different_period_lengths") for c in got) is refused
    share = _gates("ratio", [_row("Revenue", "1", period_raw=a), _row("Revenue", "2", period_raw=b)])
    assert not any(c.startswith("different_period_lengths") for c in share)


def test_balances_of_different_dates_still_compare():
    rows = [_row("Strategic Investments", "665", period_raw="FY25", region="Abridged Balance Sheet - Consolidated"),
            _row("Strategic Investments", "692", period_raw="Q1 FY26", region="Abridged Balance Sheet - Consolidated")]
    assert not _gates("delta", rows)


def test_before_exceptional_and_combined_entity():
    pat = [_row("PAT Before Exceptions", "-652"), _row("PAT", "-67")]
    assert "profit_before_exceptional_items_against_after" in _gates("delta", pat)
    assert not _gates("delta", [pat[1], pat[1]])
    viyash = [_row("Revenue from Operations", "14,580", entity="Viyash"), _row("Revenue from Operations", "30,094", entity="Combined")]
    assert "component_against_a_combined_entity" in _gates("pct_change", viyash)
    assert not _gates("pct_change", [viyash[1], viyash[1]])


def test_price_against_volume():
    rows = [_row("Average Domestic Realization", "4,759", unit_raw="Rs./T"), _row("Iron Ore Sales", "502.39", unit_raw="LT")]
    normed = [{"value": Decimal(4759), "currency": "inr", "dimension": "money_per_unit"},
              {"value": Decimal("502.39"), "currency": None, "dimension": "custom:lt"}]
    for op in ("ratio", "days_ratio"):
        assert "price_per_unit_against_a_quantity_only_multiplies" in t._method_gates(_db(), op, rows, normed)


def _margin(num, den, facts=(), ratio=None):
    c = _db(facts=facts)
    
    base = {"deck_sha256": "ab", "page": 7, "region": "P&L table", "period_raw": "FY26", "period_end": "2026-03-31"}
    return t._margin_proof(c, {**_row("Gross profit", "1"), **base, **num}, {**_row("Revenue", "2"), **base, **den},
                           Decimal(str(ratio)) if ratio else None, [])


@pytest.mark.parametrize("num, den, ok", [
    ({}, {}, True),
    ({}, {"page": 8}, False),
    ({"basis": "consolidated"}, {"page": 8, "basis": "consolidated"}, True),
    ({"basis": "consolidated"}, {"page": 8, "basis": "standalone"}, False),
    ({}, {"region": "Europe Market chart"}, False),
    ({"entity": "Gross Margin", "region": "Gross Margin card"}, {"entity": "Revenue", "region": "Revenue card"}, True),
    ({"entity": "Consolidated"}, {"entity": "UK"}, False),
    ({"metric": "PAT³"}, {"entity": "Europe"}, False),
    ({}, {"period_raw": "Q1 FY26", "period_end": "2025-06-30"}, False),
])
def test_margin_operands_must_be_proved_to_belong(num, den, ok):
    assert (not _margin(num, den)) is ok


def test_margin_above_100_needs_the_same_line_printed():
    assert any(c.startswith("margin_above_100") for c in _margin({}, {}, ratio="34.766"))
    line = {"page": 3, "metric": "Gross profit margin", "amount": "3476.6%", "period": "FY26"}
    assert not _margin({}, {}, [line], ratio="34.766")
    for other in ({"metric": "PAT CAGR"}, {"period": "FY25"}, {"entity": "Europe"}):
        assert _margin({}, {}, [{**line, **other}], ratio="34.766")


@pytest.mark.parametrize("n, d, same", [
    ("Gross Margin card", "Revenue card", True),
    ("Consolidated P&L table", "Consolidated P&L table", True),
    ("GROSS MARGIN panel", "REVENUE FROM OPERATIONS panel", True),
    ("Base Business (Gland) P&L Highlights table", "Europe Market - Gland chart", False),
    ("Functional P&L - Standalone table", "Financial Performance table", False),
    ("Cenexi Updates table", "Cenexi panel", False),
])
def test_statement_block(n, d, same):
    base = {"deck_sha256": "ab", "page": 7}
    assert t._same_block({**base, "region": n}, {**base, "region": d}) is same
    assert not t._same_block({**base, "region": n}, {**base, "region": d, "page": 8})


def test_calendar_proof_is_for_the_same_year():
    assert t._calendar_quarter(_db([(1, "Sales grew in Q2 CY2025")]), ROW, HINT) is None


def test_a_table_line_does_not_prove_itself():
    assert t._unit_from_same_table(_table(), 1) is None       # only one OTHER line (EBITDA) matches


P = "D:/RealityEngine/experiments/deck_dev60_v2_20261223/dev60_v2_run/"


@pytest.mark.parametrize("store_dir, op, ids, code", [
    (E, "guidance_vs_actual", (83661, 168592), "first_operand_not_proved_to_be_guidance"),
    (E, "guidance_vs_actual", (142966, 168595), "first_operand_not_proved_to_be_guidance"),
    (E, "guidance_vs_actual", (168307, 168288), "first_operand_not_proved_to_be_guidance"),
    (P, "guidance_vs_actual", (21604, 35997), "first_operand_not_proved_to_be_guidance"),
    (E, "guidance_vs_actual", (17884, 17898), "first_operand_not_proved_to_be_guidance"),  # "milestone achieved, guidance met"
    (P, "ratio", (26190, 26250), "basis_not_stated_against_explicit_basis"),  # standalone vs unsettled segmental page
    (P, "margin_pct", (42554, 42606), "margin_operands_name_different_entities"),
    (E, "margin_pct", (62561, 62275), "margin_operands_name_different_entities"),
    (P, "margin_pct", (31261, 31589), "margin_operands_not_proved_the_same_statement_or_basis"),
    (P, "margin_pct", (17136, 17204), "margin_operands_not_proved_the_same_statement_or_basis"),
    (E, "margin_pct", (100643, 100851), "margin_operands_not_proved_the_same_statement_or_basis"),
    (E, "ratio", (139882, 140910), "standalone_figure_against_one_not_stated_standalone"),
    (E, "ratio", (94041, 94139), "price_per_unit_against_a_quantity_only_multiplies"),
    (E, "delta", (75623, 75631), "different_period_lengths"),
    (E, "pct_change", (94029, 94135), "different_period_lengths"),
    (P, "delta", (44990, 45000), "profit_before_exceptional_items_against_after"),
])
def test_review_negatives(store_dir, op, ids, code):
    from pathlib import Path
    if not Path(store_dir + "decks.db").exists():
        pytest.skip("store not on this machine")
    got = t.calculate(store_dir + "decks.db", op, [{"fact_id": i} for i in ids], basis_db=store_dir + "basis_match.db")
    assert got["status"] != "answered" and any(c.startswith(code) for c in got["checks_failed"]), got["checks_failed"]


@pytest.mark.parametrize("store_dir, op, ids, value", [
    (E, "delta", (110266, 110268), 4.3),                  # two margins contrasted across period lengths
    (P, "delta", (14583, 14587), -124.0),                 # profit before against after exceptional items, one table
    (E, "guidance_vs_actual", (160221, 51728), 10.9),     # "<symbol> net profit guidance" against PAT
    (E, "guidance_vs_actual", (168593, 168244), None),    # a balance dated "Mar 31, 2026" against the FY26 target
])
def test_fair_pairs_stay_answered(store_dir, op, ids, value):
    from pathlib import Path
    if not Path(store_dir + "decks.db").exists():
        pytest.skip("store not on this machine")
    got = t.calculate(store_dir + "decks.db", op, [{"fact_id": i} for i in ids], basis_db=store_dir + "basis_match.db")
    assert got["status"] == "answered", got.get("checks_failed")
    assert value is None or got["value"] == pytest.approx(value)


def test_a_backlog_target_for_a_year_meets_the_balance_at_that_year_end():
    point = {"period_raw": "Mar '26", "period_end": "2026-03-31"}
    for metric, held in (("Order backlog", True), ("Revenue", False)):
        codes = _proof({"metric": metric}, {"metric": metric, **point})
        assert ("guidance_and_result_periods_differ" not in codes) is held, (metric, codes)


@pytest.mark.parametrize("text, end", [("Mar 31, 2026", "2026-03-31"), ("as on 31 March 2026", "2026-03-31"),
                                       ("FY26", ""), ("Feb 30, 2026", "")])
def test_only_a_full_printed_date_is_read_as_one(text, end):
    assert t._printed_date(text) == end


# --- review 20: the starting point is not the result, India is a part, fields are judged one by one ---------

@pytest.mark.parametrize("text, start, goal", [
    ("Increase female diversity from 5.8% to 16-18%", "5.8", "16-18"),
    ("Aim: operating profit margin(EBIT) from 11.44% to 13%", "11.44", "13%"),
    ("Target of 20% ROCE, currently at 14%.", "14", "20"),
    ("Revenue target of 900 over a base of 600", "600", "900"),
    ("We target margin of 18% vs 15% in FY25", "15", "18"),
])
def test_starting_value_in_the_targets_sentence_is_not_its_result(text, start, goal):
    codes = _proof({"amount": goal, "_page_text": text}, {"amount": start, "qualifiers": "actual"})
    assert "second_operand_is_the_starting_value_of_the_target_not_its_result" in codes


def test_a_result_elsewhere_on_the_slide_is_not_a_starting_value():
    codes = _proof({"amount": "16-18", "_page_text": "Increase from 5.8% to 16-18%\n\nDiversity: 10% at the end of FY26"},
                   {"amount": "10", "region": "Actions and achievements against targets"})
    assert codes == []


@pytest.mark.parametrize("result", [{"region": None}, {"region": "ESG targets panel"}, {"region": "Management commentary box"}])
def test_an_ended_period_alone_does_not_prove_a_result(result):
    assert "second_operand_not_proved_to_be_a_result_of_an_ended_period" in _proof(
        {}, {"metric": "Revenue", **result})


@pytest.mark.parametrize("result", [{"qualifiers": "actual"}, {"region": "Consolidated P&L table"},
                                    {"region": "Key Highlights, third card"}])
def test_words_that_prove_a_result(result):
    assert _proof({}, result) == []


@pytest.mark.parametrize("entity", ["India", "Energy", "Europe"])
def test_a_part_named_on_one_side_is_another_entity_even_inside_the_company_name(entity):
    company = {"company_name": "Hitachi Energy India Limited", "symbol": "POWERINDIA"}
    codes = _proof(company, {**company, "qualifiers": "actual", "entity": entity})
    assert "guidance_and_result_name_different_entities" in codes


def test_current_and_a_year_in_two_fields_are_not_the_current_year():
    assert "first_operand_not_proved_to_be_guidance" in _proof({"qualifiers": "current", "period": "FY26"}, {})
