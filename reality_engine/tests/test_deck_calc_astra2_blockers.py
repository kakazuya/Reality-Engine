"""Astra re-review blockers on 2ba0a3b17: approximate inputs, qualifier/exclusion
mismatches, slide-proven global denials, bound-vs-interval thresholds, interval precision.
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
    # a target is proved by its own words (refusals_p4): give a hand-made target row the column name a slide carries
    if op.startswith("guidance_") and inputs and isinstance(inputs[0], dict) and inputs[0].get("nature") == "guidance":
        said = str(inputs[0].get("evidence") or "")
        inputs = [{**inputs[0], "evidence": (said + "; " if said else "") + "column 'Guidance'"}, *inputs[1:]]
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
            "'results', 'T', 2, 1, 99, 1, 2)",
            (did, sha, isin, name, sym, f"G{did}"),
        )
    txt1 = "EBITDA Revenue 1375 5500 Actual FY25 Target FY25 Waste 1.64 1.71 2000 700 720"
    txt2 = ("Initial Target vs Revised Target\nFY25 Waste per occupied bed\n"
            "Initial Target 1.64 Revised Target 1.71")
    for pid, did, pg, hd, txt in (
        (1, 1, 1, "Actual vs Target", txt1),
        (2, 1, 2, "Waste", txt2),
        (3, 2, 1, "Performance", txt1),
    ):
        con.execute(
            "INSERT INTO page(id, deck_id, page, source, heading, slide_heading, text) VALUES(?,?,?,?,?,?,?)",
            (pid, did, pg, "reader", hd, hd, zlib.compress(txt.encode())),
        )
        con.execute("INSERT INTO page_fts(rowid, body) VALUES(?, ?)", (pid, txt))

    def fact(fid, did, pg, metric, amount, unit, currency, period, ptype, pend, nature="actual"):
        con.execute(
            "INSERT INTO fact(id, deck_id, page, metric, amount, unit, currency, period, period_type, period_end, "
            "basis_value, basis_source, scope_value, nature, reader_status, check_result, figure_seen) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'consolidated', 'row', 'company', ?, 'printed', 'passed', 'text')",
            (fid, did, pg, metric, amount, unit, currency, period, ptype, pend, nature),
        )

    fact(1, 1, 1, "EBITDA", "1,375", "INR Mn", "INR", "Q4 FY26", "quarter", "2026-03-31")
    fact(2, 1, 1, "Revenue from Operations", "5,500", "INR Mn", "INR", "Q4 FY26", "quarter", "2026-03-31")
    fact(5, 2, 1, "EBITDA", "~2,000", "INR Mn", "INR", "Q4 FY26", "quarter", "2026-03-31")
    fact(6, 2, 1, "Revenue from Operations", "10,000", "INR Mn", "INR", "Q4 FY26", "quarter", "2026-03-31")
    fact(50, 1, 1, "Waste per occupied bed – target", "1.64", "KG", "", "FY25", "year", "2025-03-31", nature="guidance")
    fact(51, 1, 2, "Waste per occupied bed – target", "1.64", "KG", "", "FY25", "year", "2025-03-31", nature="guidance")
    con.commit()
    con.close()
    return path


@pytest.fixture()
def db(tmp_path):
    return _make_db(tmp_path / "decks.db")


def _man(**kw):
    base = {
        "deck_sha256": SHA_A, "page": 1, "period": "Q4 FY26", "period_type": "quarter",
        "period_start": "2026-01-01", "period_end": "2026-03-31", "basis": "consolidated",
        "scope": "company", "unit": "INR Mn", "currency": "INR",
    }
    base.update(kw)
    return base


# 1. Approximate inputs are never sure
def test_b1_approx_margin_delta_fact(db):
    r = _calc(db, "margin_delta", [{"fact_id": 1}, {"fact_id": 2}, {"fact_id": 5}, {"fact_id": 6}],
              as_of="2026-05-15")
    assert r["comparable"] is True and r["max_confidence"] in ("cautious", "refused")
    assert "approximate_input" in r["not_proven"]


@pytest.mark.parametrize("op,a,b", [
    ("delta", "~2000", "2100"),
    ("pct_change", "~100", "110"),
])
def test_b1_approx_manual_delta_pct(db, op, a, b):
    r = _calc(db, op, [_man(metric="Revenue", amount=a), _man(metric="Revenue", amount=b)], as_of="2026-05-15")
    assert r["comparable"] is True and r["max_confidence"] in ("cautious", "refused")
    assert "approximate_input" in r["not_proven"]


def test_b1_approx_guidance(db):
    r = _calc(db, "guidance_vs_actual", [
        _man(metric="Revenue", amount="~700", nature="guidance"),
        _man(metric="Revenue", amount="720", nature="actual"),
    ], as_of="2026-05-15")
    assert r["comparable"] is True and r["max_confidence"] in ("cautious", "refused")
    assert "approximate_input" in r["not_proven"]


# 2. Qualifier / exclusion mismatches across margin legs
def _legs(den_a_q=None, den_b_q=None):
    return [
        _man(metric="EBITDA", amount="1,375"),
        _man(metric="Revenue from Operations", amount="5,500", qualifiers=den_a_q),
        _man(metric="EBITDA", amount="1,000", deck_sha256=SHA_B),
        _man(metric="Revenue from Operations", amount="5,000", deck_sha256=SHA_B, qualifiers=den_b_q),
    ]


def test_b2_geo_qualifier_mismatch_refuses(db):
    r = _calc(db, "margin_delta", _legs("USA", "China"), as_of="2026-05-15")
    assert r["comparable"] is False and r["max_confidence"] in ("cautious", "refused")
    assert any("denominator_qualifier_mismatch" in c for c in r["checks_failed"])


def test_b2_exclusion_target_mismatch_refuses(db):
    r = _calc(db, "margin_delta", _legs("excluding excise", "ex-GST"), as_of="2026-05-15")
    assert r["comparable"] is False and r["max_confidence"] in ("cautious", "refused")
    assert any("denominator_exclusion_mismatch" in c for c in r["checks_failed"])


def test_b2_one_sided_geo_qualifier_cautious(db):
    r = _calc(db, "margin_delta", _legs("USA", None), as_of="2026-05-15")
    assert r["comparable"] is True and r["refused"] is False
    assert "allow_sure" not in r and r["max_confidence"] == "cautious"
    assert any("USA" in d for d in r["differences"])


def test_b2_identical_qualifiers_ok_cautious(db):
    r = _calc(db, "margin_delta", _legs("consolidated", "consolidated"), as_of="2026-05-15")
    assert r["comparable"] is True


# 3. Slide-proven global denials
def _waste(**kw):
    return _man(metric=kw.pop("metric", "Waste per occupied bed"), amount=kw.pop("amount", "1.64"),
                unit="KG", currency="", period="FY25", period_type="year",
                period_start="2024-04-01", period_end="2025-03-31", nature="guidance", **kw)


def test_b3a_two_target_slide_blocks_label_actual_route(db):
    r = _calc(db, "guidance_vs_actual", [
        _waste(page=2),
        _waste(page=2, amount="1.71", qualifiers="Actual"),
    ], as_of="2026-05-15")
    assert r["comparable"] is False
    assert any("guidance_vs_actual_nature_mismatch" in c for c in r["checks_failed"])


def test_b3b_forbidden_evidence_blocks_sibling_route(db):
    r = _calc(db, "guidance_vs_actual", [
        _waste(),
        _waste(amount="1.71", evidence="actual forecasted"),
    ], as_of="2026-05-15")
    assert r["comparable"] is False
    assert any("guidance_vs_actual_nature_mismatch" in c for c in r["checks_failed"])


# 4. Bound-vs-interval thresholds (no midpoint)
def _bound_case(guide_amount, actual_amount):
    return [
        _man(metric="Revenue", amount=guide_amount, nature="guidance"),
        _man(metric="Revenue", amount=actual_amount, nature="actual"),
    ]


@pytest.mark.parametrize("guide", [">=17", ">=18"])
def test_b4_bound_vs_range_straddles(db, guide):
    # amounts here are INR Mn; canonical INR Cr divides by 10, thresholds scale identically:
    # use Cr-denominated amounts via unit INR Cr with values 17/18 vs range 15-20.
    r = _calc(db, "guidance_vs_actual", [
        _man(metric="Revenue", amount=guide, unit="INR Cr", currency="INR", nature="guidance"),
        _man(metric="Revenue", amount="15-20", unit="INR Cr", currency="INR", nature="actual"),
    ], as_of="2026-05-15")
    assert r["comparable"] is True
    assert r["range_relation"] == "straddles_threshold" and r["threshold_met"] is None


def test_b4_bound_meets_and_misses(db):
    r = _calc(db, "guidance_vs_actual", [
        _man(metric="Revenue", amount=">=17", unit="INR Cr", currency="INR", nature="guidance"),
        _man(metric="Revenue", amount="18-20", unit="INR Cr", currency="INR", nature="actual"),
    ], as_of="2026-05-15")
    assert r["threshold_met"] is True
    r = _calc(db, "guidance_vs_actual", [
        _man(metric="Revenue", amount=">=21", unit="INR Cr", currency="INR", nature="guidance"),
        _man(metric="Revenue", amount="15-20", unit="INR Cr", currency="INR", nature="actual"),
    ], as_of="2026-05-15")
    assert r["threshold_met"] is False


def test_b4_range_vs_range_straddles(db):
    r = _calc(db, "guidance_vs_actual", [
        _man(metric="Revenue", amount="16-19", unit="INR Cr", currency="INR", nature="guidance"),
        _man(metric="Revenue", amount="15-20", unit="INR Cr", currency="INR", nature="actual"),
    ], as_of="2026-05-15")
    assert r["comparable"] is True
    assert r["range_relation"] == "straddles_range" and r["threshold_met"] is None


# 5. Interval precision
@pytest.mark.parametrize("a,exp_lo,exp_hi", [
    ("0.000051-0.000149", -0.000149, -0.000051),
    ("0.000001-0.000002", -0.000002, -0.000001),
    ("1.000051-1.000149", -1.000149, -1.000051),
])
def test_b5_interval_precision(db, a, exp_lo, exp_hi):
    r = _calc(db, "delta", [
        _man(metric="Production", amount=a, unit="MT", currency=""),
        _man(metric="Production", amount="0", unit="MT", currency=""),
    ], as_of="2026-05-15")
    assert r["comparable"] is True
    assert r["result_range"][0] == pytest.approx(exp_lo, abs=2e-6)
    assert r["result_range"][1] == pytest.approx(exp_hi, abs=2e-6)
    assert r["result_range"][0] != r["result_range"][1]
    assert "-0 to -0" not in r["result_range_str"]
    assert "-0.0001 to -0.0001" not in r["result_range_str"]
