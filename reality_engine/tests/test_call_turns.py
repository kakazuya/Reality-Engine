"""Tests for call_turns.py (T-263): exact turns by script, labels with proof, negative cases."""
from __future__ import annotations
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from reality_engine.scripts import call_turns as ct

# Real page texts (PyMuPDF lines, normalised spaces) from a scanned 2020 call transcript
# (Gayatri Projects Ltd, 3QFY20, pages 2-4 of the PDF). Short turns, a long turn across a page
# break, a repeated footer line and quick backchannels are all present in the real pages.
GAYAPROJ_PAGE_2 = """Page 1
Transcript
Gayatri Projects Ltd 3QFY20 Earnings Conference Call
Event Date / Time : 18th February 2020, 12:30 Hrs IST
Event Duration : 00 hr 31 min 57 sec
Presentation Session
Pavitra: Good afternoon ladies and gentlemen. I am Pavitra,
moderator for the conference call. Welcome to Gayatri Projects Ltd 3QFY20 Earnings
Conference Call. At this moment all participants are in listen only mode. Later we will
conduct a question and answer session. At that time if you have a question please press
star and one on your telephone keypad. Please note this conference is recorded. I would
now like to handover the floor to Mr Ankit Toshniwal of Go India Advisors. Thank you and
over to you sir.
Ankit Toshniwal: Thank you Pavitra. Good afternoon everybody and welcome
to Gayatri Projects Limited Earning call to discuss the Q3 and nine-month FY20 results.
We have on the call Mr Sandeep Reddy, managing director of the company. We must
remind you that the discussion on today's call may include certain forward-looking
statements and must be therefore viewed in conjunction with risk that the company faces.
May I now request Mr Sandeep Reddy to take us through the company's business outlook
and financial highlights, subsequent to which we will open the floor for Q&A. Thank you
and over to you sir.
Sandeep Reddy: Yeah. Thank you, Ankit. Good afternoon ladies and
gentlemen. Thank you for joining us on the con call today. I hope you would have seen
the earnings presentation which has been sent to the Exchange and uploaded on the
company website. During this quarter, we have made significant progress towards our
stated objective of deleveraging and I would like to discuss this in detail. In December
2019 we concluded the sale of 5.95% stake in power assets of Sembcorp Energy India
for cash proceeds of 4.1 billion plus an upside option. And we have used 2.1 billion
towards repayment of long-term debt and balance amount is utilized for meeting the
working capital requirements for the company and for other general corporate purpose.
We still retain significant residual economic interest, which can lead to potential upside at
the next monetization event. The Government of India has announced various measures
to improve the liquidity in the sector through fast tracking of claims settlement and
monetization of arbitration awards. Towards this end, we have made significant progress
towards monetization of our awards and claims worth nearly 19 billion rupees. The
company has recently settled a claim worth 0.44 billion with NHAI and expect cash flow in
the next 30 days. We are also in advance stage of discussion with NHAI regarding the
settlement of claims for additional two projects. We expect to close one billion in cash
flows from the three settlements over the next one to two months. We are also working
with both NHAI and banks to procure appropriate bank guarantees so that our seven
specific arbitration awards can be monetized for nearly 400 crores. We expect cash flows
from these awards over the next one to two months and same will go towards repaying
the respective bank debts. We are confident that through these expected cash flows the
long-term debt of the company will be reduced to zero. I will now briefly touch upon the
Transcript - Gayatri Projects Ltd 3QFY20 Earnings Conference Call"""

GAYAPROJ_PAGE_3 = """Page 2
operating and financial performance in the nine-month period. As you are aware, in Q2-
Q3 there were execution delays due to prolonged monsoon. The work on the projects'
sites have picked up from December onwards. For the nine-month period our revenue
grew 9% and EBITDA is just on 2% mainly due to new requirement of provisioning for
credit losses. However, PAT was majorly hit due to booking of exceptional loss on account
of diminution in the value of investment of our Sembcorp stake. Our [inaudible 00:03:39]
EPC order book now stands at 141 billion Indian rupees, which translates into a book to
bill ratio of 3.8 giving a sufficient visibility of revenue growth over the next two to three
years. With this I would like to open the floor for questions.
Pavitra: Thank you, Sir. Ladies and gentlemen, we will now begin the
question and answer session. If you have a question please press star and one on your
telephone keypad and wait for your turn to ask the question. If you would like to withdraw
your request you may do so by pressing star and one again. I repeat ladies and
gentlemen, if you have a question please press star and one on your telephone keypad.
First question comes from Preeti Singh from Value Investments. Please go ahead.
Preeti Singh: Hello.
Sandeep Reddy: Yeah. Yeah.
Preeti Singh: Thank you, Sir.
Sandeep Reddy: Yeah.
Preeti Singh: Just wanted to ask that the power stake sale has been
successfully concluded, but we have some remaining economic interest.
Sandeep Reddy: Yes.
Preeti Singh: So, can you highlight a bit on this?
Sandeep Reddy: Yeah, the economic interest is that, see we, our invested
equity was about 5.95% and also, we own a call option which expires in 2021 June for
approximately the same amount, the same value. So, we have an earning, earnout
mechanism which is agreed with Sembcorp. Where within the next five years any
monetization event like IPO or stake sale or anything else, which actually gets the real
value that difference would be paid to us and while paying the difference they will reduce
the amount paid to us with 15% IRR. It is like, so you can actually treat this amount has
been paid to us like an advance. It is not a real sale even though on paper we have
actually done the sale because it had to be done. Yeah.
Preeti Singh: Okay.
Sandeep Reddy: And the base value what was sold was about 7000 crores
valuation. So, anything above that value comes, the difference in value comes to us and
the call option also is valued at about nearly 9000 crores ultimately with the call option
cost which is 18%. So that also is valid till about next two years. So, we have two options.
If the IPO or any monetization happens within two years, we would get economic interest
on 12%. After two years we would get economic interest on 5%.
Transcript - Gayatri Projects Ltd 3QFY20 Earnings Conference Call"""

GAYAPROJ_PAGE_4 = """Page 3
Preeti Singh: Okay. Okay, thank you sir. My next question would be, how
is the current execution going on for your projects? And what run rate you expect to clock
in for revenue in Q4FY20 and what would be your guidance for FY21?
Sandeep Reddy: FY21, we are looking at a guidance of around nearly 4000
crores and the last quarter I think we have probably closed this year; I think around about
36 or 37 as per last year.
Preeti Singh: Hmm, hmm. Okay. So, what's the CapEx incurred in nine-
month FY20 and your guidance for the same for FY21?
Sandeep Reddy: CapEx, what is the CapEx incurred…
Preeti Singh: Yeah, yeah. CapEx.
Sandeep Reddy: About 59 crores of the CapEx this year and I think FY21 as of
now we don't have much CapEx at all because see all the projects, and that we win new
project and some more CapEx will be considered. As of now we have not won any new
projects.
Preeti Singh: Okay. Okay, thank you sir. That's it from my side. Thank
you, sir.
Pavitra: Thank you, ma'am. Ladies and gentlemen, if you have a
question please press star and one on your telephone keypad. We have next question
from Rachit Kamat from Anand Rathi. Please go ahead.
Rachit Kamat: Yeah.
Pavitra: We have next question from Rachit Kamat from Anand Rathi.
Please go ahead.
Rachit Kamat: Yes, sir. Thank you for taking my question.
Sandeep Reddy: Yeah.
Rachit Kamat: So I just wanted to understand, so on order book of around
14000 crores, but the momentum this has been pretty slow because of rains and other
reason, so I just wanted to understand how, like how is the progress moving and in these
how much are we planning to, you know, go ahead and execute because we need to
deliver some of these projects in a very timely manner like Purvanchal and all these sir.
Sandeep Reddy: I just told you the order book of 14000, the balance about 70%
is roads and the balance is about 22% is irrigation. See actually our irrigation projects
which were in Telangana and AP were actually not being executed because Telangana
actually, it was a fund crunch, they never gave us appointed date. So, they have just
started in December actually, in full swing now. So, after the elections Telangana two
projects have actually started which is about nearly 59 crores. Then coming to the AP
project, because of the fund crunch now they have started paying. I think they have also
tied up with funding, I understand for these projects from some, I think central government
Transcript - Gayatri Projects Ltd 3QFY20 Earnings Conference Call"""


def _parse_text_pages(page_texts, symbol=None):
    pages = ct.pages_from_text(page_texts)
    return ct.parse_document(pages, symbol=symbol, raw_pages=pages)


def test_real_page_texts_exact_turns_labels_and_accounting():
    res = _parse_text_pages([GAYAPROJ_PAGE_2, GAYAPROJ_PAGE_3, GAYAPROJ_PAGE_4], "GAYAPROJ")
    hdr = res["header"]
    assert hdr["company_printed"] == "Gayatri Projects Ltd"
    assert hdr["call_date_printed"] == "18th February 2020"
    assert hdr["call_date_iso"] == "2020-02-18"
    assert hdr["quarter_printed"] == "3QFY20"
    assert res["status"] == "ok"
    turns = res["turns"]
    assert len(turns) >= 14
    # exact speaker turns from the real page text (page numbers are fixture pages 1-3)
    assert turns[0]["speaker"] == "Pavitra" and turns[0]["role"] == "moderator"
    assert turns[0]["role_source"] == "introduction" and turns[0]["kind"] is None
    assert turns[0]["pages"] == [1]
    assert turns[0]["text"] == (
        "Good afternoon ladies and gentlemen. I am Pavitra, moderator for the conference call. "
        "Welcome to Gayatri Projects Ltd 3QFY20 Earnings Conference Call. At this moment all "
        "participants are in listen only mode. Later we will conduct a question and answer session. "
        "At that time if you have a question please press star and one on your telephone keypad. "
        "Please note this conference is recorded. I would now like to handover the floor to Mr Ankit "
        "Toshniwal of Go India Advisors. Thank you and over to you sir.")
    assert turns[1]["speaker"] == "Ankit Toshniwal" and turns[1]["role"] == "unknown"
    assert turns[1]["kind"] is None
    # long management turn joined across the page break (pages 1-2), footer line removed
    assert turns[2]["speaker"] == "Sandeep Reddy" and turns[2]["role"] == "management"
    assert turns[2]["kind"] == "opening remarks" and turns[2]["pages"] == [1, 2]
    assert "book to bill ratio of 3.8" in turns[2]["text"]
    assert turns[2]["text"].endswith("With this I would like to open the floor for questions.")
    assert "Transcript - Gayatri Projects" not in turns[2]["text"]
    assert "Page 2" not in turns[2]["text"]
    # quick turns and question numbering
    assert turns[3]["speaker"] == "Pavitra" and turns[3]["role"] == "moderator"
    assert turns[4]["speaker"] == "Preeti Singh" and turns[4]["role"] == "analyst"
    assert turns[4]["text"] == "Hello." and turns[4]["kind"] is None
    assert turns[5]["speaker"] == "Sandeep Reddy" and turns[5]["text"] == "Yeah. Yeah."
    assert turns[5]["kind"] is None  # short backchannel is not labelled opening remarks
    assert turns[8]["speaker"] == "Preeti Singh" and turns[8]["kind"] == "question"
    assert turns[8]["question_no"] == 1
    assert turns[8]["text"] == (
        "Just wanted to ask that the power stake sale has been successfully concluded, "
        "but we have some remaining economic interest.")
    # repair 3: short backchannel "Yes." gets no answer link; the real answer links to question 2
    assert turns[9]["speaker"] == "Sandeep Reddy" and turns[9]["kind"] is None
    assert turns[9]["answers_question"] is None and turns[9]["text"] == "Yes."
    assert turns[10]["question_no"] == 2 and turns[11]["answers_question"] == 2
    # repeated footer / page markers removed and accounted for, nothing dropped
    acc = res["accounting"]
    assert acc["equal"] is True
    assert acc["turn_chars"] + acc["leftover_chars"] == acc["total_chars"]
    assert acc["by_bucket"]["page_header_footer"] > 0
    assert all("Transcript - Gayatri Projects" not in t["text"] for t in turns)
    assert all("Page 1" not in t["text"] and "Page 3" not in t["text"] for t in turns)
    # statements are management only, with sentence before/after
    stmts = res["statements"]
    assert stmts and all(next(t for t in turns if t["turn_no"] == s["turn_no"])["role"] == "management" for s in stmts)
    s0 = next(s for s in stmts if "3.8" in s["sentence"])
    assert "PAT was majorly hit" in s0["sentence_prev"]
    assert "open the floor" in s0["sentence_next"]
    assert "3.8" in s0["figures"] and s0["page"] in (1, 2, 3)


def test_negative_name_in_middle_of_sentence_and_two_speakers_in_one_line():
    pages = [
        "Acme Limited Q1 FY25 Earnings Conference Call\nApril 20, 2024\n"
        "MANAGEMENT: MR. SANJIV CHADHA - MANAGING DIRECTOR\n"
        "MODERATOR: MR. VIKRAM SURYAVANSHI - ABC SECURITIES\n"
        "Moderator: Good morning. Welcome to the call of Acme Limited. We have with us Mr. Sanjiv Chadha, the Managing Director. Over to you, Mr. Chadha! Sanjiv Chadha: Thank you. We will grow. Neha: Good morning, I have a question?",
        "Sanjiv Chadha: We said Sanjiv Chadha: not a speaker label here. Also Mr. Sanjiv Chadha, the MD, was present.\n"
        "Neha: What is the margin?",
    ]
    res = _parse_text_pages(pages)
    turns = res["turns"]
    assert turns[0]["speaker"] == "Moderator" and turns[0]["role"] == "moderator"
    assert turns[0]["kind"] is None
    # mid-line split after "!" into Sanjiv Chadha, then after sentence end into unknown Neha
    assert turns[1]["speaker"] == "Sanjiv Chadha" and turns[1]["role"] == "management"
    assert turns[1]["text"] == "Thank you. We will grow."
    assert turns[2]["speaker"] == "Neha"
    assert turns[2]["text"].startswith("Good morning, I have a question?")
    # "Sanjiv Chadha:" in the middle of a sentence (after "said", no sentence end) is NOT split
    assert any(t["speaker"] == "Sanjiv Chadha" and "We said Sanjiv Chadha: not a speaker label here." in t["text"]
               for t in turns)
    assert not any(t["speaker"] == "Sanjiv Chadha" and t["text"].startswith("not a speaker label") for t in turns)
    assert res["accounting"]["equal"] is True


def test_repeated_page_header_removed_and_labelled_missing_roles_are_unknown():
    p1 = ("Globex Industries Limited\nQ2 FY26 Earnings Conference Call\nAugust 1, 2025\n"
          "Page 1 of 3\nModerator: Good morning and welcome.\nUnknown Person: I have a question about margins?")
    p2 = ("Globex Industries Limited\nQ2 FY26 Earnings Conference Call\nAugust 1, 2025\n"
          "Page 2 of 3\nManagement: Margins were 12%. We will expand next year.")
    p3 = ("Globex Industries Limited\nQ2 FY26 Earnings Conference Call\nAugust 1, 2025\n"
          "Page 3 of 3\nModerator: Thank you.")
    res = _parse_text_pages([p1, p2, p3])
    assert res["header"]["company_printed"] == "Globex Industries Limited"
    assert res["header"]["call_date_iso"] == "2025-08-01"
    turns = res["turns"]
    assert [t["speaker"] for t in turns] == ["Moderator", "Unknown Person", "Management", "Moderator"]
    assert turns[1]["role"] == "unknown" and turns[1]["kind"] == "question"
    assert turns[1]["kind_proof"] == "role unknown; '?' in turn"
    assert turns[2]["role"] == "management" and turns[2]["kind"] == "answer"
    assert turns[2]["answers_question"] == 1
    assert turns[0]["role"] == "moderator" and turns[0]["kind"] is None
    assert all("Globex Industries Limited" not in t["text"] and "Page 2 of 3" not in t["text"] for t in turns)
    acc = res["accounting"]
    assert acc["equal"] is True and acc["by_bucket"]["page_header_footer"] > 0


def test_analyst_words_never_management_and_statements_triggers():
    pages = [
        "Acme Limited Q3 FY24 Earnings Conference Call\nJanuary 10, 2024\n"
        "MANAGEMENT: MR. ANIL KUMAR - CHIEF FINANCIAL OFFICER\n"
        "Moderator: Let us begin the question and answer session.\n"
        "Analyst: At 18% margin your FY25 revenue could be Rs. 1,200 crore, will it?",
        "Anil Kumar: Thank you. Revenue for the quarter was Rs. 1,100 crore, up 12.5%. "
        "We expect margins to improve to 19% in Q4 FY25. "
        "Our new plant will be commissioned in March 2025. "
        "The board met yesterday. "
        "We will commission the plant and the target for FY26 is 20% growth. "
        "Analyst: I also forecast 25% growth in 2027.",
    ]
    res = _parse_text_pages(pages)
    turns = res["turns"]
    an = [t for t in turns if t["role"] == "analyst"]
    mg = [t for t in turns if t["role"] == "management"]
    assert an and mg
    stmts = res["statements"]
    assert stmts and all(s["turn_no"] in {t["turn_no"] for t in mg} for s in stmts)
    assert not any("18% margin" in s["sentence"] or "2027" in s["sentence"] for s in stmts)
    sfig = next(s for s in stmts if "12.5%" in s["sentence"])
    assert "Rs. 1,100 crore" in sfig["sentence"]
    assert any("11" in f or "1,100" in f for f in sfig["figures"])
    assert sfig["sentence_prev"] == "Thank you."
    assert "expect margins" in sfig["sentence_next"]
    assert any(tr.startswith("figure:") for tr in sfig["triggers"])
    # forward-looking and date-ahead sentences included
    assert any("will be commissioned in March 2025" in s["sentence"] for s in stmts)
    assert any("FY26" in s["sentence"] and "target" in s["sentence"] for s in stmts)
    # word tags are search aids only, not served facts
    mg_turn = next(t for t in mg if any(t["turn_no"] == s["turn_no"] for s in stmts))
    kinds = {k for k, _, _ in mg_turn["tags"]}
    assert "forward_looking" in kinds and "period" in kinds


