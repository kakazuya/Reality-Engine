"""T-307: one-time W1 assembly (assemble_snapshot) on tiny DuckDB/SQLite fixtures.

Fixture world: a mini truth_2026-12-08 (px_daily, isin_entity, results_key, cc_items,
board_meetings carried, events, meta stubs) and mini silo A/B/C DuckDB files +
silo D SQLite clean copies. Every owned table exists (mostly empty) so the plan's
missing-table clash stays silent unless a test omits one on purpose.
"""
import sqlite3
from pathlib import Path

import duckdb
import pytest

from reality_engine.research import assemble_snapshot as asm

RUN_COLS = ["run_id VARCHAR", "method VARCHAR", "script_path VARCHAR", "git_commit VARCHAR",
            "git_dirty INTEGER", "model VARCHAR", "gateway VARCHAR", "harness VARCHAR",
            "started_at VARCHAR", "finished_at VARCHAR", "reason VARCHAR", "input_files VARCHAR",
            "bytes_written BIGINT", "notes VARCHAR"]


def _duck(path: Path, tables: dict) -> None:
    """tables: {name: (['col TYPE', ...], [row tuples])}."""
    con = duckdb.connect(str(path))
    try:
        for name, (cols, rows) in tables.items():
            con.execute(f'CREATE TABLE "{name}" ({", ".join(cols)})')
            if rows:
                ph = ", ".join("?" * len(cols))
                con.executemany(f'INSERT INTO "{name}" VALUES ({ph})', rows)
    finally:
        con.close()


def _stub_tables(names, key="entity_id VARCHAR"):
    return {t: ([key, "run_id VARCHAR", "src_row VARCHAR"], []) for t in names}


def _build_run(con, run_id, extra_src_row=False):
    con.execute(f"CREATE TABLE build_run ({', '.join(RUN_COLS)}{', src_row VARCHAR' if extra_src_row else ''})")
    row = ([run_id, "fixture", "fixture.py", "deadbeef", 0, "none", "none", "pytest",
            "2026-12-10T00:00:00Z", "2026-12-10T00:01:00Z", "fixture", "[]", None, None]
           + (["build_run:" + run_id] if extra_src_row else []))
    ph = ", ".join("?" * len(row))
    con.execute(f"INSERT INTO build_run VALUES ({ph})", row)


def _sqlite(path: Path, tables: dict) -> None:
    con = sqlite3.connect(str(path))
    try:
        for name, (cols, rows) in tables.items():
            con.execute(f'CREATE TABLE "{name}" ({", ".join(cols)})')
            if rows:
                ph = ", ".join("?" * len(cols))
                con.executemany(f'INSERT INTO "{name}" VALUES ({ph})', rows)
        con.commit()
    finally:
        con.close()


def _d_build_run_tables(run_id):
    cols = [c.replace(" VARCHAR", " TEXT").replace(" INTEGER", " INTEGER").replace(" BIGINT", " INTEGER")
            for c in RUN_COLS]
    row = [run_id, "fixture", "fixture.py", "deadbeef", 0, "none", "none", "pytest",
           "2026-12-10T00:00:00Z", "2026-12-10T00:01:00Z", "fixture", "[]", None, None]
    return {"build_run": (cols, [tuple(row)])}


