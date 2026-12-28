"""Plain questions only. No page, measure, period, ISIN or fact hints."""
import sqlite3

import pytest

from reality_engine.scripts import deck_ask
from reality_engine.tests.test_deck_ask_calculate import _make_decks_db


@pytest.fixture()
def db(tmp_path):
    path = _make_decks_db(tmp_path / "decks.db")
    with sqlite3.connect(path) as con:
        con.execute("UPDATE deck SET fiscal_calendar='Mar'")
        con.execute("""UPDATE fact SET period_source='row', period_status='settled',
                    basis_status='settled', scale_source='row', scope_status='settled'""")
        con.execute("UPDATE fact SET not_a_fact='fixture' WHERE id=23")
    return path


def ask(db, question, day="2026-06-01"):
    return deck_ask.dispatch("retrieve", {"question": question, "as_of": day,
                                        "identity_db": str(db.parent / "none")}, db=db)


QUESTION = "How did Alpha Turbines' consolidated revenue from operations change from Q2 FY26 to Q4 FY26?"


def test_plain_question_to_calculator(db):
    result = ask(db, QUESTION)
    assert result["found"], result
    assert result["op"] == "delta"
    assert result["inputs"] == [{"fact_id": 1}, {"fact_id": 12}]
    assert [f["sha256"] for f in result["facts"]] == ["a" * 64, "b" * 64]
    assert [f["page"] for f in result["facts"]] == [2, 1]
    calc = deck_ask.calculate(result["op"], result["inputs"], as_of=result["as_of"], db=db)
    assert calc["value"] == 43.8


@pytest.mark.parametrize("question,op,ids", [
    ("What was ALPHATURB's consolidated PAT change from Q4FY25 to Q4FY26?", "delta", [20, 22]),
    ("For Alpha Turbines, what was the ratio of consolidated EBITDA margin to PAT margin in Q4FY26?",
     "ratio", [14, 15]),
    ("By what percentage did ALPHATURB consolidated revenue from operations grow from Q2FY26 to Q4FY26?",
     "pct_change", [1, 12]),
    ("ALPHATURB consolidated revenue from operations growth YoY in Q4FY26?", "pct_change", [15, 12]),
    ("What was the annualised run rate of ALPHATURB consolidated revenue from operations for Q3 FY26 and Q4 FY26?",
     "annualised_pair", [15, 12]),
])
def test_ordered_plan(db, question, op, ids):
    with sqlite3.connect(db) as con:
        if op == "ratio":
            con.execute("UPDATE fact SET metric='PAT margin', unit='%', currency='', amount='19' WHERE id=15")
        elif ids[0] == 15:
            year = "Q4 FY25" if op == "pct_change" else "Q3 FY26"
            end = "2025-03-31" if op == "pct_change" else "2025-12-31"
            con.execute("UPDATE fact SET metric='Revenue from operations',period=?,period_end=? WHERE id=15",
                        (year, end))
    r = ask(db, question)
    assert r["found"], r
    assert r["op"] == op and [f["fact_id"] for f in r["facts"]] == ids


def refused(r):
    assert r["refused"] and not r["found"] and r["message"].startswith("not found:")
    assert "inputs" not in r and "facts" not in r


@pytest.mark.parametrize("change", [
    "scope_value='segment',scope_name='India'", "entity='Alpha Turbines UK'",
    "series='Subsidiary'", "basis_value='standalone'", "basis_source='deck_default'",
    "period_source='deck_default'", "scale_source='deck_default'", "figure_seen='picture'",
    "period='FY26'", "period_start='2025-04-01'", "period_status='unsettled'",
    "check_result='failed'", "doubt='OCR'", "uncertainty='chart'", "reader_status='estimate'",
    "nature='guidance'", "qualifiers='excluding exceptional items'", "amount='5-8'",
    "metric='Revenue from operations growth'", "unit='USD Mn',currency='USD'",
])
def test_no_proxy_when_operand_unsafe(db, change):
    with sqlite3.connect(db) as con:
        con.execute(f"UPDATE fact SET {change} WHERE id=12")
    refused(ask(db, QUESTION))


def test_conflicts_are_not_ranked_away(db):
    with sqlite3.connect(db) as con:
        con.execute("UPDATE fact SET metric='Revenue from Operations' WHERE id=15")
    refused(ask(db, QUESTION))


