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
    assert iso["source"] == "assembly" and iso["new_n"] == 2
    assert any("segment-aware merge" in x for x in iso["warnings"])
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


def test_isin_entity_segment_aware_a_wins_over_c_prefix(tmp_path):
    """F40/DHFL-like: same issuer prefix, two ISINs, two segment entities.

    Silo C maps both ISINs to the prefix entity; Silo A assigns the far ISIN to its own
    segment entity. Assembly must keep A's assignment (fundamentals of the old company
    stay on the old entity, the relisted segment gets its own).
    """
    w2 = world(tmp_path)
    a_file = asm.resolve_silo_file(w2["A"], "A")
    con = duckdb.connect(str(a_file))
    try:
        con.executemany("INSERT INTO isin_entity VALUES (?, ?, ?, ?)", [
            ("INE000501012", "INE0005", "run-a", "isin:INE000501012"),
            ("INE000501038", "INE000501038", "run-a", "isin:INE000501038"),
        ])
        con.execute("INSERT INTO px_daily VALUES ('INE000501038', '2025-11-07', 'INE000501038', 10.0, 'run-a', 'px:9')")
    finally:
        con.close()
    con = duckdb.connect(str(w2["C"]))
    try:
        con.executemany("INSERT INTO isin_entity VALUES (?, ?, ?, ?)", [
            ("INE000501012", "INE0005", "run-c", "isin_entity:INE000501012"),
            ("INE000501038", "INE0005", "run-c", "isin_entity:INE000501038"),  # prefix collapse
        ])
    finally:
        con.close()
    out = tmp_path / "truth_2026-12-10.duckdb"
    assert _cli(w2, out) == 0
    con = duckdb.connect(str(out), read_only=True)
    try:
        m = dict(con.execute("SELECT isin, entity_id FROM isin_entity WHERE isin LIKE 'INE0005%'").fetchall())
        px_entities = {r[0] for r in con.execute("SELECT DISTINCT entity_id FROM px_daily").fetchall()}
        map_entities = {r[0] for r in con.execute("SELECT DISTINCT entity_id FROM isin_entity").fetchall()}
    finally:
        con.close()
    assert m == {"INE000501012": "INE0005", "INE000501038": "INE000501038"}
    assert px_entities <= map_entities  # every px_daily entity has >= 1 isin_entity row


def test_isin_entity_carries_px_segment_windows(tmp_path):
    """T-307 r2: assembled isin_entity stamps valid_from/valid_to = Silo A px window per pair.

    A reused ISIN keeps both segment rows with their own windows; a C-only (unpriced)
    ISIN keeps NULL windows (open-ended).
    """
    w2 = world(tmp_path)
    a_file = asm.resolve_silo_file(w2["A"], "A")
    con = duckdb.connect(str(a_file))
    try:
        con.executemany("INSERT INTO isin_entity VALUES (?, ?, ?, ?)", [
            ("INE117B01020", "OLDSEG", "run-a", "isin:INE117B01020:old"),
            ("INE117B01020", "NEWSEG", "run-a", "isin:INE117B01020:new"),
        ])
        con.executemany("INSERT INTO px_daily VALUES (?, ?, ?, ?, ?, ?)", [
            ("OLDSEG", "2020-01-02", "INE117B01020", 1.0, "run-a", "px:r1"),
            ("OLDSEG", "2021-12-13", "INE117B01020", 1.0, "run-a", "px:r2"),
            ("NEWSEG", "2025-03-24", "INE117B01020", 1.0, "run-a", "px:r3"),
            ("NEWSEG", "2026-01-05", "INE117B01020", 1.0, "run-a", "px:r4"),
        ])
    finally:
        con.close()
    out = tmp_path / "truth_2026-12-10.duckdb"
    assert _cli(w2, out) == 0
    con = duckdb.connect(str(out), read_only=True)
    try:
        rows = con.execute(
            "SELECT entity_id, CAST(valid_from AS VARCHAR), CAST(valid_to AS VARCHAR) "
            "FROM isin_entity WHERE isin = 'INE117B01020' ORDER BY valid_from").fetchall()
        rest = con.execute(
            "SELECT valid_from, valid_to FROM isin_entity WHERE isin = 'INE000201001'").fetchall()
    finally:
        con.close()
    assert rows == [("OLDSEG", "2020-01-02", "2021-12-13"), ("NEWSEG", "2025-03-24", "2026-01-05")]
    assert rest == [(None, None)]  # C-only ISIN: open-ended windows


