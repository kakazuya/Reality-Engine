"""Tests for T-233 golden_from_grades: a graded checkpoint pack becomes golden lines regress can gate on.

    python -m pytest reality_engine/tests/test_golden_from_grades.py -q

Fixtures live under the repo's .tmp (the dsh sandbox denies pytest's tmp_path); no live store is read.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import uuid
from pathlib import Path

import pytest

from reality_engine.scripts import golden_from_grades as gfg
from reality_engine.scripts import regress

ROOT = Path(__file__).resolve().parents[2]
DOC = "D:/raw/AAA/annual_report/22222222-bbbb.pdf"
TX = "D:/raw/AAA/transcript/33333333-cccc.pdf"
LONG = "We expect margins to improve by 150 basis points next year " * 5

DDL = """
CREATE TABLE observation (
    observation_id INTEGER PRIMARY KEY, symbol TEXT, doc_key TEXT, page INTEGER, measure TEXT DEFAULT '',
    printed_label TEXT DEFAULT '', printed_axis TEXT DEFAULT '', value_text TEXT DEFAULT '', unit TEXT DEFAULT '',
    scale REAL DEFAULT 1, period TEXT DEFAULT '', period_kind TEXT DEFAULT '', series_title TEXT DEFAULT '',
    entity_scope TEXT DEFAULT '', stage TEXT DEFAULT '', basis TEXT DEFAULT '', adjusted INTEGER DEFAULT 0,
    geography TEXT DEFAULT '', segment TEXT DEFAULT '', record_type TEXT DEFAULT 'number', speaker TEXT DEFAULT '',
    statement TEXT DEFAULT '', direction TEXT DEFAULT '', status TEXT);
CREATE TABLE event (
    event_id INTEGER PRIMARY KEY, store TEXT, symbol TEXT, doc_key TEXT, filing_date TEXT, seq INTEGER, kind TEXT,
    amount_inr_cr REAL, amount_usd_mn REAL, value_text TEXT, capacity_value REAL, capacity_unit TEXT,
    order_kind TEXT, customer TEXT, execution_months REAL, share_pct REAL, status TEXT, known_at TEXT);
