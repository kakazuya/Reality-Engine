"""script_measure: script cells against model-verified page_cell rows (T-226 / T-227 close-out)."""
from __future__ import annotations

import sqlite3

from reality_engine.v2 import script_cells as sc
from reality_engine.v2 import script_measure as sm


def _store(path):
    con = sqlite3.connect(path)
    con.executescript(sc.SCHEMA)
    con.execute("CREATE TABLE doc (doc_key TEXT, doc_type TEXT, known_at TEXT, symbol TEXT)")
    con.execute("CREATE TABLE page_cell (doc_key TEXT, page INTEGER, symbol TEXT, known_at TEXT, reader TEXT, "
                "table_title TEXT, row_label TEXT, col_header TEXT, value_text TEXT, unit_text TEXT, status TEXT, "
                "conflict TEXT, x0 REAL, y0 REAL, x1 REAL, y1 REAL)")
    con.executemany("INSERT INTO doc VALUES (?,?,?,?)", [("r1", "results", "2025-11-01", "T"),
                                                          ("d1", "deck", "2025-11-01", "T")])
    blank = [None] * 28

    def s(page, label, value, box, status="verified"):
        row = list(blank)
        row[0], row[1], row[8], row[10], row[18] = "r1", page, label, value, status
        row[21:25] = box
        con.execute(f"INSERT INTO script_cell VALUES ({','.join('?' * 28)})", row)

    def m(doc, page, label, value, box, status="verified"):
        con.execute("INSERT INTO page_cell VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (doc, page, "T", "", "dots", "", label, "Q", value, "", status, "", *box))

    s(1, "Revenue", "1,234.50", (100, 100, 130, 108))
    m("r1", 1, "Revenue", "1234.5", (99, 99, 131, 109))                     # agree on box
    s(1, "PAT", "(19.59)", (100, 120, 130, 128))
    m("r1", 1, "PAT", "19.59", (100, 120, 130, 128))                         # disagree: sign lost by model
    s(1, "EPS", "4.10", (None, None, None, None), "unverified")
    m("r1", 1, "EPS", "4.1", (0, 0, 0, 0))                                   # agree by unique figure, no box
    s(1, "Other income", "55", (200, 300, 220, 308))                         # script only
    m("r1", 1, "Tax", "77", (300, 300, 320, 308))                            # model only
    m("r1", 1, "Tax", "88", (400, 300, 420, 308), "unverified")              # not model-verified: ignored
    m("d1", 1, "Deck", "99", (1, 1, 2, 2))                                   # deck page: ignored
    con.commit()
    con.close()


def test_measure_counts(tmp_path):
    p = tmp_path / "s.db"
    _store(p)
    r = sm.measure_store(p)
    assert (r["script_served"], r["model_verified"]) == (4, 4)
    assert (r["agree"], r["disagree"], r["script_only"], r["model_only"]) == (2, 1, 1, 1)
    assert r["paired_by_box"] == 2
    assert r["precision_vs_model"] == round(2 / 3, 4)
    assert r["coverage_of_model"] == 0.5
    assert r["disagree_rows"][0]["script_value"] == "(19.59)"
    assert r["by_status"]["unverified"] == {"agree": 1}


def test_status_filter_and_missing_table(tmp_path):
    p = tmp_path / "s.db"
    _store(p)
    assert sm.measure_store(p, "unverified")["script_served"] == 1
    q = tmp_path / "empty.db"
    sqlite3.connect(q).close()
    assert "missing" in sm.measure_store(q)["error"]


def test_fallback_needs_unique_figure():
    a = {"value_text": "10", "x0": None, "y0": None, "x1": None, "y1": None}
    b = dict(a)
    m = [{"value_text": "10", "x0": 0, "y0": 0, "x1": 0, "y1": 0}]
    pairs, s_left, m_left = sm.pair_page([a, b], m)
    assert pairs == [] and len(s_left) == 2 and len(m_left) == 1


def test_model_cells_from_a_separate_reader_db(tmp_path):
    """The T-225 blend runs kept page_cell in scratch reader DBs, not in the stores (5 Dec, Perfect_Machine)."""
    full = tmp_path / "full.db"
    _store(full)
    store = tmp_path / "store.db"
    con = sqlite3.connect(store)
    con.execute("ATTACH DATABASE ? AS f", (str(full),))
    con.executescript("CREATE TABLE doc AS SELECT * FROM f.doc; CREATE TABLE script_cell AS SELECT * FROM f.script_cell;")
    con.commit()
    con.close()
    assert "missing" in sm.measure_store(store)["error"]
    r = sm.measure_store(store, model_db=full)
    assert (r["agree"], r["disagree"], r["model_verified"]) == (2, 1, 4)
    assert "missing" in sm.measure_store(store, model_db=tmp_path / "none.db")["error"]
    assert sm.main([f"{store}::{full}", "--json", str(tmp_path / "o.json")]) == 0


def test_largest_overlap_wins_over_first_touch():
    """5 Dec, c16 KRYSTAL p9 (word boxes as printed): the 6 pt-tall 45.07 line above touches the 12 pt-tall 337.43
    box; the first-touch pairing counted a right script cell as a disagreement."""
    s = {"value_text": "337.43", "x0": 249.2, "y0": 205.3, "x1": 266.2, "y1": 217.3}
    above = {"value_text": "45.07", "x0": 252.5, "y0": 201.4, "x1": 266.3, "y1": 207.4}
    same = {"value_text": "337.43", "x0": 249.2, "y0": 205.3, "x1": 266.2, "y1": 217.3}
    pairs, s_left, m_left = sm.pair_page([s], [above, same])
    assert [(p[1]["value_text"], p[2]) for p in pairs] == [("337.43", "box")]
    assert m_left == [above] and s_left == []
