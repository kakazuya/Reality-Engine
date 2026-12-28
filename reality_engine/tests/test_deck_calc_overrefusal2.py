"""Over-refusal fixes 3: only provable loosenings kept (rules A, D, E, F).

A: top-line Total Income vs operating revenue for two companies (all other main checks
unchanged) or one company over time when no matching measure exists by resolved dates;
D: refusals carry exact operands; E: issuer name + trailing basis suffix only for the
deck's own registered company (whole-string normalised); F: same-issuer same-scope
same-basis quarter-vs-year margin_delta. B and C are taken back to main behaviour.

Synthetic company names only. Every answer stays cautious. Every case is also run
with the input order reversed in both directions.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
import sqlite3
import zlib

import pytest

from reality_engine.scripts import deck_ask as da
from reality_engine.scripts import deck_labels as labels
from reality_engine.scripts import deck_store
from reality_engine.scripts.deck_second_order import measures


def _sha(tag: str) -> str:
    return hashlib.sha256(tag.encode()).hexdigest()


SHA_A = _sha("deck-alpha")
SHA_B = _sha("deck-beta")
SHA_C = _sha("deck-gamma-q4")
SHA_D = _sha("deck-gamma-q1")
SHA_E = _sha("deck-delta")
AS_OF = "2026-05-16T00:00:00"

DECKS = [
    (1, SHA_A, "INE111A01011", "Alpha Turbines Ltd", "ALPHATURB"),
    (2, SHA_B, "INE222B01022", "Beta Cements Ltd", "BETACEM"),
    (3, SHA_C, "INE333C01033", "The Gamma Turbines Limited", "GAMMATURB"),
    (4, SHA_D, "INE333C01033", "The Gamma Turbines Limited", "GAMMATURB"),
    (5, SHA_E, "INE444D01044", "Delta Motors Limited", "DELTAMOT"),
]

_PAGE_TEXT = (
    "100 200 400 500 600 800 1000 1375 5500 5000 10000 2000 120 64 "
    "1,375 5,500 5,000 1,000 2,000 10,000 6,607 5,762 6,607 5762 6607 5762 "
    "250 125 25 75 10 12 12.5 1.64 1.75 15 20 18 5 50 5.5 22 21.96 45 16 "
    "2,036 1,500 120 100 400 200 500 1000"
)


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
    for did, sha, isin, name, sym in DECKS:
        con.execute(
            "INSERT INTO deck(id, sha256, isin, company_name, symbol, exchange, sector, known_at, quarter, "
            "quarter_source, quarter_certain, group_id, duplicate, kind, title, pages, fact_lo, fact_hi, page_lo, page_hi) "
            "VALUES (?, ?, ?, ?, ?, 'BSE', 'Industrials', '2026-05-15T18:00:00', 'Q4FY26', 'title', 'yes', ?, 'no', "
            "'results', 'T', 2, 1, 100000, 1, 1000)",
            (did, sha, isin, name, sym, f"G{did}"),
        )
        con.execute(
            "INSERT INTO page(id, deck_id, page, source, heading, slide_heading, text) VALUES(?,?,?,?,?,?,?)",
            (did * 1000 + 1, did, 1, "reader", "Financial Highlights", "Financial Highlights", zlib.compress(_PAGE_TEXT.encode())),
        )
        con.execute(
            "INSERT INTO page(id, deck_id, page, source, heading, slide_heading, text) VALUES(?,?,?,?,?,?,?)",
            (did * 1000 + 2, did, 2, "reader", "H2", "H2", zlib.compress(_PAGE_TEXT.encode())),
        )
        for pg, heading in ((3, "Waste not per occupied bed"), (4, "Waste per occupied bed")):
            con.execute(
                "INSERT INTO page(id, deck_id, page, source, heading, slide_heading, text) VALUES(?,?,?,?,?,?,?)",
                (did * 1000 + pg, did, pg, "reader", heading, heading, zlib.compress(_PAGE_TEXT.encode())),
            )
    con.commit()
    con.close()
    return path


@pytest.fixture()
def db(tmp_path):
    return _make_db(tmp_path / "decks.db")


def _fact(db, deck_id=1, *, metric="Revenue from Operations", amount="100", unit="INR Mn",
          currency="INR", period="Q4 FY26", period_type="quarter", period_start="2026-01-01",
          period_end="2026-03-31", basis_value="consolidated", scope_value="company",
          scope_name=None, scope_status=None, nature="actual", qualifiers=None,
          reader_status="printed", check_result="passed", figure_seen="text",
          hint_scope_value=None, hint_scope_name=None,
          hint_period_type=None, hint_period_start=None, hint_period_end=None,
          hint_period_rule=None, period_status=None, period_source="row",
          hint_basis=None, not_a_fact=None, doubt=None, page=1):
    con = sqlite3.connect(db)
    cur = con.execute(
        "INSERT INTO fact(deck_id, page, metric, amount, unit, currency, period, period_type, period_start, "
        "period_end, basis_value, basis_source, basis_status, scope_value, scope_name, scope_source, "
        "scope_status, nature, qualifiers, reader_status, check_result, figure_seen, "
        "hint_scope_value, hint_scope_name, hint_period_type, hint_period_start, hint_period_end, "
        "hint_period_rule, hint_basis, period_source, period_status, not_a_fact, doubt) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?, 'row', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (deck_id, page, metric, amount, unit, currency, period, period_type, period_start, period_end,
         basis_value, "settled" if basis_value else None, scope_value, scope_name,
         "row" if scope_value else None, scope_status or ("settled" if scope_value else None),
         nature, qualifiers, reader_status, check_result, figure_seen,
         hint_scope_value, hint_scope_name, hint_period_type, hint_period_start, hint_period_end,
         hint_period_rule, hint_basis, period_source, period_status or "settled", not_a_fact, doubt),
    )
    fid = cur.lastrowid
    con.commit()
    con.close()
    return fid


def _man(sha=SHA_A, **kw):
    base = {
        "deck_sha256": sha, "page": 1, "period": "Q4 FY26", "period_type": "quarter",
        "period_start": "2026-01-01", "period_end": "2026-03-31", "basis": "consolidated",
        "scope": "company", "unit": "INR Mn", "currency": "INR",
        "metric": "Revenue from Operations", "amount": "100", "nature": "actual",
    }
    base.update(kw)
    return base


def _ids(*facts):
    return [{"fact_id": f} for f in facts]


def _first_line(r):
    return r["comparison"].splitlines()[0]


# ---------------------------------------------------------------- A: top-line pair

def test_review1_a_plus_f_refuses_and_names_matching_fact(db):
    # Same issuer FY26 EBITDA 100 / Total Income 400 vs Q1FY26 EBITDA 200 / Revenue 1000.
    # FY26 also holds Revenue 500, fact f5: A must refuse and name f5 (both statements first).
    e1 = _fact(db, 3, metric="EBITDA", amount="100", period="FY26", period_type="year",
               period_start="2025-04-01", period_end="2026-03-31", page=1)
    t1 = _fact(db, 3, metric="Total Income", amount="400", period="FY26", period_type="year",
               period_start="2025-04-01", period_end="2026-03-31", page=1)
    f5 = _fact(db, 3, metric="Revenue", amount="500", period="FY26", period_type="year",
               period_start="2025-04-01", period_end="2026-03-31", page=2)
    e2 = _fact(db, 3, metric="EBITDA", amount="200", period="Q1 FY26", period_type="quarter",
               period_start="2025-04-01", period_end="2025-06-30", page=2)
    r2 = _fact(db, 3, metric="Revenue from Operations", amount="1000", period="Q1 FY26",
               period_type="quarter", period_start="2025-04-01", period_end="2025-06-30", page=2)
    r = _calc(db, "margin_delta", _ids(e1, t1, e2, r2), as_of=AS_OF)
    assert r["comparable"] is False and r["refused"] is True
    assert any(f"topline_matching_measure_fact:{f5}" == c for c in r["checks_failed"])
    line = _first_line(r)
    assert "Total Income (includes other income)" in line
    assert "a quarter against a full year" in line
    assert "the same company" in line and "company 1" not in line and "company 2" not in line
    assert r["differences"][0] == line and "a quarter against a full year" in r["differences"][0]


def test_a_positive_combined_a_and_f_both_statements_first_entry(db):
    e1 = _fact(db, 3, metric="EBITDA", amount="100", period="FY26", period_type="year",
               period_start="2025-04-01", period_end="2026-03-31")
    t1 = _fact(db, 3, metric="Total Income", amount="400", period="FY26", period_type="year",
               period_start="2025-04-01", period_end="2026-03-31")
    e2 = _fact(db, 3, metric="EBITDA", amount="200", period="Q1 FY26", period_type="quarter",
               period_start="2025-04-01", period_end="2025-06-30")
    r2 = _fact(db, 3, metric="Revenue from Operations", amount="1000", period="Q1 FY26",
               period_type="quarter", period_start="2025-04-01", period_end="2025-06-30")
    r = _calc(db, "margin_delta", _ids(e1, t1, e2, r2), as_of=AS_OF)
    assert r["comparable"] is True and r["max_confidence"] == "cautious"
    assert r["value"] == pytest.approx(5.0)
    line = _first_line(r)
    assert "Total Income (includes other income)" in line and "a quarter against a full year" in line
    assert "the same company" in line and "company 1" not in line and "company 2" not in line
    assert r["differences"][0] == line
    assert r["differences"][1].startswith("metric:")


def test_review2_printed_q4_different_years_matching_fact_refuses(db):
    t = _fact(db, 3, metric="Total Income", amount="400", period="Q4", period_type="quarter",
              period_start="2026-01-01", period_end="2026-03-31", page=1)
    f3 = _fact(db, 3, metric="Revenue", amount="500", period="Q4", period_type="quarter",
               period_start="2026-01-01", period_end="2026-03-31", page=1)
    b = _fact(db, 4, metric="Revenue from Operations", amount="1000", period="Q4",
              period_type="quarter", period_start="2025-01-01", period_end="2025-03-31", page=2)
    r = _calc(db, "delta", _ids(t, b), as_of=AS_OF)
    assert r["comparable"] is False
    assert any(f"topline_matching_measure_fact:{f3}" == c for c in r["checks_failed"])


def test_review2_blank_period_labels_refuse(db):
    t = _fact(db, 3, metric="Total Income", amount="400", period="", period_type=None,
              period_start=None, period_end=None)
    b = _fact(db, 4, metric="Revenue from Operations", amount="1000", period="",
              period_type=None, period_start=None, period_end=None)
    r = _calc(db, "delta", _ids(t, b), as_of=AS_OF)
    assert r["comparable"] is False and r["refused"] is True
    assert any("date_unsettled" in c or "period" in c for c in r["checks_failed"])


def test_review3_rank_non_issuer_company_scope_refuses(db):
    for ma, mb in (("Total Income", "Revenue from Operations"),
                   ("Revenue from Operations", "Revenue from Operations")):
        a = _man(SHA_A, metric=ma, amount="400", scope_name="West Works")
        b = _man(SHA_B, metric=mb, amount="1000", scope_name="West Works")
        r = _calc(db, "rank", [a, b], as_of=AS_OF)
        assert r["comparable"] is False and r["refused"] is True


def test_review4_cross_company_conflicting_years_refuses(db):
    a1 = _fact(db, 1, metric="EBITDA", amount="100", period="Q4 FY26", period_type="quarter",
               period_start="2026-01-01", period_end="2026-03-31")
    a2 = _fact(db, 1, metric="Total Income", amount="400", period="Q4 FY26", period_type="quarter",
               period_start="2026-01-01", period_end="2026-03-31")
    b1 = _fact(db, 2, metric="EBITDA", amount="200", period="Q4 FY25", period_type="quarter",
               period_start="2025-01-01", period_end="2025-03-31")
    b2 = _fact(db, 2, metric="Revenue from Operations", amount="1000", period="Q4 FY25",
               period_type="quarter", period_start="2025-01-01", period_end="2025-03-31")
    r = _calc(db, "margin_delta", _ids(a1, a2, b1, b2), as_of=AS_OF)
    assert r["comparable"] is False
    assert any("margin_delta_period_mismatch" in c or "period_label" in c for c in r["checks_failed"])


def test_review4_cross_company_unsettled_hint_years_refuse(db):
    a1 = _fact(db, 1, metric="EBITDA", amount="100", period="Q4 FY26", period_type="quarter",
               period_start="2026-01-01", period_end="2026-03-31")
    a2 = _fact(db, 1, metric="Total Income", amount="400", period="Q4 FY26", period_type="quarter",
               period_start="2026-01-01", period_end="2026-03-31")
    b1 = _fact(db, 2, metric="EBITDA", amount="200", period="Q4 FY25", period_type=None,
               period_start=None, period_end=None, period_status="unsettled",
               hint_period_type="quarter", hint_period_start="2026-01-01", hint_period_end="2026-03-31")
    b2 = _fact(db, 2, metric="Revenue from Operations", amount="1000", period="Q4 FY25",
               period_type=None, period_start=None, period_end=None, period_status="unsettled",
               hint_period_type="quarter", hint_period_start="2026-01-01", hint_period_end="2026-03-31")
    r = _calc(db, "margin_delta", _ids(a1, a2, b1, b2), as_of=AS_OF)
    assert r["comparable"] is False


def test_a_positive_cross_company_delta_ratio_rank_margin(db):
    a = _fact(db, 1, metric="Total Income", amount="400")
    b = _fact(db, 2, metric="Revenue from Operations", amount="1000")
    for op in ("delta", "ratio", "rank"):
        r = _calc(db, op, _ids(a, b), as_of=AS_OF)
        assert r["comparable"] is True and r["max_confidence"] == "cautious", op
        assert "Total Income (includes other income)" in _first_line(r)
        assert r["differences"][0] == _first_line(r)
    a1 = _fact(db, 1, metric="EBITDA", amount="100")
    a2 = _fact(db, 1, metric="Total Income", amount="400")
    b1 = _fact(db, 2, metric="EBITDA", amount="200")
    b2 = _fact(db, 2, metric="Revenue from Operations", amount="1000")
    m = _calc(db, "margin_delta", _ids(a1, a2, b1, b2), as_of=AS_OF)
    assert m["comparable"] is True and m["value"] == pytest.approx(5.0)
    assert "Total Income (includes other income)" in _first_line(m)
    assert "company 1 uses Total Income" in _first_line(m)


def test_a_positive_same_company_over_time_no_matching_measure(db):
    a = _fact(db, 3, metric="Total Income", amount="400", period="Q4 FY26",
              period_start="2026-01-01", period_end="2026-03-31")
    b = _fact(db, 4, metric="Revenue from Operations", amount="1000", period="Q1 FY26",
              period_start="2025-04-01", period_end="2025-06-30")
    r = _calc(db, "delta", _ids(a, b), as_of=AS_OF)
    assert r["comparable"] is True
    assert "the same company uses Total Income" in _first_line(r)
    assert "company 1" not in _first_line(r)


def test_a_trap_same_company_over_time_unsettled_dates_refuses(db):
    a = _fact(db, 3, metric="Total Income", amount="400", period="Q4 FY26",
              period_type="quarter", period_start="2026-01-01", period_end="2026-03-31")
    b = _fact(db, 4, metric="Revenue from Operations", amount="1000", period="Q1 FY26",
              period_type=None, period_start=None, period_end=None, period_status="unsettled")
    r = _calc(db, "delta", _ids(a, b), as_of=AS_OF)
    assert r["comparable"] is False
    assert any("topline_matching_measure_date_unsettled" in c for c in r["checks_failed"])


def test_a_trap_same_company_same_period_refuses(db):
    t = _fact(db, 1, metric="Total Income", amount="400")
    rev = _fact(db, 1, metric="Revenue from Operations", amount="1000")
    r = _calc(db, "delta", _ids(t, rev), as_of=AS_OF)
    assert r["comparable"] is False and any("measure_mismatch" in c for c in r["checks_failed"])


def test_a_matching_measure_in_another_same_issuer_deck_refuses(db):
    t = _fact(db, 3, metric="Total Income", amount="400", period="Q4 FY26",
              period_start="2026-01-01", period_end="2026-03-31")
    b = _fact(db, 4, metric="Revenue from Operations", amount="1000", period="Q1 FY26",
              period_start="2025-04-01", period_end="2025-06-30")
    other = _fact(db, 4, metric="Revenue", amount="500", period="Q4 FY26",
                  period_start="2026-01-01", period_end="2026-03-31")
    r = _calc(db, "delta", _ids(t, b), as_of=AS_OF)
    assert r["comparable"] is False
    assert any(f"topline_matching_measure_fact:{other}" == c for c in r["checks_failed"])


def test_a_trap_part_or_project_scope_equal_across_issuers_refuses(db):
    for scope_name in ("Rotors", "West Works"):
        a = _man(SHA_A, metric="Total Income", amount="400", scope_name=scope_name)
        b = _man(SHA_B, metric="Revenue from Operations", amount="1000", scope_name=scope_name)
        for op in ("delta", "ratio", "rank", "margin_delta"):
            if op == "margin_delta":
                inputs = [
                    _man(SHA_A, metric="EBITDA", amount="100", scope_name=scope_name),
                    _man(SHA_A, metric="Total Income", amount="400", scope_name=scope_name),
                    _man(SHA_B, metric="EBITDA", amount="200", scope_name=scope_name),
                    _man(SHA_B, metric="Revenue from Operations", amount="1000", scope_name=scope_name),
                ]
            else:
                inputs = [a, b]
            r = _calc(db, op, inputs, as_of=AS_OF)
            assert r["comparable"] is False, (op, scope_name)
        a = _man(SHA_A, metric="Total Income", amount="400", scope="segment", scope_name=scope_name)
        b = _man(SHA_B, metric="Revenue from Operations", amount="1000", scope="segment", scope_name=scope_name)
        r = _calc(db, "rank", [a, b], as_of=AS_OF)
        assert r["comparable"] is False


@pytest.mark.parametrize("op", ["pct_change", "guidance_vs_actual", "spread_bps", "guidance_pct_diff"])
def test_a_trap_other_ops_topline_refuse(db, op):
    if op in ("guidance_vs_actual", "guidance_pct_diff"):
        inputs = [_man(metric="Total Income", amount="400", nature="guidance"),
                  _man(metric="Revenue from Operations", amount="1000", nature="actual")]
    else:
        inputs = [_man(metric="Total Income", amount="400"),
                  _man(metric="Revenue from Operations", amount="1000")]
    r = _calc(db, op, inputs, as_of=AS_OF)
    assert r["comparable"] is False, op


@pytest.mark.parametrize("other", [
    "Gross Revenue", "Other Income", "Interest Income", "Export Revenue",
    "Segment Revenue", "PAT", "Operating Profit", "Dividend Income",
])
def test_a_trap_manual_non_operating_measures_refuse(db, other):
    r = _calc(db, "delta", [_man(SHA_A, metric="Total Income", amount="400"),
                            _man(SHA_B, metric=other, amount="1000")], as_of=AS_OF)
    assert r["comparable"] is False and any("measure" in c for c in r["checks_failed"])


def test_a_trap_stored_non_operating_and_controls_refuse(db):
    for other in ("Gross Revenue", "Other Income", "Interest Income", "Segment Revenue",
                  "Export Revenue", "PAT"):
        a = _fact(db, 1, metric="Total Income", amount="400")
        b = _fact(db, 2, metric=other, amount="1000")
        r = _calc(db, "rank", _ids(a, b), as_of=AS_OF)
        assert r["comparable"] is False, other


def test_a_traps_basis_scope_period_identity_unchanged(db):
    # basis mismatch across issuers
    r = _calc(db, "delta", [
        _man(SHA_A, metric="Total Income", amount="400", basis="consolidated"),
        _man(SHA_B, metric="Revenue from Operations", amount="1000", basis="standalone"),
    ], as_of=AS_OF)
    assert r["comparable"] is False and any("basis_mismatch" in c for c in r["checks_failed"])
    # scope mismatch across issuers (company vs segment)
    r = _calc(db, "delta", [
        _man(SHA_A, metric="Total Income", amount="400", scope="company"),
        _man(SHA_B, metric="Revenue from Operations", amount="1000", scope="segment", scope_name="Rotors"),
    ], as_of=AS_OF)
    assert r["comparable"] is False and any("scope_mismatch" in c for c in r["checks_failed"])
    # period-type mismatch across issuers
    r = _calc(db, "delta", [
        _man(SHA_A, metric="Total Income", amount="400", period="Q4 FY26", period_type="quarter",
             period_start="2026-01-01", period_end="2026-03-31"),
        _man(SHA_B, metric="Revenue from Operations", amount="1000", period="FY26", period_type="year",
             period_start="2025-04-01", period_end="2026-03-31"),
    ], as_of=AS_OF)
    assert r["comparable"] is False and any("period_type_mismatch" in c for c in r["checks_failed"])
    # stored basis mismatch
    a = _fact(db, 1, metric="Total Income", amount="400", basis_value="consolidated")
    b = _fact(db, 2, metric="Revenue from Operations", amount="1000", basis_value="standalone")
    r = _calc(db, "rank", _ids(a, b), as_of=AS_OF)
    assert r["comparable"] is False and any("basis_mismatch" in c for c in r["checks_failed"])
    # cross-company conflicting years / unsettled dates refuse (no date-hint relaxation)
    a = _fact(db, 1, metric="Total Income", amount="400", period="Q4 FY26", period_type="quarter",
              period_start="2026-01-01", period_end="2026-03-31")
    b = _fact(db, 2, metric="Revenue from Operations", amount="1000", period="Q4 FY25",
              period_type="quarter", period_start="2025-01-01", period_end="2025-03-31")
    for op in ("delta", "ratio", "rank"):
        r = _calc(db, op, _ids(a, b), as_of=AS_OF)
        assert r["comparable"] is False, op
    a_no = _man(SHA_A, metric="Total Income", amount="400", period="Q4 FY26",
                period_start=None, period_end=None)
    b_no = _man(SHA_B, metric="Revenue from Operations", amount="1000", period="Q4 FY25",
                period_start=None, period_end=None)
    for op in ("delta", "ratio", "rank"):
        r = _calc(db, op, [a_no, b_no], as_of=AS_OF)
        assert r["comparable"] is False, op


def test_a_manual_positive_delta_ratio_rank_and_same_company_over_time(db):
    a = _man(SHA_A, metric="Total Income", amount="400")
    b = _man(SHA_B, metric="Revenue from Operations", amount="1000")
    for op in ("delta", "ratio", "rank"):
        r = _calc(db, op, [a, b], as_of=AS_OF)
        assert r["comparable"] is True and r["max_confidence"] == "cautious", op
        assert "Total Income (includes other income)" in _first_line(r)
    a2 = _man(SHA_C, metric="Total Income", amount="400", period="Q4 FY26",
              period_start="2026-01-01", period_end="2026-03-31")
    b2 = _man(SHA_D, metric="Revenue from Operations", amount="1000", period="Q1 FY26",
              period_start="2025-04-01", period_end="2025-06-30")
    r = _calc(db, "delta", [a2, b2], as_of=AS_OF)
    assert r["comparable"] is True
    assert "the same company uses Total Income" in _first_line(r)


# ---------------------------------------------------------------- B: taken back to main

def test_review5_deck_labels_keeps_segment_for_parent_and_power(db):
    company = {"company": "The Gamma Turbines Limited", "symbol": "GAMMATURB"}
    rows = [
        {**company, "page": 1, "region": "Top right logo", "heading": "Brand", "metric": "Brand text",
         "entity": "Gamma Holdings"},
        {**company, "page": 2, "region": "Segment revenue table", "heading": "Revenue",
         "metric": "Revenue", "entity": "Gamma Holdings"},
        {**company, "page": 3, "region": "Financial highlights", "heading": "Revenue",
         "metric": "Revenue", "entity": "Gamma Holdings"},
        {**company, "page": 1, "region": "Top right logo", "heading": "Brand", "metric": "Brand text",
         "entity": "Gamma Turbines Power"},
        {**company, "page": 2, "region": "Segment revenue table", "heading": "Revenue",
         "metric": "Revenue", "entity": "Gamma Turbines Power"},
        {**company, "page": 3, "region": "Financial highlights", "heading": "Revenue",
         "metric": "Revenue", "entity": "Gamma Turbines Power"},
    ]
    parts = labels.learn_parts(rows)
    assert parts.get("gamma holdings") == "segment"
    assert parts.get("gamma turbines power") == "segment"
    # scope_of also keeps the segment (never coerced to company from the logo page)
    row = {"company": "The Gamma Turbines Limited", "symbol": "GAMMATURB", "metric": "Revenue",
           "region": "Segment revenue table", "entity": "Gamma Holdings"}
    sc = labels.scope_of(row, "Revenue", parts)
    assert sc["value"] == "segment"


def test_b_practice_like_leading_the_hint_stays_refused(db):
    hint = _fact(db, 3, metric="Revenue from Operations", amount="500", basis_value="consolidated",
                 scope_value=None, scope_status="unsettled", hint_scope_value="company",
                 hint_scope_name="Gamma Turbines")
    whole = _fact(db, 3, metric="Revenue from Operations", amount="400", basis_value="consolidated",
                  scope_value="company")
    r = _calc(db, "delta", _ids(hint, whole), as_of=AS_OF)
    assert r["comparable"] is False and any("unconfirmed_part" in c for c in r["checks_failed"])


def test_b_parent_logo_not_learned_as_part(db):
    company = {"company": "The Gamma Turbines Limited", "symbol": "GAMMATURB"}
    rows = [
        {**company, "page": 1, "region": "Header", "metric": "Logo text", "entity": "Pinnacle"},
        {**company, "page": 2, "region": "Top right logo", "metric": "Logo wordmark", "entity": "Pinnacle"},
        {**company, "page": 2, "region": "Financial Highlights", "metric": "Revenue", "entity": "Pinnacle"},
        {**company, "page": 3, "region": "Financial Highlights", "metric": "Revenue", "entity": "Pinnacle"},
        {**company, "page": 2, "region": "Segment revenue table", "metric": "Revenue", "entity": "Rotors"},
        {**company, "page": 3, "region": "Segment revenue table", "metric": "Revenue", "entity": "Rotors"},
    ]
    parts = labels.learn_parts(rows)
    assert parts.get("rotors") == "segment"
    # main keeps the segment rows even when the parent logo repeats on other slides
    assert parts.get("pinnacle") != "segment"


def test_b_stored_parts_and_manual_segment_refuse(db):
    for part in ("Gamma Turbines Europe", "Gamma Paints", "Gamma Turbines Power", "Gamma Holdings"):
        hint = _fact(db, 3, metric="Revenue from Operations", amount="500", basis_value="consolidated",
                     scope_value=None, scope_status="unsettled", hint_scope_value="company",
                     hint_scope_name=part)
        whole = _fact(db, 3, metric="Revenue from Operations", amount="400", basis_value="consolidated",
                      scope_value="company")
        r = _calc(db, "delta", _ids(hint, whole), as_of=AS_OF)
        assert r["comparable"] is False, part
    for name in ("Rotors", "Pumps", "Projects"):
        r = _calc(db, "delta", [
            _man(SHA_C, scope="segment", scope_name=name),
            _man(SHA_C, scope="company"),
        ], as_of=AS_OF)
        assert r["comparable"] is False, name
    assert measures.is_issuer_itself("Gamma Turbines", "The Gamma Turbines Limited", "GAMMATURB") is False


# ---------------------------------------------------------------- C: taken back to main

REVIEW6_VARIANTS = [
    {"qualifiers": "Actual; not per occupied bed"},
    {"qualifiers": "Actual; per occupied bed"},
    {"qualifiers": "Actual; per licensed bed"},
    {"metric": "Waste per occupied bed/month"},
    {"metric": "Waste not per occupied bed"},
    {"metric": "Waste", "qualifiers": "Actual; per occupied bed", "evidence": "per occupied bed"},
]


@pytest.mark.parametrize("second", REVIEW6_VARIANTS)
def test_review6_c_per_denominator_variants_refuse_naming_denominator(db, second):
    target = _man(metric="Waste per occupied bed - target", amount="1.64",
                  unit="KG per occupied bed", currency="", nature="guidance",
                  qualifiers="T - Target")
    actual = _man(metric=second.get("metric", "Waste generation"), amount="1.75", unit="KG",
                  currency="", nature="actual", qualifiers=second.get("qualifiers"),
                  evidence=second.get("evidence"))
    r = _calc(db, "guidance_vs_actual", [target, actual], as_of=AS_OF)
    assert r["comparable"] is False and r["refused"] is True
    msg = " ".join(r["checks_failed"])
    assert "occupied bed" in msg
    assert "unit_per_denominator_missing" in msg


def test_review6_exact_title_refused_and_licensed_bed_refused(db):
    target = _man(metric="Waste per occupied bed - target", amount="1.64",
                  unit="KG per occupied bed", currency="", nature="guidance")
    exact = _man(metric="Waste", amount="1.75", unit="KG", currency="", nature="actual",
                 qualifiers="Actual; per occupied bed")
    r = _calc(db, "guidance_vs_actual", [target, exact], as_of=AS_OF)
    assert r["comparable"] is False and "occupied bed" in " ".join(r["checks_failed"])
    licensed = _man(metric="Waste", amount="1.75", unit="KG", currency="", nature="actual",
                    qualifiers="Actual; per licensed bed")
    r2 = _calc(db, "guidance_vs_actual", [target, licensed], as_of=AS_OF)
    assert r2["comparable"] is False


def test_c_stored_schema_per_denominator_refuses_naming_phrase(db):
    for amt, unit, metric, qual in [
        ("1.75", "KG", "Waste generation", "Actual; per occupied bed"),
        ("1.75", "KG", "Waste per occupied bed/month", "Actual"),
        ("1.75", "KG", "Waste not per occupied bed", "Actual"),
        ("1.75", "KG", "Waste generation per tonne", "Actual; per tonne"),
        ("1.75", "KG", "Waste generation per occupied room", "Actual; per occupied room"),
        ("1.75", "L", "Waste generation", "Actual; per occupied bed"),
    ]:
        t = _fact(db, 1, metric="Waste per occupied bed - target", amount="1.64",
                  unit="KG per occupied bed", currency="", basis_value="consolidated",
                  scope_value="company", nature="guidance", qualifiers="T - Target")
        a = _fact(db, 1, metric=metric, amount=amt, unit=unit, currency="",
                  basis_value="consolidated", scope_value="company", nature="actual",
                  qualifiers=qual)
        r = _calc(db, "guidance_vs_actual", _ids(t, a), as_of=AS_OF)
        assert r["comparable"] is False, (metric, qual)
        if unit != "L":
            assert "occupied bed" in " ".join(r["checks_failed"]) or "per " in " ".join(r["checks_failed"])


def test_c_trap_stored_title_variants_refuse_naming_denominator(db):
    t = _fact(db, 1, metric="Waste", amount="120", unit="KG per occupied bed", currency="",
              basis_value="consolidated", scope_value="company", nature="actual", page=4)
    for page, qual in ((3, None), (4, "not per occupied bed")):
        a = _fact(db, 1, metric="Waste", amount="100", unit="KG", currency="",
                  basis_value="consolidated", scope_value="company", nature="actual",
                  qualifiers=qual, page=page)
        r = _calc(db, "delta", _ids(t, a), as_of=AS_OF)
        assert r["comparable"] is False, (page, qual)
        assert "occupied bed" in " ".join(r["checks_failed"])
        rev = _calc(db, "delta", _ids(a, t), as_of=AS_OF)
        assert rev["comparable"] is False
        assert "occupied bed" in " ".join(rev["checks_failed"])
    lic = _fact(db, 1, metric="Waste", amount="100", unit="KG", currency="",
                basis_value="consolidated", scope_value="company", nature="actual",
                qualifiers="per licensed bed", page=4)
    r2 = _calc(db, "delta", _ids(t, lic), as_of=AS_OF)
    assert r2["comparable"] is False


def test_c_trap_symmetric_missing_denominator_refuses_both_orders(db):
    for inputs in (
        [_man(metric="Waste", amount="1.64", unit="KG", currency="", nature="guidance"),
         _man(metric="Waste generation", amount="1.75", unit="KG per occupied bed",
              currency="", nature="actual")],
        [_man(metric="Waste", amount="1.64", unit="KG per occupied bed",
              currency="", nature="guidance"),
         _man(metric="Waste generation", amount="1.75", unit="KG", currency="",
              nature="actual")],
    ):
        r = _calc(db, "guidance_vs_actual", inputs, as_of=AS_OF)
        assert r["comparable"] is False
        assert "occupied bed" in " ".join(r["checks_failed"])


def test_c_trap_custom_base_and_denominator_mismatch_refuse(db):
    r = _calc(db, "delta", [
        _man(metric="Load", amount="1.64", unit="widgets per occupied bed", currency=""),
        _man(metric="Load", amount="1.75", unit="gadgets", currency="", qualifiers="per occupied bed"),
    ], as_of=AS_OF)
    assert r["comparable"] is False


# ---------------------------------------------------------------- D: refusal operands

def _assert_operands(r, names, amounts, units):
    ops = r.get("operands")
    assert isinstance(ops, list) and len(ops) == len(names), r.get("checks_failed")
    for i, (item, name, amount, unit) in enumerate(zip(ops, names, amounts, units), 1):
        assert item["operand"] == i
        assert item["printed_name"] == name and item["metric"] == name
        assert item["printed_amount"] == amount and item["amount_raw"] == amount
        assert item["printed_unit"] == (unit or None)


@pytest.mark.parametrize("ma,mb", [
    ("Coaches production", "Dispatches"),
    ("Production", "Deliveries"),
    ("Manufactured units", "Dispatches"),
    ("Orders Received", "Order Book"),
    ("Installed Capacity", "Capacity Utilisation"),
    ("Unit Production", "Dispatch"),
])
def test_d_manual_production_vs_dispatch_refusal_keeps_operands(db, ma, mb):
    r = _calc(db, "guidance_vs_actual", [
        _man(metric=ma, amount="120", unit="coaches", currency="", nature="guidance"),
        _man(metric=mb, amount="64", unit="coaches", currency="", nature="actual"),
    ], as_of=AS_OF)
    assert r["comparable"] is False and r["refused"] is True
    _assert_operands(r, [ma, mb], ["120", "64"], ["coaches", "coaches"])
    rev = _calc(db, "delta", [
        _man(metric=ma, amount="120", unit="coaches", currency=""),
        _man(metric=mb, amount="64", unit="coaches", currency=""),
    ], as_of=AS_OF)
    assert rev["comparable"] is False
    _assert_operands(rev, [ma, mb], ["120", "64"], ["coaches", "coaches"])


def test_d_manual_counted_addition_and_delta_refusal_operands(db):
    r = _calc(db, "guidance_vs_actual", [
        _man(metric="Collection centers", amount="~800", unit="collection centers", currency="",
             nature="guidance", qualifiers="on track to add; across both brands"),
        _man(metric="Patient Service Centers (PSC's)", amount="6,607", unit="", currency="",
             nature="actual"),
    ], as_of=AS_OF)
    assert r["comparable"] is False
    _assert_operands(r, ["Collection centers", "Patient Service Centers (PSC's)"],
                     ["~800", "6,607"], ["collection centers", ""])
    d = _calc(db, "delta", [
        _man(metric="Patient Service Centers (PSC's)", amount="6,607", unit="", currency=""),
        _man(metric="Patient Service Centers (PSC's)", amount="5,762", unit="PSC's", currency=""),
    ], as_of=AS_OF)
    assert d["comparable"] is False
    _assert_operands(d, ["Patient Service Centers (PSC's)", "Patient Service Centers (PSC's)"],
                     ["6,607", "5,762"], ["", "PSC's"])


def test_d_stored_schema_refusal_keeps_operands_order_and_fields(db):
    a = _fact(db, 1, metric="Coaches production", amount="120", unit="coaches", currency="",
              basis_value="consolidated", scope_value="company", nature="guidance", page=1)
    b = _fact(db, 1, metric="Dispatches", amount="64", unit="coaches", currency="",
              basis_value="consolidated", scope_value="company", nature="actual", page=2)
    r = _calc(db, "guidance_vs_actual", _ids(a, b), as_of=AS_OF)
    assert r["comparable"] is False and r["refused"] is True
    _assert_operands(r, ["Coaches production", "Dispatches"], ["120", "64"], ["coaches", "coaches"])
    assert [o["fact_id"] for o in r["operands"]] == [a, b]
    assert [o["page"] for o in r["operands"]] == [1, 2]
    rev = _calc(db, "guidance_vs_actual", _ids(b, a), as_of=AS_OF)
    assert rev["refused"] is True
    assert [o["fact_id"] for o in rev["operands"]] == [b, a]
    _assert_operands(rev, ["Dispatches", "Coaches production"], ["64", "120"], ["coaches", "coaches"])


def test_d_differing_nouns_and_nature_refusal_operands(db):
    r = _calc(db, "delta", [
        _man(metric="Fleet", amount="120", unit="coaches", currency=""),
        _man(metric="Fleet", amount="64", unit="wagons", currency=""),
    ], as_of=AS_OF)
    assert r["comparable"] is False
    _assert_operands(r, ["Fleet", "Fleet"], ["120", "64"], ["coaches", "wagons"])
    r2 = _calc(db, "guidance_vs_actual", [
        _man(metric="New labs", amount="120", unit="labs", currency="", nature="actual"),
        _man(metric="New labs", amount="64", unit="labs", currency="", nature="actual"),
    ], as_of=AS_OF)
    assert r2["comparable"] is False
    _assert_operands(r2, ["New labs", "New labs"], ["120", "64"], ["labs", "labs"])


# ---------------------------------------------------------------- E: issuer name + basis suffix

def test_review7_e_short_distinct_legal_name_refused(db):
    hint = _fact(db, 3, metric="Revenue from Operations", amount="100", basis_value="consolidated",
                 scope_value=None, scope_status="unsettled", hint_scope_value="company",
                 hint_scope_name="Gamma Pvt Ltd (consolidated)")
    whole = _fact(db, 3, metric="Revenue from Operations", amount="200", basis_value="consolidated",
                  scope_value="company")
    r = _calc(db, "delta", _ids(hint, whole), as_of=AS_OF)
    assert r["comparable"] is False and r["refused"] is True


def test_review7_e_exact_issuer_suffix_allowed_and_conflicting_standalone_refused(db):
    hint = _fact(db, 3, metric="Revenue from Operations", amount="100", basis_value="consolidated",
                 scope_value=None, scope_status="unsettled", hint_scope_value="company",
                 hint_scope_name="The Gamma Turbines Limited (consolidated)")
    whole = _fact(db, 3, metric="Revenue from Operations", amount="200", basis_value="consolidated",
                  scope_value="company")
    r = _calc(db, "delta", _ids(hint, whole), as_of=AS_OF)
    assert r["comparable"] is True and r["max_confidence"] == "cautious"
    assert "unconfirmed_part_matched_issuer" in r["not_proven"]
    bad = _fact(db, 3, metric="Revenue from Operations", amount="100", basis_value="standalone",
                scope_value=None, scope_status="unsettled", hint_scope_value="company",
                hint_scope_name="The Gamma Turbines Limited (consolidated)")
    r2 = _calc(db, "delta", _ids(bad, whole), as_of=AS_OF)
    assert r2["comparable"] is False
    assert any("basis_mismatch" in c for c in r2["checks_failed"])


def test_e_positive_missing_basis_from_suffix_stored_and_manual(db):
    a = _fact(db, 3, metric="Revenue from Operations", amount="100", basis_value=None,
              scope_value=None, scope_status="unsettled", hint_scope_value="company",
              hint_scope_name="The Gamma Turbines Limited (consolidated)")
    b = _fact(db, 3, metric="Revenue from Operations", amount="200", basis_value=None,
              scope_value=None, scope_status="unsettled", hint_scope_value="company",
              hint_scope_name="The Gamma Turbines Limited (consolidated)")
    r = _calc(db, "delta", _ids(a, b), as_of=AS_OF)
    assert r["comparable"] is True
    assert "hint_basis_from_entity_name" in r["not_proven"]
    m1 = _man(SHA_C, metric="Revenue from Operations", amount="100", basis=None,
              scope_name="The Gamma Turbines Limited (consolidated)")
    m2 = _man(SHA_C, metric="Revenue from Operations", amount="200", basis=None)
    r2 = _calc(db, "delta", [m1, m2], as_of=AS_OF)
    assert r2["refused"] and "basis_not_stated_against_explicit_basis" in r2["checks_failed"]
    assert "hint_basis_from_entity_name" in r2["not_proven"]
    assert _calc(db, "delta", [m1, {**m2, "basis": "consolidated"}], as_of=AS_OF)["comparable"]


def test_e_positive_scope_name_suffix_canonicalises(db):
    a = _fact(db, 3, metric="Revenue from Operations", amount="100",
              basis_value="consolidated", scope_value="company",
              scope_name="The Gamma Turbines Limited (consolidated)")
    b = _fact(db, 3, metric="Revenue from Operations", amount="200",
              basis_value="consolidated", scope_value="company")
    r = _calc(db, "delta", _ids(a, b), as_of=AS_OF)
    assert r["comparable"] is True
    assert r["max_confidence"] == "cautious"


@pytest.mark.parametrize("entity", [
    "Gamma Pvt Ltd (consolidated)",
    "Gamma Holdings (consolidated)",
    "Gamma Turbines Power (consolidated)",
    "Gamma Turbines Ltd (consolidated)",
    "Alpha Turbines Limited (consolidated)",
    "The Gamma Turbines Limited Europe (consolidated)",
    "The Gamma Turbines Limited (consolidated) Logistics",
    "The Gamma Turbines Limited (subsidiary)",
    "The Gamma Turbines Limited (consolidated) (standalone)",
    "(consolidated)",
    "Gamma (consolidated)",
])
def test_e_trap_entity_with_basis_suffix_that_is_not_exact_issuer_refuses(db, entity):
    hint = _fact(db, 3, metric="Revenue from Operations", amount="100", basis_value="consolidated",
                 scope_value=None, scope_status="unsettled", hint_scope_value="company",
                 hint_scope_name=entity)
    whole = _fact(db, 3, metric="Revenue from Operations", amount="200", basis_value="consolidated",
                  scope_value="company")
    r = _calc(db, "delta", _ids(hint, whole), as_of=AS_OF)
    assert r["comparable"] is False, entity


@pytest.mark.parametrize("entity", [
    "The Gamma Turbines Limited \u5317\u4eac",
    "The Gamma Turbines Limited \u092d\u093e\u0930\u0924",
    "The Gamma Turbines LLC",
    "The Gamma Turbines Inc",
    "The Gamma Turbines Private Limited",
    "The Gamma Turbines",
    "The Gamma Turbines Limited+",
])
@pytest.mark.parametrize("flip", [False, True])
def test_review9_e_other_script_place_or_legal_form_refuses(db, entity, flip):
    name = entity + " (consolidated)"
    kw = dict(metric="Revenue from Operations")
    whole = _fact(db, 3, amount="200", basis_value="consolidated", scope_value="company", **kw)
    for stored in (
        dict(scope_value=None, scope_status="unsettled", hint_scope_value="company", hint_scope_name=name),
        dict(scope_value="company", scope_name=name),
    ):
        part = _fact(db, 3, amount="100", basis_value="consolidated", **stored, **kw)
        pair = (whole, part) if flip else (part, whole)
        assert _calc(db, "delta", _ids(*pair), as_of=AS_OF)["comparable"] is False
    pair = [_man(SHA_C, amount="100", basis="consolidated", scope_name=name, **kw),
            _man(SHA_C, amount="200", basis="consolidated", **kw)]
    assert _calc(db, "delta", pair[::-1] if flip else pair, as_of=AS_OF)["comparable"] is False


@pytest.mark.parametrize("entity", [
    "The Gamma Turbines Limited", "THE GAMMA TURBINES LTD.", "The  Gamma Turbines, Ltd"])
@pytest.mark.parametrize("flip", [False, True])
def test_review9_e_exact_issuer_spellings_still_compute(db, entity, flip):
    kw = dict(metric="Revenue from Operations", basis_value="consolidated")
    hint = _fact(db, 3, amount="100", scope_value=None, scope_status="unsettled",
                 hint_scope_value="company", hint_scope_name=entity + " (consolidated)", **kw)
    whole = _fact(db, 3, amount="200", scope_value="company", **kw)
    pair = (whole, hint) if flip else (hint, whole)
    assert _calc(db, "delta", _ids(*pair), as_of=AS_OF)["comparable"] is True


def test_review10_11_e_only_legal_spelling_case_and_spacing_are_neutral():
    from reality_engine.scripts.deck_second_order.calculate_tool import _registered_name_key as key
    seps = [".", "/", "-", " ", ",", ":", "", " / ", " - ", " . ", ". ", " ,", "(", " (", "'", "+", "\u2013", "\u00b7", "\u200b"]
    for left, right in (("1", "5"), ("A", "B"), ("A", "5"), ("5", "A")):
        names = [f"Gamma {left}{x}{right} Limited" for x in seps]
        assert len({key(n) for n in names}) == len(names), (left, right)
    same = ["Gamma 1.5 Private Limited", "GAMMA 1.5 PVT. LTD.", "Gamma  1.5, Pvt Ltd", "gamma 1.5 Private Ltd."]
    assert len({key(n) for n in same}) == 1
    assert key("L & T Limited") == key("L and T Ltd") == key("L&T Ltd")
    twins = ["Gamma 12 Limited", "Gamma 1\u00b2 Limited", "Gamma 1\u2082 Limited", "Gamma \u2460\u2461 Limited",
             "Gamma \u216b Limited", "Gamma XII Limited", "Gamma \uff11\uff12 Limited"]
    assert len({key(n) for n in twins}) == len(twins)
    assert key("Stra\u00dfe Limited") != key("Strasse Limited")
    assert key("") == key(None) == ""


def test_e_trap_basis_conflict_real_part_and_manual_refuse(db):
    part = _fact(db, 3, metric="Revenue from Operations", amount="100", scope_value="segment",
                 scope_name="The Gamma Turbines Limited (consolidated)", basis_value="consolidated")
    whole = _fact(db, 2, metric="Revenue from Operations", amount="200", basis_value="consolidated")
    r = _calc(db, "delta", _ids(part, whole), as_of=AS_OF)
    assert r["comparable"] is False
    conflict = _fact(db, 3, metric="Revenue from Operations", amount="100", basis_value="standalone",
                     scope_value="company", scope_name="The Gamma Turbines Limited (consolidated)")
    r2 = _calc(db, "delta", _ids(conflict, whole), as_of=AS_OF)
    assert r2["comparable"] is False
    assert any("scope_name_basis_mismatch" in c for c in r2["checks_failed"])
    m1 = _man(SHA_C, metric="Revenue from Operations", amount="100", basis="standalone",
              scope_name="The Gamma Turbines Limited (consolidated)")
    m2 = _man(SHA_C, metric="Revenue from Operations", amount="200", basis="consolidated")
    r3 = _calc(db, "delta", [m1, m2], as_of=AS_OF)
    assert r3["comparable"] is False


# ---------------------------------------------------------------- F: quarter vs year margins

def test_f_positive_same_company_quarter_vs_year_margin_stored(db):
    a1 = _fact(db, 3, metric="EBITDA", amount="500", period="FY26", period_type="year",
               period_start="2025-04-01", period_end="2026-03-31")
    a2 = _fact(db, 3, metric="Total Income", amount="2000", period="FY26", period_type="year",
               period_start="2025-04-01", period_end="2026-03-31")
    b1 = _fact(db, 4, metric="EBITDA", amount="100", period="Q1 FY26", period_type="quarter",
               period_start="2025-04-01", period_end="2025-06-30")
    b2 = _fact(db, 4, metric="Total Income", amount="500", period="Q1 FY26", period_type="quarter",
               period_start="2025-04-01", period_end="2025-06-30")
    r = _calc(db, "margin_delta", _ids(a1, a2, b1, b2), as_of=AS_OF)
    assert r["comparable"] is True and r["max_confidence"] == "cautious"
    assert r["value"] == pytest.approx(5.0)
    assert _first_line(r) == "a quarter against a full year"
    assert r["differences"][0] == "a quarter against a full year"


def test_f_positive_same_company_quarter_vs_year_margin_manual(db):
    inputs = [
        _man(SHA_A, metric="EBITDA", amount="1,375", period="FY26", period_type="year",
             period_start="2025-04-01", period_end="2026-03-31"),
        _man(SHA_A, metric="Revenue from Operations", amount="5,500", period="FY26",
             period_type="year", period_start="2025-04-01", period_end="2026-03-31"),
        _man(SHA_A, metric="EBITDA", amount="1,000", period="Q1 FY26", period_type="quarter",
             period_start="2025-04-01", period_end="2025-06-30"),
        _man(SHA_A, metric="Revenue from Operations", amount="5,000", period="Q1 FY26",
             period_type="quarter", period_start="2025-04-01", period_end="2025-06-30"),
    ]
    r = _calc(db, "margin_delta", inputs, as_of=AS_OF)
    assert r["comparable"] is True and r["max_confidence"] == "cautious"
    assert r["value"] == pytest.approx(5.0)
    assert "a quarter against a full year" in _first_line(r)


def test_f_trap_cross_company_quarter_vs_year_refuses(db):
    a1 = _fact(db, 1, metric="EBITDA", amount="500", period="FY26", period_type="year",
               period_start="2025-04-01", period_end="2026-03-31")
    a2 = _fact(db, 1, metric="Total Income", amount="2000", period="FY26", period_type="year",
               period_start="2025-04-01", period_end="2026-03-31")
    b1 = _fact(db, 2, metric="EBITDA", amount="100", period="Q1 FY26", period_type="quarter",
               period_start="2025-04-01", period_end="2025-06-30")
    b2 = _fact(db, 2, metric="Total Income", amount="500", period="Q1 FY26", period_type="quarter",
               period_start="2025-04-01", period_end="2025-06-30")
    r = _calc(db, "margin_delta", _ids(a1, a2, b1, b2), as_of=AS_OF)
    assert r["comparable"] is False


def test_f_traps_same_issuer_wrong_period_pairs_refuse(db):
    def facts(pt_a, pe_a, ps_a, pt_b, pe_b, ps_b, per_a="FY26", per_b="Q1 FY26"):
        return [
            _fact(db, 3, metric="EBITDA", amount="500", period=per_a, period_type=pt_a,
                  period_start=ps_a, period_end=pe_a),
            _fact(db, 3, metric="Total Income", amount="2000", period=per_a, period_type=pt_a,
                  period_start=ps_a, period_end=pe_a),
            _fact(db, 4, metric="EBITDA", amount="100", period=per_b, period_type=pt_b,
                  period_start=ps_b, period_end=pe_b),
            _fact(db, 4, metric="Total Income", amount="500", period=per_b, period_type=pt_b,
                  period_start=ps_b, period_end=pe_b),
        ]
    # half vs quarter
    r = _calc(db, "margin_delta", _ids(*facts(
        "half", "2025-09-30", "2025-04-01", "quarter", "2025-06-30", "2025-04-01",
        "H1 FY26", "Q1 FY26")), as_of=AS_OF)
    assert r["comparable"] is False and any("margin_delta_period_type_mismatch" in c for c in r["checks_failed"])
    # half vs year
    r = _calc(db, "margin_delta", _ids(*facts(
        "year", "2026-03-31", "2025-04-01", "half", "2025-09-30", "2025-04-01",
        "FY26", "H1 FY26")), as_of=AS_OF)
    assert r["comparable"] is False and any("margin_delta_period_type_mismatch" in c for c in r["checks_failed"])
    # point vs quarter
    r = _calc(db, "margin_delta", _ids(*facts(
        "point", "2026-03-31", None, "quarter", "2025-06-30", "2025-04-01",
        "As on March 31, 2026", "Q1 FY26")), as_of=AS_OF)
    assert r["comparable"] is False
    # quarter vs nine months
    r = _calc(db, "margin_delta", _ids(*facts(
        "quarter", "2025-06-30", "2025-04-01", "nine_months", "2025-12-31", "2025-04-01",
        "Q1 FY26", "9M FY26")), as_of=AS_OF)
    assert r["comparable"] is False and any("margin_delta_period_type_mismatch" in c for c in r["checks_failed"])


def test_f_traps_basis_scope_numerator_denominator_and_dates_refuse(db):
    # basis mismatch
    a1 = _fact(db, 3, metric="EBITDA", amount="500", period="FY26", period_type="year",
               period_start="2025-04-01", period_end="2026-03-31")
    a2 = _fact(db, 3, metric="Total Income", amount="2000", period="FY26", period_type="year",
               period_start="2025-04-01", period_end="2026-03-31")
    b1 = _fact(db, 4, metric="EBITDA", amount="100", period="Q1 FY26", period_type="quarter",
               period_start="2025-04-01", period_end="2025-06-30", basis_value="standalone")
    b2 = _fact(db, 4, metric="Total Income", amount="500", period="Q1 FY26", period_type="quarter",
               period_start="2025-04-01", period_end="2025-06-30")
    r = _calc(db, "margin_delta", _ids(a1, a2, b1, b2), as_of=AS_OF)
    assert r["comparable"] is False and any("basis" in c for c in r["checks_failed"])
    # scope mismatch
    b3 = _fact(db, 4, metric="EBITDA", amount="100", period="Q1 FY26", period_type="quarter",
               period_start="2025-04-01", period_end="2025-06-30", scope_value="segment",
               scope_name="Rotors")
    r = _calc(db, "margin_delta", _ids(a1, a2, b3, b2), as_of=AS_OF)
    assert r["comparable"] is False and any("scope" in c for c in r["checks_failed"])
    # numerator mismatch
    b4 = _fact(db, 4, metric="PAT", amount="100", period="Q1 FY26", period_type="quarter",
               period_start="2025-04-01", period_end="2025-06-30")
    r = _calc(db, "margin_delta", _ids(a1, a2, b4, b2), as_of=AS_OF)
    assert r["comparable"] is False and any("numerator_mismatch" in c for c in r["checks_failed"])
    # gross denominator refused
    b5 = _fact(db, 4, metric="Gross Revenue", amount="500", period="Q1 FY26", period_type="quarter",
               period_start="2025-04-01", period_end="2025-06-30")
    r = _calc(db, "margin_delta", _ids(a1, a2, b1, b5), as_of=AS_OF)
    assert r["comparable"] is False
    # missing dates refused
    a1n = _fact(db, 3, metric="EBITDA", amount="500", period="FY26", period_type="year",
                period_start=None, period_end=None)
    a2n = _fact(db, 3, metric="Total Income", amount="2000", period="FY26", period_type="year",
                period_start=None, period_end=None)
    r = _calc(db, "margin_delta", _ids(a1n, a2n, b1, b2), as_of=AS_OF)
    assert r["comparable"] is False


def test_f_traps_amount_ops_quarter_vs_year_refuse(db):
    a = _fact(db, 1, metric="Total Income", amount="400")
    b = _fact(db, 1, metric="Total Income", amount="2000", period="FY26", period_type="year",
              period_start="2025-04-01", period_end="2026-03-31")
    for op in ("delta", "pct_change", "rank", "spread_bps"):
        r = _calc(db, op, _ids(a, b), as_of=AS_OF)
        assert r["comparable"] is False and r["refused"] is True, op
    r = _calc(db, "margin_pct", _ids(
        _fact(db, 1, metric="EBITDA", amount="100"),
        _fact(db, 1, metric="Total Income", amount="2000", period="FY26", period_type="year",
              period_start="2025-04-01", period_end="2026-03-31")), as_of=AS_OF)
    assert r["comparable"] is False
    r = _calc(db, "guidance_vs_actual", _ids(
        _fact(db, 1, metric="Total Income", amount="400", nature="guidance"),
        _fact(db, 1, metric="Total Income", amount="2000", period="FY26", period_type="year",
              period_start="2025-04-01", period_end="2026-03-31", nature="actual")), as_of=AS_OF)
    assert r["comparable"] is False


def test_f_manual_traps_period_basis_scope_numerator_refuse(db):
    def legs(num2="EBITDA", den2="Revenue from Operations", ptype2="quarter", p2="Q1 FY26",
             s2="2025-04-01", e2="2025-06-30", basis2="consolidated", scope2="company"):
        return [
            _man(SHA_A, metric="EBITDA", amount="1,375", period="FY26", period_type="year",
                 period_start="2025-04-01", period_end="2026-03-31"),
            _man(SHA_A, metric="Revenue from Operations", amount="5,500", period="FY26",
                 period_type="year", period_start="2025-04-01", period_end="2026-03-31"),
            _man(SHA_A, metric=num2, amount="1,000", period=p2, period_type=ptype2,
                 period_start=s2, period_end=e2, basis=basis2, scope=scope2),
            _man(SHA_A, metric=den2, amount="5,000", period=p2, period_type=ptype2,
                 period_start=s2, period_end=e2, basis=basis2, scope=scope2),
        ]
    assert _calc(db, "margin_delta", legs(basis2="standalone"), as_of=AS_OF)["comparable"] is False
    assert _calc(db, "margin_delta", legs(scope2="segment"), as_of=AS_OF)["comparable"] is False
    assert _calc(db, "margin_delta", legs(num2="PAT"), as_of=AS_OF)["comparable"] is False
    assert _calc(db, "margin_delta", legs(ptype2="half", p2="H1 FY26",
                                          e2="2025-09-30"), as_of=AS_OF)["comparable"] is False
    assert _calc(db, "margin_delta", legs(den2="Gross Revenue"), as_of=AS_OF)["comparable"] is False


# ---------------------------------------------------------------- reverse-order symmetry

def _rev_inputs(op, inputs):
    if op == "margin_delta":
        return inputs[2:] + inputs[:2]
    return list(reversed(inputs))


def _norm_check(c):
    import re
    c = re.sub(r"input_\d+", "input_N", c)
    c = re.sub(r"leg_\d+", "leg_N", c)
    return c


def _sym_cases(db):
    """All review reproductions and synthetic cases (stored + manual) for both orders."""
    # stored fixtures
    a_t = _fact(db, 1, metric="Total Income", amount="400")
    b_r = _fact(db, 2, metric="Revenue from Operations", amount="1000")
    e1 = _fact(db, 3, metric="EBITDA", amount="100", period="FY26", period_type="year",
               period_start="2025-04-01", period_end="2026-03-31")
    t1 = _fact(db, 3, metric="Total Income", amount="400", period="FY26", period_type="year",
               period_start="2025-04-01", period_end="2026-03-31")
    f5 = _fact(db, 3, metric="Revenue", amount="500", period="FY26", period_type="year",
               period_start="2025-04-01", period_end="2026-03-31")
    e2 = _fact(db, 3, metric="EBITDA", amount="200", period="Q1 FY26", period_type="quarter",
               period_start="2025-04-01", period_end="2025-06-30")
    r2 = _fact(db, 3, metric="Revenue from Operations", amount="1000", period="Q1 FY26",
               period_type="quarter", period_start="2025-04-01", period_end="2025-06-30")
    f_a1 = _fact(db, 3, metric="EBITDA", amount="500", period="FY26", period_type="year",
                 period_start="2025-04-01", period_end="2026-03-31")
    f_a2 = _fact(db, 3, metric="Total Income", amount="2000", period="FY26", period_type="year",
                 period_start="2025-04-01", period_end="2026-03-31")
    f_b1 = _fact(db, 4, metric="EBITDA", amount="100", period="Q1 FY26", period_type="quarter",
                 period_start="2025-04-01", period_end="2025-06-30")
    f_b2 = _fact(db, 4, metric="Total Income", amount="500", period="Q1 FY26", period_type="quarter",
                 period_start="2025-04-01", period_end="2025-06-30")
    e_hint = _fact(db, 3, metric="Revenue from Operations", amount="100", basis_value="consolidated",
                   scope_value=None, scope_status="unsettled", hint_scope_value="company",
                   hint_scope_name="The Gamma Turbines Limited (consolidated)")
    e_whole = _fact(db, 3, metric="Revenue from Operations", amount="200", basis_value="consolidated",
                    scope_value="company")
    return [
        # review executions
        ("margin_delta", _ids(e1, t1, e2, r2)),          # review 1 (matching fact f5)
        ("margin_delta", _ids(
            _fact(db, 3, metric="EBITDA", amount="100", period="FY26", period_type="year",
                  period_start="2025-04-01", period_end="2026-03-31"),
            _fact(db, 3, metric="Total Income", amount="400", period="FY26", period_type="year",
                  period_start="2025-04-01", period_end="2026-03-31"),
            _fact(db, 3, metric="EBITDA", amount="200", period="Q1 FY26", period_type="quarter",
                  period_start="2025-04-01", period_end="2025-06-30"),
            _fact(db, 3, metric="Revenue from Operations", amount="1000", period="Q1 FY26",
                  period_type="quarter", period_start="2025-04-01", period_end="2025-06-30"),
        )),  # A+F positive
        ("rank", [_man(SHA_A, metric="Total Income", amount="400", scope_name="West Works"),
                  _man(SHA_B, metric="Revenue from Operations", amount="1000", scope_name="West Works")]),
        ("delta", _ids(
            _fact(db, 3, metric="Total Income", amount="400", period="Q4", period_type="quarter",
                  period_start="2026-01-01", period_end="2026-03-31"),
            _fact(db, 4, metric="Revenue from Operations", amount="1000", period="Q4",
                  period_type="quarter", period_start="2025-01-01", period_end="2025-03-31"),
        )),  # review 2
        ("delta", _ids(e_hint, e_whole)),                  # review 7 exact E + A? no
        ("margin_delta", _ids(f_a1, f_a2, f_b1, f_b2)),    # F positive
        ("delta", _ids(a_t, b_r)),                         # A positive cross delta
        ("ratio", _ids(a_t, b_r)),                         # A positive cross ratio
        ("rank", _ids(a_t, b_r)),                          # A positive cross rank
        ("delta", [_man(SHA_A, metric="Total Income", amount="400"),
                   _man(SHA_B, metric="Revenue from Operations", amount="1000")]),
        ("ratio", [_man(SHA_A, metric="Total Income", amount="400"),
                   _man(SHA_B, metric="Revenue from Operations", amount="1000")]),
        ("rank", [_man(SHA_A, metric="Total Income", amount="400"),
                  _man(SHA_B, metric="Revenue from Operations", amount="1000")]),
        ("margin_delta", [_man(SHA_A, metric="EBITDA", amount="100"),
                          _man(SHA_A, metric="Total Income", amount="400"),
                          _man(SHA_B, metric="EBITDA", amount="200"),
                          _man(SHA_B, metric="Revenue from Operations", amount="1000")]),
        # A traps stored/manual
        ("delta", _ids(
            _fact(db, 1, metric="Total Income", amount="400"),
            _fact(db, 2, metric="Gross Revenue", amount="1000"))),
        ("rank", _ids(
            _fact(db, 1, metric="Total Income", amount="400"),
            _fact(db, 2, metric="Other Income", amount="1000"))),
        ("pct_change", [_man(SHA_A, metric="Total Income", amount="400"),
                        _man(SHA_B, metric="Revenue from Operations", amount="1000")]),
        ("guidance_vs_actual", [_man(SHA_A, metric="Total Income", amount="400", nature="guidance"),
                                _man(SHA_B, metric="Revenue from Operations", amount="1000", nature="actual")]),
        ("spread_bps", [_man(SHA_A, metric="Total Income", amount="400"),
                        _man(SHA_B, metric="Revenue from Operations", amount="1000")]),
        ("delta", [_man(SHA_A, metric="Total Income", amount="400", basis="consolidated"),
                   _man(SHA_B, metric="Revenue from Operations", amount="1000", basis="standalone")]),
        ("rank", [_man(SHA_A, metric="Total Income", amount="400", scope="company", scope_name="West Works"),
                  _man(SHA_B, metric="Revenue from Operations", amount="1000", scope="company", scope_name="West Works")]),
        # E traps
        ("delta", _ids(
            _fact(db, 3, metric="Revenue from Operations", amount="100", basis_value="consolidated",
                  scope_value=None, scope_status="unsettled", hint_scope_value="company",
                  hint_scope_name="Gamma Pvt Ltd (consolidated)"),
            e_whole)),
        ("delta", _ids(
            _fact(db, 3, metric="Revenue from Operations", amount="100", basis_value="standalone",
                  scope_value=None, scope_status="unsettled", hint_scope_value="company",
                  hint_scope_name="The Gamma Turbines Limited (consolidated)"),
            e_whole)),
        # C traps
        ("guidance_vs_actual", [
            _man(metric="Waste per occupied bed - target", amount="1.64", unit="KG per occupied bed",
                 currency="", nature="guidance", qualifiers="T - Target"),
            _man(metric="Waste generation", amount="1.75", unit="KG", currency="",
                 nature="actual", qualifiers="Actual; per occupied bed")]),
        ("guidance_vs_actual", [
            _man(metric="Waste", amount="1.64", unit="KG", currency="", nature="guidance"),
            _man(metric="Waste generation", amount="1.75", unit="KG per occupied bed",
                 currency="", nature="actual")]),
        # D traps
        ("guidance_vs_actual", [
            _man(metric="Coaches production", amount="120", unit="coaches", currency="", nature="guidance"),
            _man(metric="Dispatches", amount="64", unit="coaches", currency="", nature="actual")]),
        ("delta", [
            _man(metric="Fleet", amount="120", unit="coaches", currency=""),
            _man(metric="Fleet", amount="64", unit="wagons", currency="")]),
        # F traps
        ("margin_delta", [
            _man(SHA_A, metric="EBITDA", amount="1,375", period="FY26", period_type="year",
                 period_start="2025-04-01", period_end="2026-03-31"),
            _man(SHA_A, metric="Revenue from Operations", amount="5,500", period="FY26",
                 period_type="year", period_start="2025-04-01", period_end="2026-03-31"),
            _man(SHA_A, metric="EBITDA", amount="1,000", period="Q1 FY26", period_type="quarter",
                 period_start="2025-04-01", period_end="2025-06-30", basis="standalone"),
            _man(SHA_A, metric="Revenue from Operations", amount="5,000", period="Q1 FY26",
                 period_type="quarter", period_start="2025-04-01", period_end="2025-06-30",
                 basis="standalone")]),
        ("delta", [
            _man(metric="Total Income", amount="400"),
            _man(metric="Total Income", amount="2000", period="FY26", period_type="year",
                 period_start="2025-04-01", period_end="2026-03-31")]),
        # more stored/manual variants from each rule
        ("delta", _ids(
            _fact(db, 3, metric="Total Income", amount="400", period="Q4 FY26",
                  period_start="2026-01-01", period_end="2026-03-31"),
            _fact(db, 4, metric="Revenue from Operations", amount="1000", period="Q1 FY26",
                  period_start="2025-04-01", period_end="2025-06-30"))),
        ("delta", _ids(
            _fact(db, 1, metric="Total Income", amount="400", period="Q4 FY26",
                  period_type="quarter", period_start="2026-01-01", period_end="2026-03-31"),
            _fact(db, 2, metric="Revenue from Operations", amount="1000", period="FY26",
                  period_type="year", period_start="2025-04-01", period_end="2026-03-31"))),
        ("delta", _ids(
            _fact(db, 3, metric="Revenue from Operations", amount="100", basis_value="consolidated",
                  scope_value=None, scope_status="unsettled", hint_scope_value="company",
                  hint_scope_name="The Gamma Turbines Limited (consolidated)"),
            _fact(db, 3, metric="Revenue from Operations", amount="200", basis_value=None,
                  scope_value=None, scope_status="unsettled", hint_scope_value="company",
                  hint_scope_name="The Gamma Turbines Limited (consolidated)"))),
        ("delta", _ids(
            _fact(db, 3, metric="Revenue from Operations", amount="100",
                  scope_value="company", scope_name="The Gamma Turbines Limited (consolidated)"),
            _fact(db, 3, metric="Revenue from Operations", amount="200", scope_value="company"))),
        ("rank", _ids(
            _fact(db, 1, metric="Total Income", amount="400"),
            _fact(db, 2, metric="Revenue from Operations", amount="1000"),
            _fact(db, 5, metric="Other Income", amount="500"))),
        ("spread_bps", [_man(SHA_A, metric="Total Income", amount="400"),
                        _man(SHA_B, metric="Revenue from Operations", amount="1000")]),
        ("pct_change", _ids(
            _fact(db, 1, metric="Total Income", amount="400"),
            _fact(db, 1, metric="Total Income", amount="500", period="Q1 FY26",
                  period_start="2025-04-01", period_end="2025-06-30"))),
        ("margin_delta", [_man(SHA_A, metric="EBITDA", amount="1,375",
                               period="FY26", period_type="year",
                               period_start="2025-04-01", period_end="2026-03-31"),
                          _man(SHA_A, metric="Revenue from Operations", amount="5,500",
                               period="FY26", period_type="year",
                               period_start="2025-04-01", period_end="2026-03-31"),
                          _man(SHA_A, metric="PAT", amount="1,000",
                               period="Q1 FY26", period_type="quarter",
                               period_start="2025-04-01", period_end="2025-06-30"),
                          _man(SHA_A, metric="Revenue from Operations", amount="5,000",
                               period="Q1 FY26", period_type="quarter",
                               period_start="2025-04-01", period_end="2025-06-30")]),
        ("margin_delta", [_man(SHA_A, metric="EBITDA", amount="1,375",
                               period="H1 FY26", period_type="half",
                               period_start="2025-04-01", period_end="2025-09-30"),
                          _man(SHA_A, metric="Revenue from Operations", amount="5,500",
                               period="H1 FY26", period_type="half",
                               period_start="2025-04-01", period_end="2025-09-30"),
                          _man(SHA_A, metric="EBITDA", amount="1,000",
                               period="Q1 FY26", period_type="quarter",
                               period_start="2025-04-01", period_end="2025-06-30"),
                          _man(SHA_A, metric="Revenue from Operations", amount="5,000",
                               period="Q1 FY26", period_type="quarter",
                               period_start="2025-04-01", period_end="2025-06-30")]),
    ]


def test_every_case_has_same_result_with_input_order_reversed(db):
    cases = _sym_cases(db)
    assert len(cases) >= 30
    for op, inputs in cases:
        first = _calc(db, op, inputs, as_of=AS_OF)
        rev_inputs = _rev_inputs(op, inputs)
        second = _calc(db, op, rev_inputs, as_of=AS_OF)
        assert first["refused"] == second["refused"], (op, first.get("checks_failed"), second.get("checks_failed"))
        assert first["comparable"] == second["comparable"], (op, first.get("checks_failed"), second.get("checks_failed"))
        if first["comparable"]:
            if op in ("delta", "margin_delta", "spread_bps"):
                assert second["value"] == pytest.approx(-first["value"]), op
            elif op == "ratio":
                assert second["value"] == pytest.approx(1.0 / first["value"]), op
            elif op == "rank":
                assert sorted((e["value"], e["rank"]) for e in first["ranking"]) == \
                       sorted((e["value"], e["rank"]) for e in second["ranking"])
            assert first["max_confidence"] == second["max_confidence"] == "cautious"
            assert first["unit"] == second["unit"]
        else:
            c1 = sorted(_norm_check(c) for c in first["checks_failed"])
            c2 = sorted(_norm_check(c) for c in second["checks_failed"])
            # Base order-sensitive reasons (e.g. guidance_vs_actual expects guidance first)
            # may add to one direction; the core refusal family must be shared.
            assert set(c1) & set(c2), (op, c1, c2)
            # operands preserve each input side in both orders, exact printed fields
            assert len(first.get("operands", [])) == len(inputs)
            assert len(second.get("operands", [])) == len(inputs)
            assert [o["printed_name"] for o in first["operands"]] == \
                   [o["metric"] if isinstance(o.get("metric"), str) else None
                    for o in first["operands"]]
        if op in ("delta", "ratio", "rank", "margin_delta") and first["comparable"] is False:
            # C denominator naming survives both orders
            if "occupied bed" in " ".join(first["checks_failed"]):
                assert "occupied bed" in " ".join(second["checks_failed"])
