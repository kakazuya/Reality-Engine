"""Revised filings, repair 4: strict replacement rule, catalogue-only, unknown periods, A->B->C chains."""

import copy
import sqlite3
from pathlib import Path

import pytest

from reality_engine.scripts import deck_ask as da
from reality_engine.scripts import deck_ask_store as st
from reality_engine.scripts import deck_store as ds
from reality_engine.tests import test_deck_ask_revisions as t
from reality_engine.tests.test_deck_ask_revisions import COMPANY, _pair_decks


def test_probe_scoped_common_headings_false_replacements_gone(tmp_path):
    titles = [
        "Subsidiary financial results", "Investor meet", "Sustainability", "Plant visit", "Investor Day",
        "Standalone financial results", "Consolidated financial results", "ESG investor briefing",
        "Capital markets day", "Product launch", "Investor presentation", "Investor presentation",
        "Revised Presentation", "Revised Presentation", "Investor Presentation", "Revised Presentation",
    ]
    for rev in (0, 1):
        for cat in (0, 1):
            folder = tmp_path / f"b{rev}{cat}"
            folder.mkdir()
            decks, catalog, pairs = [], [], []
            for i, title in enumerate(titles):
                a, b, _sym = t._pair_decks(i, new_title=title + " Q1 FY26")
                a["pages"] = [(h, "Revenue 100 operating profit 25 Alpha manufacturing segment")
                              for h in ["Financial Highlights", "Operating Results", "Cash Flow", "Balance Sheet", "Outlook"]]
                b["pages"] = [(h, "Revenue 156 Solar plant expansion climate carbon dividend")
                              for h, _ in a["pages"]]
                b["pages"][-1] = ("Site development", "New plant expansion details")
                if i == 10:
                    b["title"] = "Investor presentation Q4 FY25"
                    b["rows"][0][6] = "Q4 FY25"
                if i == 11:
                    b["title"] = "Investor presentation"
                    b["rows"] = []
                if i == 12:
                    b["pages"] = [("", "")] * 5
                    b["rows"] = []
                if i == 13:
                    b["kind"] = "sustainability"
                if i == 14:
                    b["title"] = "Investor Meet Q1 FY26 as amended"
                    b["pages"] = [("Site", "Expansion by subsidiary")]
                    b["rows"] = []
                if i == 15:
                    a["pages"] = [("Financial highlights",
                                   "Revenue 100 Costs 11 EBITDA 22 Margin 33 PAT 44 EPS 55 Debt 66 Cash 77 Order 88 Other income 50")]
                    b["pages"] = [("Financial highlights",
                                   "Revenue 156 Costs 11 EBITDA 22 Margin 33 PAT 44 EPS 55 Debt 99 Cash 98 Order 97 Other income 50")]
                    z = copy.deepcopy(b)
                    z.update(sha="f" * 64, pdf="c.pdf", known_at="2025-07-24T10:00:00",
                             title="Corrected Presentation Q1 FY26")
                    decks.append(z)
                    catalog.append((z, "Q1FY26", "Revised Presentation Q1 FY26"))
                if rev:
                    a["known_at"], b["known_at"] = b["known_at"], a["known_at"]
                decks.append(a)
                if i != 14:
                    decks.append(b)
                for d in (a, b):
                    catalog.append((d, "Q1FY26", d["title"]))
                pairs.append((a["sha"], b["sha"]))
            db = t._build(folder, decks, [COMPANY], catalog if cat else None)
            con = sqlite3.connect(db)
            try:
                links = st._stored_links(con)
                # 0-9: all 40 false replacements gone, both decks stay open (100 and 156 both live)
                for i in range(10):
                    a_sha, b_sha = pairs[i]
                    assert con.execute(
                        "SELECT COUNT(*) FROM replaced_by WHERE sha256 IN (?,?) OR new_sha256 IN (?,?)",
                        (a_sha, b_sha, a_sha, b_sha)).fetchone()[0] == 0, (rev, cat, i)
                rows0 = con.execute(
                    "SELECT amount,replaced_by FROM presentation_fact_all WHERE company_name='Case 0 Ltd'").fetchall()
                assert {r[0] for r in rows0} == {"100", "156"}, (rev, cat, rows0)
                assert all(r[1] is None for r in rows0), (rev, cat, rows0)
                live0 = {r[0] for r in con.execute(
                    "SELECT amount FROM presentation_fact WHERE company_name='Case 0 Ltd'")}
                assert live0 == {"100", "156"}, (rev, cat, live0)
                # case 14: catalogue-only newer filing never replaces; old keeps 100; possible line until read
                old14, new14 = pairs[14]
                assert con.execute(
                    "SELECT COUNT(*) FROM replaced_by WHERE sha256 IN (?,?) OR new_sha256 IN (?,?)",
                    (old14, new14, old14, new14)).fetchone()[0] == 0
                assert [r[0] for r in con.execute(
                    "SELECT amount FROM presentation_fact WHERE company_name='Case 14 Ltd'")] == ["100"]
                rd_before = da.read_slides(old14, [1], as_of="2025-07-21", db=db)
                rd_between = da.read_slides(old14, [1], as_of="2025-07-23", db=db)
                rd_after = da.read_slides(old14, [1], as_of="2025-07-25", db=db)
                assert "possible_revision" not in rd_before
                if cat == 1 and rev == 0:
                    assert "replaced_by" not in rd_between
                    assert rd_between.get("possible_revision") == "another version may have been filed on 2025-07-22"
                    assert rd_after.get("possible_revision") == "another version may have been filed on 2025-07-22"
                else:
                    assert "replaced_by" not in rd_between and "replaced_by" not in rd_after
                # case 12: blank pages with catalogue quarter and revision words -> possible only (cat)
                if cat == 1 and rev == 0:
                    old12, _new12 = pairs[12]
                    assert old12 not in links
                    rd12 = da.read_slides(old12, [1], as_of="2025-07-23", db=db)
                    assert rd12.get("possible_revision") == "another version may have been filed on 2025-07-22"
                # case 15: consecutive corrections kept in date order
                old15, mid15 = pairs[15]
                z15 = "f" * 64
                if rev == 0:
                    assert links.get(old15, (None,))[0] == mid15
                    assert links.get(mid15, (None,))[0] == z15
                else:
                    assert links.get(old15, (None,))[0] == z15
                    assert links.get(mid15, (None,))[0] == z15
            finally:
                con.close()