def test_no_labels_is_unsplittable_with_reason():
    res = _parse_text_pages(["Acme Limited Q1 FY25 Earnings Conference Call\nApril 20, 2024\n"
                             "This document has no speaker labels at all, only paragraphs of text."])
    assert res["status"] == "unsplittable"
    assert res["n_turns"] == 0 and "no speaker label" in res["status_reason"] or "only" in res["status_reason"]


def test_strikethrough_marked_in_pdf(tmp_path):
    import pymupdf
    pdf = tmp_path / "strike.pdf"
    doc = pymupdf.open()
    for i, lines in enumerate([
        ["Acme Limited", "Q1 FY25 Earnings Conference Call", "April 20, 2024",
         "Moderator: Welcome to the call of Acme Limited. First question from Neha. Please go ahead.",
         "Neha: Thank you. What is the margin?"],
        ["Acme Limited", "Q1 FY25 Earnings Conference Call", "April 20, 2024",
         "Anil Kumar: Margins were 12%. We expect 14% next quarter."],
    ], 1):
        page = doc.new_page()
        y = 60
        for line in lines:
            page.insert_text((60, y), line, fontsize=10)
            if line.startswith("Neha: Thank you"):
                # draw a strike line across the vertical middle of "Thank you"
                page.draw_line((91, y - 4), (140, y - 4), width=1.2)
            y += 16
    doc.save(str(pdf))
    doc.close()
    res = ct.parse_call(str(pdf), symbol="ACME")
    turns = res["turns"]
    neha = next(t for t in turns if t["speaker"] == "Neha")
    assert neha["struck"], "strikethrough line across text must be detected"
    assert "~~" in neha["text_marked"]
    assert "~~" not in neha["text"]
    assert res["accounting"]["equal"] is True


def test_store_incremental_and_lookup_not_shown(tmp_path):
    import pymupdf
    pdfs = []
    for name, day, text in [
        ("one.pdf", "April 20, 2024",
         ["Moderator: Welcome. First question from Neha. Please go ahead.",
          "Neha: What is the margin?",
          "Anil Kumar: Margins were 12% and we expect 14% next quarter. We will expand capacity."]),
        ("two.pdf", "July 21, 2025",
         ["Moderator: Welcome. First question from Ravi. Please go ahead.",
          "Ravi: What is the revenue?",
          "Anil Kumar: Revenue was Rs. 500 crore. Margins will improve."]),
    ]:
        doc = pymupdf.open()
        page = doc.new_page()
        y = 50
        for line in ["Acme Limited", "Q1 FY25 Earnings Conference Call", day,
                     "MANAGEMENT: MR. ANIL KUMAR - CHIEF FINANCIAL OFFICER",
                     "MODERATOR: MR. VIKRAM SURYAVANSHI - ABC SECURITIES"] + text:
            page.insert_text((50, y), line, fontsize=9)
            y += 14
        path = tmp_path / name
        doc.save(str(path))
        doc.close()
        pdfs.append({"path": str(path), "symbol": "ACME"})
    db = str(tmp_path / "calls.sqlite")
    r1 = ct.build_store(pdfs, db)
    assert len(r1["added"]) == 2 and not r1["failed"]
    r2 = ct.build_store(pdfs, db)
    assert len(r2["skipped"]) == 2 and not r2["added"]
    out = ct.lookup(db, company="ACME", words="margins", role="management", limit=1)
    assert out["total_matches"] >= 2
    assert out["shown"] == 1 and out["not_shown"] == out["total_matches"] - 1
    row = out["rows"][0]
    assert row["role"] == "management" and row["kind"] == "answer"
    assert row["date_known"] is True and row["call_date"] in ("2024-04-20", "2025-07-21")
    assert row["question_before"] and row["question_before"]["speaker"] in ("Neha", "Ravi")
    assert row["page_start"] >= 1
    out2 = ct.lookup(db, company="Acme Limited", date_from="2025-01-01", date_to="2025-12-31", words="revenue")
    assert out2["total_matches"] >= 1
    assert all(x["call_date"] == "2025-07-21" for x in out2["rows"])


def test_relay_and_courtesy_get_no_kind_link_and_opening_only_before_first_question():
    pages = [
        "Acme Limited Q3 FY24 Earnings Conference Call\nJanuary 10, 2024\n"
        "MANAGEMENT: MR. ANIL KUMAR - CHIEF FINANCIAL OFFICER\n"
        "Moderator: Welcome to the call. First question from Neha from XYZ Securities. Please go ahead.\n"
        "Neha: What is the margin?\n"
        "Anil Kumar: Thank you, Neha.\n"
        "Anil Kumar: Margins were 12% and we expect 14% next quarter.\n"
        "Neha: Thank you sir. That's all from my side. Thank you and all the best.\n"
        "Moderator: Thank you. Next question please.\n"
        "Anil Kumar: Thank you everyone for joining the call.\n"
        "Moderator: We have a follow up question from Vivek from ABC Capital. Please go ahead.\n"
        "Anil Kumar: Thanks Nikhil. There's also a follow up question from Vivek. How is the new platform taking shape?\n",
    ]
    res = _parse_text_pages(pages)
    turns = res["turns"]
    q = [t for t in turns if t["kind"] == "question"]
    assert len(q) == 1 and q[0]["speaker"] == "Neha" and q[0]["question_no"] == 1
    # courtesy turn ("Thank you sir. That's all from my side...") is not a question
    court = next(t for t in turns if "That's all from my side" in t["text"])
    assert court["kind"] is None and court["question_no"] is None
    # management courtesy and relay turns get no answer link; real answer still links to question 1
    thanks = next(t for t in turns if t["speaker"] == "Anil Kumar" and t["text"] == "Thank you, Neha.")
    assert thanks["kind"] is None and thanks["answers_question"] is None
    ans = next(t for t in turns if "Margins were 12%" in t["text"])
    assert ans["kind"] == "answer" and ans["answers_question"] == 1
    closing = next(t for t in turns if "Thank you everyone for joining" in t["text"])
    assert closing["kind"] is None and closing["answers_question"] is None
    relay = next(t for t in turns if t["speaker"] == "Anil Kumar" and "follow up question from Vivek" in t["text"])
    assert relay["kind"] is None and relay["answers_question"] is None


def test_heading_continuation_and_slide_heading_not_speaker_or_heading():
    pages = [
        "Acme Limited Q3 FY24 Earnings Conference Call\nJanuary 10, 2024\n"
        "MANAGEMENT: MR. ANIL KUMAR - CHIEF FINANCIAL OFFICER\n"
        "Moderator: Good morning. We have next question from Rachit\n"
        "Kamat from Anand Rathi. Please go ahead.\n"
        "Rachit Kamat: What is the margin?\n"
        "Anil Kumar: Margins were 12%.\n"
        "Technology-driven Innovations:\n"
        "In today's fast-paced fashion environment we digitize operations.\n"
        "Rachit Kamat: Thank you.\n",
    ]
    res = _parse_text_pages(pages)
    turns = res["turns"]
    mod = turns[0]
    assert mod["speaker"] == "Moderator"
    assert "Kamat from Anand Rathi. Please go ahead." in mod["text"]
    assert not any(lf["bucket"] == "analyst_heading" for lf in res["leftovers"])
    assert not any(t["speaker"].startswith("Technology") for t in turns)
    assert any("Technology-driven Innovations" in t["text"] and t["speaker"] == "Anil Kumar" for t in turns)
    assert res["accounting"]["equal"] is True


def test_leftovers_searchable_marked_not_part_of_turn_and_quarter_note(tmp_path):
    import pymupdf
    doc = pymupdf.open()
    # slide deck page prepended before the transcript page carries deck words as leftovers
    p0 = doc.new_page()
    p0.insert_text((50, 50), "Gross debt 1310 crore net debt 1005 crore slide deck note", fontsize=9)
    page = doc.new_page()
    y = 50
    for line in ["Acme Limited", "Q1 FY24 Earnings Conference Call", "July 20, 2023",
                 "MANAGEMENT: MR. ANIL KUMAR - CHIEF FINANCIAL OFFICER",
                 "MODERATOR: MR. VIKRAM SURYAVANSHI - ABC SECURITIES",
                 "Moderator: Welcome. First question from Neha. Please go ahead.",
                 "Neha: What is the net debt?",
                 "Anil Kumar: Net debt was Rs. 1,005 crore. Margins will improve."]:
        page.insert_text((50, y), line, fontsize=9)
        y += 14
    path = tmp_path / "q.pdf"
    doc.save(str(path))
    doc.close()
    db = str(tmp_path / "calls.sqlite")
    ct.build_store([{"path": str(path), "symbol": "ACME"}], db)
    # leftovers hit is served and marked not part of a turn
    out = ct.lookup(db, company="ACME", words="slide deck note")
    assert out["leftover_matches"] >= 1 and out["total_matches"] >= 1
    lh = next(r for r in out["rows"] if not r["part_of_turn"])
    assert lh["note"] == "not part of a turn"
    assert lh["leftover_bucket"] in ("front_matter", "title", "gap", "unsplit")
    assert list(lh.keys())[0] == "call_date" and list(lh.keys())[1] == "quarter"
    # asked quarter differs from the stored call's quarter -> hit says so
    outq = ct.lookup(db, company="ACME", words="margins", quarter="Q2 FY24")
    assert outq["other_quarter_matches"] >= 1
    row = outq["rows"][0]
    assert list(row.keys())[0] == "call_date" and list(row.keys())[1] == "quarter"
    assert row["quarter_match"] is False
    assert row["quarter_note"] and "another quarter" in row["quarter_note"]
    assert row["call_date"] == "2023-07-20" and row["quarter"] == "Q1 FY24"
    # same quarter -> no note
    same = ct.lookup(db, company="ACME", words="margins", quarter="Q1 FY24")
    assert same["rows"][0]["quarter_match"] is True and same["rows"][0]["quarter_note"] is None
    assert same["other_quarter_matches"] == 0
    # text once only: no marked copy, no FTS content copy, statements by position in turn
    cols = {r[1] for r in sqlite_conn(db).execute("PRAGMA table_info(turns)")}
    assert "text_marked" not in cols and "tags_json" not in cols
    scol = {r[1] for r in sqlite_conn(db).execute("PRAGMA table_info(statements)")}
    assert scol == {"stmt_id", "doc_id", "stmt_no", "turn_no", "page", "offset_start", "offset_end"}
    names = {r[0] for r in sqlite_conn(db).execute("SELECT name FROM sqlite_master")}
    assert "turns_fts_content" not in names and "statements_fts_content" not in names
    assert "leftovers_fts" in names
    doc_hash = sqlite_conn(db).execute("SELECT doc_hash FROM documents").fetchone()[0]
    stmts = ct.get_statements(db, doc_hash)
    assert stmts and all(s["sentence"] for s in stmts)
    assert any("Net debt was Rs. 1,005 crore" in s["sentence"] for s in stmts)


def test_short_cover_letter_not_a_call():
    res = _parse_text_pages(["Acme Limited\nSubject: Earnings call transcript\nDear Sir,\nRef: link\n"
                             "Security ID: ACME\nPath: https://example.com\nTitle: transcript\nThanking you."])
    assert res["status"] == "unsplittable"
    assert "not a call transcript" in res["status_reason"]


def test_slide_footnote_and_title_labels_are_not_speakers():
    pages = [
        "Acme Limited Q3 FY24 Earnings Conference Call\nJanuary 10, 2024\n"
        "Moderator: Good morning everyone. We will now hear the presentation.\n"
        "Anil Kumar: Revenue grew because volumes improved in every region we serve.\n"
        "Premium growth\n"
        "Source: Life Insurance Council\n"
        "H1- H1- Oct- Nov- Dec- 9M- 9M- billion chart values follow here\n"
        "Packaging Change : Interior Emulsions\n"
        "Luxury Range Premium Range Economy Range slide captions continue here\n"
        "Anil Kumar: The outlook for next year remains strong across segments.\n"
        "Rachit Kamat: What is the margin outlook for next year?\n"
        "Anil Kumar: Margins were 12% and we expect them to improve gradually.\n",
    ]
    res = _parse_text_pages(pages)
    speakers = [t["speaker"] for t in res["turns"]]
    assert not any(s in ("Source", "Packaging Change") for s in speakers)
    assert "Source: Life Insurance Council" in " ".join(t["text"] for t in res["turns"]) or \
        any("Source: Life Insurance Council" in lf["text"] for lf in res["leftovers"])
    assert res["accounting"]["equal"] is True


def test_name_line_format_and_name_variants_join_participants():
    pages = [
        "Acme Limited Q3 FY24 Earnings Conference Call\nJanuary 10, 2024\n"
        "MANAGEMENT:\n"
        "MR. ADITYA TARACHAND MALKANI – MANAGING DIRECTOR\n"
        "DR.MURALI K.DIVI – CHIEF FINANCIAL OFFICER\n"
        "Moderator\n"
        "Ladies and gentlemen, good morning and welcome to the Acme earnings call today. All participant lines will be in listen only mode and there will be an opportunity to ask questions after the presentation concludes. Please note that this conference is being recorded for the benefit of all participants.\n"
        "Aditya Malkani\n"
        "Thank you. Revenue grew strongly this quarter across all of our business segments in domestic and international markets. Demand remained resilient despite a volatile external environment and our order book gives us good visibility for the coming year. We continued to invest behind capacity expansion while maintaining a disciplined capital allocation framework throughout the period under review.\n"
        "Dr. Murali K. Divi\n"
        "Costs were under control and margins improved sequentially in the quarter. Input cost pressures moderated through the period and operating leverage supported profitability. Our balance sheet remains comfortable with negligible net debt and healthy cash generation across our businesses during the quarter.\n"
        "Moderator\n"
        "We have a question from Neha Sharma of Example Securities. Please go ahead.\n"
        "Neha Sharma\n"
        "Thank you. What is the outlook for margins next year please? And how should we think about volume growth across your key segments over the next few quarters?\n"
        "Aditya Malkani\n"
        "Margins should improve gradually as volumes normalise over coming quarters. We expect volume growth to remain broad based across segments and pricing discipline to support a steady recovery in profitability through the year ahead. Capacity additions will be phased through the year and utilisation should pick up sequentially as new projects are commissioned. Our capital allocation priorities remain growth capex first, followed by dividends and selective acquisitions where returns meet our hurdle rates.\n"
        "Moderator\n"
        "Thank you. That concludes the question and answer session for this call. We appreciate your participation and look forward to speaking again at the next quarterly results announcement. The presentation and the transcript of this call will be uploaded to the exchange and the company website later today for the benefit of all investors and analysts.\n"
        "Dr. Murali K. Divi\n"
        "One closing remark from my side on costs. We have taken several structural measures over the last few quarters to simplify our operations and reduce discretionary spending across functions. Early benefits are visible in employee and overhead ratios and we expect these efficiencies to sustain through the year even as volumes scale up progressively across businesses. Liquidity remains comfortable and we will continue to prioritise return on capital employed in every investment decision that we take. Treasury operations continue to run smoothly and hedging exposure is reviewed regularly by the finance committee.\n"
        "Aditya Malkani\n"
        "To add to that, our project execution in the quarter was disciplined and milestone acceptance from customers improved compared with the previous quarter. Working capital intensity remained broadly stable despite higher volumes, and collections from government counterparties improved during the period. We remain focused on converting our order book into revenue with strong cash discipline across every business unit.\n",
    ]
    res = _parse_text_pages(pages)
    turns = res["turns"]
    assert res["status"] == "ok", res["status_reason"]
    assert turns[0]["speaker"] == "Moderator"
    by_speaker = {}
    for t in turns:
        by_speaker.setdefault(t["speaker"], []).append(t)
    assert "Aditya Malkani" in by_speaker and all(t["role"] == "management" for t in by_speaker["Aditya Malkani"])
    assert "Dr. Murali K. Divi" in by_speaker and all(t["role"] == "management" for t in by_speaker["Dr. Murali K. Divi"])
    assert by_speaker["Neha Sharma"][0]["role"] == "analyst"
    assert by_speaker["Neha Sharma"][0]["kind"] == "question"
    assert res["accounting"]["equal"] is True


