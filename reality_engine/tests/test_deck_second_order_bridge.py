"""Bridge tests: deck_store.py -> deck_second_order side store, and blind evidence packets.

Covers the War Room hard contracts: empty scope_value stays None (never company), hint_* / deck_default
ignored, figure_kind growth/percent barred from money levels, replaced_by PIT supersession,
basis_match overlay with basis_filing_date <= as_of, and the 25-question/session blind packet builder.

Run: python -B -m pytest -q reality_engine/tests/test_deck_second_order_bridge.py
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import zlib
from decimal import Decimal
from pathlib import Path

import pytest

from reality_engine.db.readonly import connect_ro
from reality_engine.scripts.deck_second_order import calc, cli, store

ISIN_A = "INE144J01027"
ISIN_B = "INE253B01015"
ISIN_C = "INE466L01038"
SHA = {k: (c * 64) for k, c in zip("abcdefg", "abcdefg")}
REAL_DECKS_DB = Path("D:/RealityEngine/experiments/deck_trial_20261222/store/decks.db")
REAL_BASIS_MATCH_DB = Path("D:/RealityEngine/experiments/deck_second_order_20261222/basis_match/basis_match.db")

APPROVED_ROWS = [
    ("Revenue", "revenue.value", "money", "id", "same", ""),
    ("EBITDA", "ebitda", "money", "id", "same", ""),
    ("PAT", "pat", "money", "id", "same", ""),
    ("Net Profit", "pat", "money", "judged", "same", ""),
    ("EBITDA Margin", "ebitda_margin", "percent", "id", "same", ""),
    ("Depreciation", "depreciation_and_amortisation_expense", "money", "judged", "near",
     "may exclude amortisation; not safe for calculations"),
]


@pytest.fixture(scope="module")
def approved_csv(tmp_path_factory):
    path = tmp_path_factory.mktemp("bridge_approved") / "approved_names.csv"
    lines = ["printed_name,measure_id,unit_family,how,decks,figures,match,note"]
    for name, mid, fam, how, match, note in APPROVED_ROWS:
        lines.append(f'"{name}",{mid},{fam},{how},10,100,{match},"{note}"')
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


# ============================================================================================= deck_store fixture

DECK_STORE_SCHEMA = """
CREATE TABLE deck(id INTEGER PRIMARY KEY, sha256 TEXT UNIQUE, isin, company_name, symbol, exchange, sector,
    known_at, quarter, quarter_source, quarter_certain, group_id, duplicate, kind, title, pages INTEGER,
    context, signature, added_at, fact_lo INTEGER, fact_hi INTEGER, page_lo INTEGER, page_hi INTEGER);
CREATE TABLE read(id INTEGER PRIMARY KEY, deck_id INTEGER, record_id, reader, read_model, read_gateway,
    read_harness, prompt_fp, read_at, first_page INTEGER, last_page INTEGER);
CREATE TABLE page(id INTEGER PRIMARY KEY, deck_id INTEGER, page INTEGER, source, read_id INTEGER, heading,
    slide_heading, check_note, text BLOB);
CREATE TABLE fact(id INTEGER PRIMARY KEY, deck_id INTEGER, page INTEGER, read_id INTEGER, region, metric,
    amount, unit, currency, period, basis, entity, series, qualifiers, reader_status, uncertainty, evidence,
    other, check_result, doubt, not_a_fact, period_type, period_start, period_end, period_base, period_source,
    period_reason, ends_after_filing, basis_value, basis_source, scope_value, scope_name, scope_source,
    scope_reason, nature, nature_source, scale, scale_source, figure_kind, hint_period_type, hint_period_start,
    hint_period_end, hint_basis, hint_scale);
CREATE TABLE measure_name(metric TEXT PRIMARY KEY, measure_id, unit_family, how) WITHOUT ROWID;
CREATE TABLE replaced_by(sha256 TEXT PRIMARY KEY, new_sha256, why) WITHOUT ROWID;
CREATE VIRTUAL TABLE fact_fts USING fts5(body, content='', contentless_delete=1, tokenize='porter unicode61');
CREATE VIRTUAL TABLE page_fts USING fts5(body, content='', contentless_delete=1, tokenize='porter unicode61');
CREATE VIEW presentation_fact AS SELECT f.id AS fact_id, d.isin, d.company_name, d.sha256 AS deck_sha256,
    substr(d.known_at, 1, 10) AS filed_date, d.known_at, d.title AS deck_header, d.quarter, d.quarter_certain,
    d.group_id, d.duplicate, d.kind, f.page, p.slide_heading, p.source AS read_source, f.metric, f.amount,
    f.unit, f.currency, f.period, f.basis, f.entity, f.series, f.region, f.qualifiers, f.figure_kind,
    x.new_sha256 AS replaced_by,
    CASE WHEN f.figure_kind IS NULL OR m.unit_family IN ('percent', 'ratio', 'bps') THEN m.measure_id END AS measure_id,
    CASE WHEN f.figure_kind IS NULL THEN m.unit_family ELSE 'percent' END AS unit_family,
    CASE WHEN f.figure_kind = 'growth' THEN m.measure_id END AS growth_of, m.how AS measure_how,
    f.period_type, f.period_start, f.period_end, f.period_base, f.period_source, f.ends_after_filing,
    f.basis_value, f.basis_source, f.scope_value, f.scope_name, f.nature, f.scale, f.scale_source,
    f.hint_period_type, f.hint_period_end, f.hint_basis, f.hint_scale, f.check_result, r.reader, r.read_model,
    r.prompt_fp, r.read_at
  FROM fact f JOIN deck d ON d.id = f.deck_id AND f.id BETWEEN d.fact_lo AND d.fact_hi
  JOIN page p ON p.deck_id = f.deck_id AND p.page = f.page
  LEFT JOIN read r ON r.id = f.read_id LEFT JOIN measure_name m ON m.metric = f.metric
  LEFT JOIN replaced_by x ON x.sha256 = d.sha256
  WHERE f.not_a_fact IS NULL AND f.doubt IS NULL;
