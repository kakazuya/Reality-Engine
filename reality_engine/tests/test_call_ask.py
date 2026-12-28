"""Tests for call_ask.py (T-263): model tools over the call-turn store."""
from __future__ import annotations
import csv
import hashlib
import json
import os
import sqlite3
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from reality_engine.scripts import call_ask as ca, call_company as cc
from reality_engine.scripts import call_turns as ct

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")


def _pdf(path, lines, paginate=False):
    import pymupdf
    doc = pymupdf.open()
    page = doc.new_page()
    y = 50
    for line in lines:
        if y > 800:
            page = doc.new_page()
            y = 50
        page.insert_text((50, y), line, fontsize=9)
        y += 14
    doc.save(str(path))
    doc.close()
    return str(path)


def _sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def _acme_lines(day, quarter):
    return ["Acme Limited", f"{quarter} Earnings Conference Call", day,
            "MANAGEMENT: MR. ANIL KUMAR - CHIEF FINANCIAL OFFICER",
            "MODERATOR: MR. VIKRAM SURYAVANSHI - ABC SECURITIES",
            "Moderator: Welcome. First question from Neha. Please go ahead.",
            "Neha: What is the margin and capex plan?",
            "Anil Kumar: Margins were 12% and we expect 14% next quarter. Capex will be 300 crore next year.",
            "Anil Kumar: Capacity expansion completes in December.",
            "Moderator: Thank you. Next question please.",
            "Ravi: And the order book position?",
            "Anil Kumar: Order book stands at 900 crore."]


def _beta_lines(day, quarter):
    return ["Beta Industries Limited", f"{quarter} Earnings Conference Call", day,
            "MANAGEMENT: MR. RAJ MEHTA - MANAGING DIRECTOR",
            "MODERATOR: MS. SARA KHAN - DEF CAPITAL",
            "Moderator: Welcome. First question from Omar. Please go ahead.",
            "Omar: How is demand looking this year?",
            "Raj Mehta: Demand grew 8% this quarter. Margin pressure from freight continues."]


def make_identity_catalogue(tmp_path):
    """Tiny identity side database (docs/IDENTITY.md shape): ACME was once
    'Acme Widgets Private Limited', BETAIND is a near-name neighbour."""
    import duckdb
    path = str(tmp_path / "identity.duckdb")
    con = duckdb.connect(path)
    con.execute("CREATE TABLE security(security_id VARCHAR, isin_current VARCHAR, "
                "name_current VARCHAR, nse_symbol_current VARCHAR)")
    con.execute("CREATE TABLE security_name(security_id VARCHAR, attr VARCHAR, value VARCHAR, "
                "valid_from DATE, valid_to DATE, source VARCHAR)")
    secs = [("SEC_ACME", "INE000A01001", "Acme Limited", "ACME"),
            ("SEC_BETA", "INE000B01002", "Beta Industries Limited", "BETAIND"),
            ("SEC_GREEN", "INE000G01003", "GREENPANEL INDUSTRIES LIMITED", "GREENP"),
            ("SEC_ANUP", "INE000N01004", "ANUPAM RASAYAN INDIA LTD", "ANUPAM")]
    con.executemany("INSERT INTO security VALUES (?,?,?,?)", secs)
    names = []
    for sid, isin, name, sym in secs:
        names += [(sid, "isin", isin, None, None, "test"),
                  (sid, "nse_symbol", sym, None, None, "test"),
                  (sid, "name", name, None, None, "test")]
    names.append(("SEC_ACME", "nse_symbol", "ACME", "2001-01-01", None, "test"))
    names.append(("SEC_BETA", "nse_symbol", "BETAIND", "2001-01-01", None, "test"))
    names.append(("SEC_ANUP", "nse_symbol", "ANUPAM", "2001-01-01", None, "test"))
    names.append(("SEC_ACME", "name", "Acme Widgets Private Limited",
                  "2010-01-01", "2020-01-01", "namechange test"))
    names.append(("SEC_ACME", "nse_symbol", "ACMEOLD", "2010-01-01", "2020-01-01",
                  "symbolchange test"))
    con.executemany("INSERT INTO security_name VALUES (?,?,?,?,?,?)", names)
    con.close()
    return path


def _build(tmp_path, db, filename="company.sqlite"):
    path = tmp_path / filename
    cc.build(cc.documents(db), tmp_path / "identity.duckdb", path)
    os.environ["CALL_IDENTITY_DB"] = str(path)


def make_store(tmp_path):
    """Two Acme calls (2024-04-20 filed 2024-04-22 sure=1; 2025-07-21 filed empty),
    one Beta call (2024-05-10 filed 2024-05-20 sure=0), one unsplittable cover.
    Returns (db, hashes dict)."""
    p1 = _pdf(tmp_path / "acme1.pdf", _acme_lines("April 20, 2024", "Q1 FY25"))
    p2 = _pdf(tmp_path / "acme2.pdf", _acme_lines("July 21, 2025", "Q2 FY26"))
    p3 = _pdf(tmp_path / "beta1.pdf", _beta_lines("May 10, 2024", "Q4 FY24"))
    p4 = _pdf(tmp_path / "cover.pdf", ["Acme Limited", "Intimation of conference call",
                                       "The company will hold a call on Friday.Transcript link attached."])
    db = str(tmp_path / "calls.sqlite")
    ct.build_store([{"path": p1, "symbol": "ACME"}, {"path": p2, "symbol": "ACME"},
                    {"path": p3, "symbol": "BETAIND"}, {"path": p4, "symbol": "ACME"}], db)
    hashes = {"acme1": _sha(p1), "acme2": _sha(p2), "beta1": _sha(p3), "cover": _sha(p4)}
    filing = tmp_path / "filing.csv"
    with open(filing, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["doc_hash", "symbol", "isin", "exchange", "filed_at", "source_url",
                    "announcement_id", "how", "sure", "reason"])
        w.writerow([hashes["acme1"], "ACME", "INE000A01001", "BSE", "2024-04-22 17:32",
                    "https://example.invalid/a.pdf", "ann1", "same file at the exchange", "1", ""])
        w.writerow([hashes["acme2"], "ACME", "INE000A01001", "BSE", "", "", "", "", "0",
                    "no_matching_bse_announcement_for_document"])
        w.writerow([hashes["beta1"], "BETAIND", "INE000B01002", "BSE", "2024-05-20 10:00",
                    "https://example.invalid/b.pdf", "ann2", "name and date", "0",
                    "matched_announcement_attachment_size_differs"])
        w.writerow([hashes["cover"], "ACME", "INE000A01001", "BSE", "", "", "", "", "1", ""])
    ca.add_filing(str(filing), db)
    make_identity_catalogue(tmp_path)
    _build(tmp_path, db)
    return db, hashes


# ---------------- find_company ----------------

def test_find_company_by_symbol_name_and_isin(tmp_path):
    db, _ = make_store(tmp_path)
    r = ca.find_company("ACME", db=db)
    assert r["found"] and r["found"] is True
    c = r["candidates"][0]
    assert c["symbol"] == "ACME" and c["isin"] == "INE000A01001"
    assert "Acme" in c["company"]
    assert c["calls_total"] >= 2
    r2 = ca.find_company("Acme Limited", db=db)
    assert any(x["symbol"] == "ACME" for x in r2["candidates"])
    r3 = ca.find_company("INE000B01002", db=db)
    assert r3["found"] and r3["candidates"][0]["symbol"] == "BETAIND"
    r4 = ca.find_company("NoSuchCompanyXYZ", db=db)
    assert r4["found"] is False and r4["message"].startswith("not found:")


def test_find_company_several_fits_never_chosen(tmp_path):
    db, h = make_store(tmp_path)
    # rename Beta's printed company to Acme Limited too: same name, other ISIN
    con = sqlite3.connect(db)
    con.execute("UPDATE documents SET company_printed='Acme Limited' WHERE symbol='BETAIND'")
    con.commit(); con.close()
    r = ca.find_company("Acme Limited", db=db)
    syms = {x["symbol"] for x in r["candidates"]}
    assert syms == {"ACME"}  # printed names do not enter lookup
    r2 = ca.search_calls(["margin"], company="Acme Limited", db=db)
    assert r2["found"] is True
    assert all(x["doc_hash"] in {h["acme1"], h["acme2"]} for x in r2["hits"])


# ---------------- list_calls ----------------

def test_list_calls_fields_and_unsplittable(tmp_path):
    db, h = make_store(tmp_path)
    r = ca.list_calls("ACME", db=db)
    assert r["found"] is True
    calls = r["calls"]
    dates = [c["call_date"] for c in calls]
    assert "2024-04-20" in dates and "2025-07-21" in dates
    c1 = next(c for c in calls if c["doc_hash"] == h["acme1"])
    assert c1["quarter"] == "Q1 FY25"  # as printed
    assert c1["filed_at"] == "2024-04-22 17:32"
    assert c1["filed_at_known"] is True and c1["filed_at_sure"] is True
    assert c1["known_at"] == "2024-04-22"
    assert c1["pages"] >= 1 and c1["turns"] >= 7
    assert c1["state"] == c1["status"]
    mgmt = c1["management_participants"]
    assert any("ANIL KUMAR" in (p.get("name") or "") for p in mgmt)
    # unsplittable cover call is listed with its state, never hidden
    assert any(c["doc_hash"] == h["cover"] for c in calls)
    cov = next(c for c in calls if c["doc_hash"] == h["cover"])
    assert cov["state"] != "usable" and cov["turns"] == 0 or "unsplittable" in cov["state"]


def test_list_calls_filed_at_unknown_and_sure0(tmp_path):
    db, h = make_store(tmp_path)
    r = ca.list_calls("ACME", db=db)
    c2 = next(c for c in r["calls"] if c["doc_hash"] == h["acme2"])
    assert c2["filed_at"] is None and c2["filed_at_known"] is False
    assert c2["filed_at_unknown"] is True
    assert c2["known_at"] == "2025-08-20"  # call date 2025-07-21 + 30 days
    rb = ca.list_calls("BETAIND", db=db)
    b1 = rb["calls"][0]
    assert b1["filed_at_sure"] is False  # sure 0 is marked


