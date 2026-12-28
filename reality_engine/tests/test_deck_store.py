"""The one store: readings are checked, labelled, named and catalogued; it grows without being rebuilt."""
import gzip
import json
import pickle
import sqlite3
import subprocess
import sys
import zlib
from pathlib import Path

import pymupdf
import pytest

from reality_engine.scripts import deck_answer_store as answers
from reality_engine.scripts import deck_labels as labels
from reality_engine.scripts import deck_store as s
from reality_engine.scripts import deck_store_lookup as lookup

SHA, OTHER = "d" * 64, "e" * 64


def row(page, metric, amount, period="", unit="Rs crore"):
    return [str(page), "table", metric, amount, unit, "INR", period, "", "", "", "", "printed", "", "", ""]


def reply(folder, sha, kind, page, rows, record):
    d = folder / kind
    d.mkdir(parents=True, exist_ok=True)
    text = json.dumps(rows)
    event = {"response": {"output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}]}}
    with gzip.open(d / f"{record}.gz", "at", encoding="utf-8") as f:
        f.write(json.dumps({"record_id": record, "doc": {"sha256": sha}, "pages": {"first": page, "last": page},
                            "completed_at": "2026-12-22T15:00:00+05:30", "model": {"route": "go/reader-1"},
                            "prompt": {"template_sha256": "p1"}, "raw_final_event": json.dumps(event)}) + "\n")


def trial(tmp_path):
    decks = []
    (tmp_path / "pdf").mkdir()
    for sha, name in ((SHA, "a.pdf"), (OTHER, "b.pdf")):
        pdf = pymupdf.open()
        for head, body in (("Highway Business",
                            "Q2 FY25 EBITDA 725 Revenue 100 Costs 11 Margin 22 PAT 33 EPS 44 Debt 55 Cash 66"),
                           ("Our plants", "Kreos will be commercialised in Q3FY25")):
            p = pdf.new_page()
            p.insert_text((50, 80), head, fontsize=30)
            p.insert_text((50, 400), body, fontsize=9)
        pdf.save(tmp_path / "pdf" / name)
        decks.append({"sha256": sha, "drive": name, "title": "Investor Presentation Q2 FY25", "known_at": "2024-11-01T18:00:00"})
    (tmp_path / "all.json").write_text(json.dumps(decks), encoding="utf-8")
    archive = tmp_path / "arc/msi/capture/archive"
    reply(archive, SHA, "valid", 1, [row(1, "EBITDA", "725", "Q2 FY25"), row(1, "Page number", "1")], "r1")
    reply(archive, OTHER, "valid", 1, [row(1, "EBITDA", "725", "Q2 FY25")], "r2")
    (tmp_path / "cat.csv").write_text("sha256,isin,company_name,group,quarter,quarter_certain\n"
                                      f"{SHA},INE000A01010,Alpha Roads,G1,Q2FY25,yes\n", encoding="utf-8")
    (tmp_path / "names.csv").write_text("printed_name,measure_id,unit_family,how\nebitda,ebitda,money,id\n", encoding="utf-8")
    return archive, lambda: s.build(tmp_path, tmp_path / "store.db", tmp_path / "cat.csv", tmp_path / "names.csv")


def one(path, sql, *args):
    db = sqlite3.connect(path)
    got = db.execute(sql, args).fetchall()
    db.close()
    return got


def test_rank_ignores_the_frequency_in_unrelated_presentations(tmp_path):
    _, build = trial(tmp_path)
    build()
    with sqlite3.connect(tmp_path / "store.db") as db:
        # The first four pages of the new deck repeat its name. The last names a product.
        deck = db.execute("INSERT INTO deck(sha256) VALUES('new')").lastrowid
        for page in range(1, 6):
            i = db.execute("INSERT INTO page(deck_id,page) VALUES(?,?)", (deck, page)).lastrowid
            db.execute("INSERT INTO page_fts(rowid,body) VALUES(?,?)", (i, "Arbor" if page < 5 else "Plywood"))
        db.execute("UPDATE deck SET page_lo=?,page_hi=? WHERE id=?", (i - 4, i, deck))
        assert s.ranked(db, "page", "new", ["arbor", "plywood"], 1) == [(i, 5)]
        db.executemany("INSERT INTO page_fts(rowid,body) VALUES(?,?)", [(i + j, "Plywood") for j in range(1, 51)])
        assert s.ranked(db, "page", "new", ["arbor", "plywood"], 1) == [(i, 5)]


def test_a_row_keeps_the_readers_words_provenance_labels_and_company(tmp_path):
    _, build = trial(tmp_path)
    assert build()["added"] == 2
    got = one(tmp_path / "store.db", "SELECT isin,company_name,group_id,metric,amount,period,period_end,measure_id,read_model,prompt_fp,"
                                     "check_result FROM presentation_fact WHERE deck_sha256=?", SHA)
    assert got == [("INE000A01010", "Alpha Roads", "G1", "EBITDA", "725", "Q2 FY25", "2024-09-30", "ebitda", "reader-1", "p1", "passed")]
    assert one(tmp_path / "store.db", "SELECT not_a_fact IS NOT NULL FROM fact WHERE metric='Page number'") == [(1,)]


def test_only_new_or_changed_presentations_are_written(tmp_path):
    archive, build = trial(tmp_path)
    build()
    assert build()["skipped"] == 2
    rows_of = "SELECT f.id FROM fact f JOIN deck d ON d.id=f.deck_id WHERE d.sha256=?"
    before = one(tmp_path / "store.db", rows_of, OTHER)
    reply(archive, SHA, "valid", 2, [row(2, "Kreos capacity", "3", "Q3FY25")], "r3")
    got = build()
    assert (got["replaced"], got["skipped"]) == (1, 1)
    assert one(tmp_path / "store.db", rows_of, OTHER) == before
    assert len(one(tmp_path / "store.db", "SELECT 1 FROM page p JOIN deck d ON d.id=p.deck_id WHERE d.sha256=?", SHA)) == 2
    db = sqlite3.connect(tmp_path / "store.db")
    assert s.evidence(db, "What was the highway EBITDA?", SHA, 1)["pages"] == [1]
    e = s.evidence(db, "When will Kreos be commercialised?", SHA, 1)
    db.close()
    got = one(tmp_path / "store.db", "SELECT deck_sha256,count(*) FROM presentation_fact GROUP BY 1 ORDER BY 1")
    assert got == [(SHA, 2), (OTHER, 1)]
    assert e["pages"] == [2] and "Q3FY25" in e["text"][2]["text"]


def test_a_deck_wide_default_is_only_a_hint():
    none = {"value": None, "source": None}
    got = s.flatten({"period": {"type": "quarter", "start": "2024-07-01", "end": "2024-09-30", "source": "deck_default"},
                     "basis": {"value": "consolidated", "source": "deck_default"}, "scale": {"value": "crore", "source": "deck_default"},
                     "scope": {**none, "name": "", "reason": ""}, "nature": {"value": "actual", "source": "none said"}})
    assert (got["period_end"], got["basis_value"], got["scale"]) == (None, None, None)
    assert (got["hint_period_end"], got["hint_basis"], got["hint_scale"]) == ("2024-09-30", "consolidated", "crore")


def _catalogue(path, rows):
    path.write_text("sha256,isin,quarter,quarter_certain,duplicate,kind,known_at,title\n" + "".join(
        f"{sha},INE767A01016,Q4FY22,yes,no,results_presentation,{at},{title}\n" for sha, at, title in rows), encoding="utf-8")


def test_a_revised_presentation_replaces_the_original_only_from_its_own_filing(tmp_path):
    """The two Aarti Drugs filings for Q4 FY22 (catalogue 4af0048d and d3ecadec)."""
    trial(tmp_path)
    _catalogue(tmp_path / "cat.csv", [(SHA, "2022-05-09T19:44:41", "Please find attached Q4FY22 Results presentation"),
                                      (OTHER, "2022-06-07T18:15:17", "attached herewith revised Q4FY22 Results presentation")])
    s.build(tmp_path, tmp_path / "store.db", tmp_path / "cat.csv")
    db = sqlite3.connect(tmp_path / "store.db")
    assert s.live_sha(db, SHA, "2022-05-10") == SHA
    assert s.live_sha(db, SHA, "2022-06-07T18:00:00") == SHA
    assert s.live_sha(db, SHA, "2022-06-07") == s.live_sha(db, SHA) == OTHER
    assert s.evidence(db, "EBITDA?", SHA)["sha256"] == OTHER
    assert db.execute("SELECT DISTINCT deck_sha256 FROM presentation_fact").fetchall() == [(OTHER,)]
    assert db.execute("SELECT count(DISTINCT deck_sha256) FROM presentation_fact_all").fetchone() == (2,)
    db.close()


def test_a_deck_the_catalogue_does_not_hold_says_unknown(tmp_path):
    _, build = trial(tmp_path)
    build()
    assert one(tmp_path / "store.db", "SELECT quarter,quarter_certain,kind FROM deck WHERE sha256=?", OTHER) == [("unknown",) * 3]


def test_two_earlier_presentations_are_not_guessed_between(tmp_path):
    _catalogue(tmp_path / "cat.csv", [("a", "2022-05-01T10:00:00", "Presentation"), ("b", "2022-05-02T10:00:00", "Presentation"),
                                      ("c", "2022-06-01T10:00:00", "Revised presentation")])
    assert s.revisions(tmp_path / "cat.csv") == {}


KILL = """
import os, sys
from pathlib import Path
from reality_engine.scripts import deck_store as s
real, seen = s.insert, []
def dies(db, sha, *rest):
    real(db, sha, *rest)
    seen.append(sha)
    if len(seen) == int(sys.argv[2]):
        os._exit(9)  # as a power cut: nothing is closed or committed
s.insert, s.BLOCK_NEW, s.BLOCK_ADD = dies, 1, 1
t = Path(sys.argv[1])
s.build(t, t / "store.db")
"""


def test_a_build_killed_inside_a_presentation_carries_on(tmp_path):
    archive, _ = trial(tmp_path)
    root = Path(__file__).resolve().parents[2]

    def killed(after):
        return subprocess.run([sys.executable, "-c", KILL, str(tmp_path), str(after)], cwd=root).returncode

    assert killed(2) == 9  # the first presentation is committed, the second half written
    building = tmp_path / "store.db.building"  # a half-built first file never carries the store's name
    assert not (tmp_path / "store.db").exists()
    assert one(building, "SELECT sha256 FROM deck") == [(SHA,)]
    assert one(building, "PRAGMA integrity_check") == [("ok",)]
    got = s.build(tmp_path, tmp_path / "store.db")
    assert (got["added"], got["skipped"]) == (1, 1) and not building.exists()
    before = one(tmp_path / "store.db", "SELECT * FROM presentation_fact ORDER BY fact_id")
    reply(archive, SHA, "valid", 2, [row(2, "Kreos capacity", "3", "Q3FY25")], "r3")
    assert killed(1) == 9  # during a replacement: the old version stays whole
    assert one(tmp_path / "store.db", "SELECT * FROM presentation_fact ORDER BY fact_id") == before
    assert s.build(tmp_path, tmp_path / "store.db")["replaced"] == 1


def test_every_copy_of_the_original_is_replaced(tmp_path):
    (tmp_path / "cat.csv").write_text("sha256,isin,quarter,quarter_certain,group,kind,known_at,title\n"
                                      "a,I,Q4FY22,yes,G1,r,2022-05-01T10:00:00,Presentation\n"
                                      "b,I,Q4FY22,yes,G1,r,2022-05-01T11:00:00,Presentation\n"
                                      "c,I,Q4FY22,yes,G2,r,2022-06-01T10:00:00,Revised presentation\n", encoding="utf-8")
    assert {k: v[0] for k, v in s.revisions(tmp_path / "cat.csv").items()} == {"a": "c", "b": "c"}


def test_a_basis_point_or_ratio_measure_keeps_its_unit(tmp_path):
    archive, _ = trial(tmp_path)
    reply(archive, SHA, "valid", 2, [row(2, "NIM change", "20 bps", "Q2 FY25", "bps"), row(2, "EBITDA", "18%", "Q2 FY25", "%")], "r3")
    (tmp_path / "names.csv").write_text("printed_name,measure_id,unit_family,how\nnim change,nim,bps,id\nebitda,ebitda,money,id\n", encoding="utf-8")
    s.build(tmp_path, tmp_path / "store.db", names_csv=tmp_path / "names.csv")
    got = one(tmp_path / "store.db", "SELECT metric,measure_id,unit_family FROM presentation_fact WHERE page=2 ORDER BY metric")
    assert got == [("EBITDA", None, "percent"), ("NIM change", "nim", "bps")]


def test_a_slide_of_sentences_is_shown_beside_slides_with_figures(tmp_path):
    _, build = trial(tmp_path)
    build()
    with sqlite3.connect(tmp_path / "store.db") as db:
        q = "By when does the highway EBITDA business expect Kreos to be commercialised?"
        assert s.best_pages(db, q, SHA, 1) == [1]
        e = s.evidence(db, q, SHA, 1)
    assert e["pages"] == [1, 2] and "Q3FY25" in e["text"][2]["text"]


def test_a_lookup_edit_rewrites_nothing_and_a_build_edit_does(tmp_path, monkeypatch):
    _, build = trial(tmp_path)
    build()

    def edited(module):
        copy = tmp_path / f"{module.__name__.rsplit('.')[-1]}_edited.py"
        copy.write_bytes(Path(module.__file__).read_bytes() + b"\n# edit\n")
        monkeypatch.setattr(module, "__file__", str(copy))

    edited(lookup)
    edited(s.answers)
    monkeypatch.setattr(s.answers, "with_best_text", lambda joined, by_text, extra=3: joined)
    assert build()["skipped"] == 2
    edited(s.labels)
    assert build()["replaced"] == 2
    monkeypatch.setattr(s.answers, "heading", lambda page: "")  # the one function of the lookup file the build uses
    assert build()["replaced"] == 2


def test_repeat_catalogue_merges_revisions_and_warns_until_read(tmp_path, capsys):
    trial(tmp_path)
    first, second = tmp_path / "first.csv", tmp_path / "second.csv"
    _catalogue(first, [(SHA, "2022-05-09T19:44:41", "Presentation")])
    _catalogue(second, [(OTHER, "2022-06-07T18:15:17", "Revised presentation")])
    only = tmp_path / "only.json"
    only.write_text(json.dumps([SHA]))
    path = tmp_path / "store.db"
    args = ["build", "--trial", str(tmp_path), "--out", str(path), "--catalogue", str(first), "--catalogue", str(second)]
    assert s.main([*args, "--decks", str(only)]) == 0
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT quarter FROM deck").fetchone() == ("Q4FY22",)
        before = s.evidence(db, "EBITDA", SHA, as_of="2022-06-07T18:15:16")
        assert before["facts"] and not before["newer_revision_unread"]
        now = s.evidence(db, "EBITDA", SHA, as_of="2022-06-07T18:15:17")
        assert now["sha256"] == SHA and now["facts"] and not now["newer_revision_unread"]
        # a catalogue-only newer filing never replaces; it only stores a possible-revision line
        assert db.execute("SELECT COUNT(*) FROM replaced_by").fetchone() == (0,)
        assert db.execute("SELECT sha256,other_sha256 FROM possible_revision WHERE sha256=?",
                          (SHA,)).fetchone() == (SHA, OTHER)
    from reality_engine.scripts import deck_ask as da
    rd = da.read_slides(SHA, [1], as_of="2022-06-07T18:15:17", db=path)
    assert "replaced_by" not in rd
    assert rd.get("possible_revision") == "another version may have been filed on 2022-06-07"
    assert s.main(["ask", "--db", str(path), "--sha", SHA, "--question", "EBITDA"]) == 0
    assert "newer revision exists" not in capsys.readouterr().out
    assert s.main(args) == 0
    with sqlite3.connect(path) as db:
        now = s.evidence(db, "EBITDA", SHA)
        assert now["sha256"] == OTHER and now["facts"] and not now["newer_revision_unread"]
        assert not s.evidence(db, "EBITDA", OTHER, as_of="2022-06-06")["pages"]
        assert s.evidence(db, "EBITDA", SHA, as_of="2022-06-06")["sha256"] == SHA
        assert db.execute("SELECT COUNT(*) FROM possible_revision").fetchone() == (0,)


def test_later_catalogue_corrects_an_earlier_entry(tmp_path):
    trial(tmp_path)
    corrected = tmp_path / "new.csv"
    _catalogue(corrected, [(SHA, "2022-05-09T19:44:41", "Presentation")])
    assert s.catalogue([tmp_path / "cat.csv", corrected], {SHA})[SHA]["quarter"] == "Q4FY22"


def test_lookup_explains_why_growth_has_no_settled_date(tmp_path):
    archive, build = trial(tmp_path)
    reply(archive, SHA, "valid", 2, [row(2, "Turnover YoY", "14%", "FY25", "%")], "growth")
    build()
    with sqlite3.connect(tmp_path / "store.db") as db:
        facts = s.evidence(db, "Turnover YoY", SHA)["facts"]
        growth = next(f for f in facts if f["metric"] == "Turnover YoY")
        assert growth["period"] == "FY25" and growth["period_end"] is None
        assert "comparison" in growth["period_reason"]


def test_reader_version_or_archive_change_rewrites_only_that_presentation(tmp_path):
    archive, build = trial(tmp_path)
    build()
    assert build()["skipped"] == 2  # unchanged run
    f = next((archive / "valid").glob("r1*.gz"))
    line = json.loads(gzip.open(f, "rt", encoding="utf-8").readline())
    line["model"]["route"] = "go/reader-2"
    f.write_bytes(gzip.compress((json.dumps(line) + "\n").encode("utf-8")))
    got = build()
    assert (got["replaced"], got["skipped"]) == (1, 1)
    assert one(tmp_path / "store.db", "SELECT read_model FROM read r JOIN deck d ON d.id=r.deck_id WHERE d.sha256=?", SHA) == [("reader-2",)]
    # archive rows changed under the same record id
    line["raw_final_event"] = line["raw_final_event"].replace("725", "726")
    f.write_bytes(gzip.compress((json.dumps(line) + "\n").encode("utf-8")))
    got = build()
    assert (got["replaced"], got["skipped"]) == (1, 1)
    assert one(tmp_path / "store.db", "SELECT amount FROM presentation_fact WHERE deck_sha256=? AND metric='EBITDA'", SHA) == [("726",)]


def test_a_shorter_list_stops_the_build_until_removal_is_named(tmp_path):
    _, build = trial(tmp_path)
    build()
    p = tmp_path / "all.json"
    decks = json.loads(p.read_text(encoding="utf-8"))
    p.write_text(json.dumps([d for d in decks if d["sha256"] == SHA]), encoding="utf-8")
    with pytest.raises(OSError, match="shorter|missing|no longer|not listed"):
        build()
    assert one(tmp_path / "store.db", "SELECT sha256 FROM deck ORDER BY sha256") == [(SHA,), (OTHER,)]
    got = s.build(tmp_path, tmp_path / "store.db", tmp_path / "cat.csv", tmp_path / "names.csv", remove={OTHER})
    assert got["removed"] == 1 and got["skipped"] == 1
    assert one(tmp_path / "store.db", "SELECT sha256 FROM deck") == [(SHA,)]
    assert one(tmp_path / "store.db", "SELECT count(*) FROM page p LEFT JOIN deck d ON d.id=p.deck_id WHERE d.id IS NULL") == [(0,)]
    assert one(tmp_path / "store.db", "SELECT count(*) FROM fact f LEFT JOIN deck d ON d.id=f.deck_id WHERE d.id IS NULL") == [(0,)]
    assert one(tmp_path / "store.db", "PRAGMA integrity_check") == [("ok",)]


def test_missing_deck_list_stops_the_build_and_leaves_the_store(tmp_path):
    _, build = trial(tmp_path)
    build()
    p = tmp_path / "all.json"
    p.rename(tmp_path / "all.json.gone")
    with pytest.raises(OSError):
        build()
    assert one(tmp_path / "store.db", "SELECT count(*) FROM deck") == [(2,)]


def test_a_missing_b_list_is_not_a_removal(tmp_path):
    _, build = trial(tmp_path)
    decks = json.loads((tmp_path / "all.json").read_text(encoding="utf-8"))
    (tmp_path / "all.json").write_text(json.dumps(decks[:1]), encoding="utf-8")
    (tmp_path / "b" / "pdf").mkdir(parents=True)
    (tmp_path / "b" / "pdf" / "b.pdf").write_bytes((tmp_path / "pdf" / "b.pdf").read_bytes())
    (tmp_path / "b" / "all.json").write_text(json.dumps(decks[1:]), encoding="utf-8")
    build()
    (tmp_path / "b" / "all.json").unlink()
    with pytest.raises(OSError):
        build()
    assert one(tmp_path / "store.db", "SELECT count(*) FROM deck") == [(2,)]


def test_a_missing_archive_stops_the_build(tmp_path):
    _, build = trial(tmp_path)
    build()
    with pytest.raises(OSError):
        s.build(tmp_path, tmp_path / "store.db", tmp_path / "cat.csv", tmp_path / "names.csv",
                archives=[tmp_path / "arc" / "gone"])
    assert one(tmp_path / "store.db", "SELECT count(*) FROM deck") == [(2,)]
    assert one(tmp_path / "store.db", "SELECT count(*) FROM fact") == [(3,)]


def test_headings_come_from_the_native_extraction(tmp_path):
    assert not hasattr(s, "_xml_dict")
    _, build = trial(tmp_path)
    build()
    stored = one(tmp_path / "store.db", "SELECT d.sha256,p.page,p.heading,p.slide_heading FROM page p "
                                        "JOIN deck d ON d.id=p.deck_id ORDER BY d.sha256,p.page")
    names = {SHA: "a.pdf", OTHER: "b.pdf"}
    for sha, page_no, heading, slide_heading in stored:
        with pymupdf.open(tmp_path / "pdf" / names[sha]) as pdf:
            page = pdf[page_no - 1]
            assert heading == (answers.heading(page) or None)
            assert slide_heading == (labels.slide_heading(page) or None)


def test_schema_inspection_errors_are_not_read_as_old_schema(tmp_path):
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"not a database" * 64)
    with pytest.raises(sqlite3.Error):
        s._schema_current(bad)


HOT_JOURNAL = """
import os, sys
from pathlib import Path
import sqlite3
from reality_engine.scripts import deck_store as s
p = Path(sys.argv[1])
db = sqlite3.connect(p)
db.execute("PRAGMA journal_mode=TRUNCATE")
db.executescript(s.SCHEMA)
db.executescript(s.INDEXES)
db.execute("INSERT INTO deck(sha256) VALUES('x')")
db.commit()
db.execute("BEGIN")
db.execute("UPDATE deck SET sha256='y'")
os._exit(9)
"""


def test_a_hot_journal_is_recovered_before_schema_inspection(tmp_path):
    root = Path(__file__).resolve().parents[2]
    path = tmp_path / "hot.db"
    assert subprocess.run([sys.executable, "-c", HOT_JOURNAL, str(path)], cwd=root).returncode == 9
    assert (tmp_path / "hot.db-journal").exists()
    assert s._schema_current(path) is True
    assert one(path, "SELECT sha256 FROM deck") == [("x",)]


def test_a_subset_build_refuses_an_old_schema_store(tmp_path):
    _, build = trial(tmp_path)
    build()
    db = sqlite3.connect(tmp_path / "store.db")
    db.execute("ALTER TABLE deck DROP COLUMN fiscal_calendar")
    db.commit()
    db.close()
    with pytest.raises(RuntimeError, match="subset|old schema|selection"):
        s.build(tmp_path, tmp_path / "store.db", tmp_path / "cat.csv", tmp_path / "names.csv", only={SHA})
    assert one(tmp_path / "store.db", "SELECT count(*) FROM deck") == [(2,)]


def test_a_building_file_from_another_selection_is_set_aside(tmp_path):
    trial(tmp_path)
    root = Path(__file__).resolve().parents[2]
    assert subprocess.run([sys.executable, "-c", KILL, str(tmp_path), "2"], cwd=root).returncode == 9
    building = tmp_path / "store.db.building"
    assert building.exists()
    s.build(tmp_path, tmp_path / "store.db", only={OTHER})
    assert one(tmp_path / "store.db", "SELECT sha256 FROM deck") == [(OTHER,)]
    assert not building.exists()
    assert list(tmp_path.glob("store.db.building.set-aside-*"))


def test_one_bad_presentation_is_recorded_and_the_others_build(tmp_path):
    trial(tmp_path)
    (tmp_path / "pdf" / "b.pdf").write_bytes(b"not a pdf")
    args = ["build", "--trial", str(tmp_path), "--out", str(tmp_path / "store.db"),
            "--catalogue", str(tmp_path / "cat.csv"), "--names", str(tmp_path / "names.csv")]
    assert s.main(args) == 1
    assert one(tmp_path / "store.db", "SELECT sha256 FROM deck") == [(SHA,)]
    errors = one(tmp_path / "store.db", "SELECT sha256,reason FROM build_error")
    assert len(errors) == 1 and errors[0][0] == OTHER and errors[0][1]


def test_a_child_outcome_tells_an_error_from_a_crash():
    def enc(payload):
        return zlib.compress(pickle.dumps(payload, protocol=4), 1)

    assert s._child_outcome(1, enc({"__error__": "ValueError: boom"})) == (None, "ValueError: boom")
    got, reason = s._child_outcome(-11, None)
    assert got is None and "died" in reason
    assert s._child_outcome(0, enc({"pages": []})) == ({"pages": []}, None)


def _good_pdf(path):
    pdf = pymupdf.open()
    for head, body in (("Highway Business", "EBITDA 725"), ("Our plants", "Kreos will be commercialised in Q3FY25")):
        p = pdf.new_page()
        p.insert_text((50, 80), head, fontsize=30)
        p.insert_text((50, 400), body, fontsize=9)
    path.write_bytes(pdf.tobytes())


def _facts_of(tmp_path, sha):
    return one(tmp_path / "store.db",
               "SELECT count(*) FROM fact f JOIN deck d ON d.id=f.deck_id WHERE d.sha256=?", sha)[0][0]


def test_a_truncated_archive_reply_keeps_the_stored_presentation(tmp_path):
    archive, build = trial(tmp_path)
    build()
    f = next((archive / "valid").glob("r1*.gz"))
    f.write_bytes(f.read_bytes()[:20])
    got = build()
    kept = {k["sha256"]: k["reason"] for k in got["kept"]}
    assert SHA in kept and "input shrank" in kept[SHA]
    assert _facts_of(tmp_path, SHA) == 2
    assert "kept, input shrank" in one(tmp_path / "store.db", "SELECT reason FROM build_error WHERE sha256=?", SHA)[0][0]
    args = ["build", "--trial", str(tmp_path), "--out", str(tmp_path / "store.db"),
            "--catalogue", str(tmp_path / "cat.csv"), "--names", str(tmp_path / "names.csv")]
    assert s.main(args) == 1
    got = s.build(tmp_path, tmp_path / "store.db", tmp_path / "cat.csv", tmp_path / "names.csv", allow_shrink=True)
    assert got["kept"] == [] and _facts_of(tmp_path, SHA) == 0


def test_a_moved_archive_reply_keeps_the_stored_presentation(tmp_path):
    archive, build = trial(tmp_path)
    build()
    f = next((archive / "valid").glob("r1*.gz"))
    f.rename(tmp_path / "gone.gz")
    got = build()
    assert [k["sha256"] for k in got["kept"]] == [SHA]
    assert _facts_of(tmp_path, SHA) == 2


def test_a_shortened_catalogue_keeps_the_isin_until_the_flag_allows_it(tmp_path):
    _, build = trial(tmp_path)
    build()
    (tmp_path / "cat.csv").write_text("sha256,isin,company_name,group,quarter,quarter_certain\n", encoding="utf-8")
    got = build()
    assert [k["sha256"] for k in got["kept"]] == [SHA]
    assert one(tmp_path / "store.db", "SELECT isin FROM deck WHERE sha256=?", SHA) == [("INE000A01010",)]
    got = s.build(tmp_path, tmp_path / "store.db", tmp_path / "cat.csv", tmp_path / "names.csv", allow_shrink=True)
    assert got["kept"] == [] and one(tmp_path / "store.db", "SELECT isin FROM deck WHERE sha256=?", SHA) == [(None,)]


def test_fewer_facts_than_stored_keeps_the_stored_presentation(tmp_path):
    archive, build = trial(tmp_path)
    build()
    reply(archive, SHA, "valid", 2, [row(2, "Kreos capacity", "3", "Q3FY25"), row(2, "Kreos crew", "9", "Q3FY25")], "r3")
    build()
    assert _facts_of(tmp_path, SHA) == 4
    f = archive / "valid" / "r3.gz"
    line = json.loads(gzip.open(f, "rt", encoding="utf-8").readline())
    event = {"response": {"output": [{"type": "message", "content": [
        {"type": "output_text", "text": json.dumps([row(2, "Kreos capacity", "3", "Q3FY25")])}]}]}}
    line["raw_final_event"] = json.dumps(event)
    f.write_bytes(gzip.compress((json.dumps(line) + "\n").encode("utf-8")))
    got = build()
    assert [k["sha256"] for k in got["kept"]] == [SHA] and "facts" in got["kept"][0]["reason"]
    assert _facts_of(tmp_path, SHA) == 4


def test_a_failed_schema_upgrade_publishes_nothing(tmp_path):
    _, build = trial(tmp_path)
    build()
    db = sqlite3.connect(tmp_path / "store.db")
    db.execute("ALTER TABLE deck DROP COLUMN fiscal_calendar")
    db.commit()
    db.close()
    (tmp_path / "pdf" / "b.pdf").write_bytes(b"not a pdf")
    got = build()
    assert got["errors"] and got["published"] is False
    assert one(tmp_path / "store.db", "SELECT count(*) FROM deck") == [(2,)]
    cols = [r[1] for r in one(tmp_path / "store.db", "PRAGMA table_info(deck)")]
    assert "fiscal_calendar" not in cols and (tmp_path / "store.db.building").exists()
    _good_pdf(tmp_path / "pdf" / "b.pdf")
    got = build()
    assert got["published"] is True and got["errors"] == []
    cols = [r[1] for r in one(tmp_path / "store.db", "PRAGMA table_info(deck)")]
    assert "fiscal_calendar" in cols and one(tmp_path / "store.db", "SELECT count(*) FROM deck") == [(2,)]


def test_an_upgrade_is_not_blocked_by_a_pdf_that_never_could_be_read(tmp_path):
    _, build = trial(tmp_path)
    (tmp_path / "pdf" / "b.pdf").write_bytes(b"not a pdf")
    build()
    with sqlite3.connect(tmp_path / "store.db") as db:
        db.execute("ALTER TABLE deck DROP COLUMN fiscal_calendar")
    db.close()
    got = build()
    assert [e["sha256"] for e in got["errors"]] == [OTHER] and got["published"] is True
    assert one(tmp_path / "store.db", "SELECT sha256 FROM deck") == [(SHA,)]


def test_messages_of_the_pdf_program_do_not_spoil_the_result(tmp_path):
    _, build = trial(tmp_path)
    pdf = pymupdf.open(tmp_path / "pdf" / "a.pdf")
    xref = pdf[0].get_contents()[0]
    pdf.update_stream(xref, b"/Missing gs " + pdf.xref_stream(xref))
    noisy = pdf.tobytes()
    pdf.close()
    (tmp_path / "pdf" / "a.pdf").write_bytes(noisy)
    said = subprocess.run([sys.executable, "-c", "import sys,pymupdf; pymupdf.open(sys.argv[1])[0].get_text()",
                           str(tmp_path / "pdf" / "a.pdf")], capture_output=True).stdout
    assert b"MuPDF" in said  # the message goes to stdout by itself
    assert build()["errors"] == []


def test_a_successful_retry_clears_the_old_error(tmp_path):
    trial(tmp_path)
    (tmp_path / "pdf" / "b.pdf").write_bytes(b"not a pdf")
    got = s.build(tmp_path, tmp_path / "store.db", tmp_path / "cat.csv", tmp_path / "names.csv")
    assert [e["sha256"] for e in got["errors"]] == [OTHER]
    assert one(tmp_path / "store.db", "SELECT sha256 FROM build_error") == [(OTHER,)]
    _good_pdf(tmp_path / "pdf" / "b.pdf")
    got = s.build(tmp_path, tmp_path / "store.db", tmp_path / "cat.csv", tmp_path / "names.csv")
    assert got["errors"] == [] and got["added"] == 1
    assert one(tmp_path / "store.db", "SELECT sha256 FROM build_error") == []


def test_a_worker_that_cannot_start_is_retried_with_fewer_workers(tmp_path, monkeypatch):
    trial(tmp_path)
    monkeypatch.setattr(s, "PARALLEL_MIN", 1)
    real_run = subprocess.run
    calls = {"n": 0}

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise OSError(1455, "insufficient memory resources")
        return real_run(*args, **kwargs)

    monkeypatch.setattr(subprocess, "run", flaky)
    got = s.build(tmp_path, tmp_path / "store.db", tmp_path / "cat.csv", tmp_path / "names.csv", workers=3)
    assert got["added"] == 2 and got["errors"] == []


def test_workers_that_never_start_mark_the_decks_and_finish(tmp_path, monkeypatch):
    trial(tmp_path)
    monkeypatch.setattr(s, "PARALLEL_MIN", 1)

    def always(*args, **kwargs):
        raise OSError(1455, "insufficient memory resources")

    monkeypatch.setattr(subprocess, "run", always)
    got = s.build(tmp_path, tmp_path / "store.db", tmp_path / "cat.csv", tmp_path / "names.csv", workers=3)
    assert got.get("added", 0) == 0
    assert sorted(e["sha256"] for e in got["errors"]) == sorted([SHA, OTHER])
    assert one(tmp_path / "store.db", "SELECT count(*) FROM build_error") == [(2,)]


def test_a_deck_store_code_edit_rewrites_every_presentation(tmp_path, monkeypatch):
    _, build = trial(tmp_path)
    build()
    copy = tmp_path / "deck_store_edited.py"
    copy.write_bytes(Path(s.__file__).read_bytes() + b"\n# row or build edit\n")
    monkeypatch.setattr(s, "__file__", str(copy))
    assert build()["replaced"] == 2


def test_a_small_model_file_change_rewrites_only_that_presentation(tmp_path):
    archive, build = trial(tmp_path)
    build()
    f = tmp_path / "cpu" / f"{OTHER}.json.gz"
    f.parent.mkdir()
    f.write_bytes(gzip.compress(json.dumps({"pages": [{"page": 2, "rows": [
        {"metric": "EBITDA", "v": 726, "unit": "Rs crore", "per": "Q2 FY25"}]}]}).encode("utf-8")))
    got = build()
    assert (got["replaced"], got["skipped"]) == (1, 1)
    assert one(tmp_path / "store.db", "SELECT amount FROM presentation_fact WHERE deck_sha256=? AND page=2", OTHER) == [("726",)]
    assert one(tmp_path / "store.db", "SELECT count(*) FROM fact f JOIN deck d ON d.id=f.deck_id WHERE d.sha256=? AND f.page=2", SHA) == [(0,)]


def test_parallel_workers_write_the_same_rows_as_one_worker(tmp_path):
    archive, _ = trial(tmp_path)
    decks = json.loads((tmp_path / "all.json").read_text(encoding="utf-8"))
    for i in range(6):
        sha = f"{i + 1:064x}"
        name = f"x{i}.pdf"
        pdf = pymupdf.open()
        p = pdf.new_page()
        p.insert_text((50, 80), f"Plant {i}", fontsize=30)
        p.insert_text((50, 400), f"EBITDA {700 + i}", fontsize=9)
        pdf.save(tmp_path / "pdf" / name)
        decks.append({"sha256": sha, "drive": name, "title": "Investor Presentation Q2 FY25", "known_at": "2024-11-01T18:00:00"})
        reply(archive, sha, "valid", 1, [row(1, "EBITDA", str(700 + i), "Q2 FY25")], f"x{i}")
    (tmp_path / "all.json").write_text(json.dumps(decks), encoding="utf-8")

    def dump(path):
        db = sqlite3.connect(path)
        tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view') ORDER BY name")]
        got = {}
        for t in tables:
            cols = [r[1] for r in db.execute(f"PRAGMA table_info('{t}')")]
            rows = [tuple(r) for r in db.execute(f'SELECT * FROM "{t}"')]
            if "added_at" in cols:
                i = cols.index("added_at")
                rows = sorted(tuple(x for j, x in enumerate(r) if j != i) for r in rows)
            else:
                rows = sorted(rows)
            got[t] = rows
        db.close()
        return got

    one_worker = tmp_path / "one.db"
    many_workers = tmp_path / "many.db"
    assert s.build(tmp_path, one_worker, tmp_path / "cat.csv", tmp_path / "names.csv", workers=1)["added"] == 8
    assert s.build(tmp_path, many_workers, tmp_path / "cat.csv", tmp_path / "names.csv", workers=2)["added"] == 8
    assert dump(one_worker) == dump(many_workers)


def test_an_old_store_without_figure_seen_is_rebuilt_whole(tmp_path):
    _, build = trial(tmp_path)
    build()
    db = sqlite3.connect(tmp_path / "store.db")
    db.execute("DROP VIEW presentation_fact")
    db.execute("DROP VIEW presentation_fact_all")
    db.execute("ALTER TABLE fact DROP COLUMN figure_seen")
    db.commit()
    db.close()
    got = build()
    assert got["rebuilt"] is True and got["added"] == 2 and got["skipped"] == 0
    assert one(tmp_path / "store.db", "SELECT figure_seen FROM presentation_fact WHERE deck_sha256=? AND metric='EBITDA'", SHA) == [("text",)]
    cols = [r[1] for r in one(tmp_path / "store.db", "PRAGMA table_info(fact)")]
    assert "figure_seen" in cols
    view_cols = {r[1] for r in one(tmp_path / "store.db", "PRAGMA table_info(presentation_fact)")}
    assert {"figure_seen", "reader_status", "uncertainty", "other"} <= view_cols
    assert one(tmp_path / "store.db", "PRAGMA integrity_check") == [("ok",)]


CONCURRENT = """
import json, sys
from pathlib import Path
from reality_engine.scripts import deck_store as s
t = Path(sys.argv[1])
print(json.dumps(s.build(t, t / "store.db", t / "cat.csv", t / "names.csv")))
"""


def test_two_builds_at_once_make_one_complete_store(tmp_path):
    trial(tmp_path)
    root = Path(__file__).resolve().parents[2]
    procs = [subprocess.Popen([sys.executable, "-c", CONCURRENT, str(tmp_path)], cwd=root,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
    outs = [p.communicate(timeout=120) for p in procs]
    assert [p.returncode for p in procs] == [0, 0], outs
    got = sorted(((json.loads(out[0]).get("added", 0), json.loads(out[0]).get("skipped", 0)) for out in outs))
    assert got == [(0, 2), (2, 0)]
    assert one(tmp_path / "store.db", "PRAGMA integrity_check") == [("ok",)]
    assert one(tmp_path / "store.db", "SELECT count(*), count(DISTINCT sha256) FROM deck") == [(2, 2)]
    assert one(tmp_path / "store.db", "SELECT count(*) FROM presentation_fact") == [(2,)]
