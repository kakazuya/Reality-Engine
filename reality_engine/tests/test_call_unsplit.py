"""A second speaker's label left inside another person's turn. All names and words are invented."""
import sqlite3

import pytest

from reality_engine.scripts import call_turns as ct
from reality_engine.scripts import call_furniture
from reality_engine.scripts import call_unsplit as cu


def row(text, pno=1, y=100, x=50.0, bold=False):
    x1 = x + 6 * len(text)
    return {"pno": pno, "y0": y, "x0": x, "x1": x1, "text": text, "bold": bold,
            "cells": [{"x0": x, "x1": x1, "text": text}]}


def turn(speaker, role, text, **more):
    return dict({"speaker": speaker, "printed_label": speaker, "role": role, "text": text,
                 "page_start": 1, "page_end": 1, "speaker_sure": 1, "speaker_reason": None}, **more)


def call(second):
    """Two labels the reader did split, then `second` rows left inside the last turn."""
    turns = [turn("Asha Verne", "management", "Demand held up well."),
             turn("Ravi Colt", "analyst", "How is the kiln order book?"),
             turn("Asha Verne", "management", "It is " + " ".join(second))]
    rows = [row("Asha Verne: Demand held up well.", y=10), row("Ravi Colt: How is the kiln order book?", y=30),
            row("Asha Verne: It is", y=50)]
    y = 70
    for i, t in enumerate(second):
        # A new speaker starts a new paragraph (keeps "steady." + no-paragraph rule strict).
        if i and (":" in t or t.startswith("Ravi Colt") or t.startswith("Asha Verne")):
            y += 20
        rows.append(row(t, y=y))
        y += 20
    return turns, rows


def split(second):
    turns, rows = call(second)
    found = cu.find(turns, rows)
    return turns, found, cu.split(turns, found)


def test_a_label_like_the_others_is_split_and_no_word_is_lost():
    turns, found, new = split(["steady.", "Ravi Colt: And the margin?", "Asha Verne: Unchanged."])
    assert [(t["speaker"], t["role"], t["speaker_sure"]) for t in new[2:]] == [
        ("Asha Verne", "management", 1), ("Ravi Colt", "analyst", 1), ("Asha Verne", "management", 1)]
    got = " ".join(x for p in new[2:] for x in (p["_label"], p["text"]) if x)
    assert got == turns[2]["text"]


def test_a_name_mentioned_in_speech_never_splits():
    for second in (["steady, as", "Ravi Colt said: the lead time is long."],
                   ["steady and we thank", "Ravi Colt for the question."],
                   ["steady.", "Ravi Colt asked us about it last year."]):
        _, found, new = split(second)
        assert len(new) == 3 and new[2]["speaker_sure"] == 1, (second, found)


def test_when_not_sure_the_text_stays_whole_and_the_speaker_is_unsure():
    for second in (["steady and then", "Ravi Colt: the lead time."],   # sentence not finished
                   ["steady.", "Ravi Colt", "What about margin?"],      # a name alone, unlike the labels
                   ["steady, over to Mr.", "Ravi Colt: Please."]):
        turns, _, new = split(second)
        assert len(new) == 3 and new[2]["text"] == turns[2]["text"]
        assert new[2]["speaker_sure"] == 0 and cu.REASON in new[2]["speaker_reason"]


def test_an_unnamed_speaker_inside_the_new_piece_makes_it_unsure():
    _, _, new = split(["steady.", "Ravi Colt: And the margin?", "Vik- Fine by me."])
    assert new[3]["speaker"] == "Ravi Colt" and new[3]["speaker_sure"] == 0


def test_build_splits_and_the_rows_follow():
    text = ["Moderator: Welcome to the call.",
            "Asha Verne: Good morning. We fired the second kiln.",
            "Ravi Colt: What is the capacity?",
            "Asha Verne: Forty tonnes a day.",
            "Moderator: Next question. Ravi Colt: And the cost?",
            "Asha Verne: Lower than last year."]
    res = ct.parse_document(ct.pages_from_text(["\n".join(text)]))
    assert res["accounting"]["equal"]
    assert all(t["speaker_key"] == ct._name_key(t["speaker"]) for t in res["turns"])


