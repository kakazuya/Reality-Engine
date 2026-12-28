"""Tests for the blocking live/v2 baseline check."""
import os, sqlite3, sys
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from reality_engine.scripts.call_build_check import check_build


def _make(path: Path, rows):
    if path.exists():
        path.unlink()
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE documents(doc_id INTEGER PRIMARY KEY, doc_hash TEXT, symbol TEXT, status TEXT, turn_chars INTEGER, n_turns INTEGER)")
    c.executemany("INSERT INTO documents VALUES(?,?,?,?,?,?)", rows)
    c.commit(); c.close()


def test_refused_and_under_60pct_fail(tmp_path):
    live = tmp_path / "live.sqlite"; v2 = tmp_path / "v2.sqlite"; new = tmp_path / "new.sqlite"
    _make(live, [(1, "a", "AAA", "ok", 1000, 10), (2, "b", "BBB", "ok", 1000, 10), (3, "c", "CCC", "ok", 1000, 10)])
    _make(v2, [(11, "a", "AAA", "ok", 1000, 10), (12, "d", "DDD", "ok", 1000, 10)])
    _make(new, [(21, "a", "AAA", "unsplittable", 1000, 10),
                (22, "b", "BBB", "ok", 599, 10),
                (23, "c", "CCC", "ok", 600, 10),
                (24, "d", "DDD", "unsplittable", 1000, 10)])
    r = check_build(new, live, v2)
    assert not r["passed"]
    kinds = sorted((f["baseline"], f["symbol"], f["failure"]) for f in r["failures"])
    assert kinds == [("live", "AAA", "refused_or_missing"),
                     ("live", "BBB", "turn_text_under_60pct"),
                     ("v2", "AAA", "refused_or_missing"),
                     ("v2", "DDD", "refused_or_missing")]
    assert 1 not in [f["old_turn_chars"] for f in r["failures"] if f["symbol"] == "CCC"]


def test_missing_call_and_pass(tmp_path):
    live = tmp_path / "live.sqlite"; v2 = tmp_path / "v2.sqlite"; new = tmp_path / "new.sqlite"
    _make(live, [(1, "a", "AAA", "ok", 100, 3)])
    _make(v2, [])
    _make(new, [(2, "a", "AAA", "ok", 60, 3)])
    assert check_build(new, live, v2)["passed"]
    _make(new, [])
    r = check_build(new, live, v2)
    assert not r["passed"] and r["failures"][0]["failure"] == "refused_or_missing"