def test_hyphen_bullet_dialogue_and_bracket_headings():
    pages = [
        "Acme Limited Q3 FY24 Earnings Conference Call\nJanuary 10, 2024\n"
        "- Ms. Rao - Moderator, Acme Limited:\n"
        "- Good afternoon and welcome to the Acme earnings call for this quarter. All participant lines will be in listen only mode and there will be an opportunity to ask questions after the presentation concludes. Please note that this conference is being recorded.\n"
        "- Mr. Anil Surname - Chief Financial Officer, Acme Limited:\n"
        "- Revenue was strong and margins improved during the quarter just ended. Growth was broad based across our domestic businesses and export markets remained resilient. Our order book continues to give us healthy visibility for the coming year and cash generation was strong through the period.\n"
        "DARSHIL JHAVERI (CROWN CAPITAL)\n"
        "Thank you. And that would be on an EBITDA basis for the full year ahead, or does the guidance relate to reported operating margins before other income?\n"
        "- Mr. Anil Surname - Chief Financial Officer, Acme Limited:\n"
        "- At EBITDA level, yes, and we expect continuity next year as well. Input costs have stabilised and operating leverage should support margins through the coming quarters across most of our businesses. Volume growth was healthy in the quarter and our order book stands at a record level. We continue to invest behind capacity while maintaining a strong balance sheet and disciplined capital allocation. Cash flows remained robust and free cash generation funded both expansion capex and a progressive dividend through the period under review. Guidance for the coming year will be shared at our annual results presentation, including volume, margin and capex expectations by segment for all investors to track through the year.\n"
        "- Ms. Rao - Moderator, Acme Limited:\n"
        "- Thank you everyone. That concludes this earnings call and we look forward to speaking again at the next quarterly announcement. Please disconnect your lines now. The transcript and presentation will be uploaded to the bourses and our website later today for the benefit of all investors and analysts following the call.\n"
        "- Mr. Anil Surname - Chief Financial Officer, Acme Limited:\n"
        "- One final remark on liquidity. Our net debt position remains comfortable and operating cash flows were strong through the quarter. We will continue to prioritise disciplined capital allocation while funding growth capex across our businesses. Dividend policy will be reviewed at the year end board meeting based on full year cash generation and our investment pipeline for the coming year. Treasury operations continue to run smoothly and hedging exposure is reviewed regularly by the finance committee every quarter.\n"
        "- Mr. Anil Surname - Chief Financial Officer, Acme Limited:\n"
        "- To add to that, project execution in the quarter was disciplined and milestone acceptance from customers improved compared with the previous quarter. Working capital intensity remained broadly stable despite higher volumes and collections improved during the period. We remain focused on converting our order book into revenue with strong cash discipline across every business unit we operate.\n",
    ]
    res = _parse_text_pages(pages)
    turns = res["turns"]
    assert res["status"] == "ok", res["status_reason"]
    assert turns[0]["speaker"] == "Ms. Rao" and turns[0]["role"] == "moderator"
    assert "- Good afternoon" not in turns[0]["text"]
    darshil = [t for t in turns if t["speaker"].startswith("DARSHIL")]
    assert darshil and darshil[0]["role"] == "analyst" and darshil[0]["kind"] == "question"
    surname = [t for t in turns if "Surname" in t["speaker"]]
    assert surname and all(t["role"] == "management" for t in surname)
    assert res["accounting"]["equal"] is True


def test_inline_name_and_speech_on_one_line():
    pages = [
        "Acme Limited Q3 FY24 Earnings Conference Call\nJanuary 10, 2024\n"
        "Moderator Ladies and gentlemen, good day and welcome to the Acme earnings conference call for this quarter today. We have with us Anil Kumar, Managing Director of the company, to discuss the results.\n"
        "All participant lines will be in listen only mode and there will be an opportunity for questions after the presentation.\n"
        "Anil Kumar Thank you. Revenue grew strongly this quarter across all of our business segments in domestic markets.\n"
        "Demand remained resilient despite a volatile external environment through the period under review here today.\n"
        "Moderator We have a question from Neha Sharma of Example Securities. Please go ahead with your question.\n"
        "Neha Sharma Thank you. What is the outlook for margins next year and volume growth across your key segments?\n"
        "Anil Kumar Margins should improve gradually as volumes normalise over coming quarters across our businesses.\n"
        "We expect volume growth to remain broad based and pricing discipline to support profitability through the year.\n"
        "Capacity additions will be phased through the year and utilisation should pick up sequentially as new projects are commissioned across our plants.\n"
        "Our capital allocation priorities remain growth capex first, followed by dividends and selective acquisitions where returns meet our hurdle rates.\n"
        "Cash flows remained robust through the quarter and free cash generation funded both expansion capex and a progressive dividend for all shareholders.\n"
        "Moderator Thank you. That concludes the question and answer session for this call and we appreciate your participation today.\n"
        "The presentation and transcript will be uploaded to the exchange and company website later today for all investors and analysts.\n"
        "Anil Kumar One last word on liquidity. Our net debt position remains comfortable and operating cash flows were strong through the quarter just ended. We will continue to prioritise disciplined capital allocation while funding growth capex across our businesses in the coming year.\n"
        "Dividend policy will be reviewed at the year end board meeting based on full year cash generation and our investment pipeline for the coming year ahead.\n"
        "Treasury operations continue to run smoothly and hedging exposure is reviewed regularly by the finance committee every quarter.\n"
        "Anil Kumar To summarise the quarter, demand was resilient, execution was disciplined and cash conversion remained strong across all of our businesses. Our order book gives us healthy visibility for the coming year and we are well placed to deliver profitable growth while maintaining a strong balance sheet and disciplined capital allocation for all stakeholders.\n"
        "Project execution across our sites was disciplined through the quarter and milestone acceptance from customers improved compared with the preceding quarter on a like to like basis.\n"
        "Working capital intensity remained broadly stable despite higher volumes and collections from counterparties improved during the period under review across businesses.\n"
        "We remain focused on converting our order book into revenue with strong cash discipline and return on capital employed across every business unit we operate.\n",
    ]
    res = _parse_text_pages(pages)
    turns = res["turns"]
    assert res["status"] == "ok", res["status_reason"]
    assert turns[0]["speaker"] == "Moderator" and turns[0]["role"] == "moderator"
    assert turns[0]["text"].startswith("Ladies and gentlemen")
    anil = [t for t in turns if "Anil Kumar" in t["speaker"]]
    assert anil and all(t["role"] == "management" for t in anil)
    neha = [t for t in turns if "Neha Sharma" in t["speaker"]]
    assert neha and neha[0]["kind"] == "question"
    assert res["accounting"]["equal"] is True


def test_compiled_questions_list_is_marked_compiled():
    pages = [
        "Acme Limited Q3 FY24 Earnings Conference Call\nJanuary 10, 2024\n"
        "Moderator: Welcome. We have compiled the questions received in writing and will take them together without individual answers.\n"
        "Anil Kumar: Revenue grew strongly this quarter across all of our business segments in domestic and international markets. Demand remained resilient despite a volatile external environment and our order book gives us good visibility for the coming year ahead.\n"
        "Questions:\n"
        "Neha Sharma: What is the revenue outlook for next year and how much capex is planned for the coming year?\n"
        "Rahul Mehta: When will the new plant be commissioned and what capacity will it add?\n"
        "Priya Nair: Why did margins contract this quarter and which segment drove growth?\n",
    ]
    res = _parse_text_pages(pages)
    assert res.get("call_format") == "compiled"
    assert not any(t["speaker"] == "Questions" for t in res["turns"])


def sqlite_conn(path):
    import sqlite3
    return sqlite3.connect("file:" + os.path.abspath(path).replace("\\", "/") + "?mode=ro", uri=True)

@pytest.mark.parametrize("label,speech,expected", [
    ("Nia", "How many sites?", "Nia"),
    ("Vijay Das", "Seven sites.", "Vijay Das"),
    ("Maya Patel:", "The figure is six.", "Maya Patel"),
    ("Unknown Speaker:", "That answers it.", "Unknown Speaker"),
])
def test_layout_breaks_before_name_proof(label, speech, expected):
    rows = ct.pages_from_text(["Moderator: We can start.\n" + label + " " + speech +
                               "\nModerator: The next caller is waiting."])
    row = rows[0][1]
    if label == "Maya Patel:":
        row["text"] = label + speech
    else:
        row["cells"] = [{"x0": 0, "text": label}, {"x0": 125, "text": speech}]
    turns = ct.parse_document(rows)["turns"]
    assert [t["text"] for t in turns] == ["We can start.", speech, "The next caller is waiting."]
    assert turns[1]["speaker"] == expected
    assert turns[1]["printed_label"] == label
    assert not turns[1]["speaker_sure"] and turns[1]["speaker_reason"]


def test_layout_repeated_headings_are_not_headers():
    # Four distinct boundaries: question to executive, executive to executive,
    # analyst to moderator, and a second question to the first executive.
    pairs = [("Rita Sen - Research", "What drove sales?"),
             ("Jaya Rao - Director", "Higher volumes."),
             ("Ajay Das - Finance", "And better pricing."),
             ("Rita Sen - Research", "Thank you."),
             ("Nila Roy - Moderator", "Last question."),
             ("Rita Sen - Research", "What about costs?"),
             ("Jaya Rao - Director", "They fell.")]
    pages = ct.pages_from_text(["\n".join(v for pair in pairs for v in pair)] * 3)
    for page in pages:
        for row in page[::2]:
            row["bold"] = True
    # Distinct body text so repeated furniture cannot explain a passing result.
    for n, page in enumerate(pages):
        for row in page[1::2]:
            row["text"] += " " + ["Today.", "Yesterday.", "Tomorrow."][n]
    turns = ct.parse_document(pages)["turns"]
    assert [t["speaker"] for t in turns] == [n.split(" - ")[0] for n, _ in pairs] * 3
    assert all(t["text"].startswith(pairs[i % len(pairs)][1]) for i, t in enumerate(turns))


def test_layout_timestamps_qa_and_cross_checks():
    turns = _parse_text_pages(["Mira Shah [00:00:20 - 00:00:31]\nWhat happened? Yes, demand fell.\n"
                               "[00:00:31 - 00:00:32]\nPlease repeat.\n"
                               "Q - Raj Das\nWhat was the cost?\nA - Mira Shah\nTen.\n"
                               "Mira Shah: This is Anya Rao from Markets."])["turns"]
    assert [t["speaker"] for t in turns] == ["Mira Shah", "Unknown Speaker", "Raj Das", "Mira Shah", "Mira Shah"]
    assert "possible reply" in turns[0]["speaker_reason"]
    assert "unknown speaker" in turns[1]["speaker_reason"]
    assert "self-introduction" in turns[-1]["speaker_reason"]


def test_layout_gaps_and_bullet_minus():
    def span(x, end, text):
        return dict(bbox=(x, 0, end, 10), text=text, size=10)
    assert ct._join_spans([span(0, 10, "Lee"), span(13, 20, "was")]) == "Lee was"
    assert ct._join_spans([span(0, 10, "Yes."), span(10, 12, " "), span(12, 20, "No")]) == "Yes. No"
    assert ct._join_spans([span(0, 10, "in"), span(10, 20, "put")]) == "input"
    turns = _parse_text_pages(["- Ms. Roy - Moderator, Example Limited:\n- Welcome everyone.\n"
                               "- Mr. Raj Das - Director, Example Limited:\n- Our result was\n- 12 percent."])["turns"]
    assert turns[-1]["text"] == "Our result was - 12 percent."


@pytest.mark.parametrize("table", ["turns", "statements", "leftovers"])
def test_layout_restart_incomplete_hash_and_unsure_lookup(tmp_path, table):
    pdf = pytest.importorskip("pymupdf")
    path = tmp_path / "layout.pdf"
    with pdf.open() as doc:
        page = doc.new_page()
        page.insert_text((40, 60), "Example Limited\nMANAGEMENT: MR. RAJ DAS - CHIEF FINANCIAL OFFICER\n"
                         "Moderator: Please begin.\nUnknown Speaker: How many orders?\n"
                         "Raj Das: We received 55 orders.")
        doc.save(path)
    db = str(tmp_path / "layout.db")
    items = [{"path": str(path)}]
    assert ct.build_store(items, db)["added"]
    hit = ct.lookup(db, words="orders")["rows"][0]
    assert not hit["speaker_sure"] and "unsure" in hit["note"]
    assert ct.build_store(items, db)["skipped"]
    conn = ct.connect_build(db)
    assert conn.execute(f"DELETE FROM {table}").rowcount
    conn.commit()
    conn.close()
    result = ct.build_store(items, db)
    assert not result["skipped"] and "incomplete call" in result["failed"][0]["error"]

@pytest.mark.parametrize("section", ["Outlook", "Q2 highlights", "Segment performance:", "Notes: restated",
                                      "Refining", "Investments:", "Segment-IV - New operations"])
def test_layout_section_remains_in_speech(section):
    pages = ct.pages_from_text(["Moderator: I hand over to Mira Rao.\n"
                                "Mira Rao: This has been a very strong quarter for the entire company.\n"
                                + section + "\nVolumes grew by five percent.\nModerator: Next question."])
    pages[0][2].update(bold=True)
    turns = ct.parse_document(pages)["turns"]
    assert [t["speaker"] for t in turns] == ["Moderator", "Mira Rao", "Moderator"]
    assert section + " Volumes grew" in turns[1]["text"]
    assert turns[1]["speaker_reason"] == "heading in speech" and not turns[1]["speaker_sure"]


def test_layout_team_grid_and_thanks():
    pages = ct.pages_from_text(["MANAGEMENT:\nRaj Nita Arun\nDas Shah Rao",
                                "Moderator: Over to Nita.\nNita: Thank you, Raj.\n"
                                "Raj: Thank you, Raj.\nModerator: The call is over. " + "Please disconnect. " * 175])
    for row in pages[0][1:]:
        row["bold"] = True
        row["cells"] = [{"x0": i*80, "text": word} for i, word in enumerate(row["text"].split())]
    turns = ct.parse_document(pages)["turns"]
    assert all(t["page_start"] == 2 for t in turns)
    assert turns[1]["speaker_sure"] and turns[1]["speaker"] == "Nita"
    assert "addressed thanks" in turns[2]["speaker_reason"] and not turns[2]["speaker_sure"]


def test_layout_stamp_is_no_speaker():
    pages = [f"Classification: Confidential\nVolume trend in market {i}" for i in range(5)]
    result = _parse_text_pages(pages)
    assert result["call_format"] == "presentation" and result["status"] == "unsplittable"
    assert not result["turns"]
    live = _parse_text_pages([p + f"\nModerator: Next question {i}.\nNina Rao: Is volume growing {i}?" for i,p in enumerate(pages)])
    assert live["call_format"] == "live"
    assert all(t["speaker"] != "Classification" for t in live["turns"])


def test_layout_repetition_needs_an_exchange():
    turns = _parse_text_pages(["Moderator: Please begin.\nKiran: One.\nKiran: Two.\n"
                               "Raj Das: Can we sell it?\nMaya Rao: Yes.\nRaj Das: When? " + "Please clarify. " * 200])["turns"]
    assert not any(t["speaker_sure"] for t in turns if t["speaker"] == "Kiran")
    assert all(t["speaker_sure"] for t in turns if t["speaker"] == "Raj Das")


def test_layout_fixed_multiline_brand_is_not_dialogue():
    pages = [f"AN AFFILIATE\nOF HOLDINGS\nModerator: Please continue with item {n}.\n"
             f"Mira Rao: Our item {n} was delivered." for n in range(5)]
    result = _parse_text_pages(pages)
    assert [t["speaker"] for t in result["turns"]] == ["Moderator", "Mira Rao"] * 5
    assert all("AFFILIATE" not in t["text"] for t in result["turns"])


def test_layout_logo_word_in_page_header_is_no_speaker():
    pages = [f"Acme\nModerator: Next question {n}.\nMira Rao: Our item {n} was delivered.\nIt goes on" for n in range(6)]
    result = _parse_text_pages(pages)
    assert {t["speaker"] for t in result["turns"]} == {"Moderator", "Mira Rao"}
    assert all("Acme" not in t["text"] for t in result["turns"])


# ---- round 8 (T-263): check40 faults -------------------------------------------

def test_round8_heading_labels_stay_in_management_speech():
    # "Turnover:"/"Forex:" stand inside one management speech (also mid-line);
    # invented heading words in a consecutive pair merge by the group rule alone.
    # A genuine questioner with "?" keeps her own turn.
    pages = [
        "Acme Limited Q3 FY24 Earnings Conference Call\nJanuary 10, 2024\n"
        "MANAGEMENT: MR. ANIL KUMAR - CHIEF FINANCIAL OFFICER\n"
        "Moderator: Welcome. We now hand over to Mr. Anil Kumar for the presentation.\n"
        "Anil Kumar: Revenue grew strongly this quarter across every segment we operate in, with demand resilient in both domestic and export markets through the period.\n"
        "Turnover:\n"
        "Consolidated revenue for the quarter was higher than last year on volume growth in every region and better pricing discipline across our product categories.\n"
        "Margins improved sequentially. Forex: The rupee traded in a narrow range during the quarter and our hedging policy continues to protect near-term cash flows from volatility.\n"
        "Zorblax:\n"
        "Our order book now stands at a record level and gives us visibility for the coming year across infrastructure and industrial projects.\n"
        "Blorple:\n"
        "Capital expenditure remained disciplined and free cash generation funded expansion at our existing plants without adding materially to net debt levels.\n"
        "Neha: What is the outlook for margins next year?\n"
        "Anil Kumar: Margins should improve gradually as volumes normalise over coming quarters across our businesses.\n",
    ]
    res = _parse_text_pages(pages)
    turns = res["turns"]
    speakers = [t["speaker"] for t in turns]
    for heading in ("Turnover", "Forex", "Zorblax", "Blorple"):
        assert heading not in speakers
    mgmt = next(t for t in turns if "record level and gives us visibility" in t["text"])
    assert mgmt["speaker"] == "Anil Kumar"
    assert "Turnover:" in mgmt["text"] and "Forex:" in mgmt["text"]
    assert "Zorblax:" in mgmt["text"] and "Blorple:" in mgmt["text"]
    assert not mgmt["speaker_sure"] and "heading in speech" in mgmt["speaker_reason"]
    neha = next(t for t in turns if t["speaker"] == "Neha")
    assert neha["text"] == "What is the outlook for margins next year?"
    assert res["accounting"]["equal"] is True
    assert res["accounting"].get("continuation_lost_chars", 0) == 0