def test_list_calls_as_of_uses_filed_at_not_call_date(tmp_path):
    db, _ = make_store(tmp_path)
    # one day after the call but before filing: nothing known yet
    r = ca.list_calls("ACME", to="2024-12-31", as_of="2024-04-21", db=db)
    assert not r["found"]
    r2 = ca.list_calls("ACME", as_of="2024-04-22", db=db)
    assert any(c["call_date"] == "2024-04-20" for c in r2["calls"])
    # empty filed_at call counts only from call+30d
    r3 = ca.list_calls("ACME", as_of="2025-08-19", db=db)
    assert not any(c["call_date"] == "2025-07-21" for c in r3["calls"])
    r4 = ca.list_calls("ACME", as_of="2025-08-20", db=db)
    assert any(c["call_date"] == "2025-07-21" for c in r4["calls"])
    assert "hidden_not_known" not in r3 and r3["company"]["calls_total"] == 1


# ---------------- search_calls ----------------

def test_search_words_alone_and_counts(tmp_path):
    db, _ = make_store(tmp_path)
    r = ca.search_calls(["margin", "capex"], db=db, limit=2)
    assert r["found"] is True and r["total"] >= 2
    assert r["shown"] == 2 and r["remaining"] == r["total"] - 2
    assert r["how"]  # how to get the rest (offset)
    r2 = ca.search_calls(["margin", "capex"], db=db, limit=2, offset=2)
    assert r2["offset"] == 2
    keys1 = {(h["doc_hash"], h["turn_no"]) for h in r["hits"]}
    keys2 = {(h["doc_hash"], h["turn_no"]) for h in r2["hits"]}
    assert not keys1 & keys2  # paging does not repeat
    assert r["total"] == r2["total"]  # total stable across paging


def test_search_snippet_exact_and_fields(tmp_path):
    db, _ = make_store(tmp_path)
    r = ca.search_calls(["capex"], company="ACME", db=db)
    assert r["found"]
    hit = next(h for h in r["hits"] if "300 crore" in h["snippet"])
    assert hit["role"] == "management"
    assert hit["speaker"] and hit["role"] == "management"
    assert hit["page"] >= 1 and hit["turn_no"] >= 1
    assert hit["answers_question"] == 1  # an answer names the question it answers
    assert hit["call_date"] == "2024-04-20" or hit["call_date"] == "2025-07-21"


def test_search_role_and_kind_filters(tmp_path):
    db, _ = make_store(tmp_path)
    r = ca.search_calls(["margin"], role="management", db=db)
    assert r["found"] and all(h["role"] == "management" for h in r["hits"])
    rq = ca.search_calls(["margin"], kind="question", db=db)
    assert rq["found"] and all(h["kind"] == "question" for h in rq["hits"])
    ru = ca.search_calls(["order"], role="unknown", db=db)
    assert ru["found"] and all(h["role"] == "unknown" for h in ru["hits"])  # Ravi stays unknown


def test_search_analyst_said_by_and_unsure_speaker(tmp_path):
    db, _ = make_store(tmp_path)
    r = ca.search_calls(["margin"], company="ACME", db=db)
    q = next(h for h in r["hits"] if h["kind"] == "question")
    assert q["role"] == "analyst" and q["said_by"] == "analyst"
    # force one turn unsure; the guess must never be served alone
    con = sqlite3.connect(db)
    con.execute("UPDATE turns SET speaker_sure=0, speaker_reason='heading in speech' "
                "WHERE text LIKE 'Margins were 12%'")
    con.commit(); con.close()
    r2 = ca.search_calls(["Margins"], company="ACME", db=db)
    h2 = next(h for h in r2["hits"] if "Margins were" in h["snippet"] or "Margins were" in h.get("text", ""))
    assert h2["speaker"] == "unsure" and "heading in speech" in h2["speaker_reason"]


def test_search_as_of_and_from_to(tmp_path):
    db, _ = make_store(tmp_path)
    r = ca.search_calls(["margin"], as_of="2024-04-21", db=db)
    assert not any(h["call_date"] == "2024-04-20" for h in r["hits"])
    r2 = ca.search_calls(["margin"], from_="2025-01-01", to="2025-12-31", db=db)
    assert all(h["call_date"] == "2025-07-21" for h in r2["hits"])


def test_search_refuses_empty_words(tmp_path):
    db, _ = make_store(tmp_path)
    r = ca.search_calls(["  ", "OR", "*"], db=db)
    assert r["found"] is False and r.get("refused") is True


# ---------------- read_turns ----------------

def test_read_turns_by_turn_numbers(tmp_path):
    db, h = make_store(tmp_path)
    r = ca.read_turns(h["acme1"][:16], turns=[2, 3, 4], db=db)
    assert r["found"]
    assert [t["turn_no"] for t in r["turns"]] == [2, 3, 4]  # in order
    assert "What is the margin" in r["turns"][0]["text"]
    assert r["turns"][1]["page"] >= 1
    assert r["total"] == 3 and r["shown"] == 3


def test_read_turns_question_with_all_answers(tmp_path):
    db, h = make_store(tmp_path)
    r = ca.read_turns(h["acme1"], question_no=1, db=db)
    assert r["found"]
    kinds = [(t["turn_no"], t["kind"]) for t in r["turns"]]
    assert kinds[0][1] == "question"
    answers = [t for t in r["turns"] if t["kind"] == "answer"]
    assert len(answers) >= 2  # both Anil turns answer question 1
    assert all(t["answers_question"] == 1 for t in answers)
    texts = " ".join(t["text"] for t in answers)
    assert "Margins were 12%" in texts and "Capacity expansion" in texts


def test_read_turns_long_text_offsets_never_silent(tmp_path):
    db, h = make_store(tmp_path)
    long_lines = ["Anil Kumar: Capex guidance sentence repeated here."] + \
                 ["Capex guidance sentence repeated here."] * 60
    lines = _acme_lines("April 20, 2024", "Q1 FY25") + long_lines + [
            "Moderator: Thank you. Next question please.",
            "Neha: And debt?", "Anil Kumar: Debt is nil."]
    p = _pdf(tmp_path / "long.pdf", lines)
    db2 = str(tmp_path / "long.sqlite")
    ct.build_store([{"path": p, "symbol": "ACME"}], db2)
    hh = _sha(p)
    long_no = next(t["turn_no"] for t in ct.lookup(db2, words="guidance sentence repeated")["rows"]
                   if len(t["text"]) > 1000)
    r = ca.read_turns(hh, turns=[long_no], db=db2, text_max_chars=200)
    t = r["turns"][0]
    full = t["text"]
    assert t["text_total_chars"] > 200 or len(full) <= 200
    if t["text_truncated"]:
        assert t["text_remaining_chars"] > 0 and t["text_next_from"] == len(full)
        r3 = ca.read_turns(hh, turns=[long_no], db=db2, text_from=t["text_next_from"])
        assert r3["turns"][0]["text"]  # continuation returns the rest, not empty
        joined = full + r3["turns"][0]["text"]
        assert "Capex guidance sentence repeated" in joined


def _clone_turns(db, doc_hash, texts):
    """Append turns with the given texts to one stored call (paging fixtures)."""
    con = sqlite3.connect(db)
    doc_id, base = con.execute("SELECT doc_id, COALESCE(MAX(turn_no),0) FROM turns "
                               "WHERE doc_id=(SELECT doc_id FROM documents WHERE doc_hash=?)",
                               (doc_hash,)).fetchone()
    src = con.execute("SELECT speaker, role, speaker_sure, speaker_reason, printed_label, "
                      "role_source, kind, question_no, answers_question, page_start, page_end "
                      "FROM turns WHERE doc_id=? ORDER BY turn_no LIMIT 1", (doc_id,)).fetchone()
    for i, text in enumerate(texts):
        tn = base + 1 + i
        cur = con.execute(
            "INSERT INTO turns(doc_id,turn_no,speaker,role,speaker_sure,speaker_reason,printed_label,"
            "role_source,role_proof,kind,kind_proof,question_no,answers_question,page_start,page_end,"
            "text,struck_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (doc_id, tn, src[0], src[1], src[2], src[3], src[4], src[5], None, src[7], None,
             src[8], None, src[9], src[10], text, "[]"))
        con.execute("INSERT INTO turns_fts(rowid,text,speaker) VALUES(?,?,?)",
                    (cur.lastrowid, text, src[0]))
    con.commit(); con.close()
    return base


def test_search_paging_walk_every_turn_once(tmp_path):
    db, h = make_store(tmp_path)
    _clone_turns(db, h["acme1"], [f"Margin point number {i} for paging." for i in range(650)])
    seen, offset = [], 0
    for _ in range(200):
        r = ca.search_calls(["margin"], company="ACME", db=db, limit=10, offset=offset)
        assert r["found"]
        assert r["shown"] == len(r["hits"])  # never claims more than it shows
        seen += [(x["doc_hash"], x["turn_no"]) for x in r["hits"]]
        if r["remaining"] == 0:
            total = r["total"]
            break
        nxt = r["truncated"]["next_offset"]
        assert nxt == offset + r["shown"]  # the next offset is what was really passed
        offset = nxt
    else:
        raise AssertionError("paging did not terminate")
    assert len(seen) == len(set(seen)) == total  # every selected turn exactly once
    past = ca.search_calls(["margin"], company="ACME", db=db, limit=10, offset=total + 5)
    assert past["found"] is False
    assert "past the end" in past["message"] and str(total) in past["message"]


def test_search_limit30_shows_30(tmp_path):
    db, h = make_store(tmp_path)
    _clone_turns(db, h["acme1"], [f"Margin point {i}." for i in range(60)])
    r = ca.search_calls(["margin"], company="ACME", db=db, limit=30)
    assert r["shown"] == len(r["hits"]) == 30


def test_read_turns_long_never_empty_continuation_joins(tmp_path):
    db, h = make_store(tmp_path)
    texts = [("Long capex sentence number %d with enough words to fill a turn. " % i) * 12
             for i in range(60)]
    base = _clone_turns(db, h["acme1"], texts)
    want = list(range(base + 1, base + 61))
    got, turn_from = {}, 0
    for _ in range(50):
        r = ca.read_turns(h["acme1"], turns=want, turn_from=turn_from, db=db)
        assert r["found"], r
        for t in r["turns"]:
            assert len(t["text"]) > 0  # the size limit never empties a served turn
            got[t["turn_no"]] = t["text"]
        if r["total"] - r["offset"] - r["shown"] <= 0 and "turns_truncated" not in r:
            break
        turn_from = r["turns_truncated"]["next_turn_from"]
    con = sqlite3.connect(db)
    stored = {tn: tx for tn, tx in con.execute(
        "SELECT turn_no, text FROM turns WHERE doc_id=(SELECT doc_id FROM documents WHERE doc_hash=?) "
        "AND turn_no IN (%s)" % ",".join("?" * len(want)), [h["acme1"]] + want)}
    con.close()
    assert got == stored  # following the printed continuation joins to the store text


