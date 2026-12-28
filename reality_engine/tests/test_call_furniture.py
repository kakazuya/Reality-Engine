"""Page headers and footers inside call turns. All text is invented."""
import sqlite3

from reality_engine.scripts import call_furniture as cf
from reality_engine.scripts import call_turns as ct

HEADER = "Blue Heron Kilns Limited"
FOOTER = "Registered Office: 4 Lantern Road"


def row(pno, y, text):
    return {"pno": pno, "y0": y, "text": text}


def pages(n=4):
    return [[row(p, 30, HEADER), row(p, 100, f"speech line {p} alpha"), row(p, 130, f"speech line {p} beta"),
             row(p, 700, FOOTER), row(p, 720, f"Page {p} of {n}")] for p in range(1, n + 1)]


def marked(pgs):
    lines = [r for p in pgs for r in p]
    ids = cf.furniture_ids(lines)
    return [(r["pno"], r["text"]) for r in lines if id(r) in ids]


def test_header_and_footer_block_from_the_edges():
    got = {t for _, t in marked(pages())}
    assert got == {HEADER, FOOTER} | {f"Page {p} of 4" for p in range(1, 5)}


def test_repeated_sentence_away_from_the_edge_is_kept():
    pgs = pages()
    for p in pgs:
        p[2]["text"] = "Thank you for the question."
    assert "Thank you for the question." not in {t for _, t in marked(pgs)}


def test_needs_most_pages_the_same_height_and_three_pages():
    pgs = pages()
    for i, p in enumerate(pgs):
        p[0]["y0"] = 30 + 20 * i  # same words, another height on every page
    assert HEADER not in {t for _, t in marked(pgs)}
    assert marked(pages(2)) == []


def test_speaker_label_at_the_top_is_never_furniture():
    pgs = pages()
    for p in pgs:
        p[0]["text"] = "Moderator:"
    assert "Moderator:" not in {t for _, t in marked(pgs)}


def test_figures_that_differ_do_not_make_a_line_repeat():
    pgs = pages()
    for i, p in enumerate(pgs):
        p[0]["text"] = f"Revenue rose {i + 3} percent in the"
    assert not any(t.startswith("Revenue") for _, t in marked(pgs))


def stream(*rows):
    return [(t, f, p) for t, f, p in rows]


def test_cut_only_between_the_rows_printed_around_it():
    s = stream(("we expect the new kiln to", False, 1), (FOOTER, True, 1), (HEADER, True, 2),
               ("start in March.", False, 2))
    text = f"we expect the new kiln to {FOOTER} {HEADER} start in March."
    spans, unproven = cf.find_cuts(text, s)
    assert cf.apply_cuts(text, spans)[0] == "we expect the new kiln to start in March."
    assert unproven == []


def test_the_name_said_aloud_is_never_cut():
    s = stream(("I joined", False, 1), ("last year.", False, 1), (HEADER, True, 2), ("Margins held.", False, 2))
    text = f"I joined {HEADER} last year. {HEADER} Margins held."
    spans, _ = cf.find_cuts(text, s)
    assert cf.apply_cuts(text, spans)[0] == f"I joined {HEADER} last year. Margins held."


def test_unproven_place_is_flagged_and_kept():
    s = stream(("some other line", False, 1), (HEADER, True, 2), ("another line", False, 2))
    spans, unproven = cf.find_cuts(f"we at {HEADER} are pleased", s)
    assert spans == [] and unproven == [HEADER]


def test_build_keeps_the_removed_rows_as_leftovers():
    texts = ["\n".join([HEADER, f"Moderator: Welcome to part {n}, over to Asha Rao.", f"Asha Rao: We grew {n}0 percent.",
                        "Demand was firm and", f"orders rose in region {n} again.", FOOTER]) for n in range(1, 5)]
    pgs = ct.pages_from_text(texts)
    res = ct.parse_document(pgs, raw_pages=pgs)
    assert res["turns"] and not any(HEADER in t["text"] or FOOTER in t["text"] for t in res["turns"])
    kept = [x for x in res["leftovers"] if x["bucket"] == "page_header_footer"]
    assert {HEADER, FOOTER} <= {x["text"] for x in kept}