def _header_of(lines):
    return ct.extract_header(ct.pages_from_text(["\n".join(lines)]), 1)


def test_round8_event_date_beats_quarter_end_date():
    h = _header_of([
        "Transcript of Bharti Airtel Limited First Quarter Ended June 30, 2023 Earnings Conference Call",
        "Event Date/Time: August 4, 2023/1430hrs.",
    ])
    assert h["call_date_iso"] == "2023-08-04"
    assert h["call_date_printed"] == "August 4, 2023"


@pytest.mark.parametrize("printed,expected", [
    ("Q1 FY-24 Earnings Conference Call", "Q1 FY-24"),
    ("Q3 & 9M FY 2022-23 Earnings Conference Call", "Q3 & 9M FY 2022-23"),
    ("Q4'FY23 Earnings Conference Call", "Q4'FY23"),
    ("Q2 FY2021-2022 Earning Conference Call", "Q2 FY2021-2022"),
    ("THIRD QUARTER 2015-16 ANALYSTS TELECONFERENCE CALL", "THIRD QUARTER 2015-16"),
    ("Q1 Earnings Conference Call", "Q1"),
])
def test_round8_quarter_takes_the_printed_year(printed, expected):
    h = _header_of(["Acme Limited", printed])
    assert h["quarter_printed"] == expected


@pytest.mark.parametrize("lines,expected", [
    (['"Indian Railway Catering and Tourism Corporation', "Limited",
      "Q3 FY '26 Earnings Conference Call\"", "February 13, 2026"],
     "Indian Railway Catering and Tourism Corporation Limited"),
    (["Transcript of Bharti Airtel Limited First Quarter Ended June 30, 2023 Earnings Conference Call"],
     "Bharti Airtel Limited"),
    (["Raymona", "LIFESTYLE LIMITED", '"Raymond Lifestyle Limited',
      'Q4 FY26 Earnings Conference Call"'],
     "Raymond Lifestyle Limited"),
    (['"Gateway Distriparks Limited & Snowman Logistics',
      "Limited Q2 FY '24 Earnings Conference Call\""],
     "Gateway Distriparks Limited & Snowman Logistics Limited"),
])
def test_round8_company_wrapped_and_logo_lines(lines, expected):
    assert _header_of(lines)["company_printed"] == expected


def test_round8_company_suffix_alone_is_no_company():
    h = _header_of(["Limited", "Q1 FY24 Earnings Conference Call"])
    assert not h["company_printed"]


def test_round8_wrapped_last_word_is_not_page_furniture():
    # "ahead." alone on the next line, repeated on many pages: a speech
    # continuation (previous line has no full stop), never a running header.
    pages = []
    for i in range(4):
        pages.append(
            "Acme Limited Q1 FY24 Earnings Conference Call\n"
            f"Moderator: Thank you. The next question is from the line of Neha{i}. Please go\n"
            "ahead.\n"
            f"Neha{i}: What is the margin in region {i}?\n"
            "Anil Kumar: Margins were twelve percent in that region this quarter.\n")
    text_pages = ct.pages_from_text(pages)
    for pg in text_pages:  # realistic PDF heights: speech sits below the header band
        for row in pg:
            row["y0"] += 100.0
    res = ct.parse_document(text_pages)
    mods = [t for t in res["turns"] if t["speaker"] == "Moderator"]
    assert mods and all(t["text"].endswith("Please go ahead.") for t in mods)
    assert res["accounting"]["equal"] is True
    assert res["accounting"]["continuation_lost_chars"] == 0


def test_round8_first_name_alone_is_no_moderator_proof():
    pages = [
        "Acme Limited Q4 FY26 Earnings Conference Call\nMay 7, 2026\n"
        "MODERATOR: MR. AVINASH KARUMANCHI - MOTILAL OSWAL\n"
        "Moderator: Thank you. We will take the next question from the line of Avinash from Motilal Oswal Financial Services. Please go ahead.\n"
        "Avinash: Thank you, sir. What is the capex breakup for this year?\n"
        "Avinash: Okay, sir. I will join in the queue. Thank you.\n",
    ]
    res = _parse_text_pages(pages)
    ava = [t for t in res["turns"] if t["speaker"] == "Avinash"]
    assert ava and all(t["role"] == "analyst" for t in ava)
    assert all(t["role"] != "moderator" for t in ava)


def test_round8_webinar_name_firm_labels_are_speakers_not_headings():
    # Webinar format: every speaker is labelled "Name - Role/Firm". Those
    # labels are the speaker evidence in this format, never section headings.
    pages = [
        "Acme Limited Q1 FY24 Earnings Conference Call\nJanuary 10, 2024\n"
        "Deepti - Moderator\n"
        "Welcome everyone. The next question comes from Mr. Sanjesh Jain. Please introduce yourself and ask your question now.\n"
        "Sanjesh Jain - Ambit Capital\n"
        "Thank you. What is the outlook for margins next year across your businesses?\n"
        "Gopal Vittal - Chief Executive Officer\n"
        "Margins should improve gradually as volumes normalise over coming quarters across our businesses here.\n"
        "Deepti - Moderator\n"
        "Thank you. That concludes the question and answer session for this call today.\n",
    ]
    res = _parse_text_pages(pages)
    speakers = [t["speaker"] for t in res["turns"]]
    assert speakers == ["Deepti", "Sanjesh Jain", "Gopal Vittal", "Deepti"]
    assert res["accounting"]["equal"] is True


def test_round8_garbled_header_column_is_never_a_speaker():
    # A two-cell running header (garbled logo words + a date) repeated at the
    # same height: the column shape must not make it a speaker, and the
    # date-header rule must stamp it out of speech.
    pages = ct.pages_from_text([
        "Moderator: Welcome to the call.\nAnil Kumar: Revenue grew strongly this quarter.\n"
        "Anil Kumar: Margins improved sequentially through the period.\nModerator: Next question please."] * 3)
    for page in pages:
        page.insert(0, {"pno": page[0]["pno"], "text": "CART OAR BT SAA) February 20, 2023",
                        "struck": False, "struck_parts": [], "y0": 10.0, "x0": 0.0, "x1": 220.0,
                        "cells": [{"x0": 0.0, "x1": 80.0, "text": "CART OAR BT SAA)", "struck": False},
                                  {"x0": 120.0, "x1": 220.0, "text": "February 20, 2023", "struck": False}]})
    res = ct.parse_document(pages)
    assert all("CART" not in t["speaker"] for t in res["turns"])
    assert all("CART" not in t["text"] for t in res["turns"])


# ---- round 9 (T-263): company proof tiers, short-turn and first-name repairs ---

def test_round9_host_broker_fragment_is_never_the_company():
    h = _header_of([
        '"KPR Mill Limited Q3 FY2023',
        'Earnings Conference Call"',
        "February 07, 2023",
        "MODERATOR: MR. ABHISHEK NIGAM - BATLIVALA & KARANI",
        "SECURITIES INDIA PRIVATE LIMITED",
    ])
    assert h["company_printed"] == "KPR Mill Limited"
    h2 = _header_of([
        '"Suprajit Engineering Limited Q4 FY-24 Earnings',
        'Conference Call"',
        "MODERATOR: MR. X - DAM CAPITAL ADVISORS LIMITED",
        "& STOCK BROKERS LIMITED",
    ])
    assert h2["company_printed"] == "Suprajit Engineering Limited"


def test_round9_signoff_line_gives_the_printed_company():
    h = _header_of([
        "Dear Sir/Madam,",
        "For Aditya Birla Sun Life AMC Limited",
        '"Aditya Birla Sun Life Asset Management Q4 FY25',
        'Earnings Conference Call"',
    ])
    assert h["company_printed"] == "Aditya Birla Sun Life AMC Limited"
    h2 = _header_of([
        "For Kopran Limited",
        '"Kopran Limited',
        'Investors Meet on Scheme of Amalgamation"',
    ])
    assert h2["company_printed"] == "Kopran Limited"


def test_round9_two_unproved_candidates_leave_company_empty():
    h = _header_of([
        "ACME HOLDINGS LIMITED",
        "BETA INDUSTRIES LIMITED",
        "Q1 FY24 Earnings Conference Call",
    ])
    assert not h["company_printed"]


def test_round9_spaced_letter_rubbish_is_no_company():
    h = _header_of([
        '"Seamec Limited',
        "Q1 FY '26 Earnings Conference Call\"",
        "SEAMEC LIMITED C H O R L L",
    ])
    assert h["company_printed"] in ("Seamec Limited", "SEAMEC LIMITED")
    assert "C H O" not in (h["company_printed"] or "")


def test_round9_short_intervention_stays_a_speaker():
    # a short questioner turn (no "?") inside management answers is a speaker,
    # never a heading chunk: heading prose runs long
    pages = [
        "Acme Limited Q1 FY24 Earnings Conference Call\nJanuary 10, 2024\n"
        "MANAGEMENT: MR. ANIL KUMAR - CHIEF FINANCIAL OFFICER\n"
        "Moderator: Welcome. We now hand over to Mr. Anil Kumar for the presentation today.\n"
        "Anil Kumar: Revenue grew strongly this quarter across every segment we operate in, with demand resilient in both domestic and export markets through the period and margins improving sequentially.\n"
        "Roop: I know we have been asked a lot of questions around this,\n"
        "Zorblax:\n"
        "Our order book now stands at a record level and gives us visibility for the coming year across infrastructure and industrial projects in every region we serve.\n"
        "Anil Kumar: Let me answer that in detail with the numbers for this year across both segments of our business operations.\n",
    ]
    res = _parse_text_pages(pages)
    assert "Roop" in [t["speaker"] for t in res["turns"]]


def test_round9_unique_first_name_joins_non_moderator_participant():
    pages = [
        "Acme Limited Q4 FY26 Earnings Conference Call\nMay 7, 2026\n"
        "MANAGEMENT: MR. SANDEEP BARASIA - ED & CHIEF BUSINESS OFFICER\n"
        "Sahil Barua: Let me hand over to Sandeep to walk through the volume numbers in detail for the quarter.\n"
        "Sandeep: If I can add, volumes grew across every segment this quarter with demand resilient in both domestic and export markets.\n",
    ]
    res = _parse_text_pages(pages)
    san = [t for t in res["turns"] if t["speaker"] == "Sandeep"]
    assert san and all(t["role"] == "management" for t in san)


# ---- round 9 additions A-E (check40b) ------------------------------------------

def test_round9_unreadable_text_layer_is_quarantined():
    gib = ("ThaQk \\RX. The Qe[W TXeVWiRQ iV fURP Whe liQe Rf AUQab MiWUa fURP CUediW SXiVVe. "
           "PleaVe gR ahead. VR, ZhaW Ze aUe dRiQg iV Ze aUe SiYRWiQg Whe bXViQeVV agaiQ. ")
    pages = []
    for _ in range(6):
        pages.append("Acme Limited Q1 FY24 Earnings Conference Call\n"
                     "Moderator: " + gib * 3 + "\n"
                     "Anil Kumar: " + gib * 3 + "\n")
    res = _parse_text_pages(pages)
    assert res["status"] == "unreadable_text"
    assert "function-word share" in res["status_reason"]
    assert res["turns"] and all(not t["speaker_sure"] for t in res["turns"])


def test_round9_speech_rest_header_line_is_a_turn_not_participants():
    pages = [
        "Acme Limited Q1 FY24 Earnings Conference Call\nJanuary 10, 2024\n"
        "Moderator: Welcome everyone to the call. The first question comes from the line of Neha.\n"
        "Neha: What is the outlook for volumes in the coming quarters here?\n"
        "Management: Mr. Bansal, its early days, but we are optimistic, and as we move forward things should look better.\n"
        "Neha: Thank you for that clarification on the volume outlook.\n",
    ]
    res = _parse_text_pages(pages)
    mgmt = [t for t in res["turns"] if "early days" in t["text"]]
    assert mgmt and mgmt[0]["speaker"] == "Management"
    assert all("early days" not in l["text"] for l in res["leftovers"])


def test_round9_quarter_never_from_an_answer_and_conflicts_empty():
    pages = ct.pages_from_text([
        "Acme Limited\nEarnings Conference Call\nJanuary 10, 2024\n",
        "Anil Kumar: Revenue in Q4 FY24 was strong across every segment we operate in today.\n",
    ])
    assert ct.extract_header(pages, 2)["quarter_printed"] is None
    # Q3 and its 9-month form are one quarter: take the complete printed form
    h = _header_of([
        "Acme Limited Q3 Earnings Conference Call",
        "9-Month FY 26 results presented to investors today",
    ])
    assert h["quarter_printed"] == "9-Month FY 26"
    # two different quarters printed on title/cover: empty, never a guess
    h2 = _header_of([
        "Acme Limited Q3 FY26 Earnings Conference Call",
        "Q4 FY26 update deck enclosed for investors",
    ])
    assert h2["quarter_printed"] is None


def test_round9_letter_date_is_not_the_call_date():
    pages = ct.pages_from_text([
        "Date: August 18, 2023\nDear Sir/Madam,\nSub: Transcript of the Earnings Call\nFor PB Fintech Limited\n",
        "PB FINTECH LIMITED\nQ1 FY2023-24\nEarnings Call\nAugust 08, 2023\n",
    ])
    h = ct.extract_header(pages, 2)
    assert h["call_date_iso"] == "2023-08-08"
    assert h["quarter_printed"] == "Q1 FY2023-24"


def test_round9_spelling_variants_stay_printed():
    pages = [
        "Acme Limited Q1 FY24 Earnings Conference Call\nJanuary 10, 2024\n"
        "MANAGEMENT: MR. MEHAR SINGH - MANAGING DIRECTOR\n"
        "Moderator: Welcome. We hand over to Mr. Mehar Singh for the presentation today.\n"
        "Mehar Singh: Revenue grew strongly this quarter across every segment we operate in today.\n"
        "Singh: Volumes also grew during the quarter with demand resilient in domestic markets.\n"
        "Bhaskar Kanrar: What is the outlook for margins next year across your businesses?\n"
        "Bhaskar Kanrat: And could you also comment on capital expenditure plans for next year?\n"
        "Mehar Singh: Margins should improve gradually as volumes normalise over coming quarters.\n",
    ]
    res = _parse_text_pages(pages)
    speakers = {t["speaker"] for t in res["turns"]}
    assert {"Singh", "Mehar Singh", "Bhaskar Kanrar", "Bhaskar Kanrat"} <= speakers
    short = next(t for t in res["turns"] if t["speaker"] == "Singh")
    assert short["speaker_hint"] == "MR. MEHAR SINGH"
    assert "management roster" in short["speaker_hint_reason"]


def test_round9_headings_and_logo_junk_are_no_speakers():
    pages = [
        "Acme Limited Q1 FY24 Earnings Conference Call\nJanuary 10, 2024\n"
        "E&OE: This transcript is edited for factual errors and omissions in the recording.\n"
        "MANAGEMENT: MR. ANIL KUMAR - CHIEF FINANCIAL OFFICER\n"
        "Moderator: Welcome. We now hand over to Mr. Anil Kumar for the presentation today.\n"
        "Anil Kumar: Revenue grew strongly this quarter across every segment we operate in, with demand resilient in both domestic and export markets through the period.\n"
        "Agri Schemes: Entering strategic partnership with self-help groups to expand our agricultural lending portfolio while contributing to rural financial inclusion across regions.\n"
        "Disbursements: Disbursements in the quarter stood at a record level, up strongly year on year with the retail book growing across rural and urban businesses in every region we serve.\n"
        "Anil Kumar: Margins should improve gradually as volumes normalise over coming quarters in our businesses.\n",
    ]
    res = _parse_text_pages(pages)
    speakers = [t["speaker"] for t in res["turns"]]
    assert "E&OE" not in speakers and "Agri Schemes" not in speakers and "Disbursements" not in speakers
    anil = [t["text"] for t in res["turns"] if t["speaker"] == "Anil Kumar"]
    assert any("strategic partnership" in x and "record level" in x for x in anil)


def test_round9_garbled_logo_column_is_no_speaker():
    pages = ct.pages_from_text([
        "Moderator: Welcome to the call today.\nAnil Kumar: Revenue grew strongly this quarter across every segment.\n"
        "Anil Kumar: Margins improved sequentially through the period across our businesses.\nModerator: Next question please."] * 3)
    for page in pages:
        page.insert(0, {"pno": page[0]["pno"], "text": "Firational 51 [E) ApFACTORS PR",
                        "struck": False, "struck_parts": [], "y0": 10.0, "x0": 0.0, "x1": 220.0,
                        "cells": [{"x0": 0.0, "x1": 80.0, "text": "Firational", "struck": False},
                                  {"x0": 120.0, "x1": 220.0, "text": "51 [E) ApFACTORS PR", "struck": False}]})
    res = ct.parse_document(pages)
    assert all(t["speaker"] != "Firational" for t in res["turns"])
    assert all("Firational" not in t["text"] for t in res["turns"])


# --- round 10 -------------------------------------------------------------------------------
def _r10_row(pno, y, *cells):
    cs = [{"x0": float(x), "x1": float(x) + 6 * len(t), "text": t, "struck": False} for x, t in cells]
    return {"pno": pno, "text": " ".join(t for _, t in cells), "struck": False, "struck_parts": [],
            "y0": float(y), "x0": cs[0]["x0"], "x1": cs[-1]["x1"], "cells": cs, "bold": False}