def world(tmp_path: Path, *, omit=(), unlisted=False) -> dict:
    """Mini old snapshot + silos A/B/C/D under tmp_path. Returns {'A':..,'B':..,'C':..,'D':..,'old':..}."""
    omit = set(omit)
    old = tmp_path / "truth_2026-12-08.duckdb"
    _duck(old, {
        "px_daily": (["entity_id VARCHAR", "date DATE", "isin VARCHAR", "close VARCHAR"],
                     [("INE0001", "2026-12-01", "INE0001A01001", "10"),
                      ("INE0001", "2026-12-02", "INE0001A01001", "11"),
                      ("INE0002", "2026-12-01", "INE0002B01001", "20")]),
        "isin_entity": (["isin VARCHAR", "entity_id VARCHAR"],
                        [("INE000101001", "INE0001"), ("INE000201001", "INE0002")]),
        "results_key": (["file VARCHAR", "trading_isin VARCHAR", "known_at_src VARCHAR", "known_at_utc TIMESTAMP"],
                        [("f1.xml", "INE0001A01001", "2026-01-01", "2026-01-01 10:00:00"),
                         ("f2.xml", "INE0002B01001", "2026-01-02", "2026-01-02 10:00:00")]),
        "cc_items": (["doc_id INTEGER", "list_name VARCHAR", "idx INTEGER", "isin VARCHAR", "filed_at VARCHAR",
                      "metric VARCHAR", "value DOUBLE", "known_at_src VARCHAR", "known_at_utc TIMESTAMP",
                      "known_at_precision VARCHAR"],
                     [(1, "guidance", 0, "INE0001A01001", "2026-02-01", "revenue", 5.0, "2026-02-01", "2026-02-01 10:00:00", "day"),
                      (1, "guidance", 1, "INE0001A01001", "2026-02-01", "margin", 6.0, "2026-02-01", "2026-02-01 10:00:00", "day"),
                      (2, "risks", 0, "INE0002B01001", "2026-02-02", "demand", 7.0, "2026-02-02", "2026-02-02 10:00:00", "day")]),
        "board_meetings": (["symbol VARCHAR", "meeting_date DATE", "known_at_src VARCHAR", "known_at_utc TIMESTAMP",
                            "known_at_precision VARCHAR"],
                           [("AAA", "2026-03-01", "2026-02-20", "2026-02-20 10:00:00", "day"),
                            ("BBB", "2026-03-02", "2026-02-21", "2026-02-21 10:00:00", "day")]),
        "events": (["isin VARCHAR", "known_at_utc TIMESTAMP", "kind VARCHAR", "source_ref VARCHAR", "summary VARCHAR"],
                   [("INE0001A01001", "2026-02-01 10:00:00", "concall", "1", "old event")]),
        "pit_report": (["table_name VARCHAR"], [("px_daily",)]),
        "snapshot_meta": (["snapshot_date VARCHAR", "built_from TIMESTAMP", "built_to TIMESTAMP", "report_json VARCHAR"],
                          [("2026-12-08", "2026-12-08 00:00:00", "2026-12-08 01:00:00", "{}")]),
    })
    a_tables = _stub_tables([t for t in asm.SILO_A_TABLES if t != "px_daily"])
    a_tables["px_daily"] = (["entity_id VARCHAR", "date DATE", "isin VARCHAR", "close DOUBLE",
                             "run_id VARCHAR", "src_row VARCHAR"],
                            [("INE0001", "2026-12-01", "INE0001A01001", 10.5, "run-a", "px:1"),
                             ("INE0001", "2026-12-02", "INE0001A01001", 11.5, "run-a", "px:2")])
    a_tables["isin_entity"] = (["isin VARCHAR", "entity_id VARCHAR", "run_id VARCHAR", "src_row VARCHAR"],
                               [("INE000101001", "INE0001", "run-a", "isin:INE000101001")])
    silo_a = tmp_path / "a" / "silo.duckdb"
    silo_a.parent.mkdir(parents=True, exist_ok=True)
    _duck(silo_a, {k: v for k, v in a_tables.items() if k not in omit})
    con = duckdb.connect(str(silo_a)); _build_run(con, "run-a", extra_src_row=True); con.close()
    if unlisted:
        con = duckdb.connect(str(silo_a)); con.execute("CREATE TABLE surprise_table (x VARCHAR)"); con.close()

    b_tables = _stub_tables([t for t in asm.SILO_B_TABLES if t != "results_key"])
    b_tables["results_key"] = (["file VARCHAR", "trading_isin VARCHAR", "known_at_src VARCHAR",
                                "known_at_utc TIMESTAMP", "revision_no INTEGER", "run_id VARCHAR", "src_row VARCHAR"],
                               [("f1.xml", "INE0001A01001", "2026-01-01", "2026-01-01 10:00:00", 2, "run-b", "rk:1"),
                                ("f1.xml", "INE0001A01001", "2026-01-03", "2026-01-03 10:00:00", 1, "run-b", "rk:2"),
                                ("f2.xml", "INE0002B01001", "2026-01-02", "2026-01-02 10:00:00", 1, "run-b", "rk:3")])
    b_tables["freshness"] = (["table_name VARCHAR", "n_rows BIGINT", "max_known_at_utc TIMESTAMP",
                              "lag_days BIGINT", "run_id VARCHAR", "source VARCHAR"],
                             [("results_key", 3, "2026-01-03 10:00:00", 0, "run-b", "fixture")])
    silo_b = tmp_path / "b" / "silo.duckdb"
    silo_b.parent.mkdir(parents=True, exist_ok=True)
    _duck(silo_b, {k: v for k, v in b_tables.items() if k not in omit})
    con = duckdb.connect(str(silo_b)); _build_run(con, "run-b"); con.close()

    c_tables = _stub_tables([t for t in asm.SILO_C_TABLES if t != "isin_entity"])
    c_tables["isin_entity"] = (["isin VARCHAR", "entity_id VARCHAR", "run_id VARCHAR", "src_row VARCHAR"],
                               [("INE000101001", "INE0001", "run-c", "isin:INE000101001"),
                                ("INE000201001", "INE0002", "run-c", "isin:INE000201001")])
    c_tables["bse_insider_known_at"] = (
        ["isin VARCHAR", "entity_id VARCHAR", "known_at_utc TIMESTAMP", "run_id VARCHAR", "src_row VARCHAR"],
        [("INE0001A01001", "INE0001", "2022-06-28 18:29:59", "run-c", "bi:1")],
    )
    silo_c = tmp_path / "c" / "silo.duckdb"
    silo_c.parent.mkdir(parents=True, exist_ok=True)
    _duck(silo_c, {k: v for k, v in c_tables.items() if k not in omit})
    con = duckdb.connect(str(silo_c)); _build_run(con, "run-c"); con.close()

    d_dir = tmp_path / "d"
    d_dir.mkdir(parents=True, exist_ok=True)
    cc = _d_build_run_tables("run-d1")
    cc["cc_docs"] = (["doc_id INTEGER", "isin VARCHAR", "filed_at TEXT", "period_flag TEXT", "run_id TEXT", "src_row TEXT"],
                     [(1, "INE0001A01001", "2026-02-01", None, "run-d1", "cc_docs:1")])
    cc["cc_items"] = (["doc_id INTEGER", "list_name TEXT", "idx INTEGER", "isin TEXT", "filed_at TEXT",
                       "metric TEXT", "value REAL", "value_in_quote INTEGER", "direction_supported INTEGER",
                       "run_id TEXT", "src_row TEXT"],
                      [(1, "guidance", 0, "INE0001A01001", "2026-02-01", "revenue", 5.0, 1, 1, "run-d1", "cc_items:1"),
                       (2, "risks", 0, "INE0002B01001", "2026-02-02", "demand", 7.0, 1, 1, "run-d1", "cc_items:2")])
    cc["cc_item_checks"] = (["doc_id INTEGER", "list_name TEXT", "idx INTEGER", "value_in_quote INTEGER",
                             "direction_supported INTEGER", "run_id TEXT", "src_row TEXT"],
                            [(1, "guidance", 0, 1, 1, "run-d1", "chk:1")])
    _sqlite(d_dir / "concall_facts_clean.db", cc)
    flags = _d_build_run_tables("run-d2")
    flags["deck_furniture_flags"] = (["src_row TEXT", "sha256 TEXT", "page_no INTEGER", "metric TEXT", "value REAL",
                                      "unit TEXT", "reason TEXT", "run_id TEXT"], [("df:1", "abc", 3, "page", 3.0, "", "furniture", "run-d2")])
    flags["page_evidence_flags"] = (["src_table TEXT", "src_row TEXT", "page_evidence_ok INTEGER", "garbled_flag INTEGER",
                                     "reason TEXT", "run_id TEXT"], [("deck_facts", "1", 1, 0, "", "run-d2")])
    flags["pib_flags"] = (["prid TEXT", "empty_body_flag INTEGER", "body_chars INTEGER", "reason TEXT", "run_id TEXT"],
                          [("p1", 0, 100, "", "run-d2")])
    flags["policy_flags"] = (["event_id INTEGER", "label_in_quote INTEGER", "amount_in_quote INTEGER",
                              "label_and_amount_in_quote INTEGER", "reason TEXT", "run_id TEXT"],
                             [(7, 1, 1, 1, "", "run-d2")])
    _sqlite(d_dir / "reading_flags.db", flags)
    pilot = _d_build_run_tables("run-d3")
    pilot["company"] = (["symbol TEXT", "isin TEXT", "run_id TEXT", "src_row TEXT"], [("AAA", "INE0001A01001", "run-d3", "co:1")])
    pilot["kpi_series"] = (["id INTEGER", "symbol TEXT", "isin TEXT", "run_id TEXT", "src_row TEXT"], [(1, "AAA", "INE0001A01001", "run-d3", "kpi:1")])
    pilot["transcript_statement"] = (["id INTEGER", "symbol TEXT", "isin TEXT", "run_id TEXT", "src_row TEXT"],
                                     [(1, "AAA", "INE0001A01001", "run-d3", "ts:1")])
    _sqlite(d_dir / "pilot3_clean.db", pilot)
    notes = _d_build_run_tables("run-d4")
    notes["docs"] = (["news_id TEXT", "isin TEXT", "run_id TEXT", "src_row TEXT"], [("n1", "INE0001A01001", "run-d4", "doc:1")])
    notes["notes"] = (["chunk_id TEXT", "news_id TEXT", "run_id TEXT", "src_row TEXT"], [("c1", "n1", "run-d4", "note:1")])
    _sqlite(d_dir / "results_notes_clean.db", notes)
    return {"A": silo_a.parent, "B": silo_b, "C": silo_c, "D": d_dir, "old": old}