"""


def ds_fact(page, metric, amount, **kw):
    base = {
        "page": page, "metric": metric, "amount": str(amount), "unit": "Rs crore", "currency": "INR",
        "period": "Q3FY25", "period_type": "quarter", "period_start": "2024-10-01",
        "period_end": "2024-12-31", "period_source": "column", "basis": None, "basis_value": None,
        "basis_source": None, "scope_value": None, "scope_name": None, "scope_source": None,
        "nature": "actual", "nature_source": "row", "scale": "crore", "scale_source": "row",
        "figure_kind": None, "check_result": "passed", "not_a_fact": None, "doubt": None,
        "hint_period_type": None, "hint_period_start": None, "hint_period_end": None,
        "hint_basis": None, "hint_scale": None,
    }
    base.update(kw)
    return base


def write_deck_store(path: Path, decks: list[dict], measure_names: dict | None = None) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.executescript(DECK_STORE_SCHEMA)
        names = {
            "Revenue": ("revenue.value", "money", "id"),
            "EBITDA": ("ebitda", "money", "id"),
            "PAT": ("pat", "money", "id"),
            "EBITDA Margin": ("ebitda_margin", "percent", "id"),
        }
        names.update(measure_names or {})
        conn.executemany("INSERT INTO measure_name VALUES(?,?,?,?)",
                         [(k, *v) for k, v in names.items()])
        for idx, deck in enumerate(decks, 1):
            did = deck.get("id", idx)
            sha = deck["sha256"]
            conn.execute(
                "INSERT INTO deck(id, sha256, isin, company_name, symbol, known_at, title, pages) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (did, sha, deck.get("isin"), deck.get("company_name"), deck.get("symbol"),
                 deck.get("known_at"), deck.get("title", ""), len(deck.get("pages", []))))
            conn.execute(
                "INSERT INTO read(id, deck_id, record_id, reader, read_model, read_gateway, read_harness, "
                "prompt_fp, read_at, first_page, last_page) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (did, did, f"r{did}", "reader", "reader-1", "gw", "hh", "fp1",
                 deck.get("known_at", "2025-01-15T10:00:00"), 1, 100))
            if deck.get("replaced_by"):
                conn.execute("INSERT OR REPLACE INTO replaced_by(sha256, new_sha256, why) VALUES(?,?,?)",
                             (sha, deck["replaced_by"], "corrigendum"))
            pages = list(deck.get("pages") or [])
            have_pages = {int(p["page"]) for p in pages}
            for f in deck.get("facts", []):
                if int(f["page"]) not in have_pages:
                    pages.append({"page": int(f["page"]), "slide_heading": "Financials", "source": "reader",
                                  "text": "Auto page text"})
                    have_pages.add(int(f["page"]))
            for p in pages:
                text = p.get("text") or ""
                blob = zlib.compress(text.encode("utf-8"), 6)
                conn.execute(
                    "INSERT INTO page(deck_id, page, source, read_id, heading, slide_heading, check_note, text) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (did, int(p["page"]), p.get("source", "reader"), did, p.get("heading", p.get("slide_heading") or ""),
                     p.get("slide_heading") or "", None, blob))
            for i, f in enumerate(deck.get("facts", []), 1):
                fid = f.get("fact_id", did * 1000 + i)
                conn.execute(
                    "INSERT INTO fact(id, deck_id, page, read_id, metric, amount, unit, currency, period, basis, "
                    "check_result, doubt, not_a_fact, period_type, period_start, period_end, period_base, "
                    "period_source, period_reason, ends_after_filing, basis_value, basis_source, scope_value, "
                    "scope_name, scope_source, scope_reason, nature, nature_source, scale, scale_source, "
                    "figure_kind, hint_period_type, hint_period_start, hint_period_end, hint_basis, hint_scale) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (fid, did, f["page"], did, f.get("metric"), f.get("amount"), f.get("unit"), f.get("currency"),
                     f.get("period"), f.get("basis"), f.get("check_result"), f.get("doubt"), f.get("not_a_fact"),
                     f.get("period_type"), f.get("period_start"), f.get("period_end"), f.get("period_base"),
                     f.get("period_source"), None, f.get("ends_after_filing"), f.get("basis_value"),
                     f.get("basis_source"), f.get("scope_value"), f.get("scope_name"), f.get("scope_source"),
                     None, f.get("nature"), f.get("nature_source"), f.get("scale"), f.get("scale_source"),
                     f.get("figure_kind"), f.get("hint_period_type"), f.get("hint_period_start"),
                     f.get("hint_period_end"), f.get("hint_basis"), f.get("hint_scale")))
            flo, fhi = conn.execute("SELECT min(id), max(id) FROM fact WHERE deck_id=?", (did,)).fetchone()
            plo, phi = conn.execute("SELECT min(id), max(id) FROM page WHERE deck_id=?", (did,)).fetchone()
            conn.execute("UPDATE deck SET fact_lo=?, fact_hi=?, page_lo=?, page_hi=? WHERE id=?",
                         (flo, fhi, plo, phi, did))
        conn.commit()
    finally:
        conn.close()


def write_basis_match(path: Path, facts: list[dict]) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.executescript("""
CREATE TABLE basis_match(deck_id INTEGER NOT NULL, sha256 TEXT, page INTEGER NOT NULL,
    basis_value TEXT NOT NULL, basis_source TEXT NOT NULL, filing_file TEXT, filing_date TEXT,
    delta_hours REAL, period_start TEXT, period_end TEXT, n_lines INTEGER, matched_lines TEXT,
    reason TEXT, known_at TEXT, isin TEXT, symbol TEXT, PRIMARY KEY(deck_id, page));