def _add_old_index_tri(w2):
    con = duckdb.connect(str(w2["old"]))
    try:
        con.execute("CREATE TABLE index_tri (index_name VARCHAR, date VARCHAR, tri DOUBLE, price DOUBLE, "
                    "source VARCHAR, method VARCHAR, fetched_at VARCHAR, run_id VARCHAR, src_row VARCHAR)")
        con.executemany("INSERT INTO index_tri VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", [
            ("NIFTY 500", "2019-01-02", 100.0, 90.0, "niftyindices.com official TRI", "official",
             "2026-01-01", "run-old", "index_tri:NIFTY 500:2019-01-02"),
            ("BSE Sensex", "2019-01-02", 5000.0, 4900.0, "bseindia.com price + div_yield", "derived",
             "2026-01-01", "run-old", "index_tri:BSE Sensex:2019-01-02"),
        ])
    finally:
        con.close()


def _write_index_parquet(path: Path, rows) -> None:
    con = duckdb.connect()
    try:
        con.execute("CREATE TABLE t (index_name VARCHAR, date DATE, value DOUBLE, kind VARCHAR, "
                    "source VARCHAR, proxy VARCHAR)")
        con.executemany("INSERT INTO t VALUES (?, ?, ?, ?, ?, ?)", rows)
        con.execute(f"COPY t TO '{path.as_posix()}' (FORMAT PARQUET)")
    finally:
        con.close()


def test_index_history_merges_official_else_parquet(tmp_path):
    w2 = world(tmp_path)
    _add_old_index_tri(w2)
    pq = tmp_path / "index_history.parquet"
    _write_index_parquet(pq, [
        ("NIFTY 500", "2019-01-02", 100.0, "tri", "niftyindices.com official TRI", None),  # exact overlap
        ("NIFTY 500", "2010-01-04", 50.0, "tri", "niftyindices.com official TRI", None),   # new
        ("BSE 250 SmallCap", "2010-01-04", 968.0, "tri", "proxy: NIFTY SMALLCAP 250 TRI", "NIFTY SMALLCAP 250"),
    ])
    out = tmp_path / "truth_2026-12-10.duckdb"
    assert _cli(w2, out, "--index-history", str(pq)) == 0
    con = duckdb.connect(str(out), read_only=True)
    try:
        rows = {(r[0], r[1]): r for r in con.execute(
            "SELECT index_name, date, tri, price, source, kind, proxy FROM index_tri").fetchall()}
    finally:
        con.close()
    assert len(rows) == 4  # 2 official + 2 parquet-only
    held = rows[("NIFTY 500", "2019-01-02")]
    assert held[2] == 100.0 and held[3] == 90.0 and held[5] == "tri"  # official row kept whole
    added = rows[("NIFTY 500", "2010-01-04")]
    assert added[2] == 50.0 and added[3] is None and added[4] == "niftyindices.com official TRI"
    proxied = rows[("BSE 250 SmallCap", "2010-01-04")]
    assert proxied[5] == "tri" and proxied[6] == "NIFTY SMALLCAP 250"