def test_unknown_reported_periods_never_match(tmp_path):
    for rev in (0, 1):
        folder = tmp_path / f"unknown{rev}"
        folder.mkdir()
        decks = []
        for i in range(2):
            a, b, _ = t._pair_decks(i, old_title="Investor Presentation", new_title="Investor Meet",
                                    old_period="", new_period="")
            for d, v in ((a, "100"), (b, "156")):
                d["pages"] = [("Financial highlights", f"Revenue {v} highlights results of operations"),
                              ("Cash flow", "Operations and investing cash flow")]
                if i:
                    d["rows"] = []
            if rev:
                a["known_at"], b["known_at"] = b["known_at"], a["known_at"]
            decks.extend([a, b])
        db = t._build(folder, decks, [COMPANY])
        con = sqlite3.connect(db)
        con.row_factory = sqlite3.Row
        try:
            for d in con.execute("SELECT * FROM deck"):
                assert st.reported_period_key(con, dict(d), {}) is None
            assert con.execute("SELECT COUNT(*) FROM replaced_by").fetchone()[0] == 0
            assert con.execute("SELECT COUNT(*) FROM possible_revision").fetchone()[0] == 0
        finally:
            con.close()


def test_scope_words_and_no_words_never_replace(tmp_path):
    # scope word in one title only -> no replacement even with revision words and same content
    scope_old, scope_new, _ = _pair_decks(
        41, new_title="Revised Subsidiary Presentation Q1 FY26",
        new_pages=[("Financial highlights", "Revenue 100 Q1 FY26 enough words"),
                   ("Cash flow", "Other income 50 Q1 FY26 enough words")])
    # alike body and figures without words -> possible only, never replaced
    same_old, same_new, _ = _pair_decks(
        42, new_title="Management Update Q1 FY26",
        new_pages=[("Financial highlights", "Revenue 100 Q1 FY26 enough words"),
                   ("Cash flow", "Other income 50 Q1 FY26 enough words")])
    db = t._build(tmp_path, [scope_old, scope_new, same_old, same_new], [COMPANY])
    for sha in (scope_old["sha"], scope_new["sha"]):
        rd = da.read_slides(sha, [1], db=db)
        for bad in ("replaced_by", "revised_from", "revision_group"):
            assert bad not in rd, (sha, bad, rd)
        assert rd.get("possible_revision", "").startswith("another version may have been filed on 2025-07-")
    for sha in (same_old["sha"], same_new["sha"]):
        rd = da.read_slides(sha, [1], db=db)
        assert "replaced_by" not in rd and "revised_from" not in rd
        assert rd.get("possible_revision", "").startswith("another version may have been filed on 2025-07-")