CREATE TABLE basis_match_fact(fact_id INTEGER PRIMARY KEY, deck_id INTEGER, sha256 TEXT, page INTEGER,
    basis_value TEXT NOT NULL, basis_source TEXT NOT NULL, filing_file TEXT, filing_date TEXT,
    delta_hours REAL, matched_lines TEXT);
""")
        for r in facts:
            conn.execute(
                "INSERT INTO basis_match_fact(fact_id, deck_id, sha256, page, basis_value, basis_source, "
                "filing_file, filing_date, delta_hours, matched_lines) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (r["fact_id"], r.get("deck_id", 1), r["sha256"], r["page"], r["basis_value"],
                 r.get("basis_source", "matched to filing"), r.get("filing_file", "filing.xml"),
                 r.get("filing_date"), r.get("delta_hours", 0.0), r.get("matched_lines", "[]")))
        conn.commit()
    finally:
        conn.close()


# ============================================================================================= deliverable 1: ingest_deck_store

def test_ingest_deck_store_contract_scope_hints_figure_kind_fts(tmp_path, approved_csv):
    ds = tmp_path / "decks.db"
    write_deck_store(ds, [
        {
            "id": 1, "sha256": SHA["a"], "isin": ISIN_A, "company_name": "Alpha Ltd", "symbol": "ALPHA",
            "known_at": "2025-01-15T10:00:00", "title": "Alpha Q3 FY25",
            "pages": [
                {"page": 1, "slide_heading": "Financials", "source": "reader",
                 "text": "Strong HYDROGEN ELECTROLYSER order book. Revenue growth was 18 percent."},
                {"page": 2, "slide_heading": "Cover", "source": "small model", "text": "Cover page text"},
                {"page": 3, "slide_heading": "Growth", "source": "reader", "text": "Growth figures page"},
                {"page": 4, "slide_heading": "Hints", "source": "reader", "text": "Only deck-wide hints here"},
            ],
            "facts": [
                ds_fact(1, "Revenue", "1000", period="Q3FY25", basis_value="consolidated",
                        basis_source="column", scope_value=None, scope_name=None,
                        hint_period_type="year", hint_period_start="2024-04-01",
                        hint_period_end="2030-03-31", hint_basis="standalone", hint_scale="lakh",
                        fact_id=101),
                ds_fact(3, "Revenue", "18", unit="%", currency="", period="Q3FY25",
                        basis_value="consolidated", basis_source="column", scope_value="company",
                        scale="%", figure_kind="growth", fact_id=103),
                ds_fact(3, "Revenue", "15", unit="%", currency="", period="Q3FY25",
                        basis_value="consolidated", basis_source="column", scope_value="company",
                        scale="%", figure_kind="percent", fact_id=104),
                ds_fact(4, "EBITDA", "250", unit="", currency="", period="", period_type=None,
                        period_start=None, period_end=None, period_source=None, basis_value=None,
                        basis_source=None, scope_value=None, nature=None, scale=None, scale_source=None,
                        hint_period_type="year", hint_period_start="2024-04-01", hint_period_end="2025-03-31",
                        hint_basis="consolidated", hint_scale="lakh", fact_id=105),
                ds_fact(2, "PAT", "150", basis_value="standalone", basis_source="column",
                        scope_value="company", fact_id=106),
                ds_fact(2, "Revenue", "999", not_a_fact="no figure", fact_id=107),
                ds_fact(2, "Revenue", "888", doubt=1, fact_id=108),
            ],
        },
        {
            "id": 2, "sha256": SHA["b"], "isin": ISIN_A, "company_name": "Alpha Ltd", "symbol": "ALPHA",
            "known_at": "2025-04-20T10:00:00", "title": "Alpha Q4 FY25",
            "pages": [{"page": 1, "slide_heading": "Financials", "source": "reader",
                       "text": "Q4 FY25 consolidated revenue was 1,200 crore."}],
            "facts": [
                ds_fact(1, "Revenue", "1200", period="Q4FY25", period_start="2025-01-01",
                        period_end="2025-03-31", basis_value="consolidated", basis_source="column",
                        scope_value="company", scope_name="", hint_period_type="year",
                        hint_basis="standalone", hint_scale="lakh", fact_id=201),
            ],
        },
    ])

    side = tmp_path / "side.db"
    con = store.open_store(side)
    try:
        counts = store.ingest_deck_store(con, ds, approved_path=approved_csv)
        # presentation_fact excludes not_a_fact and doubtful rows
        assert counts["decks"] == 2 and counts["facts"] == 6 and counts["pages"] == 5
        assert counts["not_a_fact"] == 0 and counts["doubtful"] == 0

        fact_cols = {r["name"] for r in store.query(con, "PRAGMA table_info(labeled_fact)")}
        assert "hint_period_type" not in fact_cols and "hint_basis" not in fact_cols and "hint_scale" not in fact_cols

        rows = store.query(con, "SELECT * FROM labeled_fact ORDER BY sha256, id")
        by_page = {(r["sha256"], r["page"], r["metric_raw"]): r for r in rows}
        empty_scope = by_page[(SHA["a"], 1, "Revenue")]
        assert empty_scope["scope_kind"] is None
        assert empty_scope["scope_kind"] != "company"
        assert empty_scope["basis"] == "consolidated" and empty_scope["period_type"] == "quarter"
        assert empty_scope["period_end"] == "2024-12-31" and empty_scope["scale_value"] == "crore"
        # hint_* values must never leak into calculation columns
        assert empty_scope["period_type"] != "year" and empty_scope["period_end"] != "2030-03-31"
        assert empty_scope["basis"] != "standalone" and empty_scope["scale_value"] != "lakh"

        hint_only = by_page[(SHA["a"], 4, "EBITDA")]
        assert hint_only["period_type"] is None and hint_only["period_end"] is None
        assert hint_only["basis"] is None and hint_only["scale_value"] is None
        assert hint_only["measure_id"] == "ebitda" and hint_only["measure_allowed"] == 1

        growth = [r for r in rows if r["figure_kind"] == "growth"]
        pct = [r for r in rows if r["figure_kind"] == "percent"]
        assert len(growth) == 1 and len(pct) == 1
        for r in growth + pct:
            assert r["measure_allowed"] == 0
            assert r["unit_family"] == "percent"
            assert r["measure_id"] in (None, "")

        # page.text zlib blobs are decompressed into page_text and page_text_fts
        page1 = store.query(con, "SELECT text FROM page_text WHERE sha256=? AND page=?",
                            (SHA["a"], 1))[0]["text"]
        assert "HYDROGEN ELECTROLYSER order book" in page1
        hits = store.search_page_text(con, [SHA["a"]], "hydrogen electrolyser", limit=3)
        assert hits and hits[0]["page"] == 1
        fts_count = con.execute("SELECT COUNT(*) FROM page_text_fts").fetchone()[0]
        assert fts_count == counts["pages"]

        # A row with empty scope_kind None never matches a scope_kind='company' query and never auto-aligns as company.
        q = dict(isin=ISIN_A, measure="Revenue", periods_arg=["Q3FY25", "Q4FY25"], basis="consolidated",
                 nature="actual")
        company_q = calc.delta(con, scope_kind="company", **q)
        assert company_q["status"] == "not_comparable" and company_q["reason"] == "scope_missing"
        no_scope_q = calc.delta(con, scope_kind=None, **q)
        assert no_scope_q["status"] == "not_comparable" and no_scope_q["reason"] == "scope_missing"
    finally:
        con.close()


def test_figure_kind_growth_never_enters_money_level_calc(tmp_path, approved_csv):
    ds = tmp_path / "growth_decks.db"
    write_deck_store(ds, [
        {"id": 1, "sha256": SHA["a"], "isin": ISIN_A, "company_name": "Alpha Ltd", "symbol": "ALPHA",
         "known_at": "2025-01-15T10:00:00", "title": "Alpha Q3 FY25",
         "pages": [{"page": 1, "slide_heading": "Growth", "source": "reader", "text": "Revenue growth 18%"}],
         "facts": [ds_fact(1, "Revenue", "18", unit="%", currency="", period="Q3FY25",
                           basis_value="consolidated", basis_source="column", scope_value="company",
                           scale="%", figure_kind="growth")]},
        {"id": 2, "sha256": SHA["b"], "isin": ISIN_A, "company_name": "Alpha Ltd", "symbol": "ALPHA",
         "known_at": "2025-04-20T10:00:00", "title": "Alpha Q4 FY25",
         "pages": [{"page": 1, "slide_heading": "Growth", "source": "reader", "text": "Revenue growth 20%"}],
         "facts": [ds_fact(1, "Revenue", "20", unit="%", currency="", period="Q4FY25",
                           period_start="2025-01-01", period_end="2025-03-31",
                           basis_value="consolidated", basis_source="column", scope_value="company",
                           scale="%", figure_kind="growth", fact_id=301)]},
    ])
    con = store.open_store(tmp_path / "side.db")
    try:
        store.ingest_deck_store(con, ds, approved_path=approved_csv)
        stored = store.query(con, "SELECT figure_kind, measure_allowed, unit_family, measure_id FROM labeled_fact")
        assert len(stored) == 2
        assert all(r["figure_kind"] == "growth" and r["measure_allowed"] == 0 for r in stored)
        assert all(r["unit_family"] == "percent" and not r["measure_id"] for r in stored)
        res = calc.delta(con, isin=ISIN_A, measure="Revenue", periods_arg=["Q3FY25", "Q4FY25"],
                         basis="consolidated", scope_kind="company")
        assert res["status"] in ("not_comparable", "not_in_presentations")
        assert res["status"] != "answered" and res.get("value") is None
    finally:
        con.close()


def test_replaced_by_supersession_stored_and_pit(tmp_path, approved_csv):
    ds = tmp_path / "sup_decks.db"
    write_deck_store(ds, [
        {"id": 1, "sha256": SHA["a"], "isin": ISIN_A, "company_name": "Alpha Ltd", "symbol": "ALPHA",
         "known_at": "2025-01-15T10:00:00", "title": "Alpha Q3 FY25 original", "replaced_by": SHA["c"],
         "pages": [{"page": 1, "slide_heading": "Financials", "source": "reader", "text": "Q3 original 100"}],
         "facts": [ds_fact(1, "Revenue", "100", period="Q3FY25", period_start="2024-10-01",
                           period_end="2024-12-31", basis_value="consolidated", basis_source="column",
                           scope_value="company")]},
        {"id": 2, "sha256": SHA["b"], "isin": ISIN_A, "company_name": "Alpha Ltd", "symbol": "ALPHA",
         "known_at": "2025-04-15T10:00:00", "title": "Alpha Q4 FY25",
         "pages": [{"page": 1, "slide_heading": "Financials", "source": "reader", "text": "Q4 110"}],
         "facts": [ds_fact(1, "Revenue", "110", period="Q4FY25", period_start="2025-01-01",
                           period_end="2025-03-31", basis_value="consolidated", basis_source="column",
                           scope_value="company", fact_id=202)]},
        {"id": 3, "sha256": SHA["c"], "isin": ISIN_A, "company_name": "Alpha Ltd", "symbol": "ALPHA",
         "known_at": "2025-06-01T10:00:00", "title": "Alpha Q3 FY25 revised",
         "pages": [{"page": 1, "slide_heading": "Financials", "source": "reader", "text": "Q3 revised 120"}],
         "facts": [ds_fact(1, "Revenue", "120", period="Q3FY25", period_start="2024-10-01",
                           period_end="2024-12-31", basis_value="consolidated", basis_source="column",
                           scope_value="company", fact_id=303)]},
    ])
    con = store.open_store(tmp_path / "side.db")
    try:
        store.ingest_deck_store(con, ds, approved_path=approved_csv)
        old_deck = store.query(con, "SELECT * FROM deck WHERE sha256=?", (SHA["a"],))[0]
        assert old_deck["replaced_by"] == SHA["c"]
        assert old_deck["replacement_filed_date"] == "2025-06-01T10:00:00"

        # Historical as_of before the replacement filing keeps the old deck visible.
        before = store.fetch_decks(con, isins=[ISIN_A], as_of="2025-05-01")
        assert {d["sha256"] for d in before} == {SHA["a"], SHA["b"]}
        facts_before = store.fetch_facts(con, isins=[ISIN_A], as_of="2025-05-01")
        assert any(r["sha256"] == SHA["a"] and r["amount_raw"] == "100" for r in facts_before)

        # After the replacement filed <= as_of the superseded deck is hidden (new deck included).
        after = store.fetch_decks(con, isins=[ISIN_A], as_of="2025-07-01")
        assert {d["sha256"] for d in after} == {SHA["b"], SHA["c"]}
        facts_after = store.fetch_facts(con, isins=[ISIN_A], as_of="2025-07-01")
        assert not any(r["sha256"] == SHA["a"] for r in facts_after)
        assert {r["sha256"] for r in facts_after} == {SHA["b"], SHA["c"]}

        # Downstream calculation follows the same PIT supersession.
        q = dict(isin=ISIN_A, measure="Revenue", periods_arg=["Q3FY25", "Q4FY25"],
                 basis="consolidated", scope_kind="company", nature="actual")
        hist = calc.delta(con, as_of="2025-05-01", **q)
        assert hist["status"] == "answered" and hist["value"] == 10
        current = calc.delta(con, as_of="2025-07-01", **q)
        assert current["status"] == "answered" and current["value"] == -10
        assert {i["deck_sha256"] for i in current["inputs"]} == {SHA["c"], SHA["b"]}
    finally:
        con.close()


def test_basis_match_overlay_only_empty_and_pit_at_as_of(tmp_path, approved_csv):
    ds = tmp_path / "bm_decks.db"
    write_deck_store(ds, [
        {"id": 1, "sha256": SHA["a"], "isin": ISIN_A, "company_name": "Alpha Ltd", "symbol": "ALPHA",
         "known_at": "2025-01-15T10:00:00", "title": "Alpha Q3 FY25",
         "pages": [{"page": 1, "slide_heading": "Financials", "source": "reader", "text": "Q3 revenue 100"}],
         "facts": [
             ds_fact(1, "Revenue", "100", period="Q3FY25", period_start="2024-10-01", period_end="2024-12-31",
                     basis_value=None, basis_source=None, scope_value="company", fact_id=101),
             ds_fact(1, "PAT", "10", period="Q3FY25", basis_value="standalone", basis_source="column",
                     scope_value="company", fact_id=102),
         ]},
        {"id": 2, "sha256": SHA["b"], "isin": ISIN_A, "company_name": "Alpha Ltd", "symbol": "ALPHA",
         "known_at": "2025-04-20T10:00:00", "title": "Alpha Q4 FY25",
         "pages": [{"page": 1, "slide_heading": "Financials", "source": "reader", "text": "Q4 revenue 120"}],
         "facts": [ds_fact(1, "Revenue", "120", period="Q4FY25", period_start="2025-01-01",
                           period_end="2025-03-31", basis_value=None, basis_source=None,
                           scope_value="company", fact_id=201)]},
    ])
    bm = tmp_path / "basis_match.db"
    write_basis_match(bm, [
        {"fact_id": 101, "sha256": SHA["a"], "page": 1, "basis_value": "consolidated",
         "basis_source": "matched to filing", "filing_date": "2025-05-15T10:00:00"},
        {"fact_id": 201, "sha256": SHA["b"], "page": 1, "basis_value": "consolidated",
         "basis_source": "matched to filing", "filing_date": "2025-05-15T10:00:00"},
        # explicit standalone basis must NOT be overridden
        {"fact_id": 102, "sha256": SHA["a"], "page": 1, "basis_value": "consolidated",
         "basis_source": "matched to filing", "filing_date": "2025-05-15T10:00:00"},
    ])
    con = store.open_store(tmp_path / "side.db")
    try:
        counts = store.ingest_deck_store(con, ds, basis_match_db=bm, approved_path=approved_csv)
        assert counts["basis_overlaid"] == 2
        rows = store.query(con, "SELECT metric_raw, basis, basis_source, basis_filing_date FROM labeled_fact "
                                "WHERE metric_raw='Revenue' ORDER BY period_end")
        assert rows == [
            {"metric_raw": "Revenue", "basis": "consolidated", "basis_source": "matched to filing",
             "basis_filing_date": "2025-05-15T10:00:00"},
            {"metric_raw": "Revenue", "basis": "consolidated", "basis_source": "matched to filing",
             "basis_filing_date": "2025-05-15T10:00:00"},
        ]
        pat = store.query(con, "SELECT basis, basis_source, basis_filing_date FROM labeled_fact "
                               "WHERE metric_raw='PAT'")[0]
        assert pat == {"basis": "standalone", "basis_source": "column", "basis_filing_date": None}

        q = dict(isin=ISIN_A, measure="Revenue", periods_arg=["Q3FY25", "Q4FY25"],
                 basis="consolidated", scope_kind="company", nature="actual")
        before = calc.delta(con, as_of="2025-05-01", **q)
        assert before["status"] == "not_comparable"
        assert before["reason"] in ("basis_missing", "missing_explicit_basis")
        after = calc.delta(con, as_of="2025-06-01", **q)
        assert after["status"] == "answered" and after["value"] == 20
        assert all(i["basis"] == "consolidated" and i["basis_source"] == "matched to filing"
                   and i["basis_filing_date"] == "2025-05-15T10:00:00" for i in after["inputs"])
    finally:
        con.close()


def test_ingest_deck_store_cli(tmp_path, approved_csv, capsys):
    ds = tmp_path / "cli_decks.db"
    write_deck_store(ds, [
        {"id": 1, "sha256": SHA["a"], "isin": ISIN_A, "company_name": "Alpha Ltd", "symbol": "ALPHA",
         "known_at": "2025-01-15T10:00:00", "title": "Alpha Q3 FY25",
         "pages": [{"page": 1, "slide_heading": "Financials", "source": "reader", "text": "Revenue 100"}],
         "facts": [ds_fact(1, "Revenue", "100", basis_value="consolidated", basis_source="column",
                           scope_value=None)]},
    ])
    side = tmp_path / "cli_side.db"
    rc = cli.main(["ingest-deck-store", "--db", str(side), "--deck-store", str(ds), "--max-decks", "1"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["decks"] == 1 and out["facts"] == 1 and out["pages"] == 1
    con = store.open_store(side)
    try:
        row = store.query(con, "SELECT scope_kind FROM labeled_fact")[0]
        assert row["scope_kind"] is None
    finally:
        con.close()


def test_real_deck_store_readonly_smoke(tmp_path, approved_csv):
    if not REAL_DECKS_DB.exists():
        pytest.skip("real trial decks.db not present")
    con = store.open_store(tmp_path / "real_smoke_side.db")
    try:
        counts = store.ingest_deck_store(con, REAL_DECKS_DB, max_decks=2, approved_path=approved_csv)
        assert counts["decks"] == 2 and counts["pages"] > 0 and counts["facts"] > 0
        selected = [r["sha256"] for r in store.query(con, "SELECT sha256 FROM deck ORDER BY sha256")]
        src = connect_ro(REAL_DECKS_DB, timeout_s=30)
        try:
            src_scope = dict(src.execute(
                f"SELECT scope_value, COUNT(*) FROM presentation_fact "
                f"WHERE deck_sha256 IN ({','.join('?' * len(selected))}) GROUP BY scope_value",
                selected).fetchall())
            sample_sha = selected[0]
            page_row = src.execute(
                "SELECT p.page, p.text FROM page p JOIN deck d ON d.id=p.deck_id "
                "WHERE d.sha256=? AND p.text IS NOT NULL ORDER BY p.page LIMIT 1", (sample_sha,)).fetchone()
            expected_text = zlib.decompress(page_row[1]).decode("utf-8", "replace") if page_row else ""
        finally:
            src.close()
        side_scope = {r["scope_kind"]: r["c"] for r in store.query(
            con, "SELECT scope_kind, COUNT(*) AS c FROM labeled_fact GROUP BY scope_kind")}
        assert side_scope.get("company", 0) == src_scope.get("company", 0)
        assert side_scope.get(None, 0) == src_scope.get(None, 0)
        leaks = store.query(
            con, "SELECT COUNT(*) c FROM labeled_fact WHERE period_source='deck_default' "
                 "OR basis_source='deck_default' OR scale_source='deck_default'")[0]["c"]
        assert leaks == 0
        if page_row:
            got = store.query(con, "SELECT text FROM page_text WHERE sha256=? AND page=?",
                              (sample_sha, page_row[0]))[0]["text"]
            assert got == expected_text
            token = next((w for w in expected_text.split() if len(w) >= 5 and w.isalpha()), "revenue")
            hits = store.search_page_text(con, [sample_sha], token, limit=3)
            assert hits, f"page_text_fts returned no hit for token {token!r}"
    finally:
        con.close()



def flat_row(sha, page, metric, amount, **kw):
    row = {
        "sha256": sha, "page": page, "slide_heading": "Financials", "read_source": "reader",
        "metric_raw": metric, "amount_raw": str(amount), "unit_raw": "Rs crore", "currency_raw": "INR",
        "period_raw": "Q3FY25", "period_type": "quarter", "period_start": "2024-10-01",
        "period_end": "2024-12-31", "period_source": "column", "ends_after_filing": 0,
        "basis": "consolidated", "basis_source": "column", "scope_kind": "company", "scope_name": "",
        "scope_source": "column", "nature": "actual", "nature_source": "row", "scale_value": "crore",
        "scale_source": "row", "qualifiers": "", "is_not_a_fact": 0, "is_doubtful": 0,
        "figure_kind": None, "basis_filing_date": None,
    }
    row.update(kw)
    return row


def flat_deck(sha, *, isin=ISIN_A, filed="2025-01-15", header="Alpha Deck", company="Alpha Ltd",
              symbol="ALPHA", replaced_by=None, replacement_filed_date=None):
    return {
        "sha256": sha, "isin": isin, "company_name": company, "symbol": symbol, "filed_date": filed,
        "deck_header": header, "replaced_by": replaced_by,
        "replacement_filed_date": replacement_filed_date,
    }


def flat_page(sha, page, text, heading="Financials", source="reader"):
    return {"sha256": sha, "page": page, "slide_heading": heading, "read_source": source, "text": text}


@pytest.fixture
def side_con(tmp_path, approved_csv):
    con = store.open_store(tmp_path / "packets_side.db")
    yield con, approved_csv
    con.close()


def test_basis_filing_timestamp_same_day_pit(tmp_path, side_con):
    con, approved_csv = side_con
    row = flat_row(SHA["a"], 1, "Revenue", "500", basis="consolidated",
                   basis_source="matched to filing", basis_filing_date="2025-05-10T22:00:00")
    store.ingest_rows(
        con, [row],
        decks=[flat_deck(SHA["a"], filed="2025-01-15", header="Alpha Same Day Basis")],
        pages=[flat_page(SHA["a"], 1, "Revenue 500 crore basis settled same day.")],
        approved_path=approved_csv,
    )
    stored = store.query(con, "SELECT basis_filing_date FROM labeled_fact WHERE metric_raw='Revenue'")[0]
    assert stored["basis_filing_date"] == "2025-05-10T22:00:00"

    # Date-only is end of day; timestamps are compared exactly.
    assert store.basis_known_by("2025-05-10T22:00:00", "2025-05-10T18:00:00") is False
    assert store.basis_known_by("2025-05-10T22:00:00", "2025-05-10T22:00:00") is True
    assert store.basis_known_by("2025-05-10T22:00:00", "2025-05-10") is True
    assert store.basis_known_by("2025-05-10", "2025-05-10T18:00:00") is False

    before = store.fetch_facts(con, isins=[ISIN_A], as_of="2025-05-10T18:00:00")[0]
    assert before["basis"] is None and before["basis_source"] is None and before["basis_filing_date"] is None
    exact = store.fetch_facts(con, isins=[ISIN_A], as_of="2025-05-10T22:00:00")[0]
    assert exact["basis"] == "consolidated" and exact["basis_source"] == "matched to filing"
    assert exact["basis_filing_date"] == "2025-05-10T22:00:00"
    date_only = store.fetch_facts(con, isins=[ISIN_A], as_of="2025-05-10")[0]
    assert date_only["basis"] == "consolidated"



def test_quarter_diff_future_deck_cutoff(tmp_path, side_con):
    con, approved_csv = side_con
    rows = [
        flat_row(SHA["a"], 1, "Revenue", "100", period_raw="Q3FY25"),
        flat_row(SHA["b"], 1, "Revenue", "120", period_raw="Q4FY25",
                 period_start="2025-01-01", period_end="2025-03-31"),
    ]
    decks = [
        flat_deck(SHA["a"], filed="2025-01-15", header="Alpha Past Deck"),
        flat_deck(SHA["b"], filed="2026-01-01", header="Alpha Future Deck"),
    ]
    pages = [flat_page(SHA["a"], 1, "Revenue Q3 100"), flat_page(SHA["b"], 1, "Revenue Q4 120")]
    store.ingest_rows(con, rows, decks=decks, pages=pages, approved_path=approved_csv)

    for deck_b in (SHA["b"], SHA["b"][:12]):
        res = calc.quarter_diff(con, isin=ISIN_A, deck_a=SHA["a"], deck_b=deck_b, measure="Revenue",
                                basis="consolidated", scope_kind="company", nature="actual",
                                as_of="2025-05-15")
        assert res["status"] == "not_in_presentations" and res["reason"] == "deck_not_found"
        assert SHA["b"] not in json.dumps(res)
    res_a_future = calc.quarter_diff(con, isin=ISIN_A, deck_a=SHA["b"], deck_b=SHA["a"], measure="Revenue",
                                     basis="consolidated", scope_kind="company", nature="actual",
                                     as_of="2025-05-15")
    assert res_a_future["status"] == "not_in_presentations" and res_a_future["reason"] == "deck_not_found"


def test_future_doubtful_deck_zero_pit_leak(tmp_path, side_con):
    con, approved_csv = side_con
    rows = [
        flat_row(SHA["a"], 1, "Revenue", "100", period_raw="Q3FY25"),
        flat_row(SHA["b"], 1, "Revenue", "110", period_raw="Q3FY25"),
        flat_row(SHA["c"], 1, "Revenue", "999", period_raw="Q4FY25",
                 period_start="2025-01-01", period_end="2025-03-31", is_doubtful=1),
        flat_row(SHA["c"], 2, "Depreciation", "50", period_raw="Q4FY25",
                 period_start="2025-01-01", period_end="2025-03-31"),
    ]
    decks = [
        flat_deck(SHA["a"], filed="2025-01-15", header="Past Deck A"),
        flat_deck(SHA["b"], filed="2025-04-20", header="Past Deck B"),
        flat_deck(SHA["c"], filed="2026-02-01", header="Future Doubtful Deck"),
    ]
    pages = [flat_page(SHA["a"], 1, "Revenue 100"), flat_page(SHA["b"], 1, "Revenue 110"),
             flat_page(SHA["c"], 1, "Future doubtful revenue 999"), flat_page(SHA["c"], 2, "Future depreciation 50")]
    store.ingest_rows(con, rows, decks=decks, pages=pages, approved_path=approved_csv)

    tr = calc.trend(con, isin=ISIN_A, measure="Revenue", periods_arg=["Q3FY25", "Q4FY25"],
                    basis="consolidated", scope_kind="company", nature="actual", as_of="2025-05-15")
    assert tr["status"] == "not_in_presentations" and tr["reason"] == "no_decks_filed_by_as_of"
    assert all(i.get("deck_sha256") != SHA["c"] for i in tr.get("inputs", []))
    assert all(d.get("sha256") != SHA["c"] for d in tr.get("searched_decks", []))
    assert SHA["c"] not in json.dumps(tr)

    blocked = calc.delta(con, isin=ISIN_A, measure="Depreciation", periods_arg=["Q3FY25", "Q4FY25"],
                         basis="consolidated", scope_kind="company", nature="actual", as_of="2025-05-15")
    assert blocked["status"] == "not_comparable" and blocked["reason"] == "measure_near_not_comparable"
    assert blocked["inputs"] == []
    assert SHA["c"] not in json.dumps(blocked)


def test_figure_kind_percent_allows_approved_margin_blocks_revenue(tmp_path, approved_csv):
    ds = tmp_path / "pct_decks.db"
    write_deck_store(ds, [
        {"id": 1, "sha256": SHA["a"], "isin": ISIN_A, "company_name": "Alpha Ltd", "symbol": "ALPHA",
         "known_at": "2025-01-15T10:00:00", "title": "Alpha Q3 FY25",
         "pages": [{"page": 1, "slide_heading": "Margins", "source": "reader", "text": "Margins page"}],
         "facts": [
             ds_fact(1, "EBITDA Margin", "18", unit="%", currency="", period="Q3FY25",
                     basis_value="consolidated", basis_source="column", scope_value="company",
                     scale="%", figure_kind="percent", fact_id=401),
             ds_fact(1, "Revenue", "15", unit="%", currency="", period="Q3FY25",
                     basis_value="consolidated", basis_source="column", scope_value="company",
                     scale="%", figure_kind="percent", fact_id=402),
         ]},
        {"id": 2, "sha256": SHA["b"], "isin": ISIN_A, "company_name": "Alpha Ltd", "symbol": "ALPHA",
         "known_at": "2025-04-20T10:00:00", "title": "Alpha Q4 FY25",
         "pages": [{"page": 1, "slide_heading": "Margins", "source": "reader", "text": "Margins page Q4"}],
         "facts": [
             ds_fact(1, "EBITDA Margin", "20", unit="%", currency="", period="Q4FY25",
                     period_start="2025-01-01", period_end="2025-03-31", basis_value="consolidated",
                     basis_source="column", scope_value="company", scale="%", figure_kind="percent",
                     fact_id=403),
             ds_fact(1, "Revenue", "20", unit="%", currency="", period="Q4FY25",
                     period_start="2025-01-01", period_end="2025-03-31", basis_value="consolidated",
                     basis_source="column", scope_value="company", scale="%", figure_kind="percent",
                     fact_id=404),
         ]},
    ])
    con = store.open_store(tmp_path / "pct_side.db")
    try:
        store.ingest_deck_store(con, ds, approved_path=approved_csv)
        rows = store.query(con, "SELECT metric_raw, figure_kind, measure_allowed, measure_id, unit_family "
                                "FROM labeled_fact ORDER BY metric_raw, period_end")
        margins = [r for r in rows if r["metric_raw"] == "EBITDA Margin"]
        assert len(margins) == 2
        assert all(r["figure_kind"] == "percent" and r["measure_allowed"] == 1
                   and r["measure_id"] == "ebitda_margin" and r["unit_family"] == "percent" for r in margins)
        revenues = [r for r in rows if r["metric_raw"] == "Revenue"]
        assert len(revenues) == 2
        assert all(r["figure_kind"] == "percent" and r["measure_allowed"] == 0
                   and not r["measure_id"] and r["unit_family"] == "percent" for r in revenues)

        margin = calc.delta(con, isin=ISIN_A, measure="EBITDA Margin", periods_arg=["Q3FY25", "Q4FY25"],
                            basis="consolidated", scope_kind="company", nature="actual")
        assert margin["status"] == "answered" and margin["value"] == Decimal("2") and margin["unit"] == "pp"
        revenue = calc.delta(con, isin=ISIN_A, measure="Revenue", periods_arg=["Q3FY25", "Q4FY25"],
                             basis="consolidated", scope_kind="company", nature="actual")
        assert revenue["status"] != "answered" and revenue.get("value") is None
    finally:
        con.close()


def test_ingest_deck_store_uses_presentation_fact_all_for_historical_pit(tmp_path, side_con):
    from reality_engine.scripts import deck_store
    scon, approved_csv = side_con
    ddb = tmp_path / "decks.db"
    dcon = sqlite3.connect(ddb)
    dcon.executescript(deck_store.SCHEMA)
    dcon.executescript(deck_store.INDEXES)
    dcon.execute(
        "INSERT INTO deck(id, sha256, isin, company_name, symbol, exchange, sector, known_at, quarter, quarter_source, quarter_certain, group_id, duplicate, kind, title, pages, fact_lo, fact_hi, page_lo, page_hi) "
        "VALUES (1, ?, ?, 'Alpha Ltd', 'ALPHA', 'BSE', 'Tech', '2026-05-10T10:00:00', 'Q4FY26', 'title', 'yes', 'G1', 'no', 'results', 'Orig Q4 FY26', 1, 1, 1, 1, 1)",
        (SHA["a"], ISIN_A),
    )
    dcon.execute("INSERT INTO page(id, deck_id, page, source, heading, slide_heading, text) VALUES(1, 1, 1, 'reader', 'H', 'SH', ?)",
                 (zlib.compress(b"Revenue 1,000"),))
    dcon.execute(
        "INSERT INTO fact(id, deck_id, page, metric, amount, unit, currency, period, period_type, period_end, basis_value, basis_source, scope_value, nature, check_result, figure_seen, reader_status) "
        "VALUES(1, 1, 1, 'Revenue', '1,000', 'INR Cr', 'INR', 'Q4FY26', 'quarter', '2026-03-31', 'consolidated', 'row', 'company', 'actual', 'passed', 'text', 'printed')"
    )
    # Mark SHA['a'] replaced at 2026-05-15T10:00:00 by unread replacement SHA['b']
    dcon.execute("INSERT INTO replaced_by VALUES (?, ?, '2026-05-15T10:00:00', 'revised')", (SHA["a"], SHA["b"]))
    dcon.commit()
    dcon.close()

    store.ingest_deck_store(scon, ddb, approved_path=approved_csv)
    # Before replacement live_until (2026-05-12): original fact MUST survive via presentation_fact_all!
    before = store.fetch_facts(scon, isins=[ISIN_A], as_of="2026-05-12")
    assert len(before) == 1 and before[0]["amount_raw"] == "1,000"
    # At/after replacement live_until (2026-05-15T12:00:00): original MUST be hidden even though replacement is absent!
    after = store.fetch_facts(scon, isins=[ISIN_A], as_of="2026-05-15T12:00:00")
    assert after == []