def test_index_history_with_raw_old_snapshot_without_run_id(tmp_path):
    """A raw (unassembled) old snapshot's index_tri has no run_id/src_row; the merge stamps them (11 Dec build crash)."""
    w2 = world(tmp_path)
    con = duckdb.connect(str(w2["old"]))
    try:
        con.execute("CREATE TABLE index_tri (index_name VARCHAR, date VARCHAR, tri DOUBLE, price DOUBLE, "
                    "source VARCHAR, method VARCHAR, fetched_at VARCHAR)")
        con.execute("INSERT INTO index_tri VALUES ('NIFTY 500', '2019-01-02', 100.0, 90.0, 'official', 'official', '2026-01-01')")
    finally:
        con.close()
    pq = tmp_path / "index_history.parquet"
    _write_index_parquet(pq, [
        ("NIFTY 500", "2019-01-02", 100.0, "tri", "niftyindices.com official TRI", None),
        ("NIFTY 500", "2010-01-04", 50.0, "tri", "niftyindices.com official TRI", None),
    ])
    out = tmp_path / "truth_2026-12-12.duckdb"
    assert _cli(w2, out, "--index-history", str(pq)) == 0
    con = duckdb.connect(str(out), read_only=True)
    try:
        rows = con.execute("SELECT date, tri, run_id, src_row FROM index_tri ORDER BY date").fetchall()
    finally:
        con.close()
    assert len(rows) == 2
    assert all(r[2] for r in rows) and all(r[3] for r in rows)
    assert rows[1][3] == "index_tri:NIFTY 500:2019-01-02"


def test_index_history_overlap_disagreement_refused(tmp_path):
    w2 = world(tmp_path)
    _add_old_index_tri(w2)
    pq = tmp_path / "index_history.parquet"
    _write_index_parquet(pq, [
        ("NIFTY 500", "2019-01-02", 200.0, "tri", "niftyindices.com official TRI", None),  # 2x off
    ])
    out = tmp_path / "truth_2026-12-10.duckdb"
    assert _cli(w2, out, "--index-history", str(pq), "--dry-run") == 2
    assert not out.exists()


def _history_dbs(tmp_path: Path):
    res = tmp_path / "results_2010_2020.db"
    _sqlite(res, {
        "quarterly_results": (["isin TEXT", "symbol TEXT", "published_at TEXT", "published_date TEXT",
                               "run_id TEXT", "src_row TEXT"], [
            ("INE000101001", "AAA", "2019-02-01T10:00:00", "2019-02-01", "run-h1", "101"),
            ("INE0001A01001", "AAA", "2026-12-01T10:00:00", "2026-12-01", "run-h1", "102"),
            ("INE999901001", "ZZZ", "2018-05-01T10:00:00", "2018-05-01", "run-h1", "103"),
            ("INE000101001", "AAA", None, "2018-03-05", "run-h1", "104"),
        ]),
        "build_run": _d_build_run_tables("run-h1")["build_run"],
    })
    shp = tmp_path / "shp_2015_2020.db"
    _sqlite(shp, {
        "shp_history": (["record_id TEXT", "isin TEXT", "broadcast_at TEXT", "published_date TEXT",
                         "run_id TEXT", "src_row TEXT"], [
            ("105026", "INE000101001", "2016-01-19T17:15:02", "2016-01-19", "run-h2", "105026"),
            ("106885", None, "2016-01-22T17:15:01", "2016-01-22", "run-h2", "106885"),
        ]),
        "build_run": _d_build_run_tables("run-h2")["build_run"],
    })
    return res, shp