def test_follow_topic_says_what_it_left_out(tmp_path):
    db, h = make_store(tmp_path)
    _clone_turns(db, h["acme1"], [f"Margin point {i} here." for i in range(9)])
    r = ca.follow_topic("ACME", ["margin"], db=db, per_call=2)
    assert r["found"]
    c1 = next(c for c in r["calls"] if c["call_date"] == "2024-04-20")
    assert c1["matches"] >= 10 and len(c1["hits"]) == 2
    assert c1["left_out"] == c1["matches"] - 2 and c1["more_how"]
    # the printed how-to reaches the left-out places
    s = ca.search_calls(["margin"], company="ACME", from_="2024-04-20", to="2024-04-20", db=db, limit=1)
    assert s["matches_total"] == c1["matches"]


def test_any_of_and_number_groupings(tmp_path):
    db, h = make_store(tmp_path)
    _clone_turns(db, h["acme1"], [
        "Capital expenditure will rise next year for the new plant.",
        "Turnover crossed 1,00,000 crore this year.",
        "Revenue reached 100000 million rupees in the period.",
        "Exports were 100,000 units last quarter."])
    r = ca.search_calls([], any_of=["capex", "capital expenditure"], company="ACME", db=db)
    assert r["found"] and any("Capital expenditure" in x["snippet"] for x in r["hits"])
    for form in ("100000", "1,00,000", "100,000"):
        rn = ca.search_calls([form], company="ACME", db=db, limit=20)
        assert rn["found"], form
        assert rn["total"] >= 3  # plain, western and Indian comma forms all match


def test_snippet_around_densest_place(tmp_path):
    db, h = make_store(tmp_path)
    _clone_turns(db, h["acme1"], [
        "Margin was mentioned once at the very start of this long turn. "
        + "ordinary filler words follow here. " * 30
        + "Net debt and cash borrowings improve together next year."])
    r = ca.search_calls(["margin", "debt", "cash"], company="ACME", db=db)
    assert r["found"]
    hit = next(x for x in r["hits"] if "borrowings improve" in (x.get("text") or x["snippet"])
               or x["snippet"])
    assert "debt" in hit["snippet"] and "cash" in hit["snippet"]


def test_find_company_as_of_and_search_hidden(tmp_path):
    db, _ = make_store(tmp_path)
    r0 = ca.find_company("ACME", as_of="2024-04-21", db=db)
    assert r0["candidates"][0]["alias_only"] and r0["candidates"][0]["calls_total"] == 0
    r1 = ca.find_company("ACME", as_of="2024-04-22", db=db)
    assert r1["candidates"][0]["calls_total"] >= 1
    s = ca.search_calls(["capex"], company="ACME", as_of="2024-04-21", db=db)
    assert s["found"] is False and "hidden_not_known" not in s
    assert "past the end" not in s["message"]


def test_harmless_words_never_crash(tmp_path):
    db, _ = make_store(tmp_path)
    for w in (['"margin"'], ["-"], ["*"], ["₹crore"], ["margin", "-", "*"], ["a'b;c"]):
        r = ca.search_calls(w, db=db)  # must return a dict, never raise
        assert isinstance(r, dict) and "found" in r


def test_read_turns_unknown_call_and_turns(tmp_path):
    db, h = make_store(tmp_path)
    r = ca.read_turns("0" * 16, turns=[1], db=db)
    assert r["found"] is False and r["message"].startswith("not found:")
    r2 = ca.read_turns(h["acme1"], turns=[9999], db=db)
    assert r2["found"] is False


# ---------------- follow_topic ----------------

def test_follow_topic_time_order_few_per_call(tmp_path):
    db, _ = make_store(tmp_path)
    r = ca.follow_topic("ACME", ["capex"], db=db)
    assert r["found"]
    dates = [c["call_date"] for c in r["calls"]]
    assert dates == sorted(dates)
    assert len(dates) >= 2  # both Acme calls
    for c in r["calls"]:
        assert 1 <= len(c["hits"]) <= 3
    assert "verdict" not in json.dumps(r).lower()


def test_follow_topic_as_of(tmp_path):
    db, _ = make_store(tmp_path)
    r = ca.follow_topic("ACME", ["capex"], as_of="2024-04-22", db=db)
    assert [c["call_date"] for c in r["calls"]] == ["2024-04-20"]


# ---------------- CLI / env / filings ----------------

def test_cli_json_stdin_env_store(tmp_path):
    db, _ = make_store(tmp_path)
    env = dict(os.environ, CALL_STORE=db)
    payload = json.dumps({"words": ["capex"], "company": "ACME"})
    p = subprocess.run([sys.executable, "-B", "-m", "reality_engine.scripts.call_ask",
                        "search_calls", "-"], input=payload.encode("utf-8"),
                       capture_output=True, cwd=ROOT, env=env)
    # Git Bash / PowerShell safe: JSON arrives on stdin as UTF-8 bytes
    assert p.returncode == 0, p.stderr.decode()
    out = json.loads(p.stdout.decode("utf-8"))
    assert out["found"] and out["hits"]


def test_cli_refusals_and_errors(tmp_path):
    db, _ = make_store(tmp_path)
    env = dict(os.environ, CALL_STORE=db)
    p = subprocess.run([sys.executable, "-B", "-m", "reality_engine.scripts.call_ask",
                        "search_calls", '{"words": ["*"]}'],
                       capture_output=True, cwd=ROOT, env=env)
    assert p.returncode == 2
    out = json.loads(p.stdout.decode("utf-8"))
    assert out["refused"] is True
    p2 = subprocess.run([sys.executable, "-B", "-m", "reality_engine.scripts.call_ask",
                         "bogus_tool", "{}"], capture_output=True, cwd=ROOT, env=env)
    assert p2.returncode == 2
    env_bad = dict(os.environ, CALL_STORE=str(tmp_path / "missing.sqlite"))
    p3 = subprocess.run([sys.executable, "-B", "-m", "reality_engine.scripts.call_ask",
                         "find_company", '{"text": "ACME"}'],
                        capture_output=True, cwd=ROOT, env=env_bad)
    assert p3.returncode == 1
    out3 = json.loads(p3.stdout.decode("utf-8"))
    assert out3["found"] is False and "database error" in out3["error"]


def test_search_paging_after_a_cut_for_size(tmp_path):
    """Long turns: the reply is cut for size; the pointer must not skip what was cut."""
    db, h = make_store(tmp_path)
    _clone_turns(db, h["acme1"], [f"Margin {i} " + "of the long paragraph " * 40 for i in range(120)])
    seen, offset, cut = [], 0, 0
    for _ in range(100):
        r = ca.search_calls(["margin"], company="ACME", db=db, limit=50, offset=offset)
        assert r["found"] and r["shown"] == len(r["hits"]) and ca._jlen(r) <= ca.MAX_CHARS
        cut += r["shown"] < 50 and r["remaining"] > 0
        seen += [(x["doc_hash"], x["turn_no"]) for x in r["hits"]]
        assert r["remaining"] == r["total"] - offset - r["shown"]
        if not r["remaining"]:
            break
        offset = r["truncated"]["next_offset"]
        assert r["how"].endswith(f"offset={offset}")
    assert cut and len(seen) == len(set(seen)) == r["total"]


# ---------------- catalogue company (T-263): printed line is only a hint ----------------

def _set_printed(db, symbol, printed):
    con = sqlite3.connect(db)
    con.execute("UPDATE documents SET company_printed=? WHERE symbol=?", (printed, symbol))
    con.commit(); con.close()


def test_catalogue_name_wins_and_printed_is_hint_only(tmp_path):
    db, h = make_store(tmp_path)
    _set_printed(db, "ACME", "Industries Limited")  # the Greenpanel-style garble
    cand = ca.find_company("ACME", db=db)["candidates"][0]
    assert cand["company"] == "Acme Limited"  # catalogue name for the ISIN/symbol
    assert cand["company_printed_hint"] == "Industries Limited"
    assert cand["company_printed_is_hint"] is True
    r = ca.list_calls("ACME", db=db)
    c1 = next(c for c in r["calls"] if c["doc_hash"] == h["acme1"])
    assert c1["company"] == "Acme Limited" and c1["company_printed_hint"] == "Industries Limited"
    assert r["company"]["company"] == "Acme Limited"
    s = ca.search_calls(["capex"], company="ACME", db=db)
    assert s["hits"] and all(x["company"] == "Acme Limited" for x in s["hits"])
    rd = ca.read_turns(h["acme1"], turns=[1], db=db)
    assert rd["company"] == "Acme Limited" and rd["company_printed_hint"] == "Industries Limited"
    f = ca.follow_topic("ACME", ["capex"], db=db)
    assert f["company"]["company"] == "Acme Limited"
    assert all(x["company"] == "Acme Limited" for c in f["calls"] for x in c["hits"])


def test_four_garbled_printed_lines_get_catalogue_names(tmp_path):
    db, h = make_store(tmp_path)
    con = sqlite3.connect(db)
    con.execute("UPDATE documents SET symbol='GREENP', company_printed='Industries Limited' "
                "WHERE doc_hash=?", (h["acme1"],))
    con.execute("UPDATE filings SET symbol='GREENP', isin='INE000G01003' WHERE doc_hash=?",
                (h["acme1"],))
    con.execute("UPDATE documents SET symbol='ANUPAM', company_printed='India Limited. The' "
                "WHERE doc_hash=?", (h["beta1"],))
    con.execute("UPDATE filings SET symbol='ANUPAM', isin='INE000N01004' WHERE doc_hash=?",
                (h["beta1"],))
    con.commit(); con.close()
    _build(tmp_path, db, "changed.sqlite")
    cg = ca.find_company("GREENP", db=db)["candidates"][0]
    assert cg["company"] == "GREENPANEL INDUSTRIES LIMITED"
    assert cg["company_printed_hint"] == "Industries Limited"
    ca_ = ca.find_company("ANUPAM", db=db)["candidates"][0]
    assert ca_["company"] == "ANUPAM RASAYAN INDIA LTD"
    assert ca_["company_printed_hint"] == "India Limited. The"
    assert ca.list_calls(cg["isin"], db=db)["calls"][0]["company"] == cg["company"]