def test_plan_apply_and_undo_restore_the_store(tmp_path):
    turns, rows = call(["steady.", "Ravi Colt: And the margin?", "Asha Verne: We hold 20 percent."])
    db = str(tmp_path / "calls.sqlite")
    conn = ct.connect_build(db)
    for sql in ct.SCHEMA + ct.INDEXES:
        conn.execute(sql)
    conn.execute("INSERT INTO documents(doc_id, doc_hash, source_path, n_turns) VALUES(1,'h','x',3)")
    for n, t in enumerate(turns, 1):
        cur = conn.execute("INSERT INTO turns(doc_id, turn_no, speaker, role, speaker_sure, printed_label,"
                           " page_start, page_end, text, struck_json) VALUES(1,?,?,?,1,?,1,1,?,'[]')",
                           (n, t["speaker"], t["role"], t["speaker"], t["text"]))
        conn.execute("INSERT INTO turns_fts(rowid, text, speaker) VALUES(?,?,?)",
                     (cur.lastrowid, t["text"], t["speaker"]))
    sentence = "We hold 20 percent."
    at = turns[2]["text"].index(sentence)
    conn.execute("INSERT INTO statements(stmt_id, doc_id, stmt_no, turn_no, page, offset_start, offset_end)"
                 " VALUES(1,1,1,3,1,?,?)", (at, at + len(sentence)))
    conn.execute("INSERT INTO statements_fts(rowid, sentence) VALUES(1,?)", (sentence,))
    conn.commit()
    conn.close()

    def snap():
        c = sqlite3.connect(db)
        out = [c.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in ("documents", "turns", "statements")]
        c.close()
        return out

    before = snap()
    plan = cu.make_plan(db, extract=lambda path: [rows])
    assert cu.summary(plan)["turns_added"] == 2
    cu.run_plan(db, plan)
    c = sqlite3.connect(db)
    assert c.execute("SELECT turn_no, a.offset_start, substr(t.text, a.offset_start + 1) FROM statements a"
                     " JOIN turns t USING(doc_id, turn_no)").fetchone() == (5, 0, sentence)
    assert c.execute("SELECT n_turns FROM documents").fetchone() == (5,)
    for name in ("turns_fts",):
        c.execute(f"INSERT INTO {name}({name}) VALUES('integrity-check')")
    c.close()
    cu.run_plan(db, plan, forward=False)
    assert snap() == before


# ---- review faults of 25 Dec 2026, each with invented names ----

WIDE = "and the order book for the second kiln stayed healthy right through the whole of the quarter"


def attack(second, turns=None, participants=(), labels=None):
    """`second` rows inside the last turn, under one full-width row so no row is short by accident."""
    labels = labels or ["Asha Verne: Demand held up well.", "Ravi Colt: How is the kiln order book?"]
    turns = turns or [turn("Asha Verne", "management", "Demand held up well."),
                      turn("Ravi Colt", "analyst", "How is the kiln order book?")]
    turns = turns + [turn("Asha Verne", "management", " ".join([WIDE] + second))]
    rows = [row(t, y=10 + 20 * i) for i, t in enumerate(labels + ["Asha Verne: " + WIDE] + second)]
    return turns, cu.find(turns, rows, participants)


def sure(found):
    return [f for f in found if f["sure"]]


def test_a_phrase_after_a_name_is_not_a_firm():
    labels = ["Asha Verne, Kiln Works: Demand held up.", "Ravi Colt, Pine Wealth: How is the book?"]
    turns = [turn("Asha Verne", "management", "Demand held up.", printed_label="Asha Verne, Kiln Works"),
             turn("Ravi Colt", "analyst", "How is the book?", printed_label="Ravi Colt, Pine Wealth")]
    for said in ("In our view", "Actually"):
        _, found = attack(["continued.", f"Ravi Colt, {said}: Margins will expand by 200 bps."], turns, labels=labels)
        assert found and not sure(found), found
    _, found = attack(["continued.", "Ravi Colt, Pine Wealth: And the margin?"], turns, labels=labels)
    assert len(sure(found)) == 1, found


def test_unsure_turns_prove_no_name_role_or_pattern():
    base = [turn("Asha Verne", "management", "Demand held up well."),
            turn("Ravi Colt", "analyst", "How is the kiln order book?")]
    guess = turn("Nila Bose", "management", "Hello.", speaker_sure=0)
    _, found = attack(["steady.", "Nila Bose: What is capex for the year?"], base + [guess])
    assert found and not sure(found) and found[0]["role"] == "unknown"
    _, found = attack(["steady.", "Ravi Colt: And the margin?"], [dict(t, speaker_sure=0) for t in base])
    assert not sure(found)