def test_repair_apply_and_undo(tmp_path):
    db = str(tmp_path / "calls.sqlite")
    old = f"we expect the new kiln to {FOOTER} start in March."
    conn = sqlite3.connect(db)
    for stmt in ct.SCHEMA:
        conn.execute(stmt)
    conn.execute("INSERT INTO documents(doc_id, source_path) VALUES(1, 'x.pdf')")
    conn.execute("INSERT INTO turns(turn_id, doc_id, turn_no, speaker, speaker_sure, page_start, page_end, text,"
                 " struck_json) VALUES(7, 1, 1, 'Asha Rao', 1, 1, 2, ?, '[]')", (old,))
    conn.execute("INSERT INTO turns_fts(rowid, text, speaker) VALUES(7, ?, 'Asha Rao')", (old,))
    conn.execute("INSERT INTO statements(stmt_id, doc_id, stmt_no, turn_no, page, offset_start, offset_end)"
                 " VALUES(3, 1, 1, 1, 1, 0, ?)", (len(old),))
    conn.execute("INSERT INTO statements_fts(rowid, sentence) VALUES(3, ?)", (old,))
    conn.commit()
    conn.close()
    pgs = pages()
    pgs[0][2]["text"] = "we expect the new kiln to"
    pgs[1][1]["text"] = "start in March."
    for p in pgs:
        del p[0]  # footer only
    plan = cf.make_plan(db, extract=lambda _: pgs)
    assert cf.summary(plan)["turns_changed"] == 1

    def state():
        c = sqlite3.connect(db)
        out = (c.execute("SELECT text FROM turns").fetchone()[0],
               c.execute("SELECT offset_start, offset_end FROM statements").fetchone(),
               c.execute("SELECT COUNT(*) FROM turns_fts WHERE turns_fts MATCH 'lantern'").fetchone()[0],
               c.execute("SELECT COUNT(*) FROM statements_fts WHERE statements_fts MATCH 'lantern'").fetchone()[0])
        c.close()
        return out

    before = state()
    cf.run_plan(db, plan)
    new = "we expect the new kiln to start in March."
    assert state() == (new, (0, len(new)), 0, 0)
    c = sqlite3.connect(db)
    assert c.execute("SELECT removed FROM furniture_cuts").fetchone()[0].strip() == FOOTER
    c.close()
    cf.run_plan(db, plan, forward=False)
    assert state() == before == (old, (0, len(old)), 1, 1)


def test_a_statement_that_was_only_furniture_is_not_returned(tmp_path):
    db = str(tmp_path / "calls.sqlite")
    conn = sqlite3.connect(db)
    for stmt in ct.SCHEMA:
        conn.execute(stmt)
    text = "We expect 12% growth."
    conn.execute("INSERT INTO documents(doc_id, doc_hash, source_path) VALUES(1, 'h', 'x.pdf')")
    conn.execute("INSERT INTO turns(turn_id, doc_id, turn_no, speaker, speaker_sure, page_start, page_end, text,"
                 " struck_json) VALUES(7, 1, 1, 'Asha Rao', 1, 1, 1, ?, '[]')", (text,))
    conn.executemany("INSERT INTO statements(stmt_id, doc_id, stmt_no, turn_no, page, offset_start, offset_end)"
                     " VALUES(?, 1, ?, 1, 1, ?, ?)", [(3, 1, 0, len(text)), (4, 2, len(text), len(text))])
    conn.commit()
    conn.close()
    assert [s["sentence"] for s in ct.get_statements(db, "h")] == [text]


