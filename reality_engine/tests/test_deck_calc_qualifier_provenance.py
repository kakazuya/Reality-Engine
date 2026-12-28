"""Stored qualifier contradictions refuse; raw qualifier differences are reported plainly."""

from __future__ import annotations

from pathlib import Path
import sqlite3
import zlib

import pytest

from reality_engine.scripts import deck_ask as da
from reality_engine.scripts import deck_store

SHA_A = "a" * 64
SHA_B = "b" * 64


def _calc(db, op, inputs, **kw):
    args = {"op": op, "inputs": inputs}
    args.update(kw)
    return da.dispatch("calculate", args, db=str(db))


@pytest.fixture()
def db(tmp_path):
    path = tmp_path / "decks.db"
    con = sqlite3.connect(path)
    con.executescript(deck_store.SCHEMA)
    con.executescript(deck_store.INDEXES)
    cols = {r[1] for r in con.execute("PRAGMA table_info(fact)")}
    if "figure_seen" not in cols:
        con.execute("ALTER TABLE fact ADD COLUMN figure_seen TEXT")
    for did, sha, isin, name, sym in (
        (1, SHA_A, "INE111A01011", "Alpha Turbines Ltd", "ALPHATURB"),
        (2, SHA_B, "INE222B01022", "Beta Cements Ltd", "BETACEM"),
    ):
        con.execute(
            "INSERT INTO deck(id, sha256, isin, company_name, symbol, exchange, sector, known_at, quarter, "
            "quarter_source, quarter_certain, group_id, duplicate, kind, title, pages, fact_lo, fact_hi, page_lo, page_hi) "
            "VALUES (?, ?, ?, ?, ?, 'BSE', 'X', '2026-05-15T18:00:00', 'Q4FY26', 'title', 'yes', ?, 'no', "
            "'results', 'T', 1, 1, 99, 1, 1)",
            (did, sha, isin, name, sym, f"G{did}"),
        )
        con.execute(
            "INSERT INTO page(id, deck_id, page, source, heading, slide_heading, text) VALUES(?,?,?,?,?,?,?)",
            (did, did, 1, "reader", "Financial Highlights", "Financial Highlights", zlib.compress(b"EBITDA Revenue 1375 5500 2000 10000")),
        )

    def fact(fid, did, metric, amount, qualifiers):
        con.execute(
            "INSERT INTO fact(id, deck_id, page, metric, amount, unit, currency, period, period_type, period_end, "
            "basis_value, basis_source, scope_value, nature, reader_status, check_result, figure_seen, qualifiers) "
            "VALUES (?, ?, 1, ?, ?, 'INR Mn', 'INR', 'Q4 FY26', 'quarter', '2026-03-31', 'consolidated', 'row', "
            "'company', 'actual', 'printed', 'passed', 'text', ?)",
            (fid, did, metric, amount, qualifiers),
        )

    fact(1, 1, "EBITDA", "1,375", "scale from page heading")
    fact(2, 1, "Revenue from Operations", "5,500", None)
    fact(5, 2, "EBITDA", "2,000", "scale from table header")
    fact(6, 2, "Revenue from Operations", "10,000", "unaudited; scale from page heading")
    fact(7, 2, "EBITDA", "2,000", "footnote (2)")
    con.commit()
    con.close()
    return path


def _man(**kw):
    base = {
        "deck_sha256": SHA_A, "page": 1, "period": "Q4 FY26", "period_type": "quarter",
        "period_start": "2026-01-01", "period_end": "2026-03-31", "basis": "consolidated",
        "scope": "company", "unit": "INR Mn", "currency": "INR",
    }
    base.update(kw)
    return base


def _legs(num_a_q=None, den_a_q=None, num_b_q=None, den_b_q=None):
    return [
        _man(metric="EBITDA", amount="1,375", qualifiers=num_a_q),
        _man(metric="Revenue from Operations", amount="5,500", qualifiers=den_a_q),
        _man(metric="EBITDA", amount="2,000", deck_sha256=SHA_B, qualifiers=num_b_q),
        _man(metric="Revenue from Operations", amount="10,000", deck_sha256=SHA_B, qualifiers=den_b_q),
    ]


def test_provenance_only_differences_stay_sure(db):
    r = _calc(db, "margin_delta", [{"fact_id": 1}, {"fact_id": 2}, {"fact_id": 5}, {"fact_id": 6}],
              as_of="2026-05-15")
    assert r["comparable"] is True and r["max_confidence"] == "cautious"
    assert r["value"] == pytest.approx(5.0)


def test_footnote_opaque_computes_cautious(db):
    r = _calc(db, "margin_delta", [{"fact_id": 1}, {"fact_id": 2}, {"fact_id": 7}, {"fact_id": 6}],
              as_of="2026-05-15")
    assert r["comparable"] is True and r["max_confidence"] == "cautious"
    assert any("footnote (2)" in d for d in r["differences"])


def test_footnote_margin_pct_cautious(db):
    r = _calc(db, "margin_pct", [
        _man(metric="EBITDA", amount="1,375", qualifiers="footnote (1)"),
        _man(metric="Revenue from Operations", amount="5,500", qualifiers="scale from page heading"),
    ], as_of="2026-05-15")
    assert r["comparable"] is True and r["max_confidence"] == "cautious"
    assert any("footnote (1)" in d for d in r["differences"])
    assert "footnote_qualifier_present" not in r["not_proven"]


@pytest.mark.parametrize("qa,qb", [
    ("Plant 1", "Plant 2"),
    ("Q1 FY26", "Q4 FY26"),
    ("USD", "INR"),
    ("standalone", "consolidated"),
    ("USA", "China"),
    ("excluding excise", "ex-GST"),
    ("scale from page heading; USA", "scale from table header; China"),
    ("unit from table header; Plant 1", "Plant 2"),
])
def test_semantic_traps_still_refuse(db, qa, qb):
    r = _calc(db, "margin_delta", _legs(den_a_q=qa, den_b_q=qb), as_of="2026-05-15")
    assert r["comparable"] is False and r["max_confidence"] in ("cautious", "refused")
    assert any("qualifier_mismatch" in c or "exclusion_mismatch" in c or "modifier_mismatch" in c
               for c in r["checks_failed"])


def test_intra_leg_trap_still_refuses(db):
    r = _calc(db, "margin_delta", _legs(num_a_q="USA", den_a_q="China"), as_of="2026-05-15")
    assert r["comparable"] is False
    assert any("intra_leg_qualifier_mismatch" in c for c in r["checks_failed"])


def test_substantive_footnote_clause_not_stripped(db):
    r = _calc(db, "margin_delta", _legs(den_a_q="*After elimination of inter company transactions"),
              as_of="2026-05-15")
    assert "allow_sure" not in r and r["max_confidence"] == "cautious"
    assert any("After elimination" in d for d in r["differences"])
