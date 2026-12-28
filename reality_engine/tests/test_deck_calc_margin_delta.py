"""Commit 4: two-leg `margin_delta` — (a_num/a_den*100) - (b_num/b_den*100) in percentage points.

Every answer is cautious with both legs explicit. Cross-leg basis/period-type/denominator/numerator contradictions,
zero/negative denominators, intra-leg currency mismatch and segment-vs-company scope refuse.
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


def _make_db(path: Path) -> Path:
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
        txt = "EBITDA Revenue PAT 1375 5500 1000 5000 2000 10000"
        con.execute(
            "INSERT INTO page(id, deck_id, page, source, heading, slide_heading, text) VALUES(?,?,?,?,?,?,?)",
            (did, did, 1, "reader", "Financial Highlights", "Financial Highlights", zlib.compress(txt.encode())),
        )

    def fact(fid, did, metric, amount, period, ptype, pend):
        con.execute(
            "INSERT INTO fact(id, deck_id, page, metric, amount, unit, currency, period, period_type, period_end, "
            "basis_value, basis_source, scope_value, nature, reader_status, check_result, figure_seen) "
            "VALUES (?, ?, 1, ?, ?, 'INR Mn', 'INR', ?, ?, ?, 'consolidated', 'row', 'company', 'actual', "
            "'printed', 'passed', 'text')",
            (fid, did, metric, amount, period, ptype, pend),
        )

    # Alpha: Q4FY26 margin 25% (1375/5500), Q1FY26 margin 20% (1000/5000)
    fact(1, 1, "EBITDA", "1,375", "Q4 FY26", "quarter", "2026-03-31")
    fact(2, 1, "Revenue from Operations", "5,500", "Q4 FY26", "quarter", "2026-03-31")
    fact(3, 1, "EBITDA", "1,000", "Q1 FY26", "quarter", "2025-06-30")
    fact(4, 1, "Revenue from Operations", "5,000", "Q1 FY26", "quarter", "2025-06-30")
    # Beta: Q4FY26 margin 20% (2000/10000)
    fact(5, 2, "EBITDA", "2,000", "Q4 FY26", "quarter", "2026-03-31")
    fact(6, 2, "Revenue from Operations", "10,000", "Q4 FY26", "quarter", "2026-03-31")
    con.commit()
    con.close()
    return path


@pytest.fixture()
def db(tmp_path):
    return _make_db(tmp_path / "decks.db")


def _man(**kw):
    base = {
        "deck_sha256": SHA_A, "page": 1, "period": "Q4 FY26", "period_type": "quarter",
        "period_end": "2026-03-31", "basis": "consolidated", "scope": "company",
        "unit": "INR Mn", "currency": "INR",
    }
    base.update(kw)
    return base


def test_both_legs_sure_same_company_two_periods(db):
    r = _calc(db, "margin_delta", [{"fact_id": 1}, {"fact_id": 2}, {"fact_id": 3}, {"fact_id": 4}],
              as_of="2026-05-15")
    assert r["comparable"] is True and r["max_confidence"] == "cautious"
    assert r["value"] == pytest.approx(5.0) and r["unit"] == "percentage points"
    assert r["leg_a"]["margin_pct"] == pytest.approx(25.0)
    assert r["leg_b"]["margin_pct"] == pytest.approx(20.0)
    assert "allow_sure" not in r["leg_a"] and "allow_sure" not in r["leg_b"]


def test_both_legs_sure_two_companies_same_period(db):
    r = _calc(db, "margin_delta", [{"fact_id": 1}, {"fact_id": 2}, {"fact_id": 5}, {"fact_id": 6}],
              as_of="2026-05-15")
    assert r["comparable"] is True and r["max_confidence"] == "cautious"
    assert r["value"] == pytest.approx(5.0)


def test_one_leg_cautious_manual(db):
    r = _calc(db, "margin_delta", [
        _man(metric="EBITDA", amount="1,375"), _man(metric="Revenue from Operations", amount="5,500"),
        {"fact_id": 3}, {"fact_id": 4},
    ], as_of="2026-05-15")
    assert r["comparable"] is True and r["max_confidence"] == "cautious"
    assert "allow_sure" not in r
    assert "allow_sure" not in r["leg_a"] and "allow_sure" not in r["leg_b"]
    assert r["value"] == pytest.approx(5.0)


def test_operating_denominator_label_difference_cautious(db):
    r = _calc(db, "margin_delta", [
        _man(metric="EBITDA", amount="1,375"), _man(metric="Revenue", amount="5,500"),
        _man(metric="EBITDA", amount="1,000"), _man(metric="Revenue from Operations", amount="5,000"),
    ], as_of="2026-05-15")
    assert r["comparable"] is True and r["max_confidence"] in ("cautious", "refused")
    assert any(n.startswith("measure_labels_differ_unproven") for n in r["not_proven"])


def _leg_a():
    return [_man(metric="EBITDA", amount="1,375"), _man(metric="Revenue from Operations", amount="5,500")]


def _leg_b(**over):
    base = {"metric": "EBITDA", "amount": "1,000"}
    base.update(over.get("num", {}))
    num = _man(**base)
    base2 = {"metric": "Revenue from Operations", "amount": "5,000"}
    base2.update(over.get("den", {}))
    den = _man(**base2)
    return [num, den]


_TRAPS = [
    _leg_b(num={"basis": "standalone"}, den={"basis": "standalone"}),
    _leg_b(num={"basis": None}, den={"basis": None}),
    _leg_b(num={"deck_sha256": SHA_B, "period": "FY26", "period_type": "year", "period_end": "2026-03-31"},
           den={"deck_sha256": SHA_B, "period": "FY26", "period_type": "year", "period_end": "2026-03-31"}),
    _leg_b(num={"deck_sha256": SHA_B, "period": "Q1 FY26", "period_end": "2025-06-30"},
           den={"deck_sha256": SHA_B, "period": "Q1 FY26", "period_end": "2025-06-30"}),
    _leg_b(den={"metric": "Total Income"}),
    _leg_b(num={"metric": "PAT"}),
    _leg_b(num={"nature": "adjusted", "qualifiers": "excluding one-off items"}),
    _leg_b(den={"amount": "0"}),
    _leg_b(den={"amount": "-500"}),
    _leg_b(num={"currency": "USD", "unit": "USD Mn"}),
    _leg_b(num={"scope": "segment", "scope_name": "Chemicals"}, den={"scope": "segment", "scope_name": "Chemicals"}),
    _leg_b(num={"metric": "Revenue from Operations"}, den={"metric": "Revenue from Operations"}),
    _leg_b(den={"amount": "4,500-5,500"}),
]


@pytest.mark.parametrize("leg_b", _TRAPS)
def test_traps_still_refuse(db, leg_b):
    r = _calc(db, "margin_delta", [*_leg_a(), *leg_b], as_of="2026-05-15")
    assert r["comparable"] is False and r["refused"] is True and r["max_confidence"] in ("cautious", "refused")