def test_history_stores_copied_segment_aware_with_known_at(tmp_path):
    w2 = world(tmp_path)
    res, shp = _history_dbs(tmp_path)
    counts = asm.history_store_counts([res, shp], asm.resolve_silo_file(w2["A"], "A"))
    assert counts["hist_results_2010_2020"] == {"db": "results_2010_2020.db", "src_table": "quarterly_results",
                                                "rows": 4, "distinct_isins": 3, "no_silo_a_price": 2,
                                                "last_price_before_2021": 0}
    assert counts["hist_shp_2015_2020"]["rows"] == 2 and counts["hist_shp_2015_2020"]["distinct_isins"] == 1
    out = tmp_path / "truth_2026-12-10.duckdb"
    assert _cli(w2, out, "--history-stores", str(res), str(shp)) == 0
    con = duckdb.connect(str(out), read_only=True)
    try:
        qr = {r[0]: r for r in con.execute(
            "SELECT src_row, entity_id, CAST(known_at_utc AS VARCHAR), known_at_rule, src_run_id, run_id "
            "FROM hist_results_2010_2020").fetchall()}
        shp_rows = con.execute(
            "SELECT entity_id, CAST(known_at_utc AS VARCHAR), known_at_rule FROM hist_shp_2015_2020 "
            "ORDER BY record_id").fetchall()
    finally:
        con.close()
    assert len(qr) == 4  # nothing dropped, not even the unmapped ISIN
    assert qr["quarterly_results:101"][1] == "INE0001"  # via C rest-map
    assert qr["quarterly_results:102"][1] == "INE0001"  # via Silo A px window
    assert qr["quarterly_results:103"][1] == "isin:INE999901001"  # never dropped
    assert qr["quarterly_results:101"][2] == "2019-02-01 04:30:00"  # 10:00 IST -> UTC
    fb = qr["quarterly_results:104"]
    assert fb[2] == "2018-03-04 18:30:00" and fb[3] == "published_date_fallback"  # midnight IST, marked
    assert all(r[4] == "run-h1" and r[5] and r[5] != "run-h1" for r in qr.values())
    assert shp_rows[0][0] == "INE0001" and shp_rows[0][2] == "broadcast_at"
    assert shp_rows[1][0] is None  # blank ISIN row kept, entity unknown -- never invented


# --- T-307 (F40): segment entities in reg30_entity_map + sector tables -----------------