def _plan(w):
    return {e["table"]: e for e in asm.build_plan({"A": w["A"], "B": w["B"], "C": w["C"], "D": w["D"]}, w["old"])}


def _cli(w, out, *extra):
    return asm.main(["--silo-a", str(w["A"]), "--silo-b", str(w["B"]), "--silo-c", str(w["C"]),
                     "--silo-d", str(w["D"]), "--old-snapshot", str(w["old"]), "--out", str(out), *extra])


@pytest.fixture()
def w(tmp_path):
    return world(tmp_path)


def test_plan_sources_counts_and_schema_diff(w):
    p = _plan(w)
    px = p["px_daily"]
    assert (px["source"], px["kind"], px["old_n"], px["new_n"]) == ("A", "replace", 3, 2)
    assert "run_id" in px["cols_added"] and "close" in " ".join(px["type_changes"])
    iso = p["isin_entity"]
    assert iso["source"] == "C" and iso["new_n"] == 2
    assert any("priced subset" in x for x in iso["warnings"])
    assert (p["board_meetings"]["source"], p["board_meetings"]["kind"]) == ("old", "carry")
    assert p["board_meetings"]["cols_added"] == ["run_id", "src_row"]
    cc = p["cc_items"]
    assert (cc["source"], cc["old_n"], cc["new_n"]) == ("D", 3, 2)
    assert "known_at_utc" in cc["cols_dropped"] and "value_in_quote" in cc["cols_added"]
    assert p["results_key"]["new_n"] == 3 and "revision_no" in p["results_key"]["cols_added"]
    assert p["company"]["kind"] == "standalone" and p["docs"]["kind"] == "standalone"
    assert p["build_run"]["new_n"] == 8  # A+B+C + D x4 + assembly
    assert not [c for e in p.values() for c in e["clashes"]]