def test_missing_sidecar_never_guesses(tmp_path):
    db, h = make_store(tmp_path)
    for path in ("", str(tmp_path / "missing.sqlite"), str(tmp_path / "identity.duckdb")):
        k = dict(db=db, identity_db=path)
        for r in (ca.find_company("ACME", **k), ca.list_calls("Acme Limited", **k),
                  ca.search_calls(["margin"], company="ACME", **k),
                  ca.follow_topic("ACME", ["margin"], **k)):
            assert r["refused"] and "catalogue" in r["message"]
        hit = ca.search_calls(["margin"], **k)["hits"][0]
        assert hit["company"] == "" and "unavailable" in hit["company_reason"]
        assert ca.read_turns(h["acme1"], turns=[1], **k)["company"] == ""


def test_printed_line_alone_never_selects_a_company(tmp_path):
    db, _ = make_store(tmp_path)
    _set_printed(db, "ACME", "Ghost Plc")
    assert not ca.find_company("Ghost Plc", db=db)["found"]
    assert not ca.list_calls("Ghost Plc", db=db)["found"]


def test_renamed_company_found_by_old_and_new_name(tmp_path):
    db, h = make_store(tmp_path)
    for name in ("Acme Limited", "Acme Widgets Private Limited", "ACMEOLD"):
        r = ca.list_calls(name, db=db)
        if name != "Acme Limited":
            assert r["confirmation_required"] and r["message"] == "closest match, confirm"
            r = ca.list_calls(r["candidates"][0]["isin"], db=db)
        assert r["found"], name
        assert {c["doc_hash"] for c in r["calls"]} >= {h["acme1"], h["acme2"]}, name
        assert r["company"]["company"] == "Acme Limited", name
    old = ca.find_company("Acme Widgets Private Limited", db=db)["candidates"][0]
    assert old["symbol"] == "ACME" and old["company"] == "Acme Limited"


def test_nearly_equal_catalogue_names_stay_apart(tmp_path):
    db, h = make_store(tmp_path)
    # Industries occurs in both held and unheld names.
    r = ca.find_company("Industries", db=db)
    assert {x["company_id"] for x in r["candidates"]} == {"SEC_BETA", "SEC_GREEN"}
    sel = ca.list_calls("Beta Industries Limited", db=db)
    assert sel["found"] and all(c["company"] == "Beta Industries Limited" for c in sel["calls"])
    assert all(c["doc_hash"] == h["beta1"] for c in sel["calls"])
    amb = ca.search_calls(["demand"], company="Industries", db=db)
    assert amb.get("ambiguous") is True


def test_one_company_one_group_when_printed_differs(tmp_path):
    db, h = make_store(tmp_path)
    con = sqlite3.connect(db)
    con.execute("UPDATE documents SET company_printed='Industries Limited' WHERE doc_hash=?",
                (h["acme1"],))
    con.execute("UPDATE documents SET company_printed='Something Else Entirely' WHERE doc_hash=?",
                (h["acme2"],))
    con.commit(); con.close()
    r = ca.find_company("ACME", db=db)
    assert len([c for c in r["candidates"] if c["symbol"] == "ACME"]) == 1
    assert r["candidates"][0]["calls_total"] == 3  # one group, not split by printed line
    calls = ca.list_calls("ACME", db=db)["calls"]
    assert len(calls) == 3 and all(c["company"] == "Acme Limited" for c in calls)


def test_new_store_speaker_hint_shown_only_as_hint(tmp_path):
    db, h = make_store(tmp_path)
    con = sqlite3.connect(db)
    cols = {r[1] for r in con.execute("PRAGMA table_info(turns)")}
    assert {"speaker_hint", "speaker_hint_reason"} <= cols  # new-store schema opens
    con.execute("UPDATE turns SET speaker_hint='Anil Kumar', "
                "speaker_hint_reason='unique surname in management roster' "
                "WHERE text LIKE 'Margins were 12%'")
    con.execute("UPDATE documents SET header_json=? WHERE doc_hash=?",
                (json.dumps({"company_printed": "Acme Limited",
                             "call_date_reason": "event date on title"}), h["acme1"]))
    con.commit(); con.close()
    r = ca.search_calls(["Margins"], company="ACME", db=db)
    hit = next(x for x in r["hits"] if "Margins were" in x["snippet"])
    assert hit["speaker_hint"] == "Anil Kumar"  # hint only; speaker trust unchanged
    assert "roster" in hit["speaker_hint_reason"]
    calls = ca.list_calls("ACME", db=db)["calls"]
    c1 = next(c for c in calls if c["doc_hash"] == h["acme1"])
    assert c1.get("call_date_reason") == "event date on title"


def test_reused_alias_keeps_filing_owners_separate(tmp_path):
    import duckdb
    db, h = make_store(tmp_path)
    # Both documents and filings use one ticker. Ownership changed in May.
    con = sqlite3.connect(db)
    con.execute("UPDATE documents SET symbol='DTIL' WHERE doc_hash IN (?,?)", (h["acme1"], h["beta1"]))
    con.execute("UPDATE filings SET symbol='DTIL',sure=1 WHERE doc_hash IN (?,?)", (h["acme1"], h["beta1"]))
    con.commit()
    con.close()
    with duckdb.connect(str(tmp_path / "identity.duckdb")) as src:
        src.execute("""INSERT INTO security_name VALUES
            ('SEC_ACME','nse_symbol','DTIL',NULL,'2024-04-30','test'),
            ('SEC_BETA','nse_symbol','DTIL','2024-05-01',NULL,'test')""")
    _build(tmp_path, db, "reuse.sqlite")
    for name in ("Acme Limited", "INE000A01001"):
        for result in (ca.list_calls(name, db=db), ca.search_calls(["margin"], company=name, db=db),
                       ca.follow_topic(name, ["margin"], db=db)):
            rows = result.get("calls", result.get("hits"))
            assert rows and all(r["doc_hash"] != h["beta1"] for r in rows)
            assert any(r["doc_hash"] == h["acme1"] for r in rows)
    assert ca.list_calls("INE000B01002", db=db)["calls"][0]["doc_hash"] == h["beta1"]
    assert ca.list_calls("DTIL", db=db, as_of="2024-04-29")["company"]["company_id"] == "SEC_ACME"
    assert ca.list_calls("DTIL", db=db, as_of="2024-05-21")["company"]["company_id"] == "SEC_BETA"
    # Today's holder opens at once; the earlier holder is named.
    for result in (ca.list_calls("DTIL", db=db), ca.search_calls(["margin"], company="DTIL", db=db),
                   ca.follow_topic("DTIL", ["margin"], db=db)):
        assert result["company"]["company_id"] == "SEC_BETA"
        assert result["company"]["namesakes"] == ["Acme Limited"]


def test_dtil_dated_symbol_and_conflicts():
    spans = {"DTIL": [("ventures", None, "2010-07-25"), ("tea", None, None),
                      ("tea", "2015-01-20", "2026-12-04")]}
    def resolve(date, isin=None):
        return cc._decide(("h", "DTIL", date, isin, None, "1"), {"V": {"ventures"}}, spans)[0]
    assert resolve("2010-07-25") == "ventures"
    assert resolve("2012-01-01") is None
    assert resolve("2024-03-01") == "tea"
    assert resolve("2024-03-01", "V") is None
    assert resolve("2024-03-01", "unknown") is None
    assert resolve(None) is None
    spans["DTIL"].append(("third", "2020-01-01", None))
    assert resolve("2024-03-01") is None


def test_no_future_hints_counts_or_groups(tmp_path):
    import duckdb
    db, h = make_store(tmp_path)
    _set_printed(db, "BETAIND", "Future Secret")
    with duckdb.connect(str(tmp_path / "identity.duckdb")) as src:
        src.execute("UPDATE security SET name_current='Future Holdings' WHERE security_id='SEC_ACME'")
        src.execute("INSERT INTO security_name VALUES ('SEC_ACME','name','Future Holdings',"
                    "'2026-01-01',NULL,'test')")
    _build(tmp_path, db, "rename.sqlite")
    k = dict(db=db, as_of="2024-04-23")
    assert not ca.find_company("Future Secret", **k)["found"]
    assert ca.find_company("BETAIND", **k)["candidates"][0]["calls_total"] == 0
    assert not ca.read_turns(h["beta1"], turns=[1], **k)["found"]
    assert not ca.find_company("Limited", **k)["found"]
    for result in (ca.list_calls("ACME", **k), ca.search_calls(["margin"], company="ACME", **k),
                   ca.follow_topic("ACME", ["margin"], **k)):
        assert "Future Secret" not in str(result)
        assert result["company"]["calls_total"] == 1
        assert result["company"]["company"] == "Future Holdings"
        assert result["company"]["company_name_as_of"] == "today"


def test_size_bound_for_aliases_and_echoes(tmp_path):
    import duckdb
    db, _ = make_store(tmp_path)
    with duckdb.connect(str(tmp_path / "identity.duckdb")) as src:
        src.execute("INSERT INTO security_name SELECT 'SEC_ACME','name',repeat('X',50)||i,"
                    "NULL,NULL,'test' FROM range(500) t(i)")
    _build(tmp_path, db, "many.sqlite")
    result = ca.list_calls("ACME", db=db)
    assert result["calls"] and ca._jlen(result) <= ca.MAX_CHARS
    assert ca.list_calls("X" * 50 + "499", db=db)["confirmation_required"]
    long = "z" * 30000
    for out in (ca.find_company(long, db=db), ca.list_calls(long, db=db),
                ca.search_calls([long], db=db), ca.follow_topic("ACME", [long], db=db),
                ca.read_turns(long, turns=[1], db=db)):
        assert ca._jlen(out) <= ca.MAX_CHARS


def test_csv_builder_quarantines_conflicting_filings(tmp_path):
    db, h = make_store(tmp_path)
    csv_file = tmp_path / "filing.csv"
    with csv_file.open("a", encoding="utf-8", newline="") as f:
        csv.writer(f).writerow([h["acme1"], "ACME", "INE000B01002", "BSE",
                                "2024-04-22", "", "", "", "1", ""])
    out = tmp_path / "csv.sqlite"
    counts = cc.build(cc.documents(db, csv_file), tmp_path / "identity.duckdb", out)
    assert counts["conflicting filings"] == 1
    k = dict(db=db, identity_db=out)
    assert h["acme1"] not in str(ca.list_calls("ACME", **k))
    assert h["acme1"] not in str(ca.list_calls("BETAIND", **k))
    hit = next(x for x in ca.search_calls(["margin"], **k)["hits"] if x["doc_hash"] == h["acme1"])
    assert not hit["company"] and hit["company_reason"] == "conflicting filings"


