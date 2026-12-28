"""Round 6 regression tests: v4 label decisions kept, no wrong sure speakers,
first-line labels stay cured, Question lines become unsure turns, 16495 words back."""
from __future__ import annotations
import os, re, sqlite3, sys
from collections import Counter
from pathlib import Path
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from reality_engine.scripts import call_turns as ct
from reality_engine.scripts import call_build_check as bc

V4_DB = Path("C:/RE/calls_full/calls_v4.sqlite")
pytestmark = pytest.mark.skipif(
    not V4_DB.exists(), reason="needs the HP v4 call store and the call PDFs it names (C:/RE/calls_full)")
WORD_RE = re.compile(r"[a-z0-9]+")
NAMED = [6871, 6872, 726, 14312, 10637, 10244, 10246, 10635]

# reviewer's calls: speakers that must equal v4's speaker at that turn
REVIEWER = {
    11866: [(1, "Vishal Periwal"), (5, "Moderator")],
    790: [(3, "Sunil Kansal"), (4, "Yogesh Malhotra")],
    3986: [(2, "Smt. Parminder Chopra")],
    8011: [(5, "R. G. Agarwal")],
    11611: [(4, "Mr. Arvind Kumar Chauhan")],
    4538: [(4, "Mr. Mayur Matani"), (7, "Shirish Pardeshi"), (12, "Mr. Sagar Malviya,")],
    13667: [(91, "PL Murugappan")],
}


def _doc(doc_id):
    c = sqlite3.connect(f"file:{V4_DB}?mode=ro", uri=True)
    try:
        row = c.execute("select source_path,symbol from documents where doc_id=?", (doc_id,)).fetchone()
        assert row
        return row
    finally:
        c.close()


def _words(s):
    return WORD_RE.findall((s or "").lower())


@pytest.mark.parametrize("doc_id,turns", sorted(REVIEWER.items()))
def test_reviewer_calls_keep_v4_speaker_at_cited_turns(doc_id, turns):
    path, sym = _doc(doc_id)
    res = ct.parse_call(str(path), symbol=sym, known_at=None)
    assert res["status"] == "ok", (doc_id, res["status"], res["status_reason"])
    for tn, expected in turns:
        assert tn <= len(res["turns"]), (doc_id, tn, len(res["turns"]))
        assert res["turns"][tn - 1]["speaker"] == expected, (doc_id, tn, res["turns"][tn - 1]["speaker"])
    for t in res["turns"]:
        ok, _ = bc.label_name_designation(t["printed_label"])
        assert ok, (doc_id, t["turn_no"], t["printed_label"])


@pytest.mark.parametrize("doc_id", NAMED)
def test_eight_first_line_calls_stay_cured(doc_id):
    path, sym = _doc(doc_id)
    res = ct.parse_call(str(path), symbol=sym, known_at=None)
    assert res["status"] == "ok", (doc_id, res["status"], res["status_reason"])
    acc = set(_words(res.get("raw", "")[:0]))
    for t in res["turns"]:
        ok, lw = bc.label_name_designation(t["printed_label"])
        assert ok, (doc_id, t["turn_no"], t["printed_label"])
        acc.update(_words(t["text"]))
        acc.update(lw)
        assert not re.search(r"[-–—]\s*$", t["printed_label"] or ""), (doc_id, t["printed_label"])
    for lf in res["leftovers"]:
        acc.update(_words(lf["text"]))
    import pymupdf
    doc = pymupdf.open(str(path))
    try:
        raw = "\n".join(p.get_text("text") for p in doc)
    finally:
        doc.close()
    missing = set(_words(raw)) - acc
    assert not missing, (doc_id, sorted(missing)[:10])


def test_6871_first_line_speech_cured_from_stored_v4_label():
    c = sqlite3.connect(f"file:{V4_DB}?mode=ro", uri=True)
    rows = c.execute("select speaker,printed_label,text from turns where doc_id=? order by turn_no", (6871,)).fetchall()
    c.close()
    turns = [{"speaker": s, "printed_label": l, "text": t} for s, l, t in rows]
    assert ct.cure_turn_labels(turns) > 0
    phrase = "So we are investing in AI and ML already. And we are actually working with a"
    hits = [t for t in turns if phrase in t["text"]]
    assert len(hits) == 1
    assert hits[0]["printed_label"] == "Avinash"
    assert hits[0]["text"].startswith(phrase)
    for t in turns:
        assert bc.label_name_designation(t["printed_label"])[0], t["printed_label"]


def test_cure_turn_labels_on_all_v4_invalid_labels_keeps_words():
    c = sqlite3.connect(f"file:{V4_DB}?mode=ro", uri=True)
    bad = []
    for did, tn, sp, lab in c.execute(
            "select d.doc_id,t.turn_no,t.speaker,t.printed_label from turns t "
            "join documents d using(doc_id)"):
        if not bc.label_name_designation(lab)[0]:
            bad.append((did, tn, sp, lab or ""))
    c.close()
    assert len(bad) == 657
    for did, tn, sp, lab in bad:
        t = {"speaker": sp, "printed_label": lab, "text": ""}
        ct.cure_turn_labels([t])
        assert bc.label_name_designation(t["printed_label"])[0], (did, tn, t["printed_label"])
        old = Counter(_words(lab))
        new = Counter(_words((t["printed_label"] or "") + " " + (t.get("text") or "")))
        assert not (old - new), (did, tn, dict(old - new))


@pytest.mark.parametrize("doc_id,min_q", [(2474, 14), (2475, 13), (2477, 13)])
def test_question_lines_become_unknown_unsure_turns(doc_id, min_q):
    path, sym = _doc(doc_id)
    res = ct.parse_call(str(path), symbol=sym, known_at=None)
    q = [t for t in res["turns"] if t.get("label_style") == "question"]
    assert len(q) >= min_q, (doc_id, len(q))
    assert all(t["speaker"] == "Unknown Speaker" and t["speaker_sure"] == 0
               and t["printed_label"] == "Question:" for t in q)


def test_question_dash_phrase_not_treated_as_question_label():
    path, sym = _doc(13667)
    res = ct.parse_call(str(path), symbol=sym, known_at=None)
    assert len(res["turns"]) == 224
    assert not any(t.get("label_style") == "question" for t in res["turns"])
    assert res["turns"][90]["speaker"] == "PL Murugappan"


def test_16495_lost_words_restored_by_general_extraction_fix():
    path, sym = _doc(16495)
    res = ct.parse_call(str(path), symbol=sym, known_at=None)
    assert res["status"] == "ok"
    assert any("So for FY2019 you are working with a revenue growth of 15%" in (t["text"] or "")
               for t in res["turns"])