def _segment_world():
    """In-memory assembled snapshot: DHFL-like relisting, DVR-like line, NSE-only CLOUD-like,
    and a no-code entity. Silo C tables are prefix-keyed (the defect); Silo A maps are
    segment-keyed. Returns the connection ready for _apply_segment_label_step."""
    con = duckdb.connect()
    con.execute("CREATE TABLE px_daily (entity_id VARCHAR, date DATE, isin VARCHAR, symbol VARCHAR)")
    con.execute("CREATE TABLE isin_entity (isin VARCHAR, entity_id VARCHAR)")
    con.execute("CREATE TABLE nse_symbol_isin (symbol VARCHAR, isin VARCHAR, first_date DATE, last_date DATE, src_row VARCHAR)")
    con.execute("CREATE TABLE bse_code_isin (sc_code VARCHAR, isin VARCHAR, first_date DATE, last_date DATE, src_row VARCHAR)")
    con.execute("CREATE TABLE symbol_isin_history (symbol VARCHAR, isin VARCHAR, first_date VARCHAR, last_date VARCHAR, exchange VARCHAR, src_row VARCHAR)")
    con.execute("CREATE TABLE company_industry (isin VARCHAR, entity_id VARCHAR, symbol VARCHAR, sector VARCHAR, "
                "industry VARCHAR, label_source VARCHAR, label_pit BIGINT, known_at TIMESTAMP, "
                "effective_from DATE, effective_to DATE, run_id VARCHAR, src_row VARCHAR)")
    con.execute("CREATE TABLE unlabelled_entities (entity_id VARCHAR, isin VARCHAR, reason VARCHAR, src_row VARCHAR, run_id VARCHAR)")
    con.execute("CREATE TABLE reg30_entity_map (entity_id VARCHAR, isins VARCHAR[], nse_symbol VARCHAR, bse_scrip_cd VARCHAR, "
                "has_bse_mapping BOOLEAN, announcement_source VARCHAR, src_row VARCHAR, run_id VARCHAR)")
    con.execute("CREATE TABLE reg30_announcements (entity_id VARCHAR)")
    px = [
        # DHFL-like predecessor (prefix entity) traded to 2021-06-11; relisted segment from 2025-11-07
        ("INE202B", "2021-06-11", "INE202B01012", "DHFL"),
        ("INE202B01038", "2025-11-07", "INE202B01038", "PIRAMALFIN"),
        ("INE202B01038", "2026-12-04", "INE202B01038", "PIRAMALFIN"),
        # DVR-like: ordinary line (prefix entity) + DVR segment with two successive symbols
        ("INE224E", "2026-12-04", "INE224E01028", "GATECH"),
        ("INE224E01036", "2017-10-10", "INE224E01036", "SCAPDVR"),
        ("INE224E01036", "2026-12-04", "INE224E01036", "GATECHDVR"),
        # CLOUD-like: one (prefix) entity, two sequential ISINs, NSE-only, no label anywhere
        ("INE0JOO", "2022-09-27", "INE0JOO01013", "CLOUD"),
        ("INE0JOO", "2024-12-26", "INE0JOO01021", "CLOUD"),
        # no-code entity: priced, but no symbol/scrip for its ISIN in any held map
        ("INE999X01001", "2026-01-05", "INE999X01001", None),
    ]
    con.executemany("INSERT INTO px_daily VALUES (?, ?, ?, ?)", px)
    con.executemany("INSERT INTO isin_entity VALUES (?, ?)", [
        ("INE202B01012", "INE202B"), ("INE202B01038", "INE202B01038"),
        ("INE224E01028", "INE224E"), ("INE224E01036", "INE224E01036"),
        ("INE0JOO01013", "INE0JOO"), ("INE0JOO01021", "INE0JOO"),
        ("INE999X01001", "INE999X01001"),
    ])
    con.executemany("INSERT INTO nse_symbol_isin VALUES (?, ?, ?, ?, ?)", [
        ("DHFL", "INE202B01012", "2019-01-01", "2021-06-11", "nse_symbol_isin:DHFL:INE202B01012:2019-01-01"),
        ("PIRAMALFIN", "INE202B01038", "2025-11-07", "2026-12-04", "nse_symbol_isin:PIRAMALFIN:INE202B01038:2025-11-07"),
        ("GATECH", "INE224E01028", "2017-10-10", "2026-12-04", "nse_symbol_isin:GATECH:INE224E01028:2017-10-10"),
        ("SCAPDVR", "INE224E01036", "2017-10-10", "2023-08-02", "nse_symbol_isin:SCAPDVR:INE224E01036:2017-10-10"),
        ("GATECHDVR", "INE224E01036", "2023-08-08", "2026-12-04", "nse_symbol_isin:GATECHDVR:INE224E01036:2023-08-08"),
        ("CLOUD", "INE0JOO01013", "2022-09-27", "2023-05-11", "nse_symbol_isin:CLOUD:INE0JOO01013:2022-09-27"),
        ("CLOUD", "INE0JOO01021", "2023-05-12", "2025-09-01", "nse_symbol_isin:CLOUD:INE0JOO01021:2023-05-12"),
    ])
    con.executemany("INSERT INTO bse_code_isin VALUES (?, ?, ?, ?, ?)", [
        ("976956", "INE202B01012", "2019-01-01", "2021-06-11", "bse_code_isin:976956:INE202B01012:2019-01-01"),
        ("544597", "INE202B01038", "2025-11-07", "2026-12-04", "bse_code_isin:544597:INE202B01038:2025-11-07"),
        ("750883", "INE224E01028", "2017-10-10", "2026-12-04", "bse_code_isin:750883:INE224E01028:2017-10-10"),
        ("570005", "INE224E01036", "2024-07-01", "2026-12-04", "bse_code_isin:570005:INE224E01036:2024-07-01"),
    ])
    # Silo C prefix-keyed rows: labels exist per ISIN under the PREFIX entity; reg30 prefix row
    # carries the predecessor's codes (DHFL/976956) -- the segment must NOT inherit them.
    con.executemany("INSERT INTO company_industry VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [
        ("INE202B01012", "INE202B", "DHFL", "Housing Finance", "Housing", "bse_industry_keyword", 1,
         "2019-02-01", "2019-02-01", None, "run-c", "company_industry:INE202B01012"),
        ("INE202B01038", "INE202B", "PIRAMALFIN", "Financial Services", "Finance", "nse_label", 0,
         None, "2025-11-07", None, "run-c", "company_industry:INE202B01038"),
        ("INE224E01028", "INE224E", "GATECH", "Financial Services", "Finance", "nse_label", 0,
         None, "2017-10-10", None, "run-c", "company_industry:INE224E01028"),
        ("INE224E01036", "INE224E", "GATECHDVR", "Financial Services", "Finance", "nse_label", 0,
         None, "2017-10-10", None, "run-c", "company_industry:INE224E01036"),
    ])
    con.executemany("INSERT INTO reg30_entity_map VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [
        ("INE202B", ["INE202B01012", "INE202B01038"], "DHFL", "976956", True, "bse_ann",
         "reg30_entity_map:INE202B", "run-c"),
        ("INE224E", ["INE224E01028", "INE224E01036"], "GATECH", "750883", True, "bse_ann",
         "reg30_entity_map:INE224E", "run-c"),
    ])
    return con