def test_topic_counts_and_page_use_one_match_pass(tmp_path):
    db, _ = make_store(tmp_path)
    queries = []
    original = ca._connect
    def traced(*args, **kwargs):
        connection = original(*args, **kwargs)
        connection.set_trace_callback(queries.append)
        return connection
    from unittest.mock import patch
    with patch.object(ca, "_connect", traced):
        all_calls = ca.follow_topic("ACME", ["margin"], db=db)
    assert sum("turns_fts MATCH" in sql for sql in queries) == 1
    assert all_calls["calls_total"] == 2
    assert all_calls["matched_turns"] == sum(c["matches"] for c in all_calls["calls"])
    for i in range(2):
        page = ca.follow_topic("ACME", ["margin"], db=db, offset=i, limit_calls=1)
        assert page["calls"] == all_calls["calls"][i:i + 1]
        assert page["matched_turns"] == all_calls["matched_turns"]


def test_catalogue_decides_before_call_coverage(tmp_path):
    import duckdb
    db, _ = make_store(tmp_path)
    with duckdb.connect(str(tmp_path / "identity.duckdb")) as src:
        src.execute("""INSERT INTO security VALUES
            ('LARSEN','INE000L01001','Larsen & Toubro Ltd.','LT'),
            ('MAX','INE000M01001','Max India Limited','MAXINDIA'),
            ('TATA','INE000T01001','Tata Motors Limited','TATAMOT'),
            ('TEA','INE000D01001','Dhunseri Tea and Industries Ltd','DTIL')""")
        src.execute("""INSERT INTO security_name VALUES
            ('SEC_ACME','name','Larsen & Toubro Infotech Limited',NULL,'2020-01-01','test'),
            ('SEC_ACME','name','Max India',NULL,'2016-02-25','test'),
            ('MAX','name','Max India Limited','2016-02-26','2026-01-01','test'),
            ('SEC_BETA','name','Tata Motors Ltd.','2001-01-01','2025-10-23','test'),
            ('TATA','name','Tata Motors Limited','2025-11-12',NULL,'test'),
            ('SEC_BETA','name','Dhunseri Tea',NULL,'2010-07-25','test')""")
    _build(tmp_path, db, "names.sqlite")
    assert ca.list_calls("Larsen & Toubro Ltd.", db=db)["company"]["calls_total"] == 0
    for q in ("Larsen & Toubro", "Larsen AND Toubro Ltd.", "Larsen-and-Toubro LIMITED,"):
        assert {r["company_id"] for r in ca.find_company(q, db=db)["candidates"]} == {"LARSEN", "SEC_ACME"}
    # Another company held the name before: exact too, so ask.
    both = ca.list_calls("Tata Motors Limited", db=db)
    assert both["ambiguous"] and {r["company_id"] for r in both["candidates"]} == {"TATA", "SEC_BETA"}
    for q, ids in (("Larsen", {"LARSEN", "SEC_ACME"}), ("Max India", {"MAX", "SEC_ACME"}),
                   ("Tata Motors", {"TATA", "SEC_BETA"}),
                   ("Dhunseri Tea", {"TEA", "SEC_BETA"})):
        for result in (ca.list_calls(q, db=db), ca.search_calls(["margin"], company=q, db=db),
                       ca.follow_topic(q, ["margin"], db=db)):
            assert result["ambiguous"] and result["refused"]
            assert {r["company_id"] for r in result["candidates"]} == ids
    assert ca.list_calls("Infotech", db=db)["message"] == "closest match, confirm"
    assert ca.list_calls("INE000B01002", db=db)["company"]["company_id"] == "SEC_BETA"
    early = ca.list_calls("Tata Motors", db=db, as_of="2024-06-01")
    assert {r["company_id"]: r["validity"] for r in early["candidates"]} == {
        "SEC_BETA": [["2001-01-01", None]], "TATA": []}
    current = ca.list_calls("Max India", db=db)
    assert {r["company_id"]: r["validity"] for r in current["candidates"]} == {
        "SEC_ACME": [[None, "2016-02-25"]], "MAX": [["2016-02-26", "2026-01-01"]]}


def test_dated_followup_and_missing_filing_warning(tmp_path):
    db, h = make_store(tmp_path)
    k = dict(db=db, as_of="2024-06-01")
    topic = ca.follow_topic("ACME", ["margin"], per_call=1, **k)
    assert "as_of=2024-06-01" in topic["calls"][0]["more_how"]
    assert "filing_warning" not in topic
    con = sqlite3.connect(db)
    for statement in ("UPDATE filings SET filed_at=NULL", "DROP TABLE filings"):
        con.execute(statement)
        con.commit()
        for result in (ca.list_calls("ACME", **k), ca.find_company("ACME", **k),
                       ca.search_calls(["margin"], **k), ca.follow_topic("ACME", ["margin"], **k),
                       ca.read_turns(h["acme1"], turns=[1], **k),
                       ca.list_calls("no-such-name", **k)):
            assert "30 days" in result["filing_warning"]
        assert "filing_warning" not in ca.search_calls(["margin"], db=db)
    con.close()


def test_word_choices_order_and_cap(tmp_path):
    import duckdb
    db, _ = make_store(tmp_path)
    with duckdb.connect(str(tmp_path / "identity.duckdb")) as src:
        src.execute("""INSERT INTO security_name VALUES
            ('SEC_ACME','name','Apollo Industries',NULL,'2012-01-01','test'),
            ('SEC_BETA','name','Apollo Labs',NULL,'2013-01-01','test'),
            ('SEC_GREEN','nse_symbol','APOLLO','2020-01-01',NULL,'test'),
            ('SEC_ANUP','name','Mehul Trading',NULL,NULL,'test')""")
        src.execute("""INSERT INTO security SELECT 'OTHER'||i, 'XX'||i,
                       'Apollo Other '||i, NULL FROM range(8) t(i)""")
    _build(tmp_path, db, "choices.sqlite")
    first = ca.find_company("Apollo", db=db, limit=50)
    assert not first["confirmation_required"] and first["candidates_total"] == 11
    assert "Apollo Labs" not in first["candidates"][0]["company"] and first["candidates"][0]["namesakes"]
    assert len(first["candidates"]) == 8 and first["candidates_truncated"]["remaining"] == 3
    assert [r["company_id"] for r in first["candidates"][:3]] == ["SEC_GREEN", "SEC_ACME", "SEC_BETA"]
    assert first["candidates"][1]["former_names"]["Apollo Industries"] == [[None, "2012-01-01"]]
    rest = ca.find_company("Apollo", db=db, offset=8)
    assert len({r["company_id"] for r in first["candidates"] + rest["candidates"]}) == 11
    assert not ca.find_company("HUL", db=db)["found"]
    for result in (ca.list_calls("Widgets", db=db), ca.search_calls(["margin"], company="Widgets", db=db),
                   ca.follow_topic("Widgets", ["margin"], db=db)):
        assert result["refused"] and result["message"] == "closest match, confirm"
        assert result["candidates"][0]["isin"] == "INE000A01001"


def test_fixed_name_cases_and_alias_sources():
    from pathlib import Path
    root = Path(__file__).parents[1]
    cases = json.loads((root / "tests/golden/call_names.json").read_text())
    aliases = json.loads((root / "scripts/company_aliases.json").read_text())
    assert len(cases) == 200 and all(r["typed"] and r["source"] and r["isin"] for r in cases)
    assert all(v["source"] and v["isin"] for v in aliases.values())
    assert {"SBI", "HUL", "L&T", "Divi's Labs", "Kotak Bank", "VSNL", "HPCL"} <= aliases.keys()


def test_suggestions_never_select_even_when_unique(tmp_path):
    import duckdb
    db, _ = make_store(tmp_path)
    with duckdb.connect(str(tmp_path / "identity.duckdb")) as src:
        src.execute("""INSERT INTO security_name VALUES
            ('SEC_ACME','name','P. B. Medical Tech',NULL,NULL,'test'),
            ('SEC_BETA','name','PB Medical Technol',NULL,NULL,'test'),
            ('SEC_GREEN','name','PB Medical Technologies',NULL,NULL,'test')""")
    _build(tmp_path, db, "suggestions.sqlite")
    for query in ("PB Medical Technologies Incognito", "Acme Industries", "qzxwyv"):
        assert not ca.find_company(query, db=db)["found"]
    result = ca.find_company("The PB Med Technologies", db=db)
    assert result["confirmation_required"] and result["message"] == "closest match, confirm"
    assert [c["company_id"] for c in result["candidates"]] == ["SEC_ACME", "SEC_BETA", "SEC_GREEN"]
    for text in ("Acme Wid", "Acem Widgets", "Acme Wigdets", "Acme Widgts"):
        for answer in (ca.list_calls(text, db=db), ca.search_calls(["margin"], company=text, db=db),
                       ca.follow_topic(text, ["margin"], db=db)):
            assert answer["refused"] and answer["confirmation_required"]
            assert answer["candidates"][0]["company_id"] == "SEC_ACME"


def test_snapshot_boundary_word_ticker_and_shared_name(tmp_path):
    import duckdb
    db, _ = make_store(tmp_path)
    with duckdb.connect(str(tmp_path / "identity.duckdb")) as src:
        src.execute("""INSERT INTO security_name VALUES
            ('SEC_ACME','nse_symbol','TICK','2021-01-01','2026-12-04','test'),
            ('SEC_ACME','nse_symbol','ENDED','2021-01-01','2026-12-03','test'),
            ('SEC_ACME','nse_symbol','RETAIL','2021-01-01','2026-12-04','test'),
            ('SEC_BETA','name','Example Retail Limited',NULL,NULL,'test')""")
        src.execute("INSERT INTO security VALUES ('OTHER','INE123','Acme Limited','OTHER')")
    _build(tmp_path, db, "snapshot.sqlite")
    # A current or dated ticker is used; a word inside a name is no exact match.
    for day in (None, "2024-06-30", "2027-02-01"):
        assert ca.list_calls("RETAIL", as_of=day, db=db)["company"]["company_id"] == "SEC_ACME"
    assert ca.list_calls("TICK", as_of="2027-02-01", db=db)["found"]
    assert ca.list_calls("TICK", as_of="2020-12-31", db=db)["confirmation_required"]
    assert ca.list_calls("ENDED", as_of="2027-02-01", db=db)["confirmation_required"]
    assert ca.list_calls("Acme Limited", db=db)["message"] == "2 companies share this name; choose an ISIN"