def test_round10_stacked_label_is_one_speaker_and_speech_is_not_cut():
    first = "Good afternoon to all the investors. On behalf of the company, I"
    page = [_r10_row(1, 140, (60, "Ramesh"), (135, first)),
            _r10_row(1, 153, (60, "Kumar"), (135, "extend a very warm welcome to everyone joining this call today")),
            _r10_row(1, 166, (60, "Singh"), (135, "and we shall now begin with the quarterly results for you.")),
            _r10_row(1, 200, (60, "Moderator:"), (135, "Thank you. We will now take the first question from the line.")),
            _r10_row(1, 230, (60, "Gopal Das:"), (135, "What is the order book at present for the company, please?"))]
    turns = ct.parse_document([page])["turns"]
    assert turns[0]["speaker"] == "Ramesh Kumar Singh"
    assert "On behalf of the company, I extend a very warm welcome" in turns[0]["text"]
    assert "Kumar" not in turns[0]["text"]


def test_round10_logo_at_page_top_is_no_speaker():
    pages = []
    for pno in (1, 2):
        pages.append([_r10_row(pno, 24, (75, "CA CIT-E")),
                      _r10_row(pno, 58, (395, "Acme Builders Limited")),
                      _r10_row(pno, 95, (75, "Moderator:"), (182, "We will now take the next question from the line.")),
                      _r10_row(pno, 120, (75, "Ravi Shah:"), (182, "How much of the order book is not started yet, sir?")),
                      _r10_row(pno, 140, (75, "Rohit Katyal:"), (182, "Work has started on all projects except one of them."))])
    result = ct.parse_document(pages)
    assert "CA CIT-E" not in {t["speaker"] for t in result["turns"]}
    assert not any("Acme Builders" in t["text"] for t in result["turns"])


def test_round10_heading_in_speech_column_is_no_speaker():
    page = [_r10_row(1, 100, (72, "Moderator:"), (180, "Welcome to the call. Over to Mr. Girish Kousgi, sir.")),
            _r10_row(1, 130, (72, "Girish Kousgi:"), (180, "Good evening. The book has grown well this quarter.")),
            _r10_row(1, 160, (180, "Loan Book:")),
            _r10_row(1, 180, (180, "On the loan book, we have grown by ten per cent over last year.")),
            _r10_row(1, 210, (72, "Moderator:"), (180, "We will now take the first question from the line of Renish.")),
            _r10_row(1, 240, (72, "Renish:"), (180, "What is the outstanding book as of March, please?"))]
    turns = ct.parse_document([page])["turns"]
    assert "Loan Book" not in {t["speaker"] for t in turns}
    assert "grown by ten per cent" in turns[1]["text"]


def test_round10_misread_moderator_and_self_introduction():
    pages = ct.pages_from_text(["Moderato: Thank you. The next question is from the line of Asha Rao.\n"
                                "Asha Rao: How are margins this quarter?\n"
                                "Vijay Das: Thank you, Asha. I'm Vijay Das: from the treasury side, margins held."])
    turns = ct.parse_document(pages)["turns"]
    assert [t["speaker"] for t in turns] == ["Moderato", "Asha Rao", "Vijay Das"]
    assert turns[0]["role"] == "moderator"


@pytest.mark.parametrize("title,speech,expected", [
    ("Q1 FY24 Earnings Conference Call", "Margins rose against Q1 FY23 levels.", "Q1 FY24"),
    ("2Q & 1HFY'26 Earnings Conference Call", "Revenue for Q2 FY26 and Q1 FY26 was firm.", "2Q & 1HFY'26"),
    ("Acme Q3 FV24 Earnings Conference Call", "I welcome you all to the 3Q FY24 earnings call. Q3FY23 was weak.", "3Q FY24"),
    ("Q2 CY '25 Earnings Conference Call", "Orders were steady.", "Q2 CY '25"),
    ("Earnings Conference Call", "Welcome to the earnings call for our Q4 FY24. Q4 FY23 was weaker.", "Q4 FY24"),
    ("Q1 FY24 and Q2 FY24 Earnings Conference Call", "Orders were steady.", None),
])
def test_round10_quarter_from_title_or_call_name(title, speech, expected):
    pages = ct.pages_from_text(["Ref: ACME/Q9/2024\nAcme Industries Limited\n" + title +
                                "\nModerator: Good day and welcome. " + speech])
    assert ct.extract_header(pages, 1)["quarter_printed"] == expected


@pytest.mark.parametrize("title,signed", [
    ("INOX India Limited", "INOX India Limit"),
    ("SBI Cards and Payment Services Limited", "SDI Cards and Payment Services Limited"),
])
def test_round10_title_name_outranks_a_broken_signature(title, signed):
    pages = ct.pages_from_text(["Dear Sir,\nThanking you\nYours faithfully,\nFor " + signed,
                                '"' + title + '\nQ4 FY25 Earnings Conference Call"\n' + title +
                                "\nModerator: Good day and welcome to the call."])
    assert ct.extract_header(pages, 2)["company_printed"] == title


def test_round10_signature_keeps_the_plural_the_title_drops():
    pages = ct.pages_from_text(["Dear Sir,\nThanking you\nYours faithfully,\nFor Acme Cements Limited",
                                '"Acme Cement Limited\nQ3 FY23 Earnings Conference Call"\nModerator: Acme Cement Limited.'])
    assert ct.extract_header(pages, 2)["company_printed"] == "Acme Cements Limited"


# --- round 11 -------------------------------------------------------------------------------
def _turns(text):
    return ct.parse_document(ct.pages_from_text([text] if isinstance(text, str) else text))["turns"]


def test_round11_single_name_analyst_line_is_a_label():
    turns = _turns(["Anand Dama (Host - Emkay Global)\nNext question we will take from Ashlesh.\nAshlesh, Analyst\n"
                    "Sorry I am done. No more questions from my side, thanks.\nAnand Dama (Host - Emkay Global)\n"
                    "Next question we take from Rakesh.\nRakesh, Analyst\nThanks for the opportunity, what is the margin?\n"])
    assert [t["speaker"] for t in turns][:4] == ["Anand Dama", "Ashlesh", "Anand Dama", "Rakesh"]


def test_round11_copyright_footer_does_not_join_speakers():
    turns = _turns("Ravi Shah: We have done the ground work for the new plant.\n"
                   "(c)2023 AlphaStreet. All rights reserved. Republication of content is prohibited by\n"
                   "Rohit Ohri: Okay. We will wait for the official announcement and all the best.\n"
                   "Ravi Shah: Thank you so much for joining.")
    assert [t["speaker"] for t in turns] == ["Ravi Shah", "Rohit Ohri", "Ravi Shah"]
    # A single notice is unproved. Repeated notices at the same
    # position can be removed, without joining the two speakers.
    assert "rights reserved" in turns[0]["text"] and not turns[0]["speaker_sure"]
    pages = [f"Ravi Shah: Our margin is {n}%.\n"
             "(c)2023 AlphaStreet. All rights reserved. Republication of content is prohibited by\n"
             "Rohit Ohri: Thank you." for n in range(3)]
    repeated = _turns(pages)
    assert [t["speaker"] for t in repeated] == ["Ravi Shah", "Rohit Ohri"] * 3
    assert all("rights reserved" not in t["text"] for t in repeated)


def test_round11_first_name_keeps_the_firm_it_was_introduced_with():
    turns = _turns("Moderator: The next question is from the line of Chirag from New Asset Management.\n"
                   "Chirag: How much is the cost of production for the coil?\n"
                   "Vijay Das: It is about thirty dollars for us.\n"
                   "Moderator: The next question is from the line of Chirag Singhal from First Water Fund.\n"
                   "Chirag Singhal: What is the asset turn for the plant?\n")
    assert turns[1]["speaker"] == "Chirag"
    assert turns[4]["speaker"] == "Chirag Singhal"


def test_round11_roster_and_self_handover_are_no_turns():
    turns = _turns("MANAGEMENT: Gavin Desa - CDR India Sreekanth Reddy - Joint Managing Director\n"
                   "ANALYSTS: Shravan Shah Rajesh Ravi Janvi Mundra\n"
                   "Vibha Jain: Good morning and welcome. I hand over the call to Mr. Gavin Desa.\n"
                   "Gavin Desa: Thank you, Vibha. We will begin the discussion.\n")
    assert [t["speaker"] for t in turns] == ["Vibha Jain", "Gavin Desa"]


@pytest.mark.parametrize("text,reason", [
    ("Ravi Shah: We grew well this year.\nCEO\nThat is all from the side of the company.", "role line"),
    ("Ravi Shah: We grew well this year and the\nAsha Rao: order book is full.", "ends mid-sentence"),
])
def test_round11_unproved_turn_is_unsure_and_keeps_its_text(text, reason):
    turns = _turns(text + "\nAsha Rao: Thank you all.\nRavi Shah: Thank you.")
    assert turns[0]["speaker_sure"] == 0 and reason in turns[0]["speaker_reason"]
    assert turns[0]["text"].startswith("We grew well")


@pytest.mark.parametrize("title,speech,expected", [
    ("Q1 FY'25-'26 Earnings Conference Call", "Welcome.", "Q1 FY'25-'26"),
    ("Q1, Q2 and H1 FY27 Earnings Conference Call", "Welcome.", "Q1, Q2 and H1 FY27"),
    ("Q3 & 9 Months FY '25 Earnings Conference Call", "Welcome.", "Q3 & 9 Months FY '25"),
    ("Second Quarter and Half Year FY2021", "Welcome to the Q2 FY2022 earnings call.", None),
])
def test_round11_quarter_kept_whole_or_empty_when_contradicted(title, speech, expected):
    pages = ct.pages_from_text(["Acme Industries Limited\n" + title + "\nModerator: " + speech])
    assert ct.extract_header(pages, 1)["quarter_printed"] == expected


def test_round11_company_with_dotted_initials_before_a_hyphen():
    pages = ct.pages_from_text(['"E.I.D.- Parry (India) Limited\nQ1 FY26 Earnings Conference Call"'])
    assert ct.extract_header(pages, 1)["company_printed"] == "E.I.D.- Parry (India) Limited"


def test_round11_stale_subtitle_is_empty_though_it_names_the_call_itself():
    pages = ct.pages_from_text(["Acme Industries Limited\nSecond Quarter and Half Year FY2021\n"
                                "Earnings Conference Call\n"
                                "Moderator: Welcome to the Q2 FY2022 earnings conference call.\n"
                                "Ravi Shah: Thank you for joining our Q2 FY2022 earnings call."])
    assert ct.extract_header(pages, 1)["quarter_printed"] is None


def test_round11_quarter_from_remarks_with_the_before_half_year():
    pages = ct.pages_from_text(["Acme Industries Limited\nEarnings Call for period ended 30th September 2021\n"
                                "Ravi Shah: These are results for the quarter and the half year ended September 2021."])
    assert ct.extract_header(pages, 1)["quarter_printed"] == "quarter and the half year ended September 2021"

def test_round12_printed_identity_and_questioner():
    turns = _turns("Moderator: Our next question is from the line of Riya from Alpha Capital.\n"
                   "Riya: What is the outlook for next year?\n"
                   "Management: We see solid growth next year.\n"
                   "Riya Patel: We are also increasing production.")
    assert turns[1]["speaker"] == "Riya"
    assert turns[1]["role"] == "analyst"
    assert not turns[1]["speaker_hint"]


def test_round12_repeated_invitations_are_dialogue():
    pages = [f"Moderator: The next question is from investor number {i}.\nPlease go ahead.\n"
             "Analyst: How are volumes?\nManagement: They are up." for i in range(4)]
    assert sum(t["text"].count("Please go ahead.") for t in _parse_text_pages(pages)["turns"]) == 4


def test_round12_wrapped_dash_labels_and_welcome():
    turns = _turns("- Moderator\n- Good morning and welcome to the call.\n"
                   "- Mr. Hari Patel - Executive Director and Chief Financial Officer, Example Industries\n"
                   "Limited\n- Sales rose by twenty percent.\n"
                   "- Ms. Anu Shah - ABC Securities\n- What about volumes?\n"
                   "- Mr. Hari Patel - Executive Director and Chief Financial Officer, Example Industries\n"
                   "Limited\n- Volumes were flat.")
    assert [t["speaker"] for t in turns] == ["Moderator", "Mr. Hari Patel", "Ms. Anu Shah", "Mr. Hari Patel"]
    assert turns[1]["printed_label"].endswith("Limited")
    assert turns[1]["role"] == "management"


def test_round12_interruption_uses_document_columns():
    pages = ct.pages_from_text(["Sita Shah: Welcome to the conference.\nAmit Roy: What is demand like?\n"
                                "Unidentified Analyst: [Technical Difficulty] [1:23:45].\n"
                                "Sita Shah: We expect steady demand."])
    for row in pages[0]:
        label, speech = row["text"].split(": ", 1)
        row.update(bold=True, cells=[dict(text=label+":", x0=10), dict(text=speech, x0=170)])
    turns = ct.parse_document(pages)["turns"]
    assert turns[2]["speaker"] == "Unidentified Analyst"
    assert turns[2]["role"] == "analyst"
    assert "[1:23:45]" in turns[2]["text"]


def test_round12_role_cue_needs_a_name():
    turns = _turns("Moderator: The next question is from the line of Ashok Jain from Capital.\n"
                   "Ashok Jain: I have a question from a longer term point of view.\n"
                   "Asha Patel: Demand has grown.")
    assert turns[2]["role"] != "analyst"


def test_round12_hints_in_store(tmp_path):
    pdf = pytest.importorskip("pymupdf")
    path = tmp_path / "transcript.pdf"
    with pdf.open() as doc:
        doc.new_page().insert_text((40, 60), "Example Limited\nMANAGEMENT: MR. MEHAR SINGH - MANAGING DIRECTOR\n"
                                   "Moderator: Please begin.\nMehar Singh: Welcome to our call.\n"
                                   "Singh: Revenue increased significantly.")
        doc.save(path)
    db = str(tmp_path / "calls.db")
    assert ct.build_store([{"path": str(path)}], db)["added"]
    match = ct.lookup(db, words="significantly")["rows"][0]
    assert match["speaker"] == "Singh" and match["printed_label"] == "Singh:"
    assert match["speaker_hint"] == "MR. MEHAR SINGH" and match["speaker_hint_reason"]


def test_round12_long_label_can_push_speech_to_next_tab():
    pages = ct.pages_from_text(["Sita Shah: Welcome to the conference.\nAmit Roy: What is demand like?\n"
                                "Unidentified Analyst: Any update?\nSita Shah: Volumes grew.\n"
                                "Unidentified Analyst: [Technical Difficulty] [1:27:35] and prices?"])
    for i, row in enumerate(pages[0]):
        label, speech = row["text"].split(": ", 1)
        row.update(bold=True, font="Body-Bold",
                   cells=[dict(text=label+":", x0=10), dict(text=speech, x0=190 if i == 4 else 170)])
    turns = ct.parse_document(pages)["turns"]
    assert turns[-1]["speaker"] == "Unidentified Analyst"
    assert turns[-1]["text"].endswith("and prices?")


def test_round12_moderators_roster_before_dialogue():
    turns = _turns(["Example Limited Q2 FY24 Conference Call\n"
                    "MODERATORS: MR. JOHN DOE - EXAMPLE SECURITIES",
                    "Moderator: Welcome to the conference.\nRavi Roy: Thank you."])
    assert [t["speaker"] for t in turns] == ["Moderator", "Ravi Roy"]


def test_round13_joint_label_stays_joint():
    turns = _turns("Moderator: Welcome to the call.\nAnita Shah: What about costs?\n"
                   "Maya Roy and Ravi Das:\nThey fell.\nAnita Shah: And sales?\n"
                   "Maya Roy and Ravi Das: They rose.")
    assert [t["speaker"] for t in turns[2::2]] == ["Maya Roy and Ravi Das"] * 2
    assert all(not t["speaker_sure"] for t in turns[2::2])


def test_round13_missed_labels_in_multiple_turns_taint_call():
    turns = _turns("Moderator: Welcome.\nManagement: Thank you.\nAnalyst: How are sales?\n"
                   "Mr X / Ms Y:\nVery strong.\nAnalyst: And costs?\nMr X / Ms Y:\nStable.")
    assert all(not t["speaker_sure"] and "layout" in t["speaker_reason"] for t in turns)


def test_round13_event_words_outside_company():
    result = _parse_text_pages(["Acme Limited Institutional Investors Meet\nMay 12, 2024"])
    assert result["header"]["company_printed"] == "Acme Limited"


def test_round13_running_footer_changes_counter():
    result = _parse_text_pages([f"Moderator: Welcome to question {i}.\nAnita Shah: What about sales?\n"
                                f"Acme Q1 FY24 Earnings Call - {i} - 01/02/2024" for i in range(1, 5)])
    assert all("Earnings Call" not in t["text"] for t in result["turns"])


def test_round13_queue_heading_belongs_to_following_label():
    pages = ct.pages_from_text(["Management: Our debt has fallen.\nMaya Shah from Example Capital\n"
                               "Maya Shah: How much did it fall?\nManagement: Five percent."])
    pages[0][1]["bold"] = True
    turns = ct.parse_document(pages)["turns"]
    assert turns[0]["text"] == "Our debt has fallen."
    assert turns[1]["printed_label"] == "Maya Shah from Example Capital Maya Shah:"
    assert turns[1]["role"] == "analyst"