def test_letter_spaced_page_footer_with_numbers_is_furniture():
    # Real MARUTI doc 148/135/136 shapes: "P a g e 2 | 13" and "... 2 | P a g e".
    words = ("alpha", "beta", "gamma", "delta")
    pgs1 = [[row(p, 100, f"remarks covering {words[p - 1]}"),
             row(p, 781, "1 | P a g e" if p == 1 else f"P a g e {p} | 13"),
             row(p, 795, "Alpha Motors Conference Call Transcript 29 October 2024")]
            for p in range(1, 5)]
    got1 = {t for _, t in marked(pgs1)}
    assert "P a g e 2 | 13" in got1 and "P a g e 4 | 13" in got1 and "1 | P a g e" in got1
    assert not any(t.startswith("remarks covering") for t in got1)

    pgs2 = [[row(p, 100, f"remarks covering {words[p - 1]}"),
             row(p, 780, f"Alpha Motors Conference Call Transcript, 27th April 2021 {p} | P a g e")]
            for p in range(1, 5)]
    got2 = {t for _, t in marked(pgs2)}
    assert len(got2) == 4 and not any(t.startswith("remarks covering") for t in got2)


def test_letter_spaced_page_footer_cut_from_turn_text():
    s = stream(("disconnection. Thank you for using the", False, 13),
               ("P a g e 13 | 13", True, 13),
               ("Alpha Motors Conference Call Transcript 29 October 2024", True, 13))
    text = "disconnection. Thank you for using the P a g e 13 | 13"
    spans, unproven = cf.find_cuts(text, s)
    assert cf.apply_cuts(text, spans)[0] == "disconnection. Thank you for using the"
    assert unproven == []

    s2 = stream(("catering to", False, 2),
                ("Alpha Motors Conference Call Transcript, 27th April 2021 2 | P a g e", True, 2),
                ("specific needs of every member", False, 3))
    text2 = "catering to Alpha Motors Conference Call Transcript, 27th April 2021 2 | P a g e specific needs of every member"
    spans2, unproven2 = cf.find_cuts(text2, s2)
    assert cf.apply_cuts(text2, spans2)[0] == "catering to specific needs of every member"
    assert unproven2 == []


def test_cover_list_and_safe_harbour_before_first_spoken_line_are_not_turns():
    p1 = [
        {"pno": 1, "y0": 166, "x0": 86, "bold": False, "text": "Alpha Bank Q3 FY19 Earnings Conference Call"},
        {"pno": 1, "y0": 210, "x0": 224, "bold": True, "text": "January 21, 2019"},
        {"pno": 1, "y0": 564, "x0": 72, "bold": True, "text": "MANAGEMENT: MR. ANIL RAO: MD & CEO"},
        {"pno": 1, "y0": 580, "x0": 178, "bold": True, "text": "MR. BINA SHAH: GROUP CFO"},
        {"pno": 1, "y0": 600, "x0": 178, "bold": True, "text": "MR. CHIRAG DEV: PRESIDENT - RETAIL LIABILITIES &"},
        {"pno": 1, "y0": 616, "x0": 178, "bold": True, "text": "BRANCH BANKING"},
    ]
    p2 = [
        {"pno": 2, "y0": 90, "x0": 72, "bold": True, "text": "Safe Harbour"},
        {"pno": 2, "y0": 112, "x0": 72, "bold": False,
         "text": "This document contains certain forward-looking statements based on current expectations."},
    ]
    p3 = [
        {"pno": 3, "y0": 100, "x0": 72, "bold": False,
         "text": "Moderator: Good day, ladies and gentlemen, and welcome to the earnings call."},
        {"pno": 3, "y0": 130, "x0": 72, "bold": False,
         "text": "Anil Rao: Good evening friends. Our revenue grew 12 percent this quarter."},
        {"pno": 3, "y0": 160, "x0": 72, "bold": False,
         "text": "Bina Shah: Thank you Anil. Net profit stood at Rs. 1,291 crore for the quarter."},
        {"pno": 3, "y0": 190, "x0": 72, "bold": False,
         "text": "Moderator: We will now begin the question and answer session."},
    ]
    pgs = [p1, p2, p3]
    res = ct.parse_document(pgs, raw_pages=pgs)
    assert res["turns"]
    assert res["turns"][0]["speaker"] == "Moderator"
    assert not any("Safe Harbour" in t["text"] for t in res["turns"])
    assert not any("CHIRAG DEV" in t["speaker"] for t in res["turns"])