def test_missing_silo_table_is_a_clash(tmp_path):
    w2 = world(tmp_path, omit={"ar_facts"})
    p = _plan(w2)
    assert p["ar_facts"]["clashes"] and "missing" in p["ar_facts"]["clashes"][0]
    assert _cli(w2, tmp_path / "truth_2026-12-10.duckdb", "--dry-run") == 2


def test_dry_run_writes_no_snapshot_but_writes_reconcile(w, tmp_path):
    out = tmp_path / "truth_2026-12-10.duckdb"
    rec = tmp_path / "checks" / "assembly_reconcile.md"
    assert _cli(w, out, "--dry-run", "--reconcile", str(rec)) == 0
    assert not out.exists() and not Path(str(out) + ".building").exists()
    text = rec.read_text(encoding="utf-8")
    assert "PLANNED" in text and "px_daily" in text and "F15" in text and "cc_items" in text


def test_build_assembles_and_stamps_provenance(w, tmp_path):
    out = tmp_path / "truth_2026-12-10.duckdb"
    assert _cli(w, out) == 0
    con = duckdb.connect(str(out), read_only=True)
    try:
        assert con.execute("SELECT count(*) FROM px_daily").fetchone()[0] == 2
        assert con.execute("SELECT count(DISTINCT run_id) FROM px_daily").fetchone()[0] == 1  # silo A rows kept
        assert con.execute("SELECT count(*) FROM isin_entity").fetchone()[0] == 2  # C full map, not A's subset
        assert con.execute("SELECT count(*) FROM board_meetings WHERE run_id IS NOT NULL").fetchone()[0] == 2
        assert con.execute("SELECT count(*) FROM cc_items WHERE known_at_utc IS NOT NULL").fetchone()[0] == 2
        assert con.execute("SELECT count(*) FROM build_run").fetchone()[0] == 8
        assert con.execute("SELECT count(*) FROM assembly_provenance WHERE table_name='px_daily' AND source='A'").fetchone()[0] == 1
        assert con.execute("SELECT snapshot_date FROM snapshot_meta").fetchone()[0] == "2026-12-10"
        assert con.execute("SELECT count(*) FROM pit_report WHERE table_name='px_daily'").fetchone()[0] == 1
        assert con.execute("SELECT count(*) FROM events WHERE run_id IS NOT NULL").fetchone()[0] == 1  # copied (no sources in fixture)
        assert con.execute("SELECT count(*) FROM freshness").fetchone()[0] >= 1
        tables = {r[0] for r in con.execute("SELECT table_name FROM information_schema.tables").fetchall()}
        assert "company" not in tables and "kpi_series" not in tables and "docs" not in tables
        assert "pib_flags" in tables and "delisting_events" in tables
    finally:
        con.close()
    old_shapes = asm.duck_tables(w["old"])
    assert old_shapes["px_daily"]  # old snapshot untouched and still readable