def test_round13_opening_remarks_do_not_belong_to_host():
    turns = _turns("Moderator: Over to Mr. Patel.\nMr. Patel's opening remarks\n"
                   "Good morning, everyone. Our sales grew.\nModerator: Thank you.")
    assert turns[1]["speaker"] == "Mr. Patel"
    assert turns[1]["text"].startswith("Good morning")


def test_round13_rejected_labels_varying_height():
    turns = _turns("Moderator: Welcome.\nManagement: Good day.")
    rows = [dict(text="- Ms. Mira Desai - Chief Financial Officer", y0=y) for y in (100, 200, 350)]
    ct._doubt(turns, rows, {id(r): ("page_header_footer", None) for r in rows}, [])
    assert all("varying heights" in t["speaker_reason"] for t in turns)


def test_round14_date_rejects_speech_and_period_end():
    h = _header_of(["Acme Limited Earnings Call Transcript", "Moderator: Welcome to the call.",
                    "We discuss the quarter ending 30 June 2024.",
                    "Accounting standards changed on April 1, 2016."])
    assert h["call_date_iso"] is None and h["call_date_reason"]


def test_round14_event_date_before_header():
    pages = ct.pages_from_text(["Acme Limited Conference Call\nEvent Date: November 7, 2016",
                                "Acme Limited\nNovember 7, 2016\nModerator: Ladies and gentlemen, welcome.\n"
                                "Management: Our accounting basis changed April 1, 2016."])
    assert ct.extract_header(pages, 2)["call_date_iso"] == "2016-11-07"


@pytest.mark.parametrize("filed,valid", [("2024-08-09", False), ("2024-08-10", True),
                                          ("2024-09-24", True), ("2024-09-25", False)])
def test_round14_filing_window(filed, valid):
    pages = ct.pages_from_text(["Acme Limited Earnings Conference Call\nAugust 10, 2024"])
    h = ct.extract_header(pages, 1, known_at=filed + "T18:30:00+05:30")
    assert h["call_date_iso"] == ("2024-08-10" if valid else None)
    if not valid:
        assert not h["call_date_printed"] and "filing" in h["call_date_reason"]


def test_round14_glued_answer_is_only_doubtful():
    turns = _turns("Moderator: Welcome.\nAnalyst: Did demand rise?Mira Rao:\nYes, it did.\n"
                   "Mira Rao: Our capacity also grew.")
    assert len(turns) == 3 and "glued" in turns[1]["speaker_reason"]


def test_round14_numbered_footer_with_suffix():
    pages = [f"Moderator: Welcome to question {n}.\nAnalyst: What is revenue?\n"
             f"{n} | P a g e Q1 FY2024 Earnings Call Transcript" for n in range(1, 5)]
    assert all("Transcript" not in t["text"] for t in _turns(pages))


def test_round14_parent_and_signature_cannot_replace_title():
    pages = ct.pages_from_text(["Dear Sir,\nFor Alpha LIMI\nJANE DOE",
                                "Alpha Limited\nFY26 Earnings Conference Call\nJune 29, 2026\n"
                                "MANAGEMENT: MR. JOHN DOE - DIRECTOR - PARENT MEDIA INC.\n"
                                "MR. DEEPAK SHAH - FOUNDER - PARENT MEDIA INC."])
    assert ct.extract_header(pages, 2)["company_printed"] == "Alpha Limited"


def test_round14_quarter_requires_matching_opening():
    lines = ["Acme Conference Call", "Moderator: Welcome. We discuss the third quarter FY19 earnings.",
             "Anita: Here are our results for Q3 FY19."]
    assert _header_of(lines)["quarter_printed"] == "Q3 FY19"


def test_round14_held_date_is_distinct_from_letter():
    pages = ct.pages_from_text(["Date: August 2, 2024\nDear Sir,\nTranscript of the Earnings Call\n"
                                "held on July 26, 2024 for the quarter ended June 30, 2024.",
                                "Acme Limited Earnings Call Transcript\nModerator: Welcome."])
    assert ct.extract_header(pages, 2)["call_date_iso"] == "2024-07-26"


def test_round15_meeting_held_on_date():
    h = _header_of(["Acme Limited",
                    "Sub: Intimation of submission of the transcript of the Analyst/ Investor",
                    "meeting held on 18th July 2025. Pursuant to Regulation 46"])
    assert h["call_date_iso"] == "2025-07-18"


def test_round15_long_held_on_date():
    h = _header_of(["Acme Limited",
                    "we wish to inform you that a Conference Call for the analysts and",
                    "investors to discuss the financial and operational performance of the Company for Q1 FY 24 was",
                    "held on August 11, 2023."])
    assert h["call_date_iso"] == "2023-08-11"


def test_round15_conf_call_on_weekday_date():
    h = _header_of(["Acme Limited",
                    "The Company had organized a conference call for the Analysts and Investors on Friday, February 14, 2020",
                    "at 1:00 P.M. to discuss the financial results for the quarter ended December 31, 2019."])
    assert h["call_date_iso"] == "2020-02-14"


def test_round15_meeting_on_weekday_date_matching():
    h = _header_of(["Acme Limited",
                    "Investor/Analyst Meeting on Friday, 14th August, 2026, please find enclosed"])
    assert h["call_date_iso"] == "2026-08-14"


def test_round15_weekday_mismatch_leaves_date_empty():
    h = _header_of(["Acme Limited",
                    "in continuation of our earlier intimation regarding the",
                    "Investor/Analyst Meeting on Friday, 14th August, 2025, please find enclosed"])
    assert h["call_date_iso"] is None and h["call_date_printed"] is None
    assert "weekday" in h["call_date_reason"]


def test_round15_title_page_weekday_date_line():
    h = _header_of(["Q1 FY24 Earnings Webinar",
                    "MR. ONE, MD",
                    "MR. TWO, ED AND COO",
                    "MR. THREE, CFO",
                    "MR. FOUR - HEAD, INSTITUTIONAL EQUITIES",
                    "MONDAY, AUGUST 7, 2023"])
    assert h["call_date_iso"] == "2023-08-07"


def test_round15_repeated_missed_labels_keep_dialogue_unsure():
    pages = [f"Moderator: Welcome to the call number {i}.\n"
             "Analyst: How were volumes?\nMr X / Ms Y:\n"
             + "We grew sales this year and we are increasing output. " * 10 +
             "\nManagement: We will give an update next quarter." for i in range(7)]
    res = _parse_text_pages(["\n".join(pages)])
    assert res["status"] == "ok"
    assert all(not t["speaker_sure"] and "layout:" in t["speaker_reason"] for t in res["turns"])


def test_round15_recurring_dash_dialogue():
    pages = [f"Acme Limited Earnings Call\nAsha roy- What is the outlook for segment {i}?\n"
             "Rahul das- " + "We are increasing sales and we have a clear plan for this year. " * 10
             for i in range(6)]
    res = _parse_text_pages(pages)
    assert res["status"] == "ok"
    assert [t["speaker"] for t in res["turns"]] == ["Asha roy", "Rahul das"] * 6
    assert all(not t["speaker_sure"] for t in res["turns"])


def test_round15_unpunctuated_dialogue_and_link_guard():
    speech = "we are seeing growth in the market and we have a plan for the year " * 30
    text = ("Moderator: Welcome to the call\nAnalyst: What are the prospects? Please explain\n"
            "Management: " + speech + "\nAnalyst: What about demand? Please explain\nManagement: " + speech)
    result = _parse_text_pages([text])
    assert result["status"] == "ok"
    assert all(not t["speaker_sure"] for t in result["turns"])
    notice = text.replace("Welcome to the call", "https://example.org/presentation")
    assert _parse_text_pages([notice])["status"] == "unsplittable"


def test_round15_one_question_block_is_not_an_exchange():
    speech = "we are seeing growth in the market and we have a plan for the year " * 30
    text = ("Moderator: Welcome to the call\nAnalyst: What are the prospects? Please explain\n"
            "Management: " + speech + "\nModerator: Thank you for joining\nManagement: " + speech)
    result = _parse_text_pages([text])
    assert result["status_reason"] == "no supported dialogue"


def test_round16_cover_held_date_beats_board_meeting_on():
    pages = ct.pages_from_text([
        "Acme Limited\nDear Sirs, the transcript of the earnings call held on February 20, 2024 is enclosed.",
        "Acme Limited Earnings Conference Call Transcript\n"
        "We had our board meeting on February 12, 2024."])
    assert ct.extract_header(pages, 2)["call_date_iso"] == "2024-02-20"


def test_round16_balance_sheet_date_not_taken():
    pages = ct.pages_from_text([
        "Date: Friday, 21st October, 2022\nDear Sir,\nAcme Limited",
        "Acme Limited Earnings Conference Call Transcript\nModerator: Welcome.",
        "Management: Thank you all for joining us today.",
        "Earnings Conference Call Transcript\n"
        "gross debt stood at Rs.162.8 Crores on September 30, 2022 and gross debt was Rs.176 Crores."])
    assert ct.extract_header(pages, 4)["call_date_iso"] is None


@pytest.mark.parametrize("line", [
    "Outcome of Board Meeting held on July 25, 2025",
    "We will host an Investor Day meeting on 5th August 2025",
    "At its meeting the Board fixed the record date on 1st August 2025",
    "dividend approved by members at the meeting on 1st August 2025",
    "A call option was organised 3rd July 2025",
])
def test_round16_board_record_future_and_option_dates_not_taken(line):
    pages = ct.pages_from_text([f"Acme Limited\n{line}\nTranscript of the earnings call enclosed herewith."])
    h = ct.extract_header(pages, 1, known_at="2025-08-10T18:30:00+05:30")
    assert h["call_date_iso"] is None


def test_round16_title_page_letter_day_without_weekday_not_taken():
    h = _header_of(["Q1 FY24 Investor Presentation",
                    "MR. ONE, MD",
                    "MR. TWO, ED AND COO",
                    "MR. THREE, CFO",
                    "MR. FOUR - HEAD, INSTITUTIONAL EQUITIES",
                    "January 17, 2023"])
    assert h["call_date_iso"] is None


def test_round16_call_after_board_meeting_date_not_taken():
    h = _header_of(["Acme Limited",
                    "the conference call conducted after the meeting of the Board on October 21, 2021"])
    assert h["call_date_iso"] is None
    h = _header_of(["Acme Limited",
                    "call conducted after the Board meeting on May 31, 2022"])
    assert h["call_date_iso"] is None


def test_round16_header_confirms_after_board_sentence():
    pages = ct.pages_from_text([
        "Acme Limited Earnings Conference Call Transcript\nOctober 14, 2020",
        "Moderator: Welcome.\nthe call was conducted after the Board meeting on October 13, 2020."])
    assert ct.extract_header(pages, 2)["call_date_iso"] == "2020-10-14"


def test_round16_shareholders_meeting_date_not_taken():
    h = _header_of(["Acme Limited",
                    "Subject: Intimation for transcript of NCLT Convened Meeting of Equity Shareholders",
                    "held on 14th July 2025 at 11:30 AM (IST)."])
    assert h["call_date_iso"] is None


def test_round17_board_meeting_held_on_three_lines_not_taken():
    h = _header_of(["Acme Limited",
                    "The meeting of the Board of Directors of the Company,",
                    "which considered the unaudited financial results",
                    "for the quarter, was held on 25th July, 2025."])
    assert h["call_date_iso"] is None


def test_round17_results_published_bare_on_not_taken():
    pages = ct.pages_from_text(["Acme Limited Earnings Call\n"
                                "Please refer to our earnings call intimation and the results published on 28th July, 2025.\n"
                                "Transcript of the earnings call is enclosed herewith."])
    h = ct.extract_header(pages, 1, known_at="2025-08-10T18:30:00+05:30")
    assert h["call_date_iso"] is None


def test_round17_next_call_scheduled_not_taken():
    pages = ct.pages_from_text(["Acme Limited Earnings Call\n"
                                "The next earnings call is scheduled on 8th August, 2025.\n"
                                "Transcript of the earnings call is enclosed herewith."])
    h = ct.extract_header(pages, 1, known_at="2025-08-10T18:30:00+05:30")
    assert h["call_date_iso"] is None


def test_round17_stood_at_figure_on_not_taken():
    pages = ct.pages_from_text(["Acme Limited Earnings Call\n"
                                "Net cash discussed on the call stood at 450 on 30th June, 2025.\n"
                                "Transcript of the earnings call is enclosed herewith."])
    h = ct.extract_header(pages, 1, known_at="2025-08-10T18:30:00+05:30")
    assert h["call_date_iso"] is None


def test_round17_egm_and_investor_day_and_plant_visit_not_taken():
    h = _header_of(["Acme Limited",
                    "The EGM conducted through video conference was held on 1st August, 2025."])
    assert h["call_date_iso"] is None
    h = _header_of(["Acme Limited",
                    "The AGM conducted through video conference was held on 1st August, 2025."])
    assert h["call_date_iso"] is None
    h = _header_of(["Acme Limited",
                    "presentation made at our Annual Investor Day",
                    "for institutional investors and analysts, being a",
                    "conference held on 5th July, 2025."])
    assert h["call_date_iso"] is None
    h = _header_of(["Acme Limited",
                    "Analysts' meet and plant visit held on 3rd July, 2025 at our Dahej facility."])
    assert h["call_date_iso"] is None


def test_round17_is_to_be_held_not_taken():
    pages = ct.pages_from_text(["Acme Limited\n"
                                "An earnings conference call to discuss results is to be held on 9th August, 2025.\n"
                                "Transcript of the earnings call is enclosed herewith."])
    h = ct.extract_header(pages, 1, known_at="2025-08-10T18:30:00+05:30")
    assert h["call_date_iso"] is None


def test_round17_wrong_weekday_rescued_by_second_printing():
    pages = ct.pages_from_text([
        "Dear Sir/Madam,\nthe transcript of the Analysts / Fund Managers Meet, held on\n"
        "Thursday, 20th May, 2025 at 4 p.m., for your information & records.",
        "Acme India Ltd - Analyst / Fund Managers Meeting on 20th May 2025\nModerator: Welcome."])
    assert ct.extract_header(pages, 2)["call_date_iso"] == "2025-05-20"


def test_round17_scheduled_call_letter_still_taken():
    h = _header_of(["Acme Limited",
                    "With reference to our Conference Call scheduled on November 22, 2022",
                    "intimated vide our letter dated November 18, 2022, please find enclosed",
                    "herewith the transcript of the said Conference Call."])
    assert h["call_date_iso"] == "2022-11-22"


def test_round16_virtual_meet_held_on_still_taken():
    h = _header_of(["Acme Limited",
                    "Sub: Transcript of the Investor / Analyst Meet - Valueportal Investor-Company Connect.",
                    "Dear Sir",
                    "2015, we enclose the transcript of the virtual meet held on January 21, 2026, regarding Investor"])
    assert h["call_date_iso"] == "2026-01-21"


# ---------------------------------------------------------------------------------------------
# Two-witness call dates: candidates, settlement rules (invented calls)
# ---------------------------------------------------------------------------------------------

def test_date_candidates_keep_all_classes_and_wrapped_dates():
    pages = ct.pages_from_text([
        "Acme Limited\nDate: April 22, 2024\n"
        "Sub: Transcript of the Earnings Conference Call held on April 20, 2024 for the quarter ended on 31st March\n"
        "2024.\nDear Sir,\nTranscript enclosed.",
        "Acme Limited\nQ1 FY25 Earnings Conference Call\nApril 20, 2024\n"
        "Moderator: Welcome to the call.\nManagement: Thank you.",
        "Acme Limited\nApril 20, 2024\nPage 2 of 3\n"
        "Moderator: Welcome.\nThe Board Meeting held on April 18, 2024 approved the results.",
    ])
    cands = ct.extract_date_candidates(pages)
    by = {}
    for c in cands:
        by.setdefault((c["date_iso"], c["cue_class"]), []).append(c)
    assert ("2024-04-22", "other event") in by           # letter date
    assert ("2024-04-20", "strong") in by                # earnings call held on
    assert ("2024-03-31", "other event") in by           # quarter ended (wrapped year)
    assert ("2024-04-20", "weak") in by                  # title / header
    assert ("2024-04-18", "other event") in by           # board meeting
    board = next(c for c in by[("2024-04-18", "other event")] if c["cue_subtype"] == "board meeting")
    assert board["page"] == 3 and "Board Meeting" in board["words"]
    assert all(c["page"] >= 1 and c["words"] and c["printed"] for c in cands)


def test_date_candidates_page_footer_and_later_page_header():
    def row(pno, y, text):
        return {"pno": pno, "text": text, "struck": False, "struck_parts": [], "y0": y,
                "x0": 0.0, "x1": 100.0, "cells": []}
    pages = [[row(1, 50, "Acme Limited"), row(1, 80, "Q1 FY25 Earnings Conference Call"),
              row(1, 780, "© 2024 Acme Limited - April 1, 2024")]]
    for p in range(2, 6):
        pages.append([row(p, 50, "Acme Limited"), row(p, 70, "April 20, 2024"),
                      row(p, 300, "Moderator: Welcome.")])
    cands = ct.extract_date_candidates(pages)
    footer = [c for c in cands if c["page"] == 1 and c["date_iso"] == "2024-04-01"]
    assert footer and footer[0]["cue_class"] == "other event" and footer[0]["cue_subtype"] == "page footer"
    header5 = [c for c in cands if c["page"] == 5 and c["date_iso"] == "2024-04-20"]
    assert header5 and header5[0]["cue_class"] == "weak" and header5[0]["cue_subtype"] == "header"


