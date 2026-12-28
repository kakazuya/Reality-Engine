"""Tests for the conference-call reader script (no network, no model call)."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from reality_engine.scripts import call_reader as cr


def test_parse_label():
    assert cr.parse_label("Moderator:")["cat"] == "host"
    assert cr.parse_label("Moderator: Ladies and gentlemen")["rest"].startswith("Ladies")
    lab = cr.parse_label("Mr. Sanjay Wadhwa, Chief Financial Officer:")
    assert lab["name"] == "Sanjay Wadhwa" and lab["cat"] == "person"
    assert cr.parse_label("Shri S. L. Jain, MD & CEO")["name"] == "S. L. Jain"
    assert cr.parse_label("Date: August 05, 2021") is None
    assert cr.parse_label("Subhranshu Mishra:")["name"] == "Subhranshu Mishra"
    assert cr.parse_label("Tel: +91 141 661 8888") is None
    assert cr.parse_label("Management:")["cat"] == "mgmt"


def test_assign_roles_never_guesses():
    T = [{"id": 1, "speaker": "Moderator", "cat": "host", "text": "Welcome. We have with us Mr. Asha Rao, CFO."},
         {"id": 2, "speaker": "Asha Rao", "cat": "person", "text": "Thank you. Revenue grew 10% this quarter."},
         {"id": 3, "speaker": "Moderator", "cat": "host", "text": "The first question is from the line of Ravi Shah."},
         {"id": 4, "speaker": "Ravi Shah", "cat": "person", "text": "What is the capex plan for next year?"},
         {"id": 5, "speaker": "Asha Rao", "cat": "person", "text": "We expect capex of about 100 crores."},
         {"id": 6, "speaker": "Unknown Guest", "cat": "person", "text": "I have a comment."}]
    cr.assign_roles(T)
    assert [t["role"] for t in T] == ["host", "management", "host", "analyst", "management", "unknown"]


def test_assign_roles_block_and_generic_labels():
    T = [{"id": 1, "speaker": "Operator", "cat": "host", "text": "Welcome to the call."},
         {"id": 2, "speaker": "Meera", "cat": "person", "text": "Our margin was 12%."},
         {"id": 3, "speaker": "Participant", "cat": "unknown", "text": "A question?"},
         {"id": 4, "speaker": "Kiran", "cat": "person", "text": "Question on growth."},
         {"id": 5, "speaker": "Management", "cat": "mgmt", "text": "We expect 10% growth."}]
    cr.assign_roles(T, ["Meera Rao"], ["Kiran Das"])
    assert [t["role"] for t in T] == ["host", "management", "unknown", "analyst", "management"]


def test_windows_cut_between_turns_and_repeat_question():
    turns = [{"id": i, "page": 1, "speaker": "A" if i == 2 else "S", "role": "analyst" if i == 2 else "management",
              "text": ("question words " if i == 2 else "answer ") + ("x " * 120)} for i in range(1, 10)]
    ws = cr.windows(turns, max_chars=600)
    assert len(ws) > 1 and all(len(w["text"]) < 900 for w in ws)
    assert any(w["running_question"] == 2 for w in ws[1:])
    assert ws[1]["text"].startswith("[continuing question turn 2 | analyst | A]")


def test_checks_full_sentence_figures_and_scope():
    turns = [{"id": 1, "page": 2, "speaker": "Asha Rao", "role": "management",
              "text": "Revenue grew 19% to Rs. 1,250 crores in FY26. We expect 300 to 350 crores capex."},
             {"id": 2, "page": 2, "speaker": "Ravi Shah", "role": "analyst",
              "text": "What is the capex plan for next year?"}]
    assert cr.extract_figures("Revenue grew 19% to Rs. 1,250 crores")[:2] == ["19%", "Rs. 1,250 crore"]
    good = {"t": 1, "kind": "fact", "certainty": None, "topic": "growth", "measure": "revenue growth",
            "scope": "company", "basis": "not stated", "period": "FY26", "condition": "not stated",
            "low": 19, "high": None, "unit": "pct",
            "quote": "Revenue grew 19% to Rs. 1,250 crores in FY26.", "answers_turn": None}
    out = cr.check_rows([good, dict(good, quote="Revenue grew 20% to Rs. 1,250 crores"), dict(good, low=20),
                         dict(good, scope="After Dark"), dict(good, period="exit"),
                         dict(good, t=2, quote="What is the capex plan for next year?", kind="fact", low=None,
                              unit=None, period="next year")], turns)
    assert out[0]["status"] == "passed" and out[0]["page"] == 2 and out[0]["speaker"] == "Asha Rao"
    assert "quote_not_in_turn" in out[1]["reasons"] and "low_not_in_quote" in out[2]["reasons"]
    assert out[3]["status"] == "passed" and out[3]["scope"] == "not stated" and "scope_not_in_text" in out[3]["notes"]
    # Rule 4: a bad model period is replaced by the printed sentence period (not served as "exit").
    assert out[4]["status"] == "passed" and out[4]["period"] == "FY26" and "period_invalid" in out[4]["notes"]
    assert "analyst_kind" in out[5]["reasons"] and out[5]["status"] == "held"
    mv = dict(good, kind="view")
    fut = dict(good, quote="We expect 300 to 350 crores capex.")
    out2 = cr.check_rows([mv, fut], [dict(turns[0], role="management"), turns[1]])
    assert "management_view" in out2[0]["reasons"]
    # A fact label on a future-modal statement is held, never served as a sure fact.
    assert "fact_future_tense" in out2[1]["reasons"] and out2[1]["status"] == "held"


def test_expectation_certainty_by_script_answers_and_refusal():
    turns = [{"id": 1, "page": 1, "speaker": "A", "role": "analyst", "text": "Do you expect capex of 300?"},
             {"id": 2, "page": 1, "speaker": "M", "role": "management",
              "text": "We expect capex of 300 crores, subject to approvals. It may take two years. "
                      "I cannot comment on the market. We will add a plant."}]
    base = {"t": 2, "kind": "expectation", "certainty": "expected", "topic": "capex", "measure": "capex",
            "scope": "company", "period": "not stated", "condition": "subject to approvals", "low": 300,
            "high": None, "unit": "crore", "quote": "We expect capex of 300 crores, subject to approvals.",
            "answers_turn": 1}
    out = cr.check_rows([base, dict(base, certainty="possible"), dict(base, answers_turn=99),
                         dict(base, kind="fact", quote="I cannot comment on the market.", low=None, unit=None,
                              condition="not stated"),
                         dict(base, certainty="expected", quote="It may take two years.",
                              condition="not stated", low=None, unit=None),
                         dict(base, certainty="expected", quote="We will add a plant.",
                              condition="not stated", low=None, unit=None)], turns)
    assert out[0]["status"] == "passed" and out[0]["answers_turn"] == 1
    assert out[1]["certainty"] == "expected"  # script overrides the model certainty
    assert out[2]["status"] == "passed" and out[2]["answers_turn"] == 1
    assert "answers_turn_invalid" in out[2]["notes"]
    assert "not_a_statement" in out[3]["reasons"]
    assert out[4]["certainty"] == "possible" and out[4]["kind"] == "expectation"
    assert out[5]["certainty"] == "stated plan"
    # done = fact: an expectation label on a completed action becomes a fact.
    done = dict(base, kind="expectation", certainty="expected", quote="We completed the plant in March 2025.",
                condition="not stated", low=None, unit=None)
    assert cr.check_rows([done], [turns[0], dict(turns[1], text="We completed the plant in March 2025.")])[0]["kind"] == "fact"


def test_scope_never_defaults_to_company():
    turns = [{"id": 1, "page": 1, "speaker": "M", "role": "management",
              "text": "We expect margin of 12%. Our GDP revival may come in Q1. The industry grew 8%. "
                      "The agriculture portfolio will grow 18%. After Dark revenue rose 10%."}]
    base = {"t": 1, "kind": "fact", "certainty": None, "topic": "growth", "measure": "revenue growth",
            "scope": "company", "basis": "not stated", "period": "not stated", "condition": "not stated",
            "low": None, "high": None, "unit": None, "answers_turn": None}
    out = cr.check_rows([
        dict(base, quote="We expect margin of 12%.", kind="expectation"),
        dict(base, quote="Nothing named here.", scope="not stated"),
        dict(base, quote="Our GDP revival may come in Q1.", scope="company", topic="growth"),
        dict(base, quote="The industry grew 8%.", scope="industry"),
        dict(base, quote="The agriculture portfolio will grow 18%.", scope="agriculture", kind="expectation"),
        dict(base, quote="After Dark revenue rose 10%.", scope="After Dark"),
        dict(base, quote="After Dark revenue rose 10%.", scope="company"),
    ], turns)
    assert out[0]["scope"] == "company"  # "We" speaks of the whole company
    assert out[1]["scope"] == "not stated" and "quote_not_in_turn" in out[1]["reasons"]
    assert out[2]["scope"] == "economy"
    assert out[3]["scope"] == "industry"
    assert out[4]["scope"] == "agriculture" and out[4]["status"] == "passed"
    assert out[5]["scope"] == "After Dark" and out[5]["status"] == "passed"
    # "company" with no whole-company word in evidence falls back to not stated, never kept by default.
    turn2 = [{"id": 1, "page": 1, "speaker": "M", "role": "management",
              "text": "After Dark revenue rose 10%."}]
    o = cr.check_rows([dict(base, quote="After Dark revenue rose 10%.", scope="company")], turn2)
    assert o[0]["scope"] == "not stated" and "company_not_evidenced" in o[0]["notes"]
    # A sentence naming a geography, project or line/network is not served as company.
    turn3 = [{"id": 1, "page": 1, "speaker": "M", "role": "management",
              "text": "International projects will be on a low side. If it does not get delayed, Cosmo line is also getting added. "
                      "Customers who dropped from Fortune network will come back. Spares supply from the Russian sources is good."}]
    outs = cr.check_rows([
        dict(base, quote="International projects will be on a low side.", scope="company", kind="expectation"),
        dict(base, quote="If it does not get delayed, Cosmo line is also getting added.", scope="company",
             kind="expectation"),
        dict(base, quote="Customers who dropped from Fortune network will come back.", scope="company",
             kind="expectation"),
        dict(base, quote="Spares supply from the Russian sources is good.", scope="company"),
    ], turn3)
    assert outs[0]["scope"] == "International projects"
    assert outs[1]["scope"] == "Cosmo line"
    assert outs[2]["scope"] == "Fortune network"
    assert outs[3]["scope"] == "Russian sources"
    out_b = cr.check_rows([dict(base, kind="question", quote="Are we now advertising on KBC?", scope="not stated")],
                          [{"id": 1, "page": 1, "speaker": "A", "role": "analyst",
                            "text": "Are we now advertising on KBC?"}])
    assert out_b[0]["scope"] == "KBC"


def test_basis_standalone_consolidated():
    text = ("Consolidated EBITDA stood at INR1,205 million with an EBITDA margin of 14.2%. "
            "Stand-alone EBITDA stood at INR690 million with an EBITDA margin of 13%.")
    turns = [{"id": 1, "page": 4, "speaker": "M", "role": "management", "text": text}]
    base = {"t": 1, "kind": "fact", "topic": "margin", "measure": "EBITDA margin", "scope": "company",
            "period": "Q1 FY'25", "condition": "not stated", "low": 14.2, "high": None, "unit": "pct",
            "answers_turn": None}
    out = cr.check_rows([dict(base, quote="with an EBITDA margin of 14.2%.", basis="not stated"),
                         dict(base, quote="with an EBITDA margin of 13%.", basis="not stated", low=13),
                         dict(base, quote="with an EBITDA margin of 13%.", basis="consolidated", low=13)],
                        turns, call_date="2024-07-20")
    assert out[0]["quote"] == "Consolidated EBITDA stood at INR1,205 million with an EBITDA margin of 14.2%."
    assert out[0]["basis"] == "consolidated"
    assert out[1]["basis"] == "standalone" and out[1]["quote"].startswith("Stand-alone EBITDA")
    assert out[2]["basis"] == "standalone"
    # A model basis that does not stand in the text is dropped to not stated.
    out2 = cr.check_rows([dict(base, quote="EBITDA margin was 14% on a standalone basis.", basis="consolidated",
                               low=14)], [{"id": 1, "page": 1, "speaker": "M", "role": "management",
                                           "text": "EBITDA margin was 14% on a standalone basis."}])
    assert out2[0]["basis"] == "standalone"


def test_period_order_and_resolved_quarter():
    turns = [{"id": 1, "page": 3, "speaker": "M", "role": "management",
              "text": "Manufacturing capacity in this quarter we have added by 9,000 metric tons per annum."},
             {"id": 2, "page": 4, "speaker": "A", "role": "analyst",
              "text": "What could be your short-term borrowings, as of nine months ended, December?"},
             {"id": 3, "page": 4, "speaker": "M", "role": "management",
              "text": "At max, we have close to ~INR 3000 Crore of short-term borrowings sitting on our balance sheet."},
             {"id": 4, "page": 6, "speaker": "M", "role": "management",
              "text": "The capacity will be gradually convert into revenues from the fourth quarter onwards and in the next financial year."},
             {"id": 5, "page": 7, "speaker": "M", "role": "management",
              "text": "In the current year we are doing well. Revenue grew 10%."}]
    base = {"kind": "fact", "topic": "capex", "measure": "capacity", "scope": "company", "basis": "not stated",
            "condition": "not stated", "low": 9000, "high": None, "unit": "metric tons per annum",
            "answers_turn": None}
    out = cr.check_rows([
        dict(base, t=1, quote="added by 9,000 metric tons per annum", period="not stated"),
        dict(base, t=3, quote="short-term borrowings sitting on our balance sheet", low=3000,
             unit="INR Crore", answers_turn=2, period="not stated", topic="balance_sheet"),
        dict(base, t=4, quote="gradually convert into revenues from the fourth quarter onwards", low=None,
             unit=None, period="not stated"),
        dict(base, t=5, quote="Revenue grew 10%.", low=10, unit="pct", topic="growth", period="not stated"),
    ], turns, call_date="2025-04-25")
    assert out[0]["period"] == "this quarter" and out[0]["period_resolved"] == "Q4 FY25"
    assert out[1]["quote"].endswith("sitting on our balance sheet.")
    assert out[1]["period"] == "as of nine months ended, December"
    assert out[2]["period"].startswith("from the fourth quarter onwards")
    assert out[3]["period"] == "the current year" and out[3]["period_resolved"] == "FY25"
    # An August 2023 call reports the June 2023 quarter: Q1 FY24.
    assert cr._call_quarter("2023-08-08") == (1, 2024)
    assert cr.resolve_period("this quarter", cr._call_quarter("2023-08-08")) == "Q1 FY24"
    # A comparative baseline date ("compared to 9820 in March 2019") is not the statement's period; the question's period is.
    turns2 = [{"id": 1, "page": 5, "speaker": "A", "role": "analyst", "text": "Why our SMA book jump this quarter?"},
              {"id": 2, "page": 5, "speaker": "M", "role": "management",
               "text": "SMA 10161 jump is visible in our books. Compared to 9820 in March 2019, this 10161 includes one major government account of about 2800 Crores."}]
    o = cr.check_rows([{"t": 2, "kind": "fact", "topic": "balance_sheet", "measure": "government account",
                        "scope": "not stated", "basis": "not stated", "period": "not stated", "condition": "not stated",
                        "low": 2800, "high": None, "unit": "crores", "answers_turn": 1,
                        "quote": "this 10161 includes one major government account of about 2800 Crores."}], turns2,
                        call_date="2025-08-01")
    assert o[0]["period"] == "this quarter" and o[0]["period_resolved"] == "Q1 FY26"
    assert o[0]["scope"] == "SMA"  # named in the sentence just before the quote
    # No time expression anywhere -> not stated with invalid note.
    out2 = cr.check_rows([dict(base, t=5, quote="Revenue grew 10%.", low=10, unit="pct", period="exit")],
                         [{"id": 5, "page": 1, "speaker": "M", "role": "management", "text": "Revenue grew 10%."}])
    assert out2[0]["period"] == "not stated" and "period_invalid" in out2[0]["notes"]
    # Modal "may" is not the month of May.
    out3 = cr.check_rows([dict(base, t=5, quote="We may add capacity next year.", low=None, unit=None,
                               kind="expectation", period="not stated")],
                         [{"id": 5, "page": 1, "speaker": "M", "role": "management",
                           "text": "We may add capacity next year."}])
    assert out3[0]["period"] == "next year" and out3[0]["certainty"] == "possible"


def test_affirmation_uses_question_claim():
    turns = [{"id": 1, "page": 3, "speaker": "A", "role": "analyst",
              "text": "If I look at private banks, they grow faster. That 18% agriculture portfolio will continue to "
                      "generate demand and would be at a higher fees?"},
             {"id": 2, "page": 4, "speaker": "M", "role": "management", "text": "Correct."},
             {"id": 3, "page": 4, "speaker": "A", "role": "analyst", "text": "Is the plant operational?"},
             {"id": 4, "page": 4, "speaker": "M", "role": "management", "text": "Yes."},
             {"id": 5, "page": 4, "speaker": "M", "role": "management", "text": "Correct."}]
    base = {"kind": "fact", "certainty": None, "topic": "growth", "measure": "agriculture portfolio",
            "scope": "agriculture", "basis": "not stated", "period": "not stated", "condition": "not stated",
            "low": 18, "high": None, "unit": "pct"}
    out = cr.check_rows([dict(base, t=2, quote="Correct.", answers_turn=1),
                         dict(base, t=4, quote="Yes.", answers_turn=3, low=None, unit=None, scope="company",
                              measure="plant status"),
                         dict(base, t=5, quote="Correct.", answers_turn=None)], turns)
    assert out[0]["status"] == "passed"
    assert out[0]["quote"] == "That 18% agriculture portfolio will continue to generate demand and would be at a higher fees?"
    assert out[0]["answer_text"] == "Correct." and out[0]["quote_turn"] == 1 and out[0]["turn"] == 2
    assert out[0]["kind"] == "expectation" and out[0]["certainty"] == "stated plan"
    assert out[0]["question"].startswith("If I look at private banks") and out[0]["page"] == 3
    assert out[1]["quote"] == "Is the plant operational?" and out[1]["kind"] == "fact"
    assert "bare_affirmation_no_question" in out[2]["reasons"] and out[2]["status"] == "held"


def test_page_follows_figure_page_not_turn_start():
    text = "Opening words on page two."
    text = text + " More words on page two that continue." + " The figure is 42% on page three."
    spans = [[0, 25, 2], [26, 68, 2], [69, len(text), 3]]
    turns = [{"id": 1, "page": 2, "speaker": "M", "role": "management", "text": text, "spans": spans}]
    base = {"t": 1, "kind": "fact", "certainty": None, "topic": "growth", "measure": "margin",
            "scope": "company", "basis": "not stated", "period": "not stated", "condition": "not stated",
            "low": 42, "high": None, "unit": "pct", "answers_turn": None}
    out = cr.check_rows([dict(base, quote="The figure is 42% on page three."),
                         dict(base, quote="Opening words on page two.", low=None, unit=None)],
                        turns)
    assert out[0]["page"] == 3 and out[0]["turn_page"] == 2
    assert out[1]["page"] == 2
    assert cr.quote_page(turns[0], "The figure is 42% on page three.", None, None) == 3


def test_direction_move_and_range():
    turns = [{"id": 1, "page": 9, "speaker": "M", "role": "management",
              "text": "The steel sector compared to last year, there was a 6% dip in that. "
                      "Export contribution reached to 17% from 11% over the year. "
                      "We expect capex of 300 to 350 crores."}]
    base = {"t": 1, "kind": "fact", "certainty": None, "topic": "growth", "measure": "steel revenue",
            "scope": "steel", "basis": "not stated", "period": "last year", "condition": "not stated",
            "unit": "pct", "answers_turn": None}
    out = cr.check_rows([
        dict(base, quote="there was a 6% dip in that", low=6, high=None),
        dict(base, quote="Export contribution reached to 17% from 11% over the year", low=11, high=17,
             scope="exports", measure="export contribution"),
        dict(base, kind="expectation", certainty="expected", quote="We expect capex of 300 to 350 crores.",
             low=300, high=350, unit="crore", topic="capex", scope="company", period="not stated"),
    ], turns)
    assert out[0]["direction"] == "down" and out[0]["low"] == 6
    assert out[1]["from_value"] == 11 and out[1]["to_value"] == 17
    assert out[1]["low"] is None and out[1]["high"] is None and out[1]["direction"] == "up"
    assert out[2]["low"] == 300 and out[2]["high"] == 350 and out[2]["from_value"] is None


def test_capacity_and_unit_rules():
    turns = [{"id": 1, "page": 9, "speaker": "M", "role": "management",
              "text": "In CCL, we have got a capacity loading four rakes per day. We did 20 last year for SU 30."},
             {"id": 2, "page": 9, "speaker": "M", "role": "management",
              "text": "Conversion cost is 12% for the year."}]
    base = {"kind": "fact", "certainty": None, "topic": "delivery", "measure": "rake loading",
            "scope": "CCL", "basis": "not stated", "period": "not stated", "condition": "not stated",
            "low": 4, "high": None, "unit": "rakes per day", "answers_turn": None}
    out = cr.check_rows([
        dict(base, t=1, quote="we have got a capacity loading four rakes per day"),
        dict(base, t=1, quote="We did 20 last year for SU 30.", low=20, unit="SU 30", scope="SU 30",
             measure="ROH count", topic="other"),
        dict(base, t=2, quote="Conversion cost is 12% for the year.", low=12, unit="pct", topic="margin",
             scope="company"),
    ], turns)
    assert out[0]["quantity_type"] == "capacity" and out[0]["status"] == "passed"
    # "SU 30" as unit is not a unit: dropped because it is the named scope, so the row stands.
    assert out[1]["status"] == "passed" and out[1]["unit"] is None and out[1]["scope"] == "SU 30"
    assert "unit_dropped_as_scope" in out[1]["notes"]
    assert out[2]["status"] == "passed" and out[2]["quantity_type"] == "actual"
    bad = cr.check_rows([dict(base, t=2, quote="Conversion cost is 12% for the year.", low=None, unit="Vande Bharat",
                              topic="margin", scope="company")], turns)
    assert "unit_invalid" in bad[0]["reasons"] and bad[0]["status"] == "held"


def test_question_attached_and_inferred():
    turns = [{"id": 1, "page": 1, "speaker": "M", "role": "management", "text": "Welcome to the call."},
             {"id": 2, "page": 1, "speaker": "A", "role": "analyst", "text": "What is the capex plan for next year?"},
             {"id": 3, "page": 1, "speaker": "M", "role": "management", "text": "We expect capex of 100 crores."}]
    row = {"t": 3, "kind": "expectation", "certainty": "expected", "topic": "capex", "measure": "capex",
           "scope": "company", "basis": "not stated", "period": "next year", "condition": "not stated",
           "low": 100, "high": None, "unit": "crore", "quote": "We expect capex of 100 crores.",
           "answers_turn": None}
    out = cr.check_rows([row], turns)
    assert out[0]["status"] == "passed" and out[0]["answers_turn"] == 2
    assert out[0]["question"] == "What is the capex plan for next year?"
    # A presentation statement before any question carries no question.
    pre = dict(row, t=1, quote="Welcome to the call.", kind="fact", low=None, unit=None, period="not stated")
    out2 = cr.check_rows([pre], turns)
    assert out2[0]["answers_turn"] is None and out2[0]["question"] is None


def test_mid_sentence_condition_and_no_discourse_condition():
    turns = [{"id": 1, "page": 9, "speaker": "M", "role": "management",
              "text": "So, for us, if it's a family of four, we're charging INR4,000. If you look at the margin, it is 12%."}]
    base = {"t": 1, "kind": "fact", "certainty": None, "topic": "other", "measure": "price", "scope": "company",
            "basis": "not stated", "period": "not stated", "condition": "not stated", "low": 4000, "high": None,
            "unit": "INR", "answers_turn": None}
    out = cr.check_rows([dict(base, quote="So, for us, if it's a family of four, we're charging INR4,000."),
                         dict(base, quote="If you look at the margin, it is 12%.", low=12, unit="pct")], turns)
    assert out[0]["condition"] == "if it's a family of four"
    assert out[1]["condition"] == "not stated"


def test_topic_script_overrides():
    turns = [{"id": 1, "page": 1, "speaker": "M", "role": "management",
              "text": "The branded part is hardly 15% in case of rice. Recoveries from the NCLT were 2000 crores. "
                      "On the stress, we do not find much of the stress. The reach will also increase for these models. "
                      "The contract agreements are with the franchise operators. We saw very strong growth in Q4."}]
    base = {"t": 1, "kind": "fact", "certainty": None, "measure": "m", "scope": "not stated", "basis": "not stated",
            "period": "not stated", "condition": "not stated", "low": None, "high": None, "unit": None,
            "answers_turn": None}
    out = cr.check_rows([
        dict(base, topic="growth", quote="The branded part is hardly 15% in case of rice.", low=15, unit="pct"),
        dict(base, topic="orders", quote="Recoveries from the NCLT were 2000 crores.", low=2000, unit="crore"),
        dict(base, topic="margin", quote="On the stress, we do not find much of the stress."),
        dict(base, topic="delivery", quote="The reach will also increase for these models.", kind="expectation"),
        dict(base, topic="governance", quote="The contract agreements are with the franchise operators."),
        dict(base, topic="balance_sheet", quote="We saw very strong growth in Q4."),
    ], turns)
    assert [r["topic"] for r in out] == ["other", "balance_sheet", "balance_sheet", "growth", "other", "growth"]