def test_intraday_cutoff_and_supersession(db):
    refused(ask(db, QUESTION, "2026-05-14T17:59:59+05:30"))
    # The original filing is visible until the replacement arrives.
    assert ask(db, QUESTION, "2026-05-15T12:29:59Z")["inputs"][-1] == {"fact_id": 26}
    assert ask(db, QUESTION, "2026-05-15T12:30:00Z")["inputs"][-1] == {"fact_id": 12}


@pytest.mark.parametrize("question", [
    QUESTION.replace("Q2", "H1"), QUESTION.replace("Q2 FY26", "Q2"),
    QUESTION.replace("Alpha", "Alphaa"), QUESTION.replace("Q2", "Q4"),
    QUESTION.replace("consolidated", "adjusted consolidated"),
    QUESTION.replace("revenue", "US revenue"), QUESTION.replace("operations", "operations target"),
    QUESTION.replace("?", " excluding other income?"), QUESTION.replace("from Q2", "from Q2 FY25 and Q2"),
    "What was ALPHATURB's consolidated EBITDA in Q4FY26?",
    "ALPHATURB PAT growth YoY in Q4 FY26?", "ALPHATURB consolidated PAT YoY in Q4FY26 and FY26?",
])
def test_unsupported_or_ambiguous_question(db, question):
    refused(ask(db, question))


@pytest.mark.parametrize("question,op,periods", [
    ("How did ALPHATURB consolidated EBIT change from FY2024 to FY25?", "delta", ("fy24", "fy25")),
    ("What was the QoQ growth in ALPHATURB's gross profit in Q1 FY25?", "pct_change", ("q4fy24", "q1fy25")),
    ("ALPHATURB PAT growth year-on-year in H1 FY26?", "pct_change", ("h1fy25", "h1fy26")),
])
def test_calendar_rollover(question, op, periods):
    from reality_engine.scripts.deck_second_order.retrieve import parse
    plan = parse(question)
    assert plan.op == op and tuple(period for _, period in plan.slots) == periods


def test_per_patient_and_denominator(db):
    with sqlite3.connect(db) as con:
        con.execute("""UPDATE fact SET metric='Patients', amount='2', unit='Mn', currency=NULL,
                    reader_status='Printed' WHERE id=15""")
    q = "What was ALPHATURB consolidated operating revenue per patient in Q4 FY26?"
    result = ask(db, q)
    assert result["op"] == "per_unit" and result["inputs"] == [{"fact_id": 12}, {"fact_id": 15}]
    refused(ask(db, q.replace("patient", "sample")))
    with sqlite3.connect(db) as con:
        con.execute("UPDATE fact SET amount='0' WHERE id=15")
    refused(ask(db, q))


def test_no_basis_guess_or_conflicting_printed_basis(db):
    with sqlite3.connect(db) as con:
        con.execute("""UPDATE fact SET metric='Revenue from operations', basis_value='standalone'
                       WHERE id=15""")
    refused(ask(db, QUESTION.replace("consolidated ", "")))
    assert ask(db, QUESTION)["found"]
    with sqlite3.connect(db) as con:
        con.execute("UPDATE fact SET basis='Standalone' WHERE id=12")
    refused(ask(db, QUESTION))


def test_same_value_other_scale_is_a_repeat(db):
    with sqlite3.connect(db) as con:
        con.execute("UPDATE fact SET metric='Revenue from operations',amount='550' WHERE id=15")
    assert ask(db, QUESTION)["inputs"] == [{"fact_id": 1}, {"fact_id": 12}]


@pytest.mark.parametrize("unusable", ["qualifiers='special note'", "scope_value=NULL,scope_status='unsettled'",
                                       "entity='Other Issuer'", "figure_seen='picture'"])
def test_rejected_alternative_cannot_choose_the_basis(db, unusable):
    with sqlite3.connect(db) as con:
        con.execute(f"""UPDATE fact SET metric='Revenue from operations',basis_value='standalone',
                        {unusable} WHERE id=15""")
    refused(ask(db, QUESTION.replace("consolidated ", "")))
    assert ask(db, QUESTION)["found"]


def test_statement_requires_named_basis_and_no_subsidiary(db):
    with sqlite3.connect(db) as con:
        con.execute("""UPDATE fact SET scope_value=NULL,scope_status='unsettled',
                    region='P&L table' WHERE id=12""")
        con.execute("UPDATE page SET slide_heading='Consolidated Profit & Loss Statement' WHERE id=3")
    assert ask(db, QUESTION)["found"]
    with sqlite3.connect(db) as con:
        con.execute("UPDATE page SET slide_heading='Beta Consolidated Profit & Loss Statement' WHERE id=3")
    refused(ask(db, QUESTION))