def test_catalogue_only_newer_filing_keeps_facts_and_warns_until_read(tmp_path):
    old_d, _new_d, _sym = _pair_decks(
        61, new_title="Investor Meet Q1 FY26 as amended",
        new_pages=[("Site", "Expansion by subsidiary")], old_title="Investor Presentation Q1 FY26")
    old = old_d["sha"]
    new = "6" * 64
    new_d = dict(_new_d, sha=new, pdf=f"{new}.pdf")
    db = t._build(tmp_path, [old_d], [COMPANY],
                  catalogue=[(old_d, "Q1FY26", old_d["title"]), (new_d, "Q1FY26", new_d["title"])])
    con = sqlite3.connect(db)
    try:
        assert con.execute("SELECT COUNT(*) FROM replaced_by").fetchone()[0] == 0
        live = [r[0] for r in con.execute("SELECT amount FROM presentation_fact WHERE company_name='Case 61 Ltd'")]
        assert live == ["100"]
    finally:
        con.close()
    before = da.read_slides(old, [1], as_of="2025-07-21", db=db)
    after = da.read_slides(old, [1], as_of="2025-07-23", db=db)
    assert "possible_revision" not in before
    assert "replaced_by" not in after
    assert after.get("possible_revision") == "another version may have been filed on 2025-07-22"


def _chain_decks():
    a, b, _ = _pair_decks(1, new_title="Revised Investor Presentation Q1 FY26")
    z = copy.deepcopy(b)
    z.update(sha="f" * 64, pdf="c.pdf", known_at="2025-07-24T10:00:00",
             title="Corrected Investor Presentation Q1 FY26")
    for d, v in zip([a, b, z], ["100", "156", "175"]):
        d["pages"] = [("Financial highlights",
                       f"Revenue {v} Q1 FY26 enough words Costs 11 EBITDA 22 Margin 33 PAT 44 EPS 55 Debt 66"),
                      ("Cash flow", "Other income 50 Q1 FY26 enough words")]
        d["rows"][0][3] = v
        d["rows"][0][-2] = "Revenue " + v
    return a, b, z


def _as_of_amounts(db, company, day):
    con = sqlite3.connect(db)
    try:
        return sorted(r[0] for r in con.execute(
            "SELECT amount FROM presentation_fact_all WHERE company_name=? AND filed_date<=? "
            "AND (live_until IS NULL OR live_until>?)", (company, day, day)))
    finally:
        con.close()