def test_lists_of_people_are_never_split():
    for second in (["Participants are as follows.", "Ravi Colt - Pine Morgan", "Vikram Rao, Kotak"],
                   ["Participants are as follows.", "Ravi Colt: Kotak Institutional"],
                   ["Participants are as follows.", "Ravi Colt: Pine Institutional", "Vikram Rao, Kotak"],
                   ["Participants are as follows.", "Ravi Colt - Head of sales", "Vikram Rao - Head of plants"]):
        _, found = attack(second)
        assert not sure(found), (second, found)
    r = row("Ravi Colt Kotak Institutional", y=70)
    r["cells"] = [{"x0": 50, "x1": 100, "text": "Ravi Colt"}, {"x0": 200, "x1": 300, "text": "Kotak Institutional"}]
    turns, _ = attack([])
    turns[2]["text"] = WIDE + " as follows. " + r["text"]
    rows = [row("Asha Verne: Demand held up well.", y=10), row("Ravi Colt: How is it?", y=30),
            row("Asha Verne: " + WIDE, y=50), row("as follows.", y=60), r]
    assert not sure(cu.find(turns, rows))


def test_a_short_word_with_a_full_stop_is_not_an_end():
    for tail in ("We acquired Acme Ltd.", "Order book is Rs.", "We ranked No.", "It is Acme Pvt.",
                 "Acme Co.", "Acme Inc.", "We are on MG St.", "It was us vs.", "Over to Mr."):
        _, found = attack([tail, "Ravi Colt: Thanks for that."])
        assert not sure(found), (tail, found)


def test_a_full_line_that_wraps_is_not_shown_to_have_ended():
    _, found = attack(["and that was the year in which we saw " + WIDE[:60] + " demand.",
                       "Ravi Colt: And the margin?"])
    assert found and not sure(found), found


def test_role_tie_is_unknown():
    turns = [turn("Nila Bose", "analyst", "a"), turn("Nila Bose", "management", "b")]
    assert cu.known_names(turns)["nilabose"]["role"] == "unknown"


def store(tmp_path, turns, statements=()):
    db = str(tmp_path / "calls.sqlite")
    conn = ct.connect_build(db)
    for sql in ct.SCHEMA + ct.INDEXES:
        conn.execute(sql)
    conn.execute("INSERT INTO documents(doc_id, doc_hash, source_path, n_turns) VALUES(1,'h','x',?)", (len(turns),))
    for n, t in enumerate(turns, 1):
        cur = conn.execute("INSERT INTO turns(doc_id, turn_no, speaker, role, speaker_sure, printed_label,"
                           " page_start, page_end, text, struck_json) VALUES(1,?,?,?,?,?,1,?,?,'[]')",
                           (n, t["speaker"], t["role"], t["speaker_sure"], t["speaker"], t["page_end"], t["text"]))
        conn.execute("INSERT INTO turns_fts(rowid, text, speaker) VALUES(?,?,?)",
                     (cur.lastrowid, t["text"], t["speaker"]))
    for k, (turn_no, words) in enumerate(statements, 1):
        at = turns[turn_no - 1]["text"].index(words)
        conn.execute("INSERT INTO statements(stmt_id, doc_id, stmt_no, turn_no, page, offset_start, offset_end)"
                     " VALUES(?,1,?,?,1,?,?)", (k, k, turn_no, at, at + len(words)))
        conn.execute("INSERT INTO statements_fts(rowid, sentence) VALUES(?,?)", (k, words))
    conn.commit()
    conn.close()
    return db


def snap(db):
    c = sqlite3.connect(db)
    out = [c.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in ("documents", "turns", "statements")]
    c.close()
    return out


