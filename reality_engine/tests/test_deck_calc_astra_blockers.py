"""Astra review blockers (REQUEST_CHANGES on e6eac3264): one regression test per repro.

1 mixed-company margin legs, 2 bounds as exact sure margins, 3 gross/net/geo/ex-excise
denominators, 4 inconsistent peer periods, 5 slide-proven bypasses (two-target slide,
same-day/future period, stem phrasing), 6 rank/pct_change midpoints, 7 interval/formula
precision. The calculator always returns `max_confidence: "cautious"` with plain `differences`
(never sure); contradictions refuse.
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
SHA_C = "c" * 64
SHA_D = "d" * 64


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
    decks = [
        (1, SHA_A, "INE111A01011", "Alpha Turbines Ltd", "ALPHATURB", "2026-05-15T18:00:00"),
        (2, SHA_B, "INE222B01022", "Beta Cements Ltd", "BETACEM", "2026-05-15T18:00:00"),
        (3, SHA_C, "INE333C01033", "Gamma Labs Ltd", "GAMMA", "2025-03-31T10:00:00"),
        (4, SHA_D, "INE444D01044", "Delta Labs Ltd", "DELTA", "2025-03-30T10:00:00"),
    ]
    for did, sha, isin, name, sym, known in decks:
        con.execute(
            "INSERT INTO deck(id, sha256, isin, company_name, symbol, exchange, sector, known_at, quarter, "
            "quarter_source, quarter_certain, group_id, duplicate, kind, title, pages, fact_lo, fact_hi, page_lo, page_hi) "
            "VALUES (?, ?, ?, ?, ?, 'BSE', 'X', ?, 'Q4FY26', 'title', 'yes', ?, 'no', 'results', 'T', 3, 1, 99, 1, 3)",
            (did, sha, isin, name, sym, known, f"G{did}"),
        )
    txt_a = "EBITDA Revenue 1375 5500 Actual FY25 Target FY25 15 20 21 100 100.000001"
    pages = [
        (1, 1, 1, "Performance", txt_a),
        (2, 1, 2, "Waste", "Initial Target vs Revised Target\nFY25 Waste per occupied bed\n"
                           "Initial Target 1.64 Revised Target 1.71"),
        (3, 1, 3, "Performance", txt_a),
        (4, 2, 1, "Performance", txt_a),
        (5, 3, 1, "Performance", "New labs actual 18"),
        (6, 4, 1, "Performance", "New labs actual 18"),
    ]
    for pid, did, pg, hd, txt in pages:
        con.execute(
            "INSERT INTO page(id, deck_id, page, source, heading, slide_heading, text) VALUES(?,?,?,?,?,?,?)",
            (pid, did, pg, "reader", hd, hd, zlib.compress(txt.encode())),
        )
        con.execute("INSERT INTO page_fts(rowid, body) VALUES(?, ?)", (pid, txt))

    def fact(fid, did, pg, metric, amount, unit, currency, period, ptype, pend, nature="actual", qualifiers=None):
        con.execute(
            "INSERT INTO fact(id, deck_id, page, metric, amount, unit, currency, period, period_type, period_end, "
            "basis_value, basis_source, scope_value, nature, reader_status, check_result, figure_seen, qualifiers) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'consolidated', 'row', 'company', ?, 'printed', 'passed', 'text', ?)",
            (fid, did, pg, metric, amount, unit, currency, period, ptype, pend, nature, qualifiers),
        )

    fact(1, 1, 1, "EBITDA", "1,375", "INR Mn", "INR", "Q4 FY26", "quarter", "2026-03-31")
    fact(2, 1, 1, "Revenue from Operations", "5,500", "INR Mn", "INR", "Q4 FY26", "quarter", "2026-03-31")
    fact(3, 1, 1, "EBITDA", "1,000", "INR Mn", "INR", "Q1 FY26", "quarter", "2025-06-30")
    fact(4, 1, 1, "Revenue from Operations", "5,000", "INR Mn", "INR", "Q1 FY26", "quarter", "2025-06-30")
    fact(5, 2, 1, "EBITDA", "2,000", "INR Mn", "INR", "Q4 FY26", "quarter", "2026-03-31")
    fact(6, 2, 1, "Revenue from Operations", "10,000", "INR Mn", "INR", "Q4 FY26", "quarter", "2026-03-31")
    fact(9, 1, 1, "Revenue from Operations (Gross)", "5,500", "INR Mn", "INR", "Q4 FY26", "quarter", "2026-03-31")
    fact(10, 2, 1, "Revenue from Operations (Net)", "10,000", "INR Mn", "INR", "Q4 FY26", "quarter", "2026-03-31")
    fact(11, 2, 1, "Revenue from Operations - India", "10,000", "INR Mn", "INR", "Q4 FY26", "quarter", "2026-03-31")
    fact(12, 2, 1, "Revenue from Operations excluding excise", "10,000", "INR Mn", "INR", "Q4 FY26", "quarter", "2026-03-31")
    # Beta Q2 FY26 label ending 2025-06-30 (a Q1 end date): label/end contradiction.
    fact(13, 2, 1, "EBITDA", "2,000", "INR Mn", "INR", "Q2 FY26", "quarter", "2025-06-30")
    fact(14, 2, 1, "Revenue from Operations", "10,000", "INR Mn", "INR", "Q2 FY26", "quarter", "2025-06-30")
    # Sibling target rows for slide-proven routes (page 1 route-ii positive evidence; page 2 two-target).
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


def _md(db, ids):
    return _calc(db, "margin_delta", [{"fact_id": i} for i in ids], as_of="2026-05-15")


# 1. Mixed-company legs
@pytest.mark.parametrize("ids", [(1, 6, 5, 2), (1, 6, 1, 2), (1, 2, 5, 2)])
def test_b1_mixed_company_within_leg_refuses(db, ids):
    r = _md(db, ids)
    assert r["comparable"] is False and r["max_confidence"] in ("cautious", "refused")
    assert any("company_mismatch_within_leg" in c for c in r["checks_failed"])


# 2. Bounds never become exact margins; not_proven => never sure
@pytest.mark.parametrize("amount", ["< 2000", ">=10000", "<= 2000", "> 1000"])
def test_b2_bound_inputs_refuse_margin_delta(db, amount):
    r = _calc(db, "margin_delta", [
        _man(metric="EBITDA", amount="1,375"), _man(metric="Revenue from Operations", amount="5,500"),
        _man(metric="EBITDA", amount=amount), _man(metric="Revenue from Operations", amount="5,000"),
    ], as_of="2026-05-15")
    assert r["comparable"] is False and r["max_confidence"] in ("cautious", "refused")


def test_b2_invariant_not_proven_never_sure(db):
    # Operating-label difference is cautious: not_proven flagged, never sure.
    r = _calc(db, "margin_delta", [
        _man(metric="EBITDA", amount="1,375"), _man(metric="Revenue", amount="5,500"),
        _man(metric="EBITDA", amount="1,000"), _man(metric="Revenue from Operations", amount="5,000"),
    ], as_of="2026-05-15")
    assert r["comparable"] is True and r["not_proven"] and r["max_confidence"] in ("cautious", "refused")


# 3. Modifier contradictions
@pytest.mark.parametrize("ids", [(1, 9, 5, 10), (1, 2, 5, 11), (1, 2, 5, 12), (1, 9, 5, 6)])
def test_b3_modifier_contradictions_refuse(db, ids):
    r = _md(db, ids)
    assert r["comparable"] is False and r["max_confidence"] in ("cautious", "refused")
    assert any("margin_delta" in c for c in r["checks_failed"])


def test_b3_differing_denominator_wording_caps_sure(db):
    r = _calc(db, "margin_delta", [
        _man(metric="EBITDA", amount="1,375"), _man(metric="Revenue", amount="5,500"),
        _man(metric="EBITDA", amount="1,000"), _man(metric="Total operating revenue", amount="5,000"),
    ], as_of="2026-05-15")
    assert r["comparable"] is True and r["max_confidence"] in ("cautious", "refused")
    assert any("Revenue" in n and "Total operating revenue" in n for n in r["not_proven"])


# 4. Period consistency
def test_b4a_cross_company_label_vs_end_and_part_mismatch_refuses(db):
    r = _md(db, [3, 4, 13, 14])  # Alpha Q1 FY26 vs Beta "Q2 FY26" ending 2025-06-30
    assert r["comparable"] is False and r["max_confidence"] in ("cautious", "refused")


def test_b4b_cross_company_period_start_mismatch_refuses(db):
    r = _calc(db, "margin_delta", [
        _man(metric="EBITDA", amount="1,000", period="Q1 FY26", period_start="2025-04-01", period_end="2025-06-30"),
        _man(metric="Revenue from Operations", amount="5,000", period="Q1 FY26", period_start="2025-04-01", period_end="2025-06-30"),
        _man(metric="EBITDA", amount="2,000", deck_sha256=SHA_B, period="Q1 FY26", period_start="2025-04-10", period_end="2025-06-30"),
        _man(metric="Revenue from Operations", amount="10,000", deck_sha256=SHA_B, period="Q1 FY26", period_start="2025-04-10", period_end="2025-06-30"),
    ], as_of="2026-05-15")
    assert r["comparable"] is False and r["max_confidence"] in ("cautious", "refused")


def test_b4_intra_leg_period_start_mismatch_refuses(db):
    r = _calc(db, "margin_delta", [
        _man(metric="EBITDA", amount="1,375", period_start="2026-01-01"),
        _man(metric="Revenue from Operations", amount="5,500", period_start="2026-01-05"),
        _man(metric="EBITDA", amount="1,000", period="Q1 FY26", period_start="2025-04-01", period_end="2025-06-30"),
        _man(metric="Revenue from Operations", amount="5,000", period="Q1 FY26", period_start="2025-04-01", period_end="2025-06-30"),
    ], as_of="2026-05-15")
    assert r["comparable"] is False


# 5. Slide-proven hardening
def _waste_guidance(**kw):
    return _man(metric=kw.pop("metric", "Waste per occupied bed"), amount=kw.pop("amount", "1.64"), unit="KG",
                currency="", period="FY25", period_type="year", period_start="2024-04-01",
                period_end="2025-03-31", nature="guidance", **kw)


def test_b5a_two_target_slide_refuses_route_ii(db):
    r = _calc(db, "guidance_vs_actual", [
        _waste_guidance(page=2),
        _waste_guidance(page=2, amount="1.71"),
    ], as_of="2026-05-15")
    assert r["comparable"] is False and r["max_confidence"] in ("cautious", "refused")
    assert any("guidance_vs_actual_nature_mismatch" in c for c in r["checks_failed"])


@pytest.mark.parametrize("sha", [SHA_C, SHA_D])
def test_b5b_same_day_or_future_period_refuses_even_with_actual_label(db, sha):
    r = _calc(db, "guidance_vs_actual", [
        _man(metric="New labs", amount="15", unit="labs", currency="", deck_sha256=sha,
             period="FY25", period_type="year", period_start="2024-04-01", period_end="2025-03-31",
             nature="guidance"),
        _man(metric="New labs – actual", amount="18", unit="labs", currency="", deck_sha256=sha,
             period="FY25", period_type="year", period_start="2024-04-01", period_end="2025-03-31",
             nature="guidance", qualifiers="Actual"),
    ], as_of="2026-05-15")
    assert r["comparable"] is False and r["max_confidence"] in ("cautious", "refused")


@pytest.mark.parametrize("qual", ["actual forecasted", "actual planned", "actual projection"])
def test_b5c_stem_phrasing_bypasses_refuse(db, qual):
    r = _calc(db, "guidance_vs_actual", [
        _waste_guidance(metric="Waste per occupied bed"),
        _waste_guidance(metric="Waste per occupied bed", amount="1.71", qualifiers=qual),
    ], as_of="2026-05-15")
    assert r["comparable"] is False and r["max_confidence"] in ("cautious", "refused")


# 6. Midpoints never fabricated
def test_b6a_rank_disjoint_range_preserves_interval(db):
    r = _calc(db, "rank", [
        _man(metric="Revenue", amount="15-20"),
        _man(metric="Revenue", amount="21", deck_sha256=SHA_B),
    ], as_of="2026-05-15")
    assert r["comparable"] is True and r["max_confidence"] in ("cautious", "refused")
    by_label = {row["label"]: row for row in r["ranking"]}
    alpha = by_label["Alpha Turbines Ltd"]
    assert alpha["value"] is None
    assert alpha["value_range"] == pytest.approx([1.5, 2.0])
    assert "1.75" not in r["formula"] and "[1.5, 2]" in r["formula"]


def test_b6b_pct_change_refusal_interval_not_midpoint(db):
    r = _calc(db, "pct_change", [
        _man(metric="Revenue", amount="-5 to 5"),
        _man(metric="Revenue", amount="18"),
    ], as_of="2026-05-15")
    assert r["comparable"] is False
    assert r["absolute_delta"] is None
    assert r["absolute_delta_range"] == pytest.approx([1.3, 2.3])


# 7. Precision
def test_b7a_delta_tiny_range_endpoints_preserved(db):
    r = _calc(db, "delta", [
        _man(metric="Production", amount="0.000051-0.000149", unit="MT", currency=""),
        _man(metric="Production", amount="0", unit="MT", currency=""),
    ], as_of="2026-05-15")
    assert r["comparable"] is True and r["is_range_result"] is True
    assert r["result_range"][0] == pytest.approx(-0.000149, abs=2e-6)
    assert r["result_range"][1] == pytest.approx(-0.000051, abs=2e-6)
    assert r["result_range"][0] != r["result_range"][1]


@pytest.mark.parametrize("b,sign", [("100.000001", ""), ("99.999999", "-")])
def test_b7b_pct_formula_never_zero_percent(db, b, sign):
    r = _calc(db, "pct_change", [
        _man(metric="Revenue", amount="100", period="FY25", period_type="year",
             period_start="2024-04-01", period_end="2025-03-31"),
        _man(metric="Revenue", amount=b, period="FY25", period_type="year",
             period_start="2024-04-01", period_end="2025-03-31"),
    ], as_of="2026-05-15")
    assert r["comparable"] is True and r["value"] != 0.0
    assert "0.0000%" not in r["formula"] and "-0.0000%" not in r["formula"]