def _cand(iso, cls="strong", page=2, sub=None, words=None, printed=None):
    import datetime as _dt
    d = _dt.date.fromisoformat(iso)
    if printed is None:
        printed = d.strftime("%B ") + str(d.day) + ", " + str(d.year)
    if sub is None:
        sub = {"strong": "held on", "weak": "title"}.get(cls, "other date")
    if words is None:
        if cls == "strong":
            words = f"Acme Limited earnings conference call held on {printed}"
        elif cls == "weak":
            words = f"Acme Limited Q1 FY27 Earnings Conference Call {printed}"
        else:
            words = f"Acme Limited board meeting {printed}"
    return {"date_iso": iso, "printed": printed, "page": page, "cue_class": cls,
            "cue_subtype": sub, "words": words,
            "year": d.year, "month": d.month, "day": d.day}


def test_settle_rules_with_invented_candidates():
    import datetime as _dt
    today = _dt.date(2026, 12, 23)
    filing = {"filed_at": "2026-08-18 12:00", "sure": 1}
    # one possible day -> checked by filing, no 45-day window
    r = ct._settle_one([_cand("2026-08-13")], filing, today)
    assert r["call_date"] == "2026-08-13" and r["call_date_state"] == "checked by filing"
    r = ct._settle_one([_cand("2026-08-13", "weak")], filing, today)
    assert r["call_date"] == "2026-08-13" and r["call_date_state"] == "checked by filing"
    # same day title and held-on agree
    r = ct._settle_one([_cand("2026-08-13", "weak"), _cand("2026-08-13", "strong")],
                       filing, today)
    assert r["call_date"] == "2026-08-13" and r["call_date_state"] == "checked by filing"
    assert "agree on 2026-08-13" in r["call_date_reason"]
    # different possible title and held-on days -> not sure, show both
    r = ct._settle_one([_cand("2026-08-13", "weak"), _cand("2026-08-14", "strong")],
                       filing, today)
    assert r["call_date"] is None and r["call_date_state"] == "not sure"
    assert "show both" in r["call_date_reason"]
    assert "2026-08-13" in r["call_date_reason"] and "2026-08-14" in r["call_date_reason"]
    # two own-title days -> not sure, show both
    r = ct._settle_one([_cand("2026-08-13", "weak"), _cand("2026-08-14", "weak")], filing, today)
    assert r["call_date"] is None and r["call_date_state"] == "not sure"
    assert "2026-08-13" in r["call_date_reason"] and "2026-08-14" in r["call_date_reason"]
    # another transcript in the same filing: own title wins over running header
    r = ct._settle_one([
        _cand("2026-08-13", "weak", page=2),
        _cand("2026-08-14", "weak", page=3, sub="header",
              words="Acme Limited August 14, 2026")], filing, today)
    assert r["call_date"] == "2026-08-13" and r["call_date_state"] == "checked by filing"
    assert "running header ignored: 2026-08-14" in r["call_date_reason"]
    # impossible days: after filing, quarter end, before reported quarter end, weekday
    r = ct._settle_one([_cand("2026-08-19", "weak")], filing, today)
    assert r["call_date"] is None and r["call_date_state"] == "not sure"
    assert "after filing" in r["call_date_reason"]
    r = ct._settle_one([_cand("2026-06-30", "strong")], filing, today)
    assert r["call_date"] is None and r["call_date_state"] == "not sure"
    assert "quarter end" in r["call_date_reason"]
    r = ct._settle_one([_cand("2026-06-20", "weak")], filing, today,
                       doc={"quarter_printed": "Q1 FY27"})
    assert r["call_date"] is None and r["call_date_state"] == "not sure"
    assert "before reported quarter end 2026-06-30" in r["call_date_reason"]
    r = ct._settle_one([_cand("2026-08-13", "strong", printed="August 13, 2026",
                              words="Monday, August 13, 2026 held on")], filing, today)
    assert r["call_date"] is None and r["call_date_state"] == "not sure"
    assert "printed weekday mismatch" in r["call_date_reason"]
    # one impossible day leaves one possible day -> checked, reason says why
    r = ct._settle_one([_cand("2026-08-13"), _cand("2026-06-30", "weak")], filing, today)
    assert r["call_date"] == "2026-08-13" and r["call_date_state"] == "checked by filing"
    assert "excluded:" in r["call_date_reason"] and "quarter end" in r["call_date_reason"]
    # year rescue never uses another event's date
    r = ct._settle_one([_cand("2027-08-13", "weak"), _cand("2026-08-13", "other event")],
                       filing, today)
    assert r["call_date"] is None and r["call_date_state"] == "not sure"
    assert r["call_date_printed"] == "August 13, 2027"
    # a second printed title date with the right year is a possible date
    r = ct._settle_one([_cand("2027-08-13", "weak", page=2),
                        _cand("2026-08-13", "weak", page=3)], filing, today)
    assert r["call_date"] == "2026-08-13" and r["call_date_state"] == "checked by filing"
    # ties to letters/board/record/another call are not call dates
    for c, why in [
            (_cand("2026-08-13", "weak", words="our letters dated August 13, 2026"),
             "letter/reference date"),
            (_cand("2026-08-13", "strong", words="Board Meeting held on August 13, 2026"),
             "board/record date"),
            (_cand("2026-08-13", "strong", words="record date August 13, 2026"),
             "board/record date"),
            (_cand("2026-08-13", "strong",
                   words="another earnings call held on August 13, 2026"),
             "another call")]:
        r = ct._settle_one([c], filing, today)
        assert r["call_date"] is None and r["call_date_state"] == "unknown"
        assert why in r["call_date_reason"]
    # no filing time: one plain title date is printed only, not unknown
    r = ct._settle_one([_cand("2026-08-13", "weak")], None, today)
    assert r["call_date"] == "2026-08-13" and r["call_date_state"] == "printed only"
    assert "printed, not checked" in r["call_date_reason"]
    r = ct._settle_one([_cand("2026-08-13")], {"filed_at": "2026-08-18", "sure": 0}, today)
    assert r["call_date"] == "2026-08-13" and r["call_date_state"] == "printed only"
    r = ct._settle_one([_cand("2026-08-13", "weak"), _cand("2026-08-14", "strong")],
                       None, today)
    assert r["call_date"] is None and r["call_date_state"] == "not sure"
    assert "show both" in r["call_date_reason"]
    # only other-event dates or no candidates -> unknown
    r = ct._settle_one([_cand("2026-08-13", "other event")], filing, today)
    assert r["call_date"] is None and r["call_date_state"] == "unknown"
    r = ct._settle_one([], filing, today)
    assert r["call_date"] is None and r["call_date_state"] == "unknown"
    # old reader date is never dropped without a stated reason
    r = ct._settle_one([_cand("2026-08-13", "weak")], filing, today,
                       doc={"reader_date": "2026-08-01"})
    assert r["call_date"] == "2026-08-13" and r["call_date_state"] == "checked by filing"
    assert "old reader date 2026-08-01 not used: not among printed candidates" in r["call_date_reason"]


def _round3_turn(no, speaker, text, style="colon"):
    return {"turn_no": no, "speaker": speaker, "speaker_key": ct._name_key(speaker), "text": text,
            "label_style": style, "printed_label": speaker + ":",
            "role": "unknown", "role_source": "none", "role_proof": None,
            "speaker_sure": 1, "speaker_reason": None}


def _round3_row(pno, y, cells):
    cs = [{"x0": float(x0), "x1": float(x1), "text": text, "struck": False}
          for x0, x1, text in cells]
    return {"pno": pno, "text": " ".join(t for _, _, t in cells), "struck": False, "struck_parts": [],
            "y0": float(y), "x0": cs[0]["x0"], "x1": cs[-1]["x1"], "cells": cs, "bold": False}


def _port_bold_name_turns(before, name="Nikush"):
    pages = ct.pages_from_text([before + "\n" + name + "\n"
                                "How much revenue can we achieve next year?\nRaj Das: About the same."])
    pages[0][before.count("\n") + 1].update(bold=True)
    label = ct._heading_or_name_label(pages[0], before.count("\n") + 1)
    return label, ct.parse_document(pages)["turns"]


@pytest.mark.parametrize("handover", ["from Nikush.", "from Mr. Nikush.", "from the line of Nikush.",
                                      "from the line of Dr. Nikush.", "from Shri Nikush."])
def test_port_lone_bold_word_after_a_handover_is_a_speaker(handover):
    label, turns = _port_bold_name_turns("Moderator: We have the next question " + handover)
    assert label and label["name"] == "Nikush"
    assert [t["speaker"] for t in turns] == ["Moderator", "Nikush", "Raj Das"]


@pytest.mark.parametrize("handover", ["I will hand over to Nikush.", "I will pass the call to Nikush.",
                                      "Handing it over to Mr. Nikush."])
def test_port_to_a_name_needs_a_handover_verb(handover):
    label, turns = _port_bold_name_turns("Moderator: " + handover)
    assert label and label["name"] == "Nikush"
    assert [t["speaker"] for t in turns] == ["Moderator", "Nikush", "Raj Das"]


@pytest.mark.parametrize("before, name", [("Moderator: We have the next question about demand.", "Nikush"),
                                          ("Raj Das: Let me now turn to Refining.", "Refining"),
                                          ("Raj Das: Let us move over to Refining.", "Refining"),
                                          ("Raj Das: We are switching over to Refining.", "Refining")])
def test_port_lone_bold_word_without_a_handover_is_speech(before, name):
    label, turns = _port_bold_name_turns(before, name)
    assert label is None
    assert [t["speaker"] for t in turns] == [before.partition(":")[0], "Raj Das"]
    assert name + " How much revenue" in turns[0]["text"]


@pytest.mark.parametrize("header, line, next_line, expected, kept", [
    ("ANALYSTS:\nMr. Siddhartha Bera - Nomura\n", "Siddhartha Bera: Nomura",
     "What is the outlook for margins next year?", "Siddhartha Bera", False),
    ("", "Siddhartha Bera: Nomura", "India expects margins to expand. Is that realistic?",
     "Siddhartha Bera", True),
    ("ANALYSTS:\nMr. Siddhartha Bera - Jefferies\n", "Siddhartha Bera: Nomura",
     "India expects margins to expand. Is that realistic?", "Siddhartha Bera", True),
    ("ANALYSTS:\nMr. Siddhartha Bera - Nomura Securities\n", "Siddhartha Bera: Nomura",
     "India expects margins to expand. Is that realistic?", "Siddhartha Bera", True),
    ("ANALYSTS:\nMr. Siddhartha Bera - Nomura\n", "Siddhartha Bera: Nomura",
     "has cut its forecast twice. Why are you more optimistic?", "Siddhartha Bera", True),
    ("", "Medical Solutions: Sameer Lal", "Sameer Lal: Good afternoon everybody.", "Sameer Lal", False)])
def test_port_whole_bold_line_label(header, line, next_line, expected, kept):
    pages = ct.pages_from_text([header + "Moderator: Please go ahead.\n" + line + "\n" + next_line])
    pages[0][header.count("\n") + 1].update(bold=True)
    turns = ct.parse_document(pages)["turns"]
    assert [t["speaker"] for t in turns] == ["Moderator", expected]
    assert turns[1]["text"].startswith("Nomura") is kept
    if kept:
        assert turns[1]["speaker_sure"] == 0
        assert "bold name" in turns[1]["speaker_reason"]


def test_label_check_never_falls_back_past_a_broken_checker(monkeypatch):
    def broken(name):
        raise ModuleNotFoundError("No module named 'other'", name="other")
    monkeypatch.setattr(ct.importlib, "import_module", broken)
    with pytest.raises(ModuleNotFoundError):
        ct._label_valid("Nikush")


def test_gaps150_r2_ordinals_meta_speaker0_and_parenthesized_role():
    assert ct._label_name("First") is None
    assert ct._label_name("Second") is None
    assert ct._label_name("Last") is None
    assert ct.parse_label("Speaker 0: hello") is None
    assert ct.parse_label("Speaker 1: hello")["name"] == "Speaker 1"
    for meta in ("Presentation Link: https://x.com", "Meeting Video: https://x.com",
                 "Meeting Audio: https://x.com", "File Name: call.mp3",
                 "DIN: 00023629", "Caution: Forward looking"):
        assert ct.parse_label(meta) is None
    pm = ct.parse_label("(Moderator) Welcome everyone to our earnings call today for Q1.")
    assert pm and pm["name"] == "Moderator"


def test_gaps150_r2_lowercase_inline_timed_names():
    pages = ct.pages_from_text([
        "Example Ltd\nTranscript\n"
        "[0:05] Arun Rao: Good evening everyone, welcome to the call.\n"
        "[0:20] vignesh iyer: What is the outlook for margins?\n"
        "[0:35] Arun Rao: Margins are stable this quarter.\n"
        "[0:50] rishi -greencurve securities: Thanks for the clarity."
    ])
    turns = ct.parse_document(pages)["turns"]
    assert [t["speaker"] for t in turns] == ["Arun Rao", "Vignesh Iyer", "Arun Rao", "Rishi"]


def test_gaps150_r2_bidi_fix_dict_preserves_word_gaps():
    def ch(c, x0, x1):
        return {"c": c, "bbox": (x0, 0.0, x1, 10.0)}
    fake_dict = {"blocks": [{"type": 0, "lines": [{"spans": [{"text": "\u202dthe\u202c\u202dIKS\u202c", "size": 9.0, "bbox": (0, 0, 50, 10)}]}]}]}
    fake_raw = {"blocks": [{"type": 0, "lines": [{"spans": [{
        "size": 9.0, "bbox": (0, 0, 50, 10),
        "chars": [
            ch("\u202d", 0, 0), ch("t", 0, 3), ch("h", 3, 7), ch("e", 7, 11),
            ch("\u202c", 11, 12), ch("\u202d", 14, 14),
            ch("I", 14, 16), ch("K", 16, 20), ch("S", 20, 24), ch("\u202c", 24, 25),
        ],
    }]}]}]}
    class FakePage:
        def get_text(self, mode, flags=0):
            assert mode == "rawdict"
            return fake_raw
    out = ct._bidi_fix_dict(FakePage(), fake_dict, 0)
    span = out["blocks"][0]["lines"][0]["spans"][0]
    assert span["text"] == "the IKS"
    assert span["bbox"] == (0, 0.0, 24, 10.0)


def test_gaps150_r2_future_scheduled_is_not_strong():
    pages = ct.pages_from_text([
        "Example Limited\n"
        "The earnings conference call is scheduled on May 20, 2026 to discuss Q4 results."
    ])
    cands = ct.extract_date_candidates(pages)
    assert all(c["cue_class"] != "strong" for c in cands)


def _flag(text, speaker="Moderator", no=9, timed=False, kind="check_text"):
    turns = [{"turn_no": no, "speaker": speaker, "text": text}]
    turns += [{"turn_no": no + i, "speaker": "A", "text": "Sure."} for i in (1, 2, 3)]  # not a closing turn
    ct.flag_turns(turns, timed=timed)
    return turns[0][kind] or ""


def test_gaps150_r5_findings_are_flags_and_only_lost_words_refuse():
    assert _flag("Good morning everyone, welcome to the call.") == ""
    assert "sentence-long" in _flag("Hi.", speaker="A" * 60)
    assert "ordinal" in _flag("Hi.", speaker="First")
    assert "metadata" in _flag("x.mp3", speaker="File Name", no=1)
    assert "glued" in _flag(" ".join(["a" * 26] * 10))
    assert ct.outside_text_flag(500, 10000) is None
    assert ct.outside_text_flag(4000, 10000) == "large text outside turns (40% of characters)"


def test_gaps150_r6_closing_note_is_its_own_flag():
    turns = [{"turn_no": n, "speaker": "A", "text": "End of Transcript" if n in (1, 5) else "Sure."}
             for n in range(1, 6)]
    ct.flag_turns(turns)
    assert [(t["closing_note"], t["check_text"]) for t in (turns[0], turns[4])] == [
        (None, "not speech inside turn"), ("closing note inside turn", None)]


def test_gaps150_r5_timed_findings():
    assert "clock time" in _flag("Sure. bt 2:00:44 Yeah, socks.", timed=True)
    assert _flag("Sure. bt 2:00:44 Yeah, socks.") == ""
    assert _flag("From [inaudible 00:10:49], we open at 10:30 a.m. tomorrow.", timed=True) == ""
    assert "clock time" in _flag("Done. Male Speaker [00:12:07]: Right", timed=True)
    assert "clock time" in _flag("1:00 Good evening, everyone.")
    assert "clock time" in _flag("0:0:7.538 --> 0:0:26.338, Don Good evening.")
    assert _flag("10:30 AM was the time we had announced for this call.") == ""
    assert _flag("We start at 9:30 sharp.") == ""
    assert "speaker label" in _flag("When was that? Manesh Madeka [00:25: 18]: Yes, we expect growth.")


@pytest.mark.parametrize("tail", [
    "Please note that this transcript has been edited for readability.",
    "Cheers. End of Transcript", "See you. - END OF TRANSCRIPT", "Thank you. (Audio End)",
    "2:00:17 Bye. Sachin Srivastava stopped transcription",
    "Meeting duration: 1h 2m 3s",
    "Goodbye. (This document has been edited for readability purposes)",
    "Asha Rao, Ajay Jain, Paras Shah, Sachit Motwani, Varsha Kedia, Gokul M, Aman Soni, Pratik Devani, harsh g, man s, and Lancy D",
])
def test_gaps150_r5_non_speech_in_a_turn_is_flagged(tail):
    why = _flag("That concludes the call. " + tail)
    assert "not speech" in why or "list of names" in why