def test_series_can_repeat_only_the_same_period(db):
    with sqlite3.connect(db) as con:
        con.execute("UPDATE fact SET series='Q4FY26' WHERE id=12")
    assert ask(db, QUESTION)["found"]
    with sqlite3.connect(db) as con:
        con.execute("UPDATE fact SET series='H1FY26' WHERE id=12")
    refused(ask(db, QUESTION))


@pytest.mark.parametrize("heading", ["Financial Snapshot", "Financial Snapshot For the Quarter Ended 31 March 2026"])
def test_panel_basis_is_not_an_issuer_name(db, heading):
    with sqlite3.connect(db) as con:
        con.execute("""UPDATE fact SET entity='Consolidated', qualifiers='bar',
                    region='Consolidated | INR Mn - Revenue from Operations chart' WHERE id=12""")
        con.execute("UPDATE page SET slide_heading=? WHERE id=3", (heading,))
    assert ask(db, QUESTION)["found"]
    with sqlite3.connect(db) as con:
        con.execute("UPDATE page SET slide_heading='Subsidiary Financial Snapshot' WHERE id=3")
    refused(ask(db, QUESTION))


def test_quoted_scale_is_formatting_only_if_it_matches(db):
    with sqlite3.connect(db) as con:
        con.execute("UPDATE fact SET qualifiers=? WHERE id=12", ("scale from table header 'Particulars (INR Mn)'",))
    assert ask(db, QUESTION)["found"]
    with sqlite3.connect(db) as con:
        con.execute("UPDATE fact SET qualifiers=? WHERE id=12", ("scale from table header 'Particulars (INR Cr)'",))
    refused(ask(db, QUESTION))


def statement(db, heading, body, entity, qualifiers=None, **extra):
    import zlib

    fields = dict(entity=entity, qualifiers=qualifiers, region=heading + " table",
                  basis="Consolidated", scope_source="slide heading", **extra)
    with sqlite3.connect(db) as con:
        con.execute("UPDATE fact SET " + ",".join(k + "=?" for k in fields) + " WHERE id=12",
                    tuple(fields.values()))
        con.execute("UPDATE page SET heading=?, slide_heading=?, text=? WHERE id=3",
                    (heading, heading, zlib.compress(body.encode())))


TITLE = "Consolidated Key Financials"
COLUMNS = """Q4 FY25
Q4 FY26
H1 FY26
Revenue from Operations
3,200
5,500
72%
8,775
Consolidated Key Financials
INR Mn"""
NOTE = "*After elimination of inter-company sales"
PANELS = f"""Financial Statement Q4FY26
{NOTE}
INR Mn
Q4 FY25
Particulars
Q4 FY26
Local Export Consolidated*
Local Export Consolidated*
2,000
1,400
3,200
Revenue from Operations
4,000
1,620
5,500"""


@pytest.mark.parametrize("entity", ["Alpha - Consolidated", "Alpha Turbines – Consolidated"])
def test_caption_with_issuer_and_basis_uses_the_printed_column(db, entity):
    statement(db, TITLE, COLUMNS, entity)
    result = ask(db, QUESTION)
    assert result["found"] and result["inputs"][1] == {"fact_id": 12}
    assert result["facts"][1]["cell_proof"]["column"] == 2


@pytest.mark.parametrize("entity", ["Alpha – Consolidated*", "Consolidated"])
def test_matching_group_footnote_and_repeated_panel_headers(db, entity):
    statement(db, "Financial Statement Q4FY26", PANELS, entity, "scale from page heading; " + NOTE)
    result = ask(db, QUESTION)
    assert result["found"], result
    assert result["facts"][1]["cell_proof"]["column"] == 3
    assert result["facts"][1]["qualifiers"].endswith(NOTE)


@pytest.mark.parametrize("body,entity,note", [
    (PANELS, "Other – Consolidated*", NOTE),
    (PANELS, "Alpha UK – Consolidated*", NOTE),
    (PANELS, "Alpha – Standalone*", NOTE),
    (PANELS.replace("1,620\n5,500", "5,500\n1,620"), "Consolidated", NOTE),
    (PANELS.replace("Local Export", "Export Local", 1), "Consolidated", NOTE),
    (PANELS.replace(NOTE, ""), "Consolidated", NOTE),
    (PANELS.replace("sales", "segment sales"), "Consolidated", NOTE.replace("sales", "segment sales")),
    (PANELS.replace("Consolidated*", "Consolidated"), "Consolidated", NOTE),
    (PANELS, "Consolidated", NOTE + "; adjusted"),
    (PANELS.replace("Q4 FY26", "Q4 FY25"), "Consolidated", NOTE),
])
def test_panel_needs_consistent_source_evidence(db, body, entity, note):
    statement(db, "Financial Statement Q4FY26", body, entity, "scale from page heading; " + note)
    refused(ask(db, QUESTION))