def test_segment_label_step_covers_every_px_entity_without_prefix_leak():
    con = _segment_world()
    try:
        counts = asm._apply_segment_label_step(con, "run-asm", log=lambda *a: None)
        assert counts == {"reg30_entity_map": 4, "company_industry": 2, "unlabelled_entities": 3}
        reg = {r[0]: r[1:] for r in con.execute(
            "SELECT entity_id, nse_symbol, bse_scrip_cd, announcement_source, run_id FROM reg30_entity_map").fetchall()}
        px_ents = {r[0] for r in con.execute("SELECT DISTINCT entity_id FROM px_daily").fetchall()}
        assert px_ents <= set(reg)  # every priced entity mapped
        # DHFL-like relisting: segment gets PIRAMALFIN/544597, never the predecessor DHFL/976956
        assert reg["INE202B01038"][:3] == ("PIRAMALFIN", "544597", "bse_ann")
        assert reg["INE202B01038"][3] == "run-asm"
        # DVR-like: latest in-window symbol for the DVR ISIN, its own BSE scrip
        assert reg["INE224E01036"][:3] == ("GATECHDVR", "570005", "bse_ann")
        # CLOUD-like NSE-only: symbol present, scrip NULL, flagged nse_missing (F16 contract)
        assert reg["INE0JOO"][:3] == ("CLOUD", None, "nse_missing")
        # no-code entity: explicit none_in_window row, still covered
        assert reg["INE999X01001"][:3] == (None, None, "none_in_window")
        # pre-existing prefix rows untouched
        assert reg["INE202B"][:3] == ("DHFL", "976956", "bse_ann")
        lab = {r[0]: r[1:] for r in con.execute(
            "SELECT entity_id, isin, sector, label_source, run_id, src_row FROM company_industry").fetchall()
            if r[0] in ("INE202B01038", "INE224E01036")}
        # relisting label = the new ISIN's OWN label (Financial Services), not predecessor's (Housing Finance)
        assert lab["INE202B01038"][:3] == ("INE202B01038", "Financial Services", "nse_label")
        assert lab["INE202B01038"][3] == "run-asm" and "company_industry_segment:INE202B01038" in lab["INE202B01038"][4]
        assert lab["INE224E01036"][:2] == ("INE224E01036", "Financial Services")
        unlab = con.execute(
            "SELECT entity_id, isin, reason FROM unlabelled_entities ORDER BY entity_id, isin").fetchall()
        assert unlab == [("INE0JOO", "INE0JOO01013", "f40_segment_unlabelled"),
                         ("INE0JOO", "INE0JOO01021", "f40_segment_unlabelled"),
                         ("INE999X01001", "INE999X01001", "f40_segment_unlabelled")]
        labelled_ents = {r[0] for r in con.execute("SELECT DISTINCT entity_id FROM company_industry").fetchall()}
        unlab_ents = {r[0] for r in con.execute("SELECT DISTINCT entity_id FROM unlabelled_entities").fetchall()}
        assert px_ents <= labelled_ents | unlab_ents  # every priced entity in a sector table
        # idempotent: a second run adds nothing
        assert asm._apply_segment_label_step(con, "run-asm2", log=lambda *a: None) == \
            {"reg30_entity_map": 0, "company_industry": 0, "unlabelled_entities": 0}
    finally:
        con.close()


