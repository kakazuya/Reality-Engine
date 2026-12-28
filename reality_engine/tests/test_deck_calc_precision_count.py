"""Commit 3: full-precision readable scaling + general count-unit normalization.

A non-zero result is never shown as 0.0 (money-per-unit values rescale to a readable
unit, e.g. INR per MT instead of INR Cr per MT); exact zero stays 0.0. Count units are
normalized morphologically (possessive/plural abbreviations like PSC's/PSCs, ATM's/ATMs,
SKU's/SKUs, centres/centers) with no hardcoded nouns, and ISO currencies with `'s`
(USD's, XCG's, INR's) are still rejected as custom count units.
"""

from __future__ import annotations

from pathlib import Path
import sqlite3
import zlib

import pytest

from reality_engine.scripts import deck_ask as da
from reality_engine.scripts import deck_store

SHA = "a" * 64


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
    con.execute(
        "INSERT INTO deck(id, sha256, isin, company_name, symbol, exchange, sector, known_at, quarter, "
        "quarter_source, quarter_certain, group_id, duplicate, kind, title, pages, fact_lo, fact_hi, page_lo, page_hi) "
        "VALUES (1, ?, 'INE481G01011', 'UltraTech Cement Ltd', 'ULTRACEMCO', 'BSE', 'Cement', "
        "'2025-04-28T10:00:00', 'Q4FY25', 'title', 'yes', 'G1', 'no', 'results', 'Q4 FY25', 1, 1, 1, 1, 1)",
        (SHA,),
    )
    txt = "EBITDA per MT 1270 965 305 PSC 5762 6607 ATM SKU labs stores centres centers"
    con.execute(
        "INSERT INTO page(id, deck_id, page, source, heading, slide_heading, text) VALUES(1,1,1,'reader','Financial Highlights','Financial Highlights',?)",
        (zlib.compress(txt.encode()),),
    )
    con.commit()
    con.close()
    return path


@pytest.fixture()
def db(tmp_path):
    return _make_db(tmp_path / "decks.db")


def _in(**kw):
    base = {
        "deck_sha256": SHA, "page": 1, "period": "FY25", "period_type": "year",
        "period_start": "2024-04-01", "period_end": "2025-03-31", "basis": "consolidated",
        "scope": "company",
    }
    base.update(kw)
    return base


# --- scaling positives/guards ---

def test_scaling_money_per_unit_never_zero_readable_unit(db):
    r = _calc(db, "delta", [
        _in(metric="Domestic operating EBITDA/Mt", amount="1,270", unit="₹/Mt", currency="INR"),
        _in(metric="Domestic operating EBITDA/Mt", amount="965", unit="₹/Mt", currency="INR"),
    ], as_of="2025-04-28")
    assert r["comparable"] is True
    assert r["value"] == pytest.approx(-305.0)
    assert r["value"] != 0.0
    assert r["unit"] == "INR per MT"
    assert "INR per MT" in r["formula"]


def test_scaling_tiny_pct_change_preserved(db):
    r = _calc(db, "pct_change", [
        _in(metric="Revenue", amount="100", unit="INR Mn", currency="INR", period="FY24",
            period_start="2023-04-01", period_end="2024-03-31"),
        _in(metric="Revenue", amount="100.00001", unit="INR Mn", currency="INR"),
    ], as_of="2025-04-28")
    assert r["comparable"] is True and r["value"] != 0.0
    assert r["value"] == pytest.approx(0.00001, rel=1e-3)


def test_scaling_true_zero_stays_zero(db):
    r = _calc(db, "delta", [
        _in(metric="EBITDA/Mt", amount="965", unit="₹/Mt", currency="INR"),
        _in(metric="EBITDA/Mt", amount="965", unit="₹/Mt", currency="INR"),
    ], as_of="2025-04-28")
    assert r["comparable"] is True and r["value"] == 0.0


# --- general count-unit positives ---

@pytest.mark.parametrize("ua,ub", [
    ("PSC's", "PSCs"),
    ("ATM's", "ATMs"),
    ("SKU's", "SKUs"),
    ("centres", "centers"),
    ("labs", "lab"),
])
def test_count_unit_morphology_comparable(db, ua, ub):
    r = _calc(db, "delta", [
        _in(metric="Fleet", amount="100", unit=ua, currency=""),
        _in(metric="Fleet", amount="40", unit=ub, currency=""),
    ], as_of="2025-04-28")
    assert r["comparable"] is True and r["value"] == pytest.approx(-60.0)


def test_count_unit_metric_derived_psc_blank_units(db):
    r = _calc(db, "delta", [
        _in(metric="No. of PSCs", amount="5,762", unit="", currency="", period="FY24",
            period_start="2023-04-01", period_end="2024-03-31"),
        _in(metric="No. of PSCs", amount="6,607", unit="", currency=""),
    ], as_of="2025-04-28")
    assert r["comparable"] is True and r["value"] == pytest.approx(845.0)
    assert "unit_inferred_from_metric" in r["not_proven"] and r["max_confidence"] in ("cautious", "refused")


# --- refusal traps ---

_TRAPS = [
    ({"metric": "Fleet", "amount": "100", "unit": "PSC's", "currency": ""},
     {"metric": "Fleet", "amount": "40", "unit": "labs", "currency": ""}),
    ({"metric": "Inventory", "amount": "100", "unit": "SKUs", "currency": ""},
     {"metric": "Inventory", "amount": "40", "unit": "stores", "currency": ""}),
    ({"metric": "Fleet", "amount": "100", "unit": "PSC's", "currency": ""},
     {"metric": "Fleet", "amount": "40", "unit": "INR Cr", "currency": "INR"}),
    ({"metric": "Cash", "amount": "100", "unit": "USD's", "currency": ""},
     {"metric": "Cash", "amount": "40", "unit": "USD's", "currency": ""}),
    ({"metric": "Cash", "amount": "100", "unit": "XCG's", "currency": ""},
     {"metric": "Cash", "amount": "40", "unit": "XCG's", "currency": ""}),
    ({"metric": "Cash", "amount": "100", "unit": "INR's", "currency": ""},
     {"metric": "Cash", "amount": "40", "unit": "INR's", "currency": ""}),
    ({"metric": "EBITDA/Mt", "amount": "1,270", "unit": "₹/Mt", "currency": "INR"},
     {"metric": "EBITDA/Mt", "amount": "965", "unit": "$/Mt", "currency": "USD"}),
    ({"metric": "Cost", "amount": "100", "unit": "INR Cr/MT", "currency": "INR"},
     {"metric": "Cost", "amount": "40", "unit": "Rs/coach", "currency": "INR"}),
    ({"metric": "No. of PSCs", "amount": "100", "unit": "", "currency": ""},
     {"metric": "Labs", "amount": "40", "unit": "", "currency": ""}),
    ({"metric": "Fleet", "amount": "100", "unit": "USDs", "currency": ""},
     {"metric": "Fleet", "amount": "40", "unit": "USDs", "currency": ""}),
]


@pytest.mark.parametrize("a,b", _TRAPS)
def test_traps_still_refuse(db, a, b):
    r = _calc(db, "delta", [_in(**a), _in(**b)], as_of="2025-04-28")
    assert r["comparable"] is False and r["refused"] is True and r["max_confidence"] in ("cautious", "refused")