def test_statements_are_never_shortened_and_the_page_follows(tmp_path):
    turns, rows = call(["steady.", "Ravi Colt: And the margin?", "Asha Verne: We hold 20 percent."])
    rows[-1]["pno"], turns[2]["page_end"] = 2, 2
    text = turns[2]["text"]
    across = text[text.index("steady."):]
    db = store(tmp_path, turns, [(3, across), (3, "We hold 20 percent."), (3, "And the margin?")])
    before = snap(db)
    plan = cu.make_plan(db, extract=lambda path: [rows])
    assert cu.summary(plan)["statements_emptied"] == 2
    cu.run_plan(db, plan)
    c = sqlite3.connect(db)
    got = c.execute("SELECT stmt_id, turn_no, page, offset_end - offset_start FROM statements ORDER BY 1").fetchall()
    assert [g[3] for g in got] == [0, 19, 0] and got[1][1:3] == (5, 2), got
    c.close()
    cu.run_plan(db, plan, forward=False)
    assert snap(db) == before


def test_any_changed_turn_stops_apply_and_undo(tmp_path):
    turns, rows = call(["steady.", "Ravi Colt: And the margin?"])
    db = store(tmp_path, turns)
    plan = cu.make_plan(db, extract=lambda path: [rows])
    for column, value in (("text", "other"), ("speaker", "X Y"), ("speaker_sure", 0), ("role", "analyst"),
                          ("struck_json", "[1]")):
        c = sqlite3.connect(db)
        was = c.execute(f"SELECT {column} FROM turns WHERE turn_no=1").fetchone()[0]
        c.execute(f"UPDATE turns SET {column}=? WHERE turn_no=1", (value,))
        c.commit()
        before = snap(db)
        with pytest.raises(ValueError):
            cu.run_plan(db, plan)
        assert snap(db) == before
        c.execute(f"UPDATE turns SET {column}=? WHERE turn_no=1", (was,))
        c.commit()
        c.close()
    cu.run_plan(db, plan)
    c = sqlite3.connect(db)
    c.execute("UPDATE turns SET role='unknown' WHERE turn_no=1")
    c.commit()
    c.close()
    with pytest.raises(ValueError):
        cu.run_plan(db, plan, forward=False)


def test_header_undo_waits_for_the_later_label_undo(tmp_path):
    turns, rows = call(["steady.", "Ravi Colt: And the margin?"])
    db = store(tmp_path, turns)
    header = {"plan_id": "h1", "docs": [{"doc_id": 1, "turns": [
        {"turn_id": 1, "turn_no": 1, "old": "Demand held up well.", "new": "Demand held up.", "old_struck": "[]",
         "new_struck": "[]", "removed": [], "statements": []}]}]}
    call_furniture.run_plan(db, header)
    plan = cu.make_plan(db, extract=lambda path: [rows])
    cu.run_plan(db, plan)
    with pytest.raises(ValueError, match="call_unsplit"):
        call_furniture.run_plan(db, header, forward=False)
    cu.run_plan(db, plan, forward=False)
    call_furniture.run_plan(db, header, forward=False)


def test_unknown_document_id_is_reported_not_a_crash(tmp_path):
    db = store(tmp_path, call([])[0])
    plan = cu.make_plan(db, doc_ids=[999], extract=lambda path: [])
    assert plan["failed"] == [{"doc_id": 999, "error": "no such document in this store"}]


def test_dialogue_rows_around_a_label_are_not_a_list():
    turns, found = attack(["continued.", "Ravi Colt: And what of the margin from here?", "Asha Verne: Yes, unchanged.",
                           "Ravi Colt: Thank you for that."])
    assert len(sure(found)) == 3, found


def test_a_repeated_label_line_is_judged_at_its_own_place():
    turns, rows = call(["steady.", "Ravi Colt", "And the margin from here on?"])
    for t, r in zip(turns[:2], rows[:2]):
        r["bold"] = True
    rows.insert(0, row("Ravi Colt", y=1))
    turns[2]["spans"] = []
    found = cu.find(turns, rows)
    assert found and found[0]["why"] != "the words before are not shown to have ended", found


def test_a_short_reply_under_a_bare_label_is_speech():
    flat = [row("in the east,"), row("Asha Verne"), row("Right."), row("Vikram Rao (Kotak)")]
    assert not cu._in_list(flat, 1, len("Asha Verne"), cu._pattern(cu.known_names(call([])[0])))


# ---- repair 2 regression tests (25 Dec 2026), all invented names ----