# ---------------------------------------------------------------------------------------------
# Two-witness call dates in the tools (invented calls)
# ---------------------------------------------------------------------------------------------

def _pdf_pages(path, pages_lines):
    import pymupdf
    doc = pymupdf.open()
    for lines in pages_lines:
        page = doc.new_page()
        y = 50
        for line in lines:
            page.insert_text((50, y), line, fontsize=9)
            y += 14
    doc.save(str(path))
    doc.close()
    return str(path)


def _dialog():
    return [
        "MANAGEMENT: MR. ANIL KUMAR - CHIEF FINANCIAL OFFICER",
        "MODERATOR: MR. VIKRAM SURYAVANSHI - ABC SECURITIES",
        "Moderator: Welcome. First question from Neha. Please go ahead.",
        "Neha: What is the margin and capex plan?",
        "Anil Kumar: Margins were 12% and we expect 14% next quarter. Capex will be 300 crore next year.",
        "Anil Kumar: Capacity expansion completes in December.",
        "Moderator: Thank you. Next question please.",
        "Ravi: And the order book position?",
        "Anil Kumar: Order book stands at 900 crore.",
    ]


def _settled_store(tmp_path):
    specs = {}
    specs["wrongyear"] = _pdf_pages(tmp_path / "wrongyear.pdf", [[
        "Acme Limited", "Date: August 18, 2026",
        "Dear Sir, the transcript of the earnings call held on Thursday, August 13, 2026 is enclosed.",
        "Thanking you."], [
        "Acme Limited", "Q1 FY27 Earnings Conference Call", "August 13, 2027"] + _dialog()])
    specs["other"] = _pdf_pages(tmp_path / "other.pdf", [[
        "Acme Limited", "Board Meeting held on October 15, 2024",
        "The transcript of the earnings call is enclosed."] + _dialog()])
    specs["printonly"] = _pdf_pages(tmp_path / "printonly.pdf", [[
        "Acme Limited",
        "Dear Sir, the transcript of the earnings call held on November 20, 2024 is enclosed.",
        "Thanking you."] + _dialog()])
    specs["weaknofile"] = _pdf_pages(tmp_path / "weaknofile.pdf", [[
        "Acme Limited", "Q2 FY25 Earnings Conference Call", "December 10, 2024"] + _dialog()])
    specs["unsure"] = _pdf_pages(tmp_path / "unsure.pdf", [[
        "Acme Limited", "Date: January 20, 2025", "Dear Sir, transcript enclosed."], [
        "Acme Limited", "Q3 FY25 Earnings Conference Call", "January 15, 2027",
        "The call was recorded for the record."] + _dialog()])
    specs["rescue"] = _pdf_pages(tmp_path / "rescue.pdf", [[
        "Acme Limited", "Date: April 20, 2024", "Dear Sir, transcript enclosed."], [
        "Acme Limited", "Q4 FY24 Earnings Conference Call", "April 20, 2027"] + _dialog()])
    specs["future"] = _pdf_pages(tmp_path / "future.pdf", [[
        "Acme Limited",
        "Dear Sir, the transcript of the earnings call held on December 29, 2030 is enclosed."] + _dialog()])
    db = str(tmp_path / "calls.sqlite")
    ct.build_store([{"path": p, "symbol": "ACME"} for p in specs.values()], db)
    hashes = {k: _sha(p) for k, p in specs.items()}
    filing = tmp_path / "filing.csv"
    rows = [
        (hashes["wrongyear"], "2026-08-18 12:28", "1", ""),
        (hashes["other"], "", "0", "no_bse_announcement"),
        (hashes["printonly"], "", "0", "no_bse_announcement"),
        (hashes["weaknofile"], "", "0", "no_bse_announcement"),
        (hashes["unsure"], "2025-01-20 10:00", "1", ""),
        (hashes["rescue"], "2024-04-22 10:00", "1", ""),
        (hashes["future"], "", "0", "no_bse_announcement"),
    ]
    with open(filing, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["doc_hash", "symbol", "isin", "exchange", "filed_at", "source_url",
                    "announcement_id", "how", "sure", "reason"])
        for h, filed, sure, reason in rows:
            w.writerow([h, "ACME", "INE000A01001", "BSE", filed, "", "", "test", sure, reason])
    ca.add_filing(str(filing), db)
    make_identity_catalogue(tmp_path)
    _build(tmp_path, db)
    return db, hashes


def test_settle_call_dates_states_and_turns_untouched(tmp_path):
    db, h = _settled_store(tmp_path)
    con = sqlite3.connect(db)
    before = (con.execute("SELECT COUNT(*) FROM turns").fetchone()[0],
              con.execute("SELECT COALESCE(SUM(length(text)),0) FROM turns").fetchone()[0])
    con.close()
    res = ca.settle_call_dates(db, today="2026-12-23")
    assert res["settled"] == 7
    assert res["states"]["checked by filing"] == 1   # wrongyear
    assert res["states"]["printed only"] == 3        # printonly + weaknofile + future
    assert res["states"]["not sure"] == 2            # unsure + rescue (no other-event rescue)
    assert res["states"]["unknown"] == 1             # other (board meeting)
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    after = (con.execute("SELECT COUNT(*) FROM turns").fetchone()[0],
             con.execute("SELECT COALESCE(SUM(length(text)),0) FROM turns").fetchone()[0])
    assert after == before
    rows = {r["doc_hash"]: dict(r) for r in con.execute("SELECT * FROM documents")}
    assert rows[h["wrongyear"]]["call_date_iso"] == "2026-08-13"
    assert rows[h["wrongyear"]]["call_date_state"] == "checked by filing"
    assert rows[h["wrongyear"]]["call_date_printed"] == "August 13, 2026"
    assert rows[h["wrongyear"]]["reader_date"] == "2027-08-13"  # old chosen date kept
    assert rows[h["wrongyear"]]["reader_date_printed"] == "August 13, 2027"
    assert rows[h["wrongyear"]]["call_date_page"] in (1, 2) and rows[h["wrongyear"]]["call_date_words"]
    assert rows[h["unsure"]]["call_date_iso"] is None
    assert rows[h["unsure"]]["call_date_state"] == "not sure"
    assert rows[h["unsure"]]["call_date_printed"] == "January 15, 2027"
    assert rows[h["other"]]["call_date_iso"] is None and rows[h["other"]]["call_date_state"] == "unknown"
    assert rows[h["printonly"]]["call_date_iso"] == "2024-11-20"
    assert rows[h["printonly"]]["call_date_state"] == "printed only"
    assert rows[h["weaknofile"]]["call_date_iso"] == "2024-12-10"
    assert rows[h["weaknofile"]]["call_date_state"] == "printed only"
    assert rows[h["weaknofile"]]["call_date_state"] != "unknown"
    # year rescue never uses the cover-letter (other-event) date
    assert rows[h["rescue"]]["call_date_iso"] is None
    assert rows[h["rescue"]]["call_date_state"] == "not sure"
    assert "April 20, 2027" in rows[h["rescue"]]["call_date_printed"]
    assert rows[h["future"]]["call_date_iso"] == "2030-12-29"
    assert rows[h["future"]]["call_date_state"] == "printed only"
    assert con.execute("SELECT COUNT(*) FROM call_date_candidates").fetchone()[0] > 0
    view = con.execute("SELECT call_date, call_date_state, reason, page, words FROM call_dates "
                       "WHERE doc_hash=?", (h["wrongyear"],)).fetchone()
    assert view["call_date"] == "2026-08-13" and view["call_date_state"] == "checked by filing"
    assert view["reason"] and view["page"] and view["words"]
    con.close()


