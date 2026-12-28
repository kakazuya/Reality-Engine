"""Astra re-review #2 blockers: intra-leg qualifier consistency (incl. margin_pct),
raw qualifier comparison (no meaningful-token stripping), sub-1e-12 interval precision.
"""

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
            "'results', 'T', 1, 1, 1, 1, 1)",
            (did, sha, isin, name, sym, f"G{did}"),
        )
        con.execute(
            "INSERT INTO page(id, deck_id, page, source, heading, slide_heading, text) VALUES(?,?,?,?,?,?,?)",
            (did, did, 1, "reader", "Financial Highlights", "Financial Highlights", zlib.compress(b"EBITDA Revenue 1375 5500 2000 10000")),
        )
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


# 1. Intra-leg contradictions refuse in margin_delta AND margin_pct
def test_b1_intra_leg_qualifier_mismatch_margin_delta(db):
    r = _calc(db, "margin_delta", _legs(num_a_q="USA", den_a_q="China", num_b_q="USA", den_b_q="China"),
              as_of="2026-05-15")
    assert r["comparable"] is False and r["max_confidence"] in ("cautious", "refused")
    assert any("intra_leg_qualifier_mismatch" in c for c in r["checks_failed"])


def test_b1_intra_leg_mismatch_margin_pct(db):
    r = _calc(db, "margin_pct", [
        _man(metric="EBITDA", amount="1,375", qualifiers="USA"),
        _man(metric="Revenue from Operations", amount="5,500", qualifiers="China"),
    ], as_of="2026-05-15")
    assert r["comparable"] is False and r["max_confidence"] in ("cautious", "refused")
    assert any("intra_leg_qualifier_mismatch" in c for c in r["checks_failed"])


def test_b1_intra_leg_exclusion_mismatch(db):
    r = _calc(db, "margin_delta", _legs(num_a_q="excluding excise", den_a_q="ex-GST"), as_of="2026-05-15")
    assert r["comparable"] is False
    assert any("intra_leg_qualifier_mismatch" in c for c in r["checks_failed"])


# 2. Raw qualifier comparison: nothing meaningful is stripped
@pytest.mark.parametrize("qa,qb", [
    ("Plant 1", "Plant 2"),
    ("Q1 FY26", "Q4 FY26"),
    ("USD", "INR"),
    ("standalone", "consolidated"),
])
def test_b2_differing_qualifiers_refuse(db, qa, qb):
    r = _calc(db, "margin_delta", _legs(den_a_q=qa, den_b_q=qb), as_of="2026-05-15")
    assert r["comparable"] is False and r["max_confidence"] in ("cautious", "refused")
    assert any("qualifier_mismatch" in c for c in r["checks_failed"])


def test_b2_identical_qualifiers_still_compute(db):
    r = _calc(db, "margin_delta", _legs(den_a_q="Plant 1", den_b_q="Plant 1"), as_of="2026-05-15")
    assert r["comparable"] is True


# 3. Sub-1e-12 interval precision never collapses
def test_b3_tiny_interval_exact_fallback(db):
    r = _calc(db, "delta", [
        _man(metric="Production", amount="0.0000000000001-0.0000000000002", unit="MT", currency=""),
        _man(metric="Production", amount="0", unit="MT", currency=""),
    ], as_of="2026-05-15")
    assert r["comparable"] is True
    assert r["result_range"][0] == pytest.approx(-2e-13, rel=1e-9)
    assert r["result_range"][1] == pytest.approx(-1e-13, rel=1e-9)
    assert r["result_range"][0] != r["result_range"][1] != 0.0
    assert r["result_range_str"] != "0 to 0"
    assert "-0 to" not in r["result_range_str"]