def test_rebuilt_events_carry_run_id_and_src_row(w, tmp_path, monkeypatch):
    def fake_add_events(con, log=print):
        con.execute("CREATE TABLE events (isin VARCHAR, known_at_utc TIMESTAMP, kind VARCHAR, "
                    "source_ref VARCHAR, summary VARCHAR)")
        con.execute("INSERT INTO events VALUES ('INE1', TIMESTAMP '2026-01-01', 'k', 'r', 's')")
    monkeypatch.setattr(asm, "add_events", fake_add_events)
    monkeypatch.setattr(asm, "EVENTS_SOURCES", ())
    out = tmp_path / "truth_2026-12-10.duckdb"
    assert _cli(w, out) == 0
    con = duckdb.connect(str(out), read_only=True)
    try:
        assert con.execute("SELECT count(*) FROM events WHERE run_id IS NOT NULL AND src_row IS NOT NULL").fetchone()[0] == 1
    finally:
        con.close()


def test_unlisted_silo_table_is_not_imported(tmp_path):
    w2 = world(tmp_path, unlisted=True)
    p = _plan(w2)
    assert p["surprise_table"]["kind"] == "unlisted"
    out = tmp_path / "truth_2026-12-10.duckdb"
    assert _cli(w2, out) == 0
    assert "surprise_table" not in asm.duck_tables(out)


def test_guards_refuse_overwriting_old_or_existing(w, tmp_path):
    paths = {"A": w["A"], "B": w["B"], "C": w["C"], "D": w["D"]}
    problems = asm.check_guards(paths, w["old"], w["old"], dry_run=False)
    assert any("never overwrite" in p for p in problems)
    out = tmp_path / "truth_2026-12-10.duckdb"
    out.write_text("x", encoding="utf-8")
    assert _cli(w, out) == 2  # real build (not dry-run) refuses an existing --out
    out.unlink()
    assert _cli(w, out) == 0
    with pytest.raises(SystemExit):
        asm.build(paths, w["old"], out, asm.build_plan(paths, w["old"]))  # second build onto existing file


def test_build_filters_isin_entity_to_equity_only(tmp_path):
    """F15: Silo C non-equity ('07'), dummy and lone-'13' ISINs never reach the snapshot."""
    w2 = world(tmp_path)
    con = duckdb.connect(str(w2["C"]))
    try:
        con.executemany("INSERT INTO isin_entity VALUES (?, ?, ?, ?)", [
            ("INE000901001", "INE0009", "run-c", "isin:INE000901001"),  # type 01: kept
            ("INE000913001", "INE0009", "run-c", "isin:INE000913001"),  # type 13 with a 01 sibling: kept
            ("INE001007001", "INE0010", "run-c", "isin:INE001007001"),  # type 07: dropped
            ("INE111111111", "INE1111", "run-c", "isin:INE111111111"),  # dummy: dropped
            ("INE001113001", "INE0011", "run-c", "isin:INE001113001"),  # type 13, no 01 sibling: dropped
            ("INE_AUTO01001", "INEAUTO", "run-c", "isin:INE_AUTO01001"),  # synthetic: dropped
        ])
    finally:
        con.close()
    assert _plan(w2)["isin_entity"]["new_n"] == 4  # 2 fixture 01s + new 01 + paired 13
    out = tmp_path / "truth_2026-12-10.duckdb"
    assert _cli(w2, out) == 0
    con = duckdb.connect(str(out), read_only=True)
    try:
        isins = {r[0] for r in con.execute("SELECT isin FROM isin_entity").fetchall()}
    finally:
        con.close()
    assert isins == {"INE000101001", "INE000201001", "INE000901001", "INE000913001"}