def test_call_ask_settled_order_filters_as_of_and_printed(tmp_path):
    db, h = _settled_store(tmp_path)
    # an assigned call can still lack both a call date and a filing time
    side = sqlite3.connect(str(tmp_path / "company.sqlite"))
    side.execute("UPDATE call_company SET company_id='SEC_ACME', sure=1, method='fixture' "
                 "WHERE doc_hash=?", (h["other"],))
    side.commit()
    side.close()
    ca.settle_call_dates(db, today="2026-12-23")
    r = ca.list_calls("ACME", db=db)
    calls = {c["doc_hash"]: c for c in r["calls"]}
    # settled date wins over wrong printed title year
    wy = calls[h["wrongyear"]]
    assert wy["call_date"] == "2026-08-13" and wy["call_date_state"] == "checked by filing"
    assert wy["call_date_printed"] == "August 13, 2026"
    # not sure: no settled date, printed kept as printed, placed by filing time
    un = calls[h["unsure"]]
    assert un["call_date"] is None and un["call_date_state"] == "not sure"
    assert un["call_date_printed"] == "January 15, 2027"
    assert un["order_date"] == "2025-01-20" and un["date_order_basis"] == "filing time"
    assert "filing time" in un["date_note"]
    assert r.get("order_note")
    # order uses settled date for checked only and filing time otherwise
    po = calls[h["printonly"]]
    assert po["call_date"] == "2024-11-20" and po["call_date_state"] == "printed only"
    # changed 25 Dec 2026: a printed date orders the call (1,391 real calls stood in hash order)
    assert po["order_date"] == "2024-11-20" and "printed date is not checked" in po["date_note"]
    assert po["date_order_basis"] == "printed call date, not checked by filing"
    ordered = [c["doc_hash"] for c in r["calls"] if c.get("order_date")]
    assert ordered.index(h["rescue"]) < ordered.index(h["unsure"]) < ordered.index(h["wrongyear"])
    # a printed-only date without a filing time also answers from/to, with its note
    assert h["printonly"] in {c["doc_hash"] for c in ca.list_calls(
        "ACME", from_="2024-11-01", to="2024-11-30", db=db)["calls"]}
    # from/to filter uses the settled/order date, not the 2027 printed date
    in_jan = ca.list_calls("ACME", from_="2025-01-15", to="2025-01-31", db=db)
    assert {c["doc_hash"] for c in in_jan["calls"]} == {h["unsure"]}
    not_jan = ca.list_calls("ACME", from_="2027-01-01", to="2027-12-31", db=db)
    assert h["unsure"] not in {c["doc_hash"] for c in not_jan["calls"]}
    # as_of stays on filing time (not the call date or printed date)
    before = ca.list_calls("ACME", as_of="2026-08-17", db=db)
    assert h["wrongyear"] not in {c["doc_hash"] for c in before["calls"]}
    on = ca.list_calls("ACME", as_of="2026-08-18", db=db)
    assert h["wrongyear"] in {c["doc_hash"] for c in on["calls"]}
    # no call placed after its own filing or after today
    for c in r["calls"]:
        if c.get("order_date"):
            assert c["order_date"] <= "2026-12-23"
            if c.get("filed_at"):
                assert c["order_date"] <= c["filed_at"][:10]
    fut = calls[h["future"]]
    assert fut["call_date"] == "2030-12-29" and fut["call_date_state"] == "printed only"
    assert fut.get("order_date") is None and "no filing time" in fut["date_note"]
    assert fut["known_at"] == "2031-01-28"
    assert fut["known_at_basis"] == "printed call date + 30 days"
    assert "printed only: known_at is printed call date + 30 days" in fut["known_at_note"]
    # as_of does not silently drop calls with neither a filing time nor a call date
    early = ca.list_calls("ACME", as_of="2024-04-21", db=db)
    assert early["without_any_date_left_out"] == 1
    assert "1 calls without any date left out" in early["known_at_note"]
    assert h["other"] not in {c["doc_hash"] for c in early["calls"]}
    es = ca.search_calls(["margin"], company="ACME", as_of="2024-04-21", db=db)
    assert es["without_any_date_left_out"] == 1 and es["known_at_note"]
    ef = ca.follow_topic("ACME", ["margin"], as_of="2024-04-21", db=db)
    assert ef["without_any_date_left_out"] == 1 and ef["known_at_note"]
    fc = ca.find_company("ACME", as_of="2024-04-21", db=db)
    assert fc["without_any_date_left_out"] == 1 and fc["known_at_note"]
    ru = ca.read_turns(h["other"][:12], turns=[1], as_of="2024-04-21", db=db)
    assert not ru["found"] and ru["without_any_date_left_out"] == 1
    assert "no filing time and no call date" in ru["message"] and ru["known_at_note"]
    # printed only known_at = printed call date + 30 days, said in every reply shape
    pr = calls[h["printonly"]]
    assert pr["known_at"] == "2024-12-20"
    assert pr["known_at_basis"] == "printed call date + 30 days"
    assert "printed only" in pr["known_at_note"]
    ps = ca.search_calls(["margin"], company="ACME", db=db)
    ps_hits = list(ps["hits"])
    ps_next = (ps.get("truncated") or {}).get("next_offset")
    while ps_next:
        ps_more = ca.search_calls(["margin"], company="ACME", db=db, offset=ps_next)
        ps_hits.extend(ps_more["hits"])
        ps_next = (ps_more.get("truncated") or {}).get("next_offset")
    hit_po = next(x for x in ps_hits if x["doc_hash"] == h["printonly"])
    assert hit_po["known_at"] == "2024-12-20" and hit_po["known_at_basis"]
    ft2_calls = []
    ft_off = 0
    while True:
        ft2 = ca.follow_topic("ACME", ["margin"], db=db, offset=ft_off)
        ft2_calls.extend(ft2["calls"])
        ft_next = (ft2.get("calls_truncated") or {}).get("next_offset")
        if not ft_next or ft_next <= ft_off:
            break
        ft_off = ft_next
    cv_po = next(c for c in ft2_calls if c["doc_hash"] == h["printonly"])
    assert cv_po["known_at"] == "2024-12-20" and cv_po["known_at_basis"]
    rd = ca.read_turns(h["printonly"][:12], turns=[1], db=db)
    assert rd["found"] and rd["known_at"] == "2024-12-20"
    assert rd["known_at_basis"] == "printed call date + 30 days" and rd["known_at_note"]
    # search and follow_topic also order by settled/order date and say why
    s = ca.search_calls(["margin"], company="ACME", db=db)
    assert s["found"] and s.get("order_note")
    by_h = {x["doc_hash"]: x for x in s["hits"]}
    assert by_h[h["unsure"]]["call_date"] is None and "filing time" in by_h[h["unsure"]]["date_note"]
    assert by_h[h["wrongyear"]]["call_date"] == "2026-08-13"
    ft = ca.follow_topic("ACME", ["margin"], db=db)
    assert ft["found"] and ft.get("order_note")
    vals = [c.get("order_date") for c in ft["calls"] if c.get("order_date")]
    assert vals == sorted(vals)


def test_cli_settle_subcommand(tmp_path, capsys):
    db, h = _settled_store(tmp_path)
    ct.main(["settle", "--db", db, "--today", "2026-12-23"])
    out = json.loads(capsys.readouterr().out)
    assert out["settled"] == 7
    assert out["states"]["checked by filing"] == 1
    assert out["states"]["printed only"] == 3
    con = sqlite3.connect(db)
    state = con.execute("SELECT call_date_state FROM documents WHERE doc_hash=?",
                        (h["weaknofile"],)).fetchone()[0]
    con.close()
    assert state == "printed only"


# ---------------- the names people use ----------------

def _named_index(extra, counts=None):
    """alias rows: (company_id, kind, value, valid_from, valid_to, name_today)"""
    cur = {"T": "TITAN COMPANY LIMITED", "B": "TITAN BIOTECH LTD.",
           "N": "National Securities Depository", "E": "EIKO LIFESCIENCES LIMITED",
           "M": "APOLLO MICRO SYSTEMS LTD", "H": "APOLLO HOSPITALS ENTERPRISE LTD"}
    rows = []
    for sid, name in cur.items():
        rows += [(sid, "name", name, None, None), (sid, "isin", f"INE{sid}1", None, None),
                 (sid, "bse_code", f"code{sid}", "2010-01-01", None)]
    rows += [("T", "nse_symbol", "TITAN", "2010-01-01", None),
             ("M", "nse_symbol", "APOLLO", "2010-01-01", None),
             ("E", "nse_symbol", "NSDL", "2001-01-01", "2005-01-01"),
             ("T", "isin", "INEA0", None, "2011-01-01")] + list(extra)
    cols = ("company_id", "kind", "value", "valid_from", "valid_to", "name_today")
    return ca._NameIndex([dict(zip(cols, (*r, cur[r[0]]))) for r in rows])


def test_exact_symbol_with_calls_is_used():
    order, _, single = _named_index([]).ranked("Titan", {"T": 9})
    assert single and order[0] == "T"


def test_exact_symbol_opens_even_when_a_namesake_has_calls():
    index = _named_index([])
    order, matches, single = index.ranked("Apollo", {"M": 4, "H": 20})
    assert single and order[0] == "M" and "H" in index.namesakes("Apollo", "M", matches)


def test_initials_of_full_name_beat_an_expired_symbol():
    idx = _named_index([("N", "name", "National Securities Depository Ltd", None, None)])
    order, _, single = idx.ranked("NSDL", {"N": 3})
    assert order[0] == "N" and "N" in idx.exact_ids("NSDL", {"N": 3})


def test_current_isin_is_named():
    assert _named_index([]).describe("T", None)["isin"] == "INET1"


def test_master_and_printed_aliases(tmp_path):
    db, _ = make_store(tmp_path)
    master = tmp_path / "master.db"
    con = sqlite3.connect(master)
    con.execute("CREATE TABLE master_companies(isin,nse_symbol,company_name)")
    con.execute("INSERT INTO master_companies VALUES('INE000B01002','BETAIND','Beta Industries and Allied Limited')")
    con.execute("CREATE TABLE symbol_isin_history(exchange,symbol,isin,first_date,last_date)")
    con.execute("INSERT INTO symbol_isin_history VALUES('NSE','BETAOLD','INE000B01002','2011-01-01','2012-01-01')")
    con.commit(); con.close()
    out = tmp_path / "with_master.sqlite"
    rows = list(cc.documents(db))
    printed = {rows[0][0]: "Zed Printed Name Limited"}
    cc.build(rows, tmp_path / "identity.duckdb", out, master=master, printed=printed)
    os.environ["CALL_IDENTITY_DB"] = str(out)
    for q in ("Beta Industries and Allied Limited", "BETAOLD"):
        got = ca.find_company(q, db=db)["candidates"][0]
        assert got["isin"] == "INE000B01002" and got["exact"], q
    z = ca.find_company("Zed Printed Name Limited", db=db)
    assert z["candidates"][0]["exact"] and z["confirmation_required"]
    assert "Zed Printed Name Limited" not in z["candidates"][0]["former_names"]


def test_tools_name_the_company_used_and_isin(tmp_path):
    db, _ = make_store(tmp_path)
    for r in (ca.list_calls("ACME", db=db), ca.search_calls(["margin"], company="ACME", db=db),
              ca.follow_topic("ACME", ["margin"], db=db)):
        assert r["company"]["company"] == "Acme Limited" and r["company"]["isin"] == "INE000A01001"


def test_reused_name_follows_the_day_and_undated_history_asks():
    idx = _named_index([("T", "name", "Old Heg Limited", "2000-01-01", "2020-01-01"),
                        ("B", "name", "Old Heg Limited", "2021-01-01", None)])
    for cut, sid in (("2015-01-01", "T"), ("2022-01-01", "B")):
        order, _, single = idx.ranked("Old Heg Limited", {}, cut)
        assert single and order[0] == sid
    assert not idx.ranked("Old Heg Limited", {})[2]
    undated = _named_index([("T", "name", "Old Heg Limited", "2000-01-01", "2020-01-01"),
                            ("B", "name", "Old Heg Limited", None, None)])
    assert not undated.ranked("Old Heg Limited", {}, "2015-01-01")[2]


def test_initials_former_printed_and_ended_ticker_always_ask():
    idx = _named_index([("N", "name", "National Securities Depository Ltd", None, None),
                        ("B", "name", "Zed Former Limited", None, "2012-01-01"),
                        ("M", "printed", "Zed Printed Limited", None, None),
                        ("H", "nse_symbol", "GONE", "2001-01-01", "2005-01-01")])
    for q, sid in (("NSDL", "N"), ("Zed Former", "B"), ("Zed Printed Limited", "M"), ("GONE", "H")):
        _, exact, _, single = idx.lookup(q, None, {sid: 50})
        assert sid in exact and not single, q
        assert idx.ranked(q, {sid: 50})[0][0] in exact, q


# ---------------- exact current ticker, and titles naming another company ----------------