def test_three_step_chain_fresh_and_incremental_any_order(tmp_path):
    a, b, z = _chain_decks()
    db = t._build(tmp_path, [a, b, z], [COMPANY])
    trial = tmp_path / "trial"
    company = a["company_name"]

    def check_links(store):
        con = sqlite3.connect(store)
        try:
            links = st._stored_links(con)
        finally:
            con.close()
        assert links.get(a["sha"], (None,))[0] == b["sha"]
        assert links[a["sha"]][1] == "2025-07-22T10:00:00"
        assert links.get(b["sha"], (None,))[0] == z["sha"]
        assert links[b["sha"]][1] == "2025-07-24T10:00:00"

    def check_days(store):
        assert _as_of_amounts(store, company, "2025-07-21") == ["100"]
        assert _as_of_amounts(store, company, "2025-07-23") == ["156"]
        assert _as_of_amounts(store, company, "2025-07-25") == ["175"]
        r21 = da.read_slides(a["sha"], [1], as_of="2025-07-21", db=store)
        assert r21.get("replaced_by") is None and r21.get("revised_from") is None
        r23 = da.read_slides(a["sha"], [1], as_of="2025-07-23", db=store)
        assert r23.get("replaced_by") == b["sha"]
        assert da.read_slides(b["sha"], [1], as_of="2025-07-23", db=store).get("replaced_by") is None
        r25 = da.read_slides(b["sha"], [1], as_of="2025-07-25", db=store)
        assert r25.get("replaced_by") == z["sha"]
        group = da.read_slides(a["sha"], [1], as_of="2025-07-25", db=store).get("revision_group") or []
        assert [g["sha256"] for g in group] == [z["sha"], b["sha"], a["sha"]]

    check_links(db)
    check_days(db)
    for k, order in enumerate([(a, b, z), (z, b, a), (b, z, a)]):
        inc = tmp_path / f"inc_{k}.db"
        for d in order:
            ds.build(trial, inc, only={d["sha"]})
        check_links(inc)
        check_days(inc)


def test_exam_db_right_pairs_classified_and_no_wrong_new_pairs():
    db = Path(r"D:/RealityEngine/experiments/deck_trial_20261222/exam_run/exam.db")
    if not db.exists():
        pytest.skip("exam.db not on this PC")
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        decks = {str(r["sha256"]).lower(): dict(r) for r in con.execute("SELECT * FROM deck")}
        stored = st._stored_links(con)
        plan = st.plan_metadata(con, stored)
        links = {k.lower(): v for k, v in plan["links"].items()}
        possible = {(a.lower(), b.lower()) for (a, b) in plan["possible"]}
        right = [
            ("Shalibhadra", "1d2935f8", "04d86f78"), ("Cyient", "52406d05", "de8c8226"),
            ("Iris", "2414c031", "56a66f10"), ("IGI", "1179d1b5", "c56a124d"),
            ("ABB", "02c56a0c", "3c610114"), ("Netweb", "57ef8c60", "f6eee9f1"),
            ("Mitsu", "3ce7b3fb", "6e8a294c"), ("Tataconsum", "9c13f836", "ebcb3272"),
            ("JSL", "f9865910", "da404e41"), ("Pricol", "91d0af7e", "5c6d427e"),
            ("Redington", "f46b0602", "e0d52cf4"), ("Prevest", "027c6233", "1731c364"),
            ("SpaL", "ab717125", "e2f27cbe"), ("Castrolind", "81ee748f", "d410c150"),
        ]
        right_pairs = set()
        replaced = 0
        for name, old_p, new_p in right:
            old = next(k for k in decks if k.startswith(old_p))
            new = next(k for k in decks if k.startswith(new_p))
            right_pairs.add((old, new))
            if links.get(old, (None,))[0] == new:
                replaced += 1
            else:
                assert (old, new) in possible, (name, "lost altogether")
        assert replaced >= 1, replaced
        latentview = (next(k for k in decks if k.startswith("54b29407")),
                      next(k for k in decks if k.startswith("20036331")))
        allowed = right_pairs | {latentview}
        # no catalogue-only link and no pair outside the page-checked true revisions
        for old, (new, _when, _why) in links.items():
            assert old in decks and new in decks, (old[:8], new[:8])
            assert (old, new) in allowed, (old[:8], new[:8])
        for pair in possible:
            if pair[0] in decks and pair[1] in decks:
                assert pair in allowed, (pair[0][:8], pair[1][:8])
        assert len(stored) >= 204
    finally:
        con.close()