"""

NUMBER = {"observation_id": 11, "symbol": "AAA", "doc_key": DOC, "page": 40, "record_type": "number",
          "measure": "revenue", "printed_label": "Revenue from operations", "value_text": "1,234.5",
          "unit": "₹ Cr", "scale": 1e7, "period": "FY26", "basis": "consolidated", "entity_scope": "company",
          "segment": "", "status": "verified"}
STATEMENT = {"observation_id": 12, "symbol": "AAA", "doc_key": TX, "page": 3, "record_type": "statement",
             "measure": "", "speaker": "CFO", "statement": LONG, "period": "FY27", "entity_scope": "company",
             "direction": "up", "status": "unverified"}
EVENT = {"id": 7, "store": "c01", "symbol": "AAA", "doc_key": "D:/raw/AAA/material_filing/x.pdf", "seq": 1,
         "kind": "order_win", "amount_inr_cr": 52.5, "amount_usd_mn": None, "order_kind": "new_order",
         "customer": "NTPC", "status": "unverified", "filing_date": "2026-10-01"}


@pytest.fixture()
def tmp_path():
    base = ROOT / ".tmp" / f"gfg_{uuid.uuid4().hex}"
    base.mkdir(parents=True, exist_ok=True)
    try:
        yield base
    finally:
        shutil.rmtree(base, ignore_errors=True)


def _pack(tmp: Path, rows: list[dict], grades: str) -> tuple[Path, Path]:
    pack = tmp / "pack.jsonl"
    pack.write_text("\n".join(json.dumps({**r, "page_text": "..."}) for r in rows) + "\n", encoding="utf-8")
    csv = tmp / "grades.csv"
    csv.write_text("id,grade,reason\n" + grades, encoding="utf-8")
    return pack, csv


def _db(tmp: Path, obs: list[dict], events: list[dict] = ()) -> Path:
    db = tmp / f"{uuid.uuid4().hex}.db"
    con = sqlite3.connect(db)
    con.executescript(DDL)
    for row in obs:
        row = {k: v for k, v in row.items() if k not in ("observation_id",)}
        con.execute(f"INSERT INTO observation ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                    list(row.values()))
    for row in events:
        row = {k: v for k, v in row.items() if k != "id"}
        con.execute(f"INSERT INTO event ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
    con.commit()
    con.close()
    return db


def _golden(tmp: Path) -> Path:
    directory = tmp / "golden"
    directory.mkdir(exist_ok=True)
    for name in ("observations", "claims", "events"):
        (directory / f"{name}.jsonl").write_text("", encoding="utf-8")
    return directory


def test_grades_map_to_golden_lines_keyed_by_content(tmp_path):
    pack, csv = _pack(tmp_path, [NUMBER, STATEMENT], '1,R,"Revenue row, FY26 column"\n2,J,fragment\n')
    lines, problems = gfg.convert("observations", pack, csv, "t242/ar_grade_ckpt6")
    assert problems == []
    right, junk = lines
    assert right["grade"] == "RIGHT" and right["source"] == "t242/ar_grade_ckpt6#1"
    assert right["key"]["value_text"] == "1,234.5" and "observation_id" not in right["key"]
    assert right["expect"]["basis"] == "consolidated" and right["expect"]["scale"] == 1e7
    assert junk["grade"] == "WRONG" and junk["defect"].startswith("junk: ")
    assert junk["key"]["statement_head"] == LONG[:160] and junk["wrong"]["speaker"] == "CFO"


def test_ungraded_rows_and_stray_ids_are_reported(tmp_path):
    pack, csv = _pack(tmp_path, [NUMBER, STATEMENT], "1,R,ok\n9,W,bad\n")
    lines, problems = gfg.convert("observations", pack, csv, "s")
    assert len(lines) == 1
    assert "pack row 2: no grade" in problems and "grade id 9: not in the pack" in problems


def test_regress_gates_on_the_converted_set(tmp_path):
    pack, csv = _pack(tmp_path, [NUMBER, STATEMENT], "1,R,ok\n2,P,period missing\n")
    golden = _golden(tmp_path)
    lines, _ = gfg.convert("observations", pack, csv, "t242/x")
    assert gfg.append(lines, golden / "observations.t242.jsonl") == 2
    assert gfg.append(lines, golden / "observations.t242.jsonl") == 0      # idempotent
    good = _db(tmp_path, [NUMBER, STATEMENT])
    report = regress.run("observations", good, golden_dir=golden)
    assert report["counts"] == {"still_right": 1, "still_wrong": 1} and report["newly_broken"] == 0
    broken = _db(tmp_path, [{**NUMBER, "basis": "standalone"}, STATEMENT])
    assert regress.run("observations", broken, golden_dir=golden)["newly_broken"] == 1
    fixed_statement = _db(tmp_path, [NUMBER, {**STATEMENT, "period": "FY28"}])
    assert regress.run("observations", fixed_statement, golden_dir=golden)["counts"].get("changed") == 1


def test_baseline_makes_the_gate_relative(tmp_path):
    pack, csv = _pack(tmp_path, [NUMBER], "1,R,ok\n")
    golden = _golden(tmp_path)
    gfg.append(gfg.convert("observations", pack, csv, "t242/x")[0], golden / "observations.t242.jsonl")
    right = _db(tmp_path, [NUMBER])
    drifted = _db(tmp_path, [{**NUMBER, "period": "Year ended FY26"}])
    assert regress.run("observations", drifted, golden_dir=golden)["newly_broken"] == 1         # no baseline: strict
    before = regress.run("observations", drifted, baseline=drifted, golden_dir=golden)       # main fails it too
    assert before["newly_broken"] == 0 and before["counts"] == {"broken_before": 1}
    assert "baseline also fails" in before["verdicts"][0]["detail"][-1]
    assert regress.run("observations", drifted, baseline=right, golden_dir=golden)["newly_broken"] == 1


def test_event_pack_lines_gate_amount_and_customer(tmp_path):
    pack, csv = _pack(tmp_path, [EVENT], "7,R,Rs 52.5 crore NTPC\n")
    golden = _golden(tmp_path)
    lines, problems = gfg.convert("events", pack, csv, "t242/audit_orderwin_fresh10")
    assert problems == [] and lines[0]["expect"]["amount_inr_cr"] == 52.5
    assert "status" not in lines[0]["expect"]                               # packs are graded as if verified
    gfg.append(lines, golden / "events.t242.jsonl")
    assert regress.run("events", _db(tmp_path, [], [EVENT]), golden_dir=golden)["newly_broken"] == 0
    moved = _db(tmp_path, [], [{**EVENT, "amount_inr_cr": 5.25}])
    assert regress.run("events", moved, golden_dir=golden)["newly_broken"] == 1


def test_unknown_grade_is_refused():
    with pytest.raises(ValueError):
        gfg.line_for("observations", NUMBER, "X", "", "s#1")


def test_jsonl_grades_and_err_rows(tmp_path):
    pack, _ = _pack(tmp_path, [NUMBER, STATEMENT], "")
    grades = tmp_path / "grade_gemma.jsonl"
    grades.write_text(json.dumps({"id": 1, "grade": "R", "reason": "ok"}) + "\n"
                      + json.dumps({"id": 2, "grade": "ERR", "reason": "no valid reply"}) + "\n", encoding="utf-8")
    lines, problems = gfg.convert("observations", pack, grades, "s")
    assert len(lines) == 1 and problems and "not a grade" in problems[0]
    code = gfg.main(["observations", "--pack", str(pack), "--grades", str(grades), "--source", "s",
                     "--golden", str(_golden(tmp_path)), "--write"])
    assert code == 1 and not (tmp_path / "golden" / "observations.t242.jsonl").exists()   # 50% ungraded: refused