def _rows(cid, name, *codes, ended=()):
    out = [{"company_id": cid, "kind": "name", "value": name, "valid_from": None,
            "valid_to": None, "name_today": name}]
    for kind, value, lo, hi in [("symbol_today", c, None, None) for c in codes] + [
            ("nse_symbol", c, "2016-01-01", "2025-07-07") for c in ended]:
        out.append({"company_id": cid, "kind": kind, "value": value, "valid_from": lo,
                    "valid_to": hi, "name_today": name})
    return out


def test_current_ticker_opens_at_once_and_names_the_namesakes():
    index = ca._NameIndex(_rows("air", "InterGlobe Aviation Ltd", "INDIGO")
                          + _rows("paint", "Indigo Paints Ltd", "INDIGOPNTS")
                          + _rows("cer", "Manoj Ceramic Limited", "MCPL")
                          + _rows("chem", "Mitsu Chem Plast Limited", "MITSU"))
    counts = {"air": 11, "paint": 30, "chem": 19, "cer": 4}
    for q, own in (("INDIGO", "air"), ("indigo", "air"), ("MCPL", "cer")):
        order, matches, single = index.ranked(q, counts)
        assert single and order[0] == own, q
    order, matches, _ = index.ranked("INDIGO", counts)
    assert index.namesakes("INDIGO", order[0], matches) == ["paint"]


def test_ended_ticker_ranks_its_holder_first_and_still_asks():
    index = ca._NameIndex(_rows("old", "Oriental Carbon & Chemicals Lt", ended=("OCCL",))
                          + _rows("new", "OCCL Limited", "OCCLLTD"))
    order, _, single = index.ranked("OCCL", {"old": 2, "new": 5})
    assert not single and order[0] == "old"


def test_ticker_reply_carries_the_namesake_note(tmp_path):
    db, _ = make_store(tmp_path)
    con = sqlite3.connect(os.environ["CALL_IDENTITY_DB"])
    con.execute("INSERT INTO alias VALUES ('SEC_ANUP','name','Acme Paints Limited',NULL,NULL,"
                "'ANUPAM RASAYAN INDIA LTD')")
    con.commit()
    con.close()
    for reply in (ca.list_calls("ACME", db=db)["company"],
                  ca.find_company("ACME", db=db)["candidates"][0]):
        assert reply["namesakes"] == ["ANUPAM RASAYAN INDIA LTD"]
        assert "name" in reply["namesakes_note"]


def test_title_naming_a_second_company_is_flagged_in_every_reply(tmp_path):
    joint = _acme_lines("April 20, 2024", "Q1 FY25")
    joint[0] = "Acme Limited and Beta Industries Limited"
    path = _pdf(tmp_path / "joint.pdf", joint)
    make_identity_catalogue(tmp_path)
    db = str(tmp_path / "joint.sqlite")
    ct.build_store([{"path": path, "symbol": "ACME"}], db)
    filing = tmp_path / "joint.csv"
    filing.write_text("doc_hash,symbol,isin,exchange,filed_at,source_url,announcement_id,how,sure,reason\n"
                      f"{_sha(path)},ACME,INE000A01001,BSE,2024-04-22 10:00,,,t,1,\n", encoding="utf8")
    ca.add_filing(str(filing), db)
    _build(tmp_path, db)
    replies = [ca.list_calls("ACME", db=db)["calls"][0],
               ca.search_calls("capex", db=db)["hits"][0],
               ca.read_turns(_sha(path), turns=[1], db=db),
               ca.follow_topic("ACME", "capex", db=db)["calls"][0]]
    for reply in replies:
        assert reply["title_also_names"] == ["Beta Industries Limited"]
        assert reply["company"] == "Acme Limited"


def test_title_rule_leaves_out_hosts_attendees_and_the_owners_own_words():
    names = {("icici", "securities"): {"i"}, ("indian", "bank"): {"b"}, ("sanghi", "industries"): {"s"}}
    for row in ("Mr. Bharat Jain ICICI Securities Limited", "Mayan Kak - Acme Services",
                "1 Saurabh Goyal : Goyal Associates", "https://example.invalid/investor-call"):
        assert ca._no_title(row), row
    assert not ca._no_title("Ambuja Cements, ACC, and Sanghi Industries")
    hosted = ["Beta Q1 Earnings Call hosted by ICICI Securities Limited"]
    assert ca._title_companies(hosted, names, 2) == []
    aside = ["MRPL (A subsidiary of Indian Bank Limited) Q4 Earnings Call"]
    assert ca._title_companies(aside, names, 2) == []


def _page(*texts):
    return [{"page": 2, "text": t} for t in texts]


_INVENTED = {(("acme", "power")): {"p"}, ("acme", "green", "energy"): {"g"}, ("acme", "cement"): {"c"},
             ("zed", "securities"): {"z"}, ("t", "t"): {"t"}}


def _named(*texts):
    found = ca._title_companies(ca._title_lines(_page(*texts), _INVENTED), _INVENTED, 3)
    return {next(iter(ids)) for _, ids in found}


def test_title_block_any_length_wrapped_and_any_event_word():
    long = ("Transcript of Acme Power Limited and Acme Green Energy Limited Fourth Quarter and "
            "Financial Year Ended March 31, 2024 Earnings Webinar for all")
    assert len(long) > 120 and _named(long) == {"p", "g"}
    assert _named('"Acme Cement Limited Q4 & FY2021 Earnings Conference', 'Call"') == {"c"}
    assert _named("Acme Power Limited and", "Acme Green Energy Limited", "Investor Meet") == {"p", "g"}


def test_title_block_ignores_attendee_firms_logos_and_hosts():
    for sep in (" - ", ": ", ", ", " (", " | "):
        rows = ("CONFERENCE CALL PARTICIPANTS", f"Vikram Sample{sep}Zed Securities", "Q1 Call")
        assert "z" not in _named(*rows), sep
    assert _named("Mr. Vikram Sample", "Zed Securities Limited", "Q3 Earnings Conference Call") == set()
    assert _named('"Acme Power Limited Q1 Earnings Call"', "May 05, 2023", "t t", "Zed Securities") == {"p"}
    assert "c" in _named("Acme Power Limited", "And Acme Cement (North) Limited", "Earnings Call")


def test_renamed_ticker_says_the_new_one_first_and_still_asks():
    index = ca._NameIndex(_rows("ren", "Acme Life Insurance Ltd", "ACMELIFE", ended=("ACMEPRU",))
                          + _rows("other", "Acmepru Traders Limited", "APT"))
    order, _, single = index.ranked("ACMEPRU", {"other": 9})
    assert not single and order[0] == "ren"
    assert index.renamed("ACMEPRU") == {"ren": "ACMELIFE"}
    assert index.renamed("ACMELIFE") == {}


def test_dr_company_titles_survive_while_dr_attendees_are_excluded():
    dr_names = {
        ("dr", "reddy", "s", "laboratories"): {"drl"},
        ("dr", "lal", "pathlabs"): {"lal"},
        ("dr", "agarwal", "s", "eye", "hospital"): {"eye"},
        ("zed", "securities"): {"z"},
    }
    # Real company titles starting with "Dr." (calls_lookup_review2.md: DRREDDY, LALPATHLAB, USER4ALEYE).
    assert ca._title_lines(_page("Dr. Reddy's Laboratories Limited", "Q1 FY25 Earnings Conference Call"), dr_names) == [
        "Dr. Reddy's Laboratories Limited Q1 FY25 Earnings Conference Call"
    ]
    assert ca._title_lines(_page("Dr. Lal PathLabs Limited", "Q4 FY24 Earnings Conference Call"), dr_names) == [
        "Dr. Lal PathLabs Limited Q4 FY24 Earnings Conference Call"
    ]
    assert ca._title_lines(_page("Dr. Lal PathLabs", "Q4 FY24 Earnings Conference Call"), dr_names) == [
        "Dr. Lal PathLabs Q4 FY24 Earnings Conference Call"
    ]
    assert ca._title_lines(_page("Dr. Agarwal's Eye Hospital Limited", "Q2 FY25 Earnings Conference Call"), dr_names) == [
        "Dr. Agarwal's Eye Hospital Limited Q2 FY25 Earnings Conference Call"
    ]
    # Real "Dr." attendee lines from dev18_calls.sqlite and store.sqlite remain excluded.
    assert ca._title_lines(_page("DR. ALOK DAS - GROUP CHIEF EXECUTIVE", "KPI GREEN ENERGY LIMITED", "Q3 Earnings Call"), dr_names) == [
        "Q3 Earnings Call"
    ]
    for attendee in (
        "DR. ALOK DAS - GROUP CEO, KPI GREEN ENERGY",
        "Dr. M Sambasiva Rao - President",
        "DR ABHAY KIMMATKAR -MANAGING DIRECTOR --",
        "Dr. Vikram Sample - Zed Securities Limited",
    ):
        assert ca._no_title(attendee, dr_names), attendee
    # Employer row immediately below a "Dr." person name is still skipped.
    assert ca._title_lines(_page("Dr. Vikram Sample", "Zed Securities Limited", "Q3 Earnings Conference Call"), dr_names) == [
        "Q3 Earnings Conference Call"
    ]


def test_person_firm_and_title_event_on_either_side_of_separator():
    # Real doc 17239 from calls_lookup_review2.md: event words sit on the left of the dash.
    assert not ca._no_title("IHCL Earnings Call - Q3 FY 2022/23")
    assert not ca._no_title("Investor Meet - Q3 FY25")
    # Real dev18 lines where an unspaced hyphen inside FY-XX or Tower-1 made group 1 capture the wrong part.
    for row in (
        'Q2 FY-25 Results Conference Call"',
        "Q4 FY-25 / FY-25 Earnings Conference Call",
        "Q1 FY-17 Earning Conference Call",
        "Padma Tower-1, Rajendra Place, New Delhi-110 008",
    ):
        assert ca._PERSON_FIRM.match(row) is None, (row, ca._PERSON_FIRM.match(row))
    # Real attendee rows remain rejected (including "Meet" as a first name).
    for row in (
        "Vikash Singh, ICICI Securities",
        "Meet Shah - Zed Securities",
        "Meet Patel, ICICI Securities",
    ):
        assert ca._no_title(row), row
    assert ca._PERSON_FIRM.match("Vikram Sample -Zed Securities")[1] == "Vikram Sample"
    assert ca._PERSON_FIRM.match("Vikram Sample- Zed Securities")[1] == "Vikram Sample"