def test_wrapped_mention_stays_a_mention_even_when_alike():
    # Two bold bare sure labels so alike >= 2 for bare rows at x=50, bold=True.
    turns = [
        turn("Asha Verne", "management", "Demand held up well."),
        turn("Ravi Colt", "analyst", "How is the kiln order book?"),
        turn("Moderator", "moderator", "Thank you. The next question is from the line of Ravi Colt from Pine Wealth. Please go ahead."),
        turn("Moderator", "moderator", "Good morning, everybody. Asha Verne , am I audible?"),
        turn("Asha Verne", "management", "We pass the mike to the person who has raised Ravi Colt hands. Okay?"),
    ]
    rows = [
        row("Asha Verne", y=10, bold=True), row("Demand held up well.", y=30),
        row("Ravi Colt", y=50, bold=True), row("How is the kiln order book?", y=70),
        row("Moderator", y=90, bold=True), row("Thank you. The next question is from the line of", y=110),
        row("Ravi Colt", y=130, bold=True), row("from Pine Wealth. Please go ahead.", y=150),
        row("Moderator", y=170, bold=True), row("Good morning, everybody.", y=190),
        row("Asha Verne", y=210, bold=True), row(", am I audible?", y=230),
        row("Asha Verne", y=250, bold=True), row("We pass the mike to the person who has raised", y=270),
        row("Ravi Colt", y=290, bold=True), row("hands. Okay?", y=310),
    ]
    found = cu.find(turns, rows)
    assert not found, found
    new = cu.split(turns, found)
    assert all(t["speaker_sure"] == 1 for t in new)


def test_real_unsplit_labels_still_turn_unsure():
    # Unknown colon speaker, single-word dash speaker, column unlike doc labels: all start a new sentence.
    turns = [
        turn("Asha Verne", "management", "Demand held up well."),
        turn("Ravi Colt", "analyst", "How is the kiln order book?"),
        turn("Mira Dosh", "analyst", "Hi.", speaker_sure=0),
        turn("Kiran", "unknown", "Hi.", printed_label="Kiran", speaker_sure=0),
        turn("Asha Verne", "management", "Good, thanks. Mira Dosh: And what about fuel cost?"),
        turn("Asha Verne", "management", "Fine, thanks. Kiran - What about exports?"),
        turn("Asha Verne", "management", "Yes, okay. Ravi Colt; One more question please."),
    ]
    rows = [
        row("Asha Verne: Demand held up well.", y=10),
        row("Ravi Colt: How is the kiln order book?", y=30),
        row("Asha Verne: Good, thanks.", y=50), row("Mira Dosh: And what about fuel cost?", y=70),
        row("Asha Verne: Fine, thanks.", y=90), row("Kiran - What about exports?", y=110),
        row("Asha Verne: Yes, okay.", y=130),
    ]
    col = row("Ravi Colt; One more question please.", y=150)
    col["cells"] = [{"x0": 50, "x1": 100, "text": "Ravi Colt;"}, {"x0": 200, "x1": 350, "text": "One more question please."}]
    rows.append(col)
    found = cu.find(turns, rows)
    assert {f["turn"] for f in found if not f["sure"]} == {4, 5, 6}, found


def test_firm_match_uses_whole_tokens_and_rejects_short_or_bracketed_non_firms():
    labels = ["Asha Verne, Kiln Works: Demand held up.", "Ravi Colt, Pine Wealth: How is the book?"]
    turns = [
        turn("Asha Verne", "management", "Demand held up.", printed_label="Asha Verne, Kiln Works"),
        turn("Ravi Colt", "analyst", "How is the book?", printed_label="Ravi Colt, Pine Wealth"),
        turn("Moderator", "moderator", "The next question is from the line of Ravi Colt from Pine Wealth. Please go ahead."),
    ]
    for bad in ("In", "We", "I", "Wealth", "Pine"):
        _, found = attack(["continuing.", f"Ravi Colt, {bad}: Margins will expand by 200 bps."], turns, labels=labels)
        assert not sure(found), (bad, found)
    # Moderator cannot bypass firm check via announced firms.
    _, found = attack(["continuing.", "Moderator, Pine: Next question please."], turns, labels=labels)
    assert not sure(found), found
    # Words in brackets that are no firm or designation are no label at all.
    for phrase in ("actually", "In our view", "A"):
        _, found = attack(["continuing.", f"Ravi Colt ({phrase}): Margins will expand by 200 bps."], turns, labels=labels)
        assert not found, (phrase, found)
    # Whole-token firm in brackets still matches the proven firm.
    _, found = attack(["continuing.", "Ravi Colt (Pine Wealth): And the margin?"], turns, labels=labels)
    assert len(sure(found)) == 1, found
    # Unknown firm in brackets is doubted, not split.
    _, found = attack(["continuing.", "Ravi Colt (Other Capital): And the margin?"], turns, labels=labels)
    assert found and not sure(found), found