@pytest.mark.parametrize("change", [
    {"entity": "Alpha Retail - Consolidated"}, {"scope_value": "segment"},
    {"scope_name": "Other Ltd"}, {"scope_status": "unsettled"}, {"figure_seen": "picture"},
    {"basis_value": "standalone"}, {"period_source": "deck_default"}, {"series": "Subsidiary"},
    {"amount": "3,200"}, {"qualifiers": "adjusted for FX"},
])
def test_recovered_cell_is_subject_to_all_gates(db, change):
    statement(db, TITLE, COLUMNS, **{"entity": "Alpha - Consolidated", **change})
    refused(ask(db, QUESTION))


def test_unnamed_row_needs_issuer_title_and_matching_printed_unit(db):
    title = "Consolidated Profit & Loss Summary"
    body = "(All amounts are in INR Mn)\n" + COLUMNS.replace(TITLE, "Alpha Turbines Ltd\n" + title)
    def show(text):
        statement(db, title, text, None, "All amounts are in INR Mn",
                  scope_value=None, scope_status="unsettled")
        return ask(db, QUESTION)
    assert show(body)["found"]
    refused(show(body.replace("Alpha Turbines Ltd", "Alpha Turbines Ltd UK")))
    refused(show(body.replace("INR Mn", "INR Cr")))
    refused(show(body.replace("5,500", "5,499")))


def test_caption_cannot_erase_a_foreign_table_owner(db):
    statement(db, TITLE, COLUMNS, "Alpha - Consolidated")
    with sqlite3.connect(db) as con:
        con.execute("UPDATE fact SET region='Other Firm Consolidated Key Financials table' WHERE id=12")
    refused(ask(db, QUESTION))


def test_ambiguous_issuer_stem_never_selects_one(db):
    statement(db, TITLE, COLUMNS, "Alpha - Consolidated")
    with sqlite3.connect(db) as con:
        con.execute("""UPDATE deck SET company_name='Alpha Energy Limited',symbol='ALPHAEN',
                    isin='INE111A01022' WHERE id=3""")
    refused(ask(db, QUESTION))


def test_reader_search_supplement_cannot_supply_the_header(db):
    import zlib
    statement(db, TITLE, COLUMNS, "Alpha - Consolidated")
    with sqlite3.connect(db) as con:
        con.execute("""UPDATE fact SET not_a_fact='no figure', metric='INR Mn', amount=NULL,unit=NULL,
                    currency=NULL,period=NULL,region=NULL,basis=NULL,entity=NULL,series=NULL,qualifiers=NULL
                    WHERE id=23""")
        con.execute("UPDATE page SET text=? WHERE id=3", (zlib.compress(COLUMNS.encode()),))
    refused(ask(db, QUESTION))


def test_partial_neighbour_cannot_shift_a_panel_value(db):
    body = PANELS.replace("1,620\n5,500", "1,620\n5,500\n900\n800\nEBITDA\n30\n10\n40")
    statement(db, "Financial Statement Q4FY26", body, "Consolidated", "scale from page heading; " + NOTE)
    refused(ask(db, QUESTION))


@pytest.mark.parametrize("entity", ["Alpha Turbines", "Alpha Turbines – Consolidated*"])
def test_panel_can_get_issuer_independently_of_combined_label(db, entity):
    heading = "Operational Performance Q4FY26"
    body = PANELS.replace("Financial Statement Q4FY26", heading)
    statement(db, heading, body, entity, NOTE, scope_value=None, scope_status="unsettled")
    with sqlite3.connect(db) as con:
        con.execute("UPDATE fact SET region=? WHERE id=12",
                    (heading + " table, Q4 FY26 Consolidated* column, Revenue from Operations row",))
    result = ask(db, QUESTION)
    assert result["found"], result
    assert result["facts"][1]["cell_proof"]["panel"] == "consolidated*"
    with sqlite3.connect(db) as con:
        con.execute("UPDATE fact SET entity='Alpha' WHERE id=12")
    refused(ask(db, QUESTION))


def test_unsettled_scope_and_basis_alone_never_identify_an_issuer(db):
    statement(db, "Financial Statement Q4FY26", PANELS, "Consolidated*", NOTE,
              scope_value=None, scope_status="unsettled")
    refused(ask(db, QUESTION))