def test_cover_heading_before_safe_harbour_is_not_turn():
    p1 = [
        {"pno": 1, "y0": 166, "x0": 177, "bold": True, "text": "Alpha Bank Limited"},
        {"pno": 1, "y0": 200, "x0": 187, "bold": True, "text": "Q1FY26 Earnings Conference Call"},
        {"pno": 1, "y0": 503, "x0": 72, "bold": True, "text": "Management: Mr. Anil Rao - Managing Director & CEO"},
        {"pno": 1, "y0": 540, "x0": 180, "bold": True, "text": "Mr. Chirag Dev - Head, Commercial Banking"},
    ]
    p2 = [
        {"pno": 2, "y0": 90, "x0": 72, "bold": True, "text": "Safe Harbour"},
        {"pno": 2, "y0": 112, "x0": 72, "bold": False,
         "text": "This document contains certain forward-looking statements based on current expectations."},
    ]
    p3 = [
        {"pno": 3, "y0": 100, "x0": 72, "bold": False,
         "text": "Moderator: Ladies and gentlemen, good day and welcome to the earnings call."},
        {"pno": 3, "y0": 130, "x0": 72, "bold": False,
         "text": "Anil Rao: Thank you so much. Good evening everyone, glad to join you today."},
        {"pno": 3, "y0": 160, "x0": 72, "bold": False,
         "text": "Moderator: We will now begin the question and answer session."},
    ]
    pgs = [p1, p2, p3]
    res = ct.parse_document(pgs, raw_pages=pgs)
    assert res["turns"] and res["turns"][0]["speaker"] == "Moderator"
    assert not any("Safe Harbour" in t["text"] for t in res["turns"])
    assert not any("Chirag Dev" in t["speaker"] for t in res["turns"])


def test_spoken_safe_harbour_is_kept():
    pgs = [[
        {"pno": 1, "y0": 100, "x0": 72, "bold": False,
         "text": "Moderator: Good day and welcome to the call. Before we start, note the safe harbour statement."},
        {"pno": 1, "y0": 130, "x0": 72, "bold": False,
         "text": "Anil Rao: Thank you. Our revenue grew 10 percent this quarter."},
        {"pno": 1, "y0": 160, "x0": 72, "bold": False,
         "text": "Moderator: Thank you very much. Ladies and gentlemen, please ask questions."},
    ]]
    res = ct.parse_document(pgs, raw_pages=pgs)
    assert res["turns"] and "safe harbour" in res["turns"][0]["text"].lower()


def test_board_of_directors_meeting_is_not_call_date():
    # Real SANGHVIMOV p3 board meeting mention vs p1 title call date.
    cands = [
        {"page": 1, "printed": "May 22, 2025", "date_iso": "2025-05-22",
         "cue_class": "weak", "cue_subtype": "title",
         "words": 'Q4 FY2024-2025 Post Earnings Conference Call" May 22, 2025'},
        {"page": 3, "printed": "20 May, 2025", "date_iso": "2025-05-20",
         "cue_class": "strong", "cue_subtype": "held on",
         "words": "The Board of Directors in their meeting held on 20 May, 2025 , have approved a capex plan"},
    ]
    import datetime as _dt
    res = ct._settle_one(cands, None, _dt.date(2026, 12, 25))
    assert res["call_date"] == "2025-05-22"
    assert res["call_date_state"] == "printed only"