def test_attendee_rows_rejected_by_structure_even_when_long():
    for second in (
        ["Participants are as follows.", "Ravi Colt: Maple Institutional equities"],
        ["Participants are as follows.", "Ravi Colt: Maple Institutional and team"],
        ["Participants are as follows.", "Ravi Colt: Senior analyst covering banks at Maple"],
        ["Participants are as follows.",
         "Ravi Colt - Senior Institutional Equities Analyst covering Banks and Financials at Maple",
         "Vikram Rao - Pine Wealth Management Advisory"],
    ):
        _, found = attack(second)
        assert not sure(found), (second, found)
    # Long column attendee row beside another non-speech name row.
    r1 = row("Ravi Colt Senior Institutional Equities Analyst covering Banks at Maple", y=90)
    r1["cells"] = [{"x0": 50, "x1": 100, "text": "Ravi Colt"},
                   {"x0": 200, "x1": 520, "text": "Senior Institutional Equities Analyst covering Banks at Maple"}]
    r2 = row("Vikram Rao Pine Wealth Advisory", y=110)
    r2["cells"] = [{"x0": 50, "x1": 100, "text": "Vikram Rao"},
                   {"x0": 200, "x1": 360, "text": "Pine Wealth Advisory"}]
    turns = [
        turn("Asha Verne", "management", "Demand held up well."),
        turn("Ravi Colt", "analyst", "How is the kiln order book?"),
        turn("Asha Verne", "management", WIDE + " as follows. " + r1["text"] + " " + r2["text"]),
    ]
    rows = [row("Asha Verne: Demand held up well.", y=10), row("Ravi Colt: How is it?", y=30),
            row("Asha Verne: " + WIDE, y=50), row("as follows.", y=70), r1, r2]
    assert not sure(cu.find(turns, rows))


def test_short_word_abbreviations_without_paragraph_gap_are_not_sentence_ends():
    for tail in ("We supply kilns, valves, etc.", "Volume was 500 approx.",
                 "Export markets, e.g.", "Key peers, i.e.", "From Maple Assoc.",
                 "Shipped 20 nos.", "Owned by Maple ltd.", "Joint venture co.",
                 "Spoke to mfg.", "Checked with dept."):
        _, found = attack([tail, "Ravi Colt: Thanks for that."])
        assert not sure(found), (tail, found)
    # Capitalized/dotted abbreviations stay blocked even across a paragraph gap.
    for tail in ("We acquired Acme Ltd.", "Export markets, e.g."):
        labels = ["Asha Verne: Demand held up well.", "Ravi Colt: How is the kiln order book?"]
        turns = [turn("Asha Verne", "management", "Demand held up well."),
                 turn("Ravi Colt", "analyst", "How is the kiln order book?"),
                 turn("Asha Verne", "management", " ".join([WIDE, tail, "Ravi Colt: Thanks for that."]))]
        rows = [row(labels[0], y=10), row(labels[1], y=30), row("Asha Verne: " + WIDE, y=50),
                row(tail, y=70), row("Ravi Colt: Thanks for that.", y=110)]
        assert not sure(cu.find(turns, rows)), (tail, cu.find(turns, rows))
    # Ordinary short word WITH a real paragraph gap IS a sentence end.
    labels = ["Asha Verne: Demand held up well.", "Ravi Colt: How is the kiln order book?"]
    turns = [turn("Asha Verne", "management", "Demand held up well."),
             turn("Ravi Colt", "analyst", "How is the kiln order book?"),
             turn("Asha Verne", "management", " ".join([WIDE, "Demand stayed strong for us.", "Ravi Colt: And the margin?"]))]
    rows = [row(labels[0], y=10), row(labels[1], y=30), row("Asha Verne: " + WIDE, y=50),
            row("Demand stayed strong for us.", y=70), row("Ravi Colt: And the margin?", y=110)]
    assert len(sure(cu.find(turns, rows))) == 1