def test_segment_label_step_runs_in_full_build(tmp_path):
    """Wiring: build() applies the step after copying silo tables; pit_report counts include it."""
    w2 = world(tmp_path)
    a_file = asm.resolve_silo_file(w2["A"], "A")
    con = duckdb.connect(str(a_file))
    try:
        con.execute("DROP TABLE px_daily")
        con.execute("CREATE TABLE px_daily (entity_id VARCHAR, date DATE, isin VARCHAR, symbol VARCHAR, "
                    "close DOUBLE, run_id VARCHAR, src_row VARCHAR)")
        con.executemany("INSERT INTO px_daily VALUES (?, ?, ?, ?, ?, ?, ?)", [
            ("INE202B", "2021-06-11", "INE202B01012", "DHFL", 16.6, "run-a", "px:d1"),
            ("INE202B01038", "2025-11-07", "INE202B01038", "PIRAMALFIN", 1300.0, "run-a", "px:p1"),
            ("INE0001", "2026-12-01", "INE000101001", "AAA", 10.5, "run-a", "px:1"),
        ])
        con.execute("DROP TABLE isin_entity")
        con.execute("CREATE TABLE isin_entity (isin VARCHAR, entity_id VARCHAR, run_id VARCHAR, src_row VARCHAR)")
        con.executemany("INSERT INTO isin_entity VALUES (?, ?, ?, ?)", [
            ("INE202B01012", "INE202B", "run-a", "isin:INE202B01012"),
            ("INE202B01038", "INE202B01038", "run-a", "isin:INE202B01038"),
        ])
        con.execute("DROP TABLE nse_symbol_isin")
        con.execute("CREATE TABLE nse_symbol_isin (symbol VARCHAR, isin VARCHAR, first_date DATE, "
                    "last_date DATE, src VARCHAR, run_id VARCHAR, src_row VARCHAR)")
        con.executemany("INSERT INTO nse_symbol_isin VALUES (?, ?, ?, ?, ?, ?, ?)", [
            ("DHFL", "INE202B01012", "2019-01-01", "2021-06-11", "observed", "run-a", "nsi:1"),
            ("PIRAMALFIN", "INE202B01038", "2025-11-07", None, "observed", "run-a", "nsi:2"),
        ])
        con.execute("DROP TABLE bse_code_isin")
        con.execute("CREATE TABLE bse_code_isin (sc_code VARCHAR, isin VARCHAR, first_date DATE, "
                    "last_date DATE, src VARCHAR, run_id VARCHAR, src_row VARCHAR)")
        con.executemany("INSERT INTO bse_code_isin VALUES (?, ?, ?, ?, ?, ?, ?)", [
            ("976956", "INE202B01012", "2019-01-01", "2021-06-11", "observed", "run-a", "bci:1"),
            ("544597", "INE202B01038", "2025-11-07", None, "observed", "run-a", "bci:2"),
        ])
    finally:
        con.close()
    con = duckdb.connect(str(w2["C"]))
    try:
        con.execute("DROP TABLE company_industry")
        con.execute("CREATE TABLE company_industry (isin VARCHAR, entity_id VARCHAR, symbol VARCHAR, "
                    "sector VARCHAR, industry VARCHAR, label_source VARCHAR, label_pit BIGINT, "
                    "known_at TIMESTAMP, effective_from DATE, effective_to DATE, run_id VARCHAR, src_row VARCHAR)")
        con.executemany("INSERT INTO company_industry VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [
            ("INE202B01012", "INE202B", "DHFL", "Housing Finance", "Housing", "bse_industry_keyword", 1,
             "2019-02-01", "2019-02-01", None, "run-c", "company_industry:INE202B01012"),
            ("INE202B01038", "INE202B", "PIRAMALFIN", "Financial Services", "Finance", "nse_label", 0,
             None, "2025-11-07", None, "run-c", "company_industry:INE202B01038"),
        ])
        con.execute("DROP TABLE reg30_entity_map")
        con.execute("CREATE TABLE reg30_entity_map (entity_id VARCHAR, isins VARCHAR[], nse_symbol VARCHAR, "
                    "bse_scrip_cd VARCHAR, has_bse_mapping BOOLEAN, announcement_source VARCHAR, "
                    "src_row VARCHAR, run_id VARCHAR)")
        con.execute("INSERT INTO reg30_entity_map VALUES ('INE202B', ['INE202B01012', 'INE202B01038'], "
                    "'DHFL', '976956', TRUE, 'bse_ann', 'reg30_entity_map:INE202B', 'run-c')")
        con.execute("DROP TABLE symbol_isin_history")
        con.execute("CREATE TABLE symbol_isin_history (symbol VARCHAR, isin VARCHAR, first_date VARCHAR, "
                    "last_date VARCHAR, exchange VARCHAR, run_id VARCHAR, src_row VARCHAR)")
        con.execute("DROP TABLE unlabelled_entities")
        con.execute("CREATE TABLE unlabelled_entities (entity_id VARCHAR, isin VARCHAR, reason VARCHAR, "
                    "src_row VARCHAR, run_id VARCHAR)")
    finally:
        con.close()
    out = tmp_path / "truth_2026-12-10.duckdb"
    assert _cli(w2, out) == 0
    con = duckdb.connect(str(out), read_only=True)
    try:
        reg = con.execute("SELECT nse_symbol, bse_scrip_cd, announcement_source FROM reg30_entity_map "
                          "WHERE entity_id = 'INE202B01038'").fetchall()
        lab = con.execute("SELECT isin, sector FROM company_industry "
                          "WHERE entity_id = 'INE202B01038'").fetchall()
        pit = con.execute("SELECT count_ok FROM pit_report WHERE table_name = 'reg30_entity_map'").fetchone()
        prov = con.execute("SELECT warnings FROM assembly_provenance "
                           "WHERE table_name = 'reg30_entity_map'").fetchone()
    finally:
        con.close()
    assert reg == [("PIRAMALFIN", "544597", "bse_ann")]  # own codes, not predecessor DHFL/976956
    assert lab == [("INE202B01038", "Financial Services")]  # own-ISIN label, entity corrected
    assert pit == (True,)
    assert prov and "segment-label step" in prov[0]


def test_segment_label_step_skips_stub_schemas():
    con = duckdb.connect()
    try:
        con.execute("CREATE TABLE px_daily (entity_id VARCHAR, date DATE, isin VARCHAR)")
        con.execute("INSERT INTO px_daily VALUES ('INE0001', '2026-12-01', 'INE0001A01001')")
        con.execute("CREATE TABLE isin_entity (isin VARCHAR, entity_id VARCHAR)")
        con.execute("CREATE TABLE company_industry (entity_id VARCHAR, run_id VARCHAR, src_row VARCHAR)")
        con.execute("CREATE TABLE unlabelled_entities (entity_id VARCHAR, isin VARCHAR, reason VARCHAR, src_row VARCHAR, run_id VARCHAR)")
        con.execute("CREATE TABLE reg30_entity_map (entity_id VARCHAR, run_id VARCHAR, src_row VARCHAR)")
        assert asm._apply_segment_label_step(con, "run-x", log=lambda *a: None) == {}
    finally:
        con.close()