def test_gaps150_r5_ordinary_comma_lists_are_not_a_roster():
    for text in ("We believes, expects, aims, assumes, intends, plans, seeks, will, may, anticipates, would grow.",
                 "TVH Towers, Tower 2, 5th Floor, MRC Nagar, Raja Puram, Chennai, Tamil Nadu, India, Asia, Earth, x",
                 "showrooms, boutiques, manufacturing, small hospitals, small healthcare, and Tier 3, 4, 5, 6, 7, 8, 9"):
        assert _flag(text) == ""


def _gaps150_note_call(tail="", extra_turns=""):
    long_speech = ("Revenue for the quarter was Rs. 1,100 crore, up 12.5 percent. "
                   "We expect margins to improve to 19 percent in Q4 FY25. ") * 40
    return ct.pages_from_text([
        "Acme Limited Q3 FY24 Earnings Conference Call\nJanuary 10, 2024\n"
        "MANAGEMENT: MR. ANIL KUMAR - CHIEF FINANCIAL OFFICER\n"
        "MODERATOR: MR. VIKRAM SURYAVANSHI - ABC SECURITIES\n"
        "Moderator: Good morning everyone. Welcome to the Acme earnings call for the quarter. "
        "We will now begin the question and answer session and take questions from analysts. " * 10 + "\n"
        "Neha Sharma: What is the outlook for margins next year and how should we think about "
        "volume growth across key segments of the business?\n"
        "Anil Kumar: " + long_speech + "\n" + extra_turns + tail])


def _assert_every_word_in_turns(res, lines):
    """Each printed line stands whole, in page order, in the turns (label kept as printed)."""
    said = " ".join(t["printed_label"] + " " + t["text"] for t in res["turns"])
    at = 0
    for line in lines:
        for word in line.split():
            found = said.find(word, at)
            assert found >= 0, (line, word)
            at = found + len(word)
    assert not {x["text"] for x in res["leftovers"]} & set(lines)
    assert res["accounting"]["equal"] is True
    for t in res["turns"]:
        assert all(0 <= a < b <= len(t["text"]) for a, b, _ in t["spans"])


def test_gaps150_r5_disclaimer_5977_stays_behind_the_offset():
    tail = ("Disclaimer\nThis transcript has been auto-generated and carefully reviewed to reflect, as closely as "
            "possible, the discussions held during the Analyst Day webinar call.")
    res = ct.parse_document(_gaps150_note_call(tail))
    assert res["status"] == "ok", res["status_reason"]
    last = res["turns"][-1]
    assert last["text"][last["maybe_note_from"]:].startswith("Disclaimer")
    assert last["text"][:last["maybe_note_from"]].rstrip().endswith("Q4 FY25.")
    _assert_every_word_in_turns(res, tail.split("\n"))


@pytest.mark.parametrize("tail,marker", [
    ("Note: This transcript has been edited for readability and does not purport to be a verbatim record.", "Note:"),
    ("Disclaimer - The following transcript has been edited for language and grammar.", "Disclaimer"),
    ("(This document has been edited for readability purpose)\nContact Information\nMr. Ashutosh Kumar Jha - Group Chief", "(This document"),
    ("***End of Transcript***", "***End of Transcript"),
    ("For further information, please contact:\nNeha Sharma\ninvestor@example.com", "For further information"),
    ("Please note: This transcript has been edited for readability.", "Please note"),
])
def test_gaps150_r5_note_forms_are_kept_and_marked(tail, marker):
    res = ct.parse_document(_gaps150_note_call(tail))
    assert res["status"] == "ok", res["status_reason"]
    _assert_every_word_in_turns(res, tail.split("\n"))
    hinted = [t for t in res["turns"] if t["maybe_note_from"] is not None]
    if hinted:  # a contact block may itself read as a later label, then no hint
        assert hinted == res["turns"][-1:]
        assert hinted[0]["text"][hinted[0]["maybe_note_from"]:].startswith(marker)


def test_gaps150_r5_hint_needs_no_later_question_or_label():
    assert ct.maybe_note_from("Thank you. End of Transcript") == 11
    assert ct.maybe_note_from("For further information please contact our team. Priya Shah: We confirm.") is None
    assert ct.maybe_note_from("End of Transcript. One follow-up, is capex Rs 100 crore?") is None
    assert ct.maybe_note_from("For further information, please contact: Email: a@b.com Tel: 022") == 0
    assert ct.maybe_note_from("We begin at 4:42 sharp.") is None


_HDR = [
    "Acme Industries Limited",
    "Q4 FY25 Earnings Conference Call Transcript",
    "May 15, 2025",
    "MANAGEMENT:",
    "Mr. Rajesh Kumar - Managing Director",
    "Ms. Priya Shah - Chief Financial Officer",
    "MODERATOR:",
    "Mr. Amit Surname - Axis Capital",
]

_CALL = [
    "Moderator: Ladies and gentlemen, good day and welcome to Acme Industries Q4 FY25 Earnings Conference Call. As a reminder all participant lines will be in the listen-only mode and there will be an opportunity for you to ask questions after the presentation concludes.",
    "Rajesh Kumar: Thank you Amit. Revenue grew 18% year on year to Rs 500 crore in Q4 FY25, driven by strong volume growth across both domestic manufacturing plants and our key export geographies in Europe and North America.",
    "Revenue momentum remains strong across domestic and export markets. Our capacity utilization reached 84 percent in the quarter, up from 76 percent in the prior year period, and raw material inflation moderated meaningfully.",
    "Amit Surname: What is your EBITDA margin guidance for FY26, and how should we think about gross margins going forward given the recent drop in crude derivatives and freight costs across major shipping lanes?",
    "Priya Shah: We expect EBITDA margins to stay in the 14% to 15% band for FY26. Gross margins improved 180 basis points sequentially to 42.5 percent, supported by better product mix and lower spot input costs across our specialty chemical portfolio.",
    "Amit Surname: Could you also share an update on your balance sheet, net debt position, and expected tax rate for the next fiscal year? Are there any major refinancing requirements coming due in the first half?",
    "Priya Shah: Our net debt stood at Rs 180 crore as of March 31, 2025, down from Rs 290 crore a year ago. Net debt to EBITDA is now 0.6 times. We have no major refinancing requirements in the first half, and our effective tax rate should remain around 25.2 percent.",
    "Rajesh Kumar: On the strategic side, we added four new tier-one customers during the quarter and completed trial runs for two high-margin polymer grades. We expect commercial shipments from these new product lines to scale up steadily starting in the second quarter of FY26.",
]

_HARD = [
    ("1_mid_answer_disclaimer_and_contact",
     _HDR + _CALL + [
         "Rajesh Kumar: To clarify, the disclaimer applies only to forward estimates, not actuals.",
         "For further information please contact our team in Mumbai at the investor desk.",
         "We still expect strong cash flow conversion of 85 percent next year.",
         "Priya Shah: Our capex guidance remains Rs 120 crore.",
     ]),
    ("2_question_after_end_marker",
     _HDR + _CALL + [
         "Moderator: Thank you for joining us today.",
         "End of Transcript",
         "Amit Surname: One quick follow-up before we disconnect, is capex Rs 100 crore?",
         "Priya Shah: Yes, maintenance capex is Rs 100 crore.",
     ]),
    ("3_second_session_after_end_marker",
     _HDR + _CALL + [
         "Moderator: Thank you everyone.",
         "End of Transcript",
         "Session 2 - Analyst Briefing",
         "Moderator: Welcome back to the second session of the call.",
         "Rajesh Kumar: Our new plant will commission in Q2 FY26 with 50,000 MT capacity.",
     ]),
    ("4_note_between_two_spoken_turns",
     _HDR + _CALL[:3] + [
         "Note: This transcript has been edited for clarity and readability.",
         "Amit Surname: Thanks. Could you comment on working capital days.",
         "Priya Shah: Working capital improved from 62 days to 54 days.",
         "Moderator: Thank you for joining.",
     ]),
    ("5_speaker_called_note",
     _HDR + [
         "PARTICIPANTS:",
         "Note - Research Analyst",
     ] + _CALL + [
         "Note: This transcript of your last quarter showed flat margins; why did exports dip.",
         "Priya Shah: Exports dipped due to Red Sea freight delays in January.",
         "Note: Thank you, that makes sense. What about Q1 volumes.",
         "Rajesh Kumar: Q1 volumes are tracking 12 percent higher.",
     ]),
    ("6_time_in_speech_start_of_line",
     _HDR + _CALL + [
         "Rajesh Kumar: Our power plant tripped briefly yesterday morning.",
         "10:30 AM was when the backup turbine restarted and stabilized.",
         "09:15 to 10:00 we lost roughly 40 megawatt hours of generation.",
         "[10:45] we resumed full commercial dispatch to the grid.",
         "Moderator: Thank you everyone.",
     ]),
    ("7_time_in_speech_turn_start",
     _HDR + _CALL + [
         "Rajesh Kumar: 10:30 AM was the exact time the plant came back online.",
         "Priya Shah: 4:42 is when the auction closed yesterday.",
         "Moderator: Thank you everyone.",
     ]),
    ("8_mid_answer_contact_phrase_end_of_call",
     _HDR + _CALL + [
         "Rajesh Kumar: We will share the plant schedule shortly.",
         "For further information please contact our team at the Pune office.",
         "We also expect export margins to expand by 150 bps in FY26.",
     ]),
    ("9_bare_disclaimer_and_spoken_answer_no_q",
     _HDR + _CALL + [
         "Rajesh Kumar: Let me add one caveat before closing.",
         "Disclaimer:",
         "This release of our margin bridge is provisional until the board meets.",
         "Sunil Mehta: Noted, thank you for confirming the Rs 42 crore depreciation.",
     ]),
    ("10_end_marker_followed_by_person_no_q_no_honorific",
     _HDR + _CALL + [
         "End of Transcript",
         "Sunil Mehta: One closing point, our depreciation will be Rs 42 crore next year.",
         "Priya Shah: We confirm depreciation guidance of Rs 42 crore.",
     ]),
]

_PAD = [
    "Amit Surname: Thanks for that update. Could you walk us through how the business is doing on revenue growth and what the demand in the market looks like across the regions that you serve right now?",
    "Rajesh Kumar: Sure, I can talk about that. The domestic business is doing very well and we have seen that the demand is steady across all the markets that we are in. The export side has also been growing because we have a good relationship with our clients and we are able to supply them on time with the quality that they need. We have also worked on our costs so that we can keep the margins at a level that we are happy with.",
] * 5



@pytest.mark.parametrize("name,lines", _HARD, ids=[c[0] for c in _HARD])
def test_gaps150_r5_hard_cases_keep_every_word(name, lines):
    at = len(_HDR) + (2 if name == "5_speaker_called_note" else 0)
    res = ct.parse_document(ct.pages_from_text(["\n".join(lines[:at] + _PAD + lines[at:])]), symbol="ACME")
    assert res["status"] == "ok", res["status_reason"]
    _assert_every_word_in_turns(res, _PAD + lines[at:])


def test_gaps150_r3_spoken_brackets_and_spoken_time_stay():
    spoken = ("We have noted the (inaudible) comments and the [laughter] in the room. "
              "See the slide (see slide 4) and the video-(16:55-17:24) clipping. "
              "We will begin at 4:42 sharp and discuss margins.")
    res = ct.parse_document(_gaps150_note_call("Anil Kumar: " + spoken + "\n"))
    assert res["status"] == "ok", res["status_reason"]
    assert "at 4:42" in res["turns"][-1]["text"]
    assert "(inaudible)" in res["turns"][-1]["text"] and "[laughter]" in res["turns"][-1]["text"]
    assert all(t["maybe_note_from"] is None for t in res["turns"])


def test_gaps150_r3_timed_bracket_label_manesh_madeka_and_abhishek_gosh():
    pages = ct.pages_from_text([
        "Example Limited Q1 FY23 Earnings Call\nJuly 10, 2022\n"
        "Moderator: Welcome to the call. We have a question from the line of Neha.\n"
        "Neha Sharma [00:01:00]: What is the growth outlook for the year?\n"
        "Manesh Madeka [00:09:02]: For bearings we do not import the steel.\n"
        "Manesh Madeka [00:25: 18]: Yes. See, you will see from last quarter our revenue was 1017 crore and we expect 20% growth. "
        + "We remain confident about margins and capacity utilisation across plants. " * 35 + "\n"
        "Neha Sharma [00:26:00]: Thank you.\n"
        "Abhishek Gosh [00:21: 46]: Okay, got that. Sir the other thing is about new customers and domestic demand. "
        + "We are seeing good traction in the domestic market at the bearing side of it. " * 35 + "\n"
        "Manesh Madeka [00:27:00]: Thank you very much.\n"])
    res = ct.parse_document(pages)
    names = [t["speaker"] for t in res["turns"]]
    assert "Manesh Madeka" in names and "Abhishek Gosh" in names
    manesh = next(t for t in res["turns"] if t["speaker"] == "Manesh Madeka" and t["text"].startswith("Yes. See"))
    assert "Manesh Madeka" not in manesh["text"] and "[00:25: 18]" not in manesh["text"]
    abhi = next(t for t in res["turns"] if t["speaker"] == "Abhishek Gosh")
    assert abhi["text"].startswith("Okay, got that.") and "[00:21: 46]" not in abhi["text"]


def test_gaps150_r3_generic_voice_male_speaker_and_bt_keep_printed_label_no_person():
    pages = ct.pages_from_text([
        "Example Limited Q2 FY23 Earnings Call\nOctober 10, 2022\n"
        "Moderator: Welcome to the call. First question please.\n"
        "Male Speaker [00:10:55]: Yeah, hi, good morning. Thanks for taking my question about scrap sales. " + "Please explain the quarterly number in detail. " * 35 + "\n"
        "Hiren Doshi [00:11:16]: The scrap sales for the quarter is Rs. 63 crore annual. " + "Margins were stable across products. " * 40 + "\n"
        "Male Speaker [00:12:07]: Right so could you give the total other operating income for the quarter?\n"
        "bt 2:25:55\nOkay, so Shreya, go ahead with your statement please. " + "We will continue with the next speaker now. " * 35 + "\n"
        "bt 2:26:01\nThank you. We will now conclude the call and take no further questions.\n"])
    res = ct.parse_document(pages)
    names = [t["speaker"] for t in res["turns"]]
    assert names.count("Male Speaker") >= 2 and names.count("bt") >= 2
    male = next(t for t in res["turns"] if t["speaker"] == "Male Speaker")
    assert male["role"] == "unknown" and male["speaker_sure"] == 0
    btt = next(t for t in res["turns"] if t["speaker"] == "bt")
    assert btt["role"] == "unknown" and btt["speaker_sure"] == 0
    assert "Male Speaker" not in male["text"] and "2:25:55" not in btt["text"]


def test_gaps150_r3_reliance_time_range_and_paren_timestamp_labels():
    pages = ct.pages_from_text([
        "Reliance Industries Limited Q2 FY23 Media & Analyst Call Transcript\nOctober 21, 2022\n"
        "Sh V Srikanth 00:00:04 - 00:08:13 (Consolidated Financials)\n"
        "Good evening, everyone. I am welcoming you to the second quarter FY 23 financial results. " + "We will start with consolidated financials and hand over to the teams. " * 35 + "\n"
        "Sh Kiran Thomas 00:08:14 - 00:17:57 (Digital Services)\n"
        "Another great quarter with very strong performance. " + "We are still number one in AGR market share at 45 percent. " * 35 + "\n"
        "Sh V Srikanth 00:46:04 - 01:01:02 (O2C Business, Summary and Closure)\n"
        "Last section on O2C. " + "We have seen crude prices and margins move through the quarter. " * 35 + "\n"
        "Ms. Shankhini Saha (00:50:00 - 00:50:05)\nGood evening everyone. Welcome to the call. We will now begin the session.\n"
        "Ms. Shankhini Saha (00:51:27 - 00:51:30) Thanks, Ankit. Cheers, everybody.\n"])
    res = ct.parse_document(pages)
    assert res["status"] == "ok", res["status_reason"]
    first = res["turns"][0]
    assert first["speaker"] == "Sh V Srikanth" and first["text"].startswith("Good evening, everyone.")
    assert "00:00:04" not in first["text"] and "Consolidated Financials" not in first["text"]
    last = res["turns"][-1]
    assert last["speaker"] == "Ms. Shankhini Saha" and last["text"] == "Thanks, Ankit. Cheers, everybody."


def test_gaps150_r3_leading_bracket_time_label_and_label_form_inside_turn_refused():
    pages = ct.pages_from_text([
        "Pakka Limited Q1 FY25 Investor Call\nAugust 13, 2024\n"
        "Moderator: Welcome to the call. We will start the presentation now. " + "Please keep your lines muted during the presentation. " * 35 + "\n"
        "[1:33] Pranay Pasricha: Good evening everyone, welcome to the investor call for the first quarter. " + "We will introduce our leadership team and then begin the presentation. " * 35 + "\n"
        "[2:16] Pranay Pasricha: Thank you for watching the video. I will hand over now to Ved. " + "We will continue with the business overview section. " * 35 + "\n"
        "[5:56] Ved Krishna: Namaskar. First of all, apologies that I am in a car. " + "We will discuss the project pipeline and the order book position. " * 35 + "\n"])
    res = ct.parse_document(pages)
    first = next(t for t in res["turns"] if t["speaker"] == "Pranay Pasricha")
    assert first["text"].startswith("Good evening everyone")
    assert "[1:33]" not in first["text"]
