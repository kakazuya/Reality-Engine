"""Cross-deck comparative restatement check tests (Fix #2).

Verifies:
- Clear restatement in a later PIT-visible deck refuses with `comparative_restated_in_later_deck`
  naming the restated `fact_id` and offering a rerun `how` option.
- Probable match (basis/scope/measure not identically stated) answers with the restated amount
  shown in `alternatives` and `NOT PROVEN (not sure)` in `say` -- never silent.
- PIT `as_of` hides future restatements; non-triggers (rounding <= 0.5%, basis/scope/owners/
  maturity/guidance/revised_filing/duplicate/superseded) pass with zero false refusals.
- Read-only real-store checks on R1 and controls C1-C4.
"""

from __future__ import annotations

import sqlite3
import zlib
from pathlib import Path

import pytest

from reality_engine.scripts import deck_ask
from reality_engine.scripts.deck_second_order import calculate_tool as ct
from reality_engine.tests.test_deck_calc_overrefusal2 import (  # noqa: F401 - db fixture
    _calc,
    _fact,
    _ids,
    db,
)
from reality_engine.tests.test_deck_calc_two_companies import _reader_row

Q3 = dict(period="Q3FY25", period_start="2024-10-01", period_end="2024-12-31", period_type="quarter")
Q4 = dict(period="Q4FY25", period_start="2025-01-01", period_end="2025-03-31", period_type="quarter")
SHA_Q3 = "a" * 64
SHA_Q4 = "b" * 64
SHA_Q4_DUP = "c" * 64
FILED_Q3 = "2025-01-20T10:00:00"
FILED_Q4 = "2025-04-20T10:00:00"
AS_OF_BEFORE = "2025-03-01"
AS_OF_AFTER = "2025-05-01"

DEV60_RUN = Path("D:/RealityEngine/experiments/deck_dev60_v2_20261223/dev60_v2_run")
EXAM2_RUN = Path("D:/RealityEngine/experiments/deck_exam2_answers/run")


def _add_deck(path: Path, sha: str, known_at: str, quarter: str = "Q4FY25", *,
              isin: str = "INE111A01011", company: str = "Alpha Turbines Ltd",
              symbol: str = "ALPHATURB", duplicate: str = "no", pages: int = 2) -> int:
    con = sqlite3.connect(path)
    cur = con.execute(
        "INSERT INTO deck(sha256, isin, company_name, symbol, exchange, sector, known_at, quarter, "
        "quarter_source, quarter_certain, group_id, duplicate, kind, title, pages, "
        "fact_lo, fact_hi, page_lo, page_hi) "
        "VALUES (?, ?, ?, ?, 'BSE', 'Industrials', ?, ?, 'title', 'yes', ?, ?, 'results', 'T', ?, 1, 100000, 1, 1000)",
        (sha, isin, company, symbol, known_at, quarter, f"G_{sha[:8]}", duplicate, pages),
    )
    did = int(cur.lastrowid)
    txt = zlib.compress(b"Profitability 29,235 28,579 27,872 25,000 1,470 1,470.4 12,000 10,000 20,000")
    for pg in range(1, pages + 1):
        con.execute(
            "INSERT INTO page(deck_id, page, source, heading, slide_heading, text) VALUES (?, ?, 'reader', ?, ?, ?)",
            (did, pg, "Profitability", "Profitability", txt),
        )
    con.commit()
    con.close()
    return did


def _setup_two_decks(path: Path, *, duplicate: str = "no", q3_basis=None, q3_scope="company"):
    con = sqlite3.connect(path)
    con.execute("UPDATE deck SET sha256=?, known_at=?, quarter='Q3FY25' WHERE id=1", (SHA_Q3, FILED_Q3))
    con.commit()
    con.close()
    d2 = _add_deck(path, SHA_Q4, FILED_Q4, "Q4FY25", duplicate=duplicate)
    f_q3 = _fact(path, 1, metric="PAT", amount="29,235", unit="₹ Crores", currency="INR",
                 basis_value=q3_basis, scope_value=q3_scope, **Q3)
    f_q4 = _fact(path, d2, metric="PAT", amount="28,579", unit="₹ Crores", currency="INR",
                 basis_value=q3_basis, scope_value=q3_scope, **Q4)
    return d2, f_q3, f_q4


def test_r2_clear_restatement_refuses_both_orders(db):
    d2, f_q3, f_q4 = _setup_two_decks(db)
    f_restated = _fact(
        db, d2, page=1, metric="PAT", amount="27,872", unit="₹ Crores", currency="INR",
        basis_value=None, scope_value="company", qualifiers="Q3FY25 restated for discontinued operations",
        **Q3,
    )
    for order in (_ids(f_q3, f_q4), _ids(f_q4, f_q3)):
        r = _calc(db, "pct_change", order, as_of=AS_OF_AFTER)
        assert r["refused"] is True and r["comparable"] is False, r
        hits = [c for c in r["checks_failed"] if c.startswith("comparative_restated_in_later_deck:")]
        assert len(hits) == 1, r["checks_failed"]
        assert f"fact_id={f_restated}" in hits[0]
        assert f"fact_id={f_q3}" in hits[0]
        assert f"fact_id={f_restated}" in (r.get("how") or "")


def test_c5_pit_hides_future_restatement(db):
    d2, f_q3, f_q4 = _setup_two_decks(db)
    f_restated = _fact(db, d2, page=1, metric="PAT", amount="27,872", unit="₹ Crores", currency="INR",
                       basis_value=None, scope_value="company", **Q3)
    # Use a second Q3 deck's Q4 figure? Compare Q3 old deck vs another Q3 deck-era fact when as_of < FILED_Q4.
    f_q2 = _fact(db, 1, page=2, metric="PAT", amount="25,000", unit="₹ Crores", currency="INR",
                 basis_value=None, scope_value="company",
                 period="Q2FY25", period_start="2024-07-01", period_end="2024-09-30", period_type="quarter")
    before = _calc(db, "pct_change", _ids(f_q2, f_q3), as_of=AS_OF_BEFORE)
    assert before["refused"] is False, before
    after = _calc(db, "pct_change", _ids(f_q2, f_q3), as_of=AS_OF_AFTER)
    assert after["refused"] is True, after
    assert any(f"fact_id={f_restated}" in c for c in after["checks_failed"])


def test_r2_explicit_comparison_of_old_vs_restated_is_not_blocked(db):
    d2, f_q3, _f_q4 = _setup_two_decks(db)
    f_restated = _fact(db, d2, page=1, metric="PAT", amount="27,872", unit="₹ Crores", currency="INR",
                       basis_value=None, scope_value="company", **Q3)
    r = _calc(db, "delta", _ids(f_q3, f_restated), as_of=AS_OF_AFTER)
    assert not any(c.startswith("comparative_restated_in_later_deck:") for c in (r.get("checks_failed") or [])), r


def test_c6_rounding_difference_does_not_refuse(db):
    d2, f_q3, f_q4 = _setup_two_decks(db)
    con = sqlite3.connect(db)
    con.execute("UPDATE fact SET amount='1,470' WHERE id=?", (f_q3,))
    con.commit()
    con.close()
    _fact(db, d2, page=1, metric="PAT", amount="1,470.4", unit="₹ Crores", currency="INR",
          basis_value=None, scope_value="company", **Q3)
    r = _calc(db, "pct_change", _ids(f_q3, f_q4), as_of=AS_OF_AFTER)
    assert r["refused"] is False, r
    assert not r.get("alternatives"), r


@pytest.mark.parametrize("kind", ["basis", "segment", "owners", "maturity", "guidance", "duplicate", "superseded"])
def test_c6_non_triggers_pass(db, kind):
    q3_basis = "consolidated" if kind == "basis" else None
    d2, f_q3, f_q4 = _setup_two_decks(db, q3_basis=q3_basis)
    if kind == "basis":
        _fact(db, d2, page=1, metric="PAT", amount="27,872", unit="₹ Crores", currency="INR",
              basis_value="standalone", scope_value="company", **Q3)
    elif kind == "segment":
        _fact(db, d2, page=1, metric="PAT", amount="12,000", unit="₹ Crores", currency="INR",
              basis_value=None, scope_value="segment", scope_name="Cement", **Q3)
    elif kind == "owners":
        _fact(db, d2, page=1, metric="PAT attributable to owners", amount="27,872", unit="₹ Crores",
              currency="INR", basis_value=None, scope_value="company", **Q3)
    elif kind == "maturity":
        con = sqlite3.connect(db)
        con.execute("UPDATE fact SET metric='Borrowings', period_type='point', period_start=NULL, period='As of Dec 31, 2024' WHERE id=?",
                    (f_q3,))
        con.execute("UPDATE fact SET metric='Borrowings', period_type='point', period_start=NULL, period='As of Mar 31, 2025' WHERE id=?",
                    (f_q4,))
        con.commit()
        con.close()
        _reader_row(db, f_q3, other="parent=Non-current liabilities")
        _reader_row(db, f_q4, other="parent=Non-current liabilities")
        f_other = _fact(db, d2, page=1, metric="Borrowings", amount="10,000", unit="₹ Crores", currency="INR",
                        basis_value=None, scope_value="company", period="As of Dec 31, 2024", period_start=None,
                        period_end="2024-12-31", period_type="point")
        _reader_row(db, f_other, other="parent=Current liabilities")
    elif kind == "guidance":
        _fact(db, d2, page=1, metric="PAT", amount="27,872", unit="₹ Crores", currency="INR",
              basis_value=None, scope_value="company", nature="guidance", **Q3)
    elif kind == "duplicate":
        d_dup = _add_deck(db, SHA_Q4_DUP, "2025-04-25T10:00:00", "Q4FY25", duplicate="yes")
        _fact(db, d_dup, page=1, metric="PAT", amount="20,000", unit="₹ Crores", currency="INR",
              basis_value=None, scope_value="company", **Q3)
    elif kind == "superseded":
        d3 = _add_deck(db, SHA_Q4_DUP, "2025-04-25T10:00:00", "Q4FY25", duplicate="no")
        _fact(db, d3, page=1, metric="PAT", amount="20,000", unit="₹ Crores", currency="INR",
              basis_value=None, scope_value="company", **Q3)
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE IF NOT EXISTS replaced_by (sha256 TEXT, new_sha256 TEXT, from_known_at TEXT)")
        con.execute("INSERT INTO replaced_by(sha256, new_sha256, from_known_at) VALUES (?, ?, ?)", (SHA_Q4_DUP, SHA_Q4, "2025-04-26T10:00:00"))
        con.commit()
        con.close()
    r = _calc(db, "pct_change", _ids(f_q3, f_q4), as_of=AS_OF_AFTER)
    assert r["refused"] is False, r
    assert not r.get("alternatives"), r


def test_c6_revised_filing_exempt(db):
    con = sqlite3.connect(db)
    con.execute("UPDATE deck SET sha256=?, known_at=?, quarter='Q3FY25' WHERE id=1", (SHA_Q3, FILED_Q3))
    con.execute("CREATE TABLE IF NOT EXISTS replaced_by (sha256 TEXT, new_sha256 TEXT, from_known_at TEXT)")
    con.execute("INSERT INTO replaced_by(sha256, new_sha256, from_known_at) VALUES (?, ?, ?)", (SHA_Q3, SHA_Q4, FILED_Q4))
    con.commit()
    con.close()
    d2 = _add_deck(db, SHA_Q4, FILED_Q4, "Q3FY25")
    d3 = _add_deck(db, SHA_Q4_DUP, "2025-04-25T10:00:00", "Q4FY25")
    f_old = _fact(db, 1, metric="PAT", amount="29,235", unit="₹ Crores", currency="INR",
                  basis_value=None, scope_value="company", **Q3)
    f_new = _fact(db, d2, metric="PAT", amount="27,872", unit="₹ Crores", currency="INR",
                  basis_value=None, scope_value="company", **Q3)
    _fact(db, d3, metric="PAT", amount="25,000", unit="₹ Crores", currency="INR",
          basis_value=None, scope_value="company", **Q3)
    r = _calc(db, "delta", _ids(f_old, f_new), as_of=AS_OF_AFTER, revised_filing=True)
    assert r["refused"] is False, r
    assert not any(c.startswith("comparative_restated_in_later_deck:") for c in (r.get("checks_failed") or []))


@pytest.mark.parametrize("case", ["probable_basis", "probable_scope", "probable_measure"])
def test_probable_match_answers_with_alternative_not_sure(db, case):
    q3_basis = "consolidated" if case == "probable_basis" else None
    q3_scope = "company"
    d2, f_q3, f_q4 = _setup_two_decks(db, q3_basis=q3_basis, q3_scope=q3_scope)
    if case == "probable_measure":
        con = sqlite3.connect(db)
        con.execute("UPDATE fact SET metric='Revenue' WHERE id IN (?,?)", (f_q3, f_q4))
        con.commit()
        con.close()
        f_alt = _fact(db, d2, page=1, metric="Revenue from Operations", amount="27,872",
                      unit="₹ Crores", currency="INR", basis_value=None, scope_value="company", **Q3)
    else:
        f_alt = _fact(db, d2, page=1, metric="PAT", amount="27,872",
                      unit="₹ Crores", currency="INR", basis_value=None, scope_value=None if case == "probable_scope" else "company", **Q3)
    r = _calc(db, "pct_change", _ids(f_q3, f_q4), as_of=AS_OF_AFTER)
    assert r["refused"] is False and r["status"] == "answered", r
    assert r["max_confidence"] == "cautious"
    assert "not sure" in (r.get("say") or "").lower(), r
    assert any(a.get("fact_id") == f_alt for a in (r.get("alternatives") or [])), r


def test_reconciliation_bridge_prefers_restated_row(db):
    d2, f_q3, f_q4 = _setup_two_decks(db)
    _fact(db, d2, page=1, metric="PAT", amount="29,235", unit="₹ Crores", currency="INR",
          basis_value=None, scope_value="company", qualifiers="as previously reported", **Q3)
    f_restated = _fact(db, d2, page=2, metric="PAT", amount="27,872", unit="₹ Crores", currency="INR",
                       basis_value=None, scope_value="company", qualifiers="restated for merger", **Q3)
    r = _calc(db, "pct_change", _ids(f_q3, f_q4), as_of=AS_OF_AFTER)
    assert r["refused"] is True
    assert any(f"fact_id={f_restated}" in c for c in r["checks_failed"]), r["checks_failed"]


def test_ambiguous_bridge_downgrades_to_alternative(db):
    d2, f_q3, f_q4 = _setup_two_decks(db)
    _fact(db, d2, page=1, metric="PAT", amount="29,235", unit="₹ Crores", currency="INR",
          basis_value=None, scope_value="company", **Q3)
    f_alt = _fact(db, d2, page=2, metric="PAT", amount="27,872", unit="₹ Crores", currency="INR",
                  basis_value=None, scope_value="company", **Q3)
    r = _calc(db, "pct_change", _ids(f_q3, f_q4), as_of=AS_OF_AFTER)
    assert r["refused"] is False and r["status"] == "answered", r
    assert "not sure" in (r.get("say") or "").lower(), r
    assert any(a.get("fact_id") == f_alt for a in (r.get("alternatives") or [])), r


def test_a_doubtful_line_is_not_offered_while_the_old_amount_still_stands(db):
    d2, f_q3, f_q4 = _setup_two_decks(db, q3_basis="consolidated", q3_scope="company")
    _fact(db, d2, page=1, metric="PAT", amount="29,235", unit="₹ Crores", **Q3)
    _fact(db, d2, page=2, metric="PAT", amount="15,897", unit="₹ Crores", basis_value=None, scope_value=None, **Q3)
    r = _calc(db, "pct_change", _ids(f_q3, f_q4), as_of=AS_OF_AFTER)
    assert r["refused"] is False and not r.get("alternatives"), r


def test_the_operands_own_deck_printing_the_later_amount_is_not_a_restatement(db):
    d2, f_q3, f_q4 = _setup_two_decks(db)
    own = _fact(db, 1, page=2, metric="PAT", amount="27,872", unit="₹ Crores", basis_value="consolidated",
                scope_value="company", **Q3)
    _fact(db, d2, page=1, metric="PAT", amount="27,872", unit="₹ Crores", basis_value=None, scope_value="company", **Q3)
    r = _calc(db, "pct_change", _ids(f_q3, f_q4), as_of=AS_OF_AFTER)
    assert r["refused"] is True
    codes = " ".join(r["checks_failed"])
    assert "own_deck_prints_another_amount" in codes and f"fact_id={own}" in codes and "restated" not in codes
    assert f"fact_id={own}" in r["how"] and "read both pages" in r["how"]


@pytest.mark.parametrize("metric,other", [
    ("PAT", dict(metric="PAT", scope_value="segment", scope_name="Europe", basis_value="standalone")),
    ("Other Operating Revenue", dict(metric="Export Incentives", basis_value=None, scope_value=None))])
def test_the_old_amount_on_another_line_does_not_silence_the_doubt(db, metric, other):
    d2, _, _ = _setup_two_decks(db)
    kw = dict(unit="₹ Crores", basis_value="consolidated", scope_value="company")
    a = _fact(db, 1, metric=metric, amount="100", **kw, **Q3)
    b = _fact(db, d2, metric=metric, amount="140", **kw, **Q4)
    alt = _fact(db, d2, metric=metric, amount="130", unit="₹ Crores", basis_value=None, scope_value=None, **Q3)
    _fact(db, d2, amount="100", unit="₹ Crores", **other, **Q3)
    r = _calc(db, "pct_change", _ids(a, b), as_of=AS_OF_AFTER)
    assert any(x.get("fact_id") == alt for x in r.get("alternatives") or []), r


@pytest.mark.parametrize("other", [dict(metric="PAT", scope_value="segment", scope_name="Europe"),
                                   dict(metric="PAT attributable to owners of the parent", scope_value="company")])
def test_another_line_of_the_own_deck_is_not_named_as_the_same_line(db, other):
    d2, f_q3, f_q4 = _setup_two_decks(db)
    _fact(db, 1, page=2, amount="27,872", unit="₹ Crores", basis_value=None, **other, **Q3)
    _fact(db, d2, metric="PAT", amount="27,872", unit="₹ Crores", basis_value=None, scope_value="company", **Q3)
    r = _calc(db, "pct_change", _ids(f_q3, f_q4), as_of=AS_OF_AFTER)
    assert not r.get("checks_failed") and "perhaps for another part or basis" in r["say"], r


@pytest.mark.parametrize("other_income,refused", [("110", False), ("60", True)])
def test_ebitda_that_differs_by_other_income_is_a_definition_not_a_restatement(db, other_income, refused):
    d2, _, _ = _setup_two_decks(db)
    kw = dict(unit="₹ Crores", basis_value=None, scope_value="company")
    a = _fact(db, 1, metric="EBITDA", amount="2,419", **kw, **Q3)
    b = _fact(db, d2, metric="EBITDA", amount="2,500", **kw, **Q4)
    _fact(db, d2, metric="EBITDA", amount="2,309", **kw, **Q3)
    _fact(db, d2, metric="Other Income", amount=other_income, **kw, **Q3)
    r = _calc(db, "pct_change", _ids(a, b), as_of=AS_OF_AFTER)
    assert any(c.startswith("comparative_restated") for c in r.get("checks_failed") or []) is refused, r
    if not refused:
        assert "other income" in r["say"]


def test_newest_restating_deck_is_cited(db):
    d2, f_q3, f_q4 = _setup_two_decks(db)
    _fact(db, d2, page=1, metric="PAT", amount="28,000", unit="₹ Crores", currency="INR",
          basis_value=None, scope_value="company", **Q3)
    d3 = _add_deck(db, SHA_Q4_DUP, "2025-07-20T10:00:00", "Q1FY26")
    f_newest = _fact(db, d3, page=1, metric="PAT", amount="27,500", unit="₹ Crores", currency="INR",
                     basis_value=None, scope_value="company", **Q3)
    r = _calc(db, "pct_change", _ids(f_q3, f_q4), as_of="2025-08-01")
    assert r["refused"] is True
    assert any(f"fact_id={f_newest}" in c for c in r["checks_failed"]), r["checks_failed"]


def test_unit_scale_conversion_detects_restatement(db):
    d2, f_q3, f_q4 = _setup_two_decks(db)
    f_restated = _fact(db, d2, page=1, metric="PAT", amount="2,787,200", unit="₹ Lakhs", currency="INR",
                       basis_value=None, scope_value="company", **Q3)
    r = _calc(db, "pct_change", _ids(f_q3, f_q4), as_of=AS_OF_AFTER)
    assert r["refused"] is True
    assert any(f"fact_id={f_restated}" in c for c in r["checks_failed"]), r["checks_failed"]


def test_cross_currency_and_opposite_heading_basis_skipped(db):
    d2, f_q3, f_q4 = _setup_two_decks(db)
    _fact(db, d2, page=1, metric="PAT", amount="20,000", unit="USD Mn", currency="USD",
          basis_value=None, scope_value="company", **Q3)
    r_cur = _calc(db, "pct_change", _ids(f_q3, f_q4), as_of=AS_OF_AFTER)
    assert r_cur["refused"] is False and not r_cur.get("alternatives"), r_cur

    con = sqlite3.connect(db)
    con.execute("UPDATE page SET slide_heading='Consolidated Profitability' WHERE deck_id=1 AND page=1")
    con.execute("UPDATE page SET slide_heading='Standalone Profitability' WHERE deck_id=? AND page=1", (d2,))
    con.commit()
    con.close()
    _fact(db, d2, page=1, metric="PAT", amount="25,000", unit="₹ Crores", currency="INR",
          basis_value=None, scope_value="company", **Q3)
    r_hd = _calc(db, "pct_change", _ids(f_q3, f_q4), as_of=AS_OF_AFTER)
    assert r_hd["refused"] and not r_hd.get("alternatives"), r_hd
    assert any(c.startswith("printed_basis_mismatch:") for c in r_hd["checks_failed"])
    assert not any("comparative_restated" in c for c in r_hd["checks_failed"])


def test_different_market_heading_and_exceptional_line_skipped(db):
    d2, f_q3, f_q4 = _setup_two_decks(db)
    con = sqlite3.connect(db)
    con.execute("UPDATE page SET slide_heading='US Market' WHERE deck_id=1 AND page=1")
    con.execute("UPDATE page SET slide_heading='Europe Market' WHERE deck_id=? AND page=1", (d2,))
    con.commit()
    con.close()
    _fact(db, d2, page=1, metric="PAT", amount="20,000", unit="₹ Crores", currency="INR",
          basis_value=None, scope_value="company", **Q3)
    r_mkt = _calc(db, "pct_change", _ids(f_q3, f_q4), as_of=AS_OF_AFTER)
    assert r_mkt["refused"] and not r_mkt.get("alternatives"), r_mkt
    assert any(c.startswith("heading_scope_mismatch:") for c in r_mkt["checks_failed"])
    assert not any("comparative_restated" in c for c in r_mkt["checks_failed"])

    con = sqlite3.connect(db)
    con.execute("UPDATE page SET slide_heading='Profitability' WHERE page=1")
    con.execute("UPDATE fact SET metric='Profit before tax' WHERE id IN (?,?)", (f_q3, f_q4))
    con.commit()
    con.close()
    _fact(db, d2, page=1, metric="Profit before tax & exceptional Item", amount="25,000",
          unit="₹ Crores", currency="INR", basis_value=None, scope_value="company", **Q3)
    r_exc = _calc(db, "pct_change", _ids(f_q3, f_q4), as_of=AS_OF_AFTER)
    assert r_exc["refused"] is False and not r_exc.get("alternatives"), r_exc


def test_same_exact_known_at_timestamp_is_not_strictly_later(db):
    con = sqlite3.connect(db)
    con.execute("UPDATE deck SET sha256=?, known_at=?, quarter='Q3FY25' WHERE id=1", (SHA_Q3, FILED_Q4))
    con.commit()
    con.close()
    d2 = _add_deck(db, SHA_Q4, FILED_Q4, "Q4FY25")
    f_q3 = _fact(db, 1, metric="PAT", amount="29,235", unit="₹ Crores", currency="INR",
                 basis_value=None, scope_value="company", **Q3)
    f_q4 = _fact(db, d2, metric="PAT", amount="28,579", unit="₹ Crores", currency="INR",
                 basis_value=None, scope_value="company", **Q4)
    _fact(db, d2, page=1, metric="PAT", amount="27,872", unit="₹ Crores", currency="INR",
          basis_value=None, scope_value="company", **Q3)
    r = _calc(db, "pct_change", _ids(f_q3, f_q4), as_of=AS_OF_AFTER)
    assert r["refused"] is False and not r.get("alternatives"), r


def _run_store(run_dir: Path, op: str, fids: list[int]):
    db_path = run_dir / "decks.db"
    if not db_path.is_file():
        pytest.skip(f"missing store {db_path}")
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        return ct.calculate(
            con, op, [{"fact_id": i} for i in fids], "2027-01-01",
            basis_db=run_dir / "basis_match.db",
            issuer_short_names=deck_ask._issuer_short_names(str(db_path), None, None),
        )
    finally:
        con.close()


def test_r1_real_store_ultratech_refuses_citing_20629():
    r = _run_store(DEV60_RUN, "pct_change", [4938, 20630])
    assert r["refused"] is True and r["comparable"] is False, r
    hits = [c for c in r["checks_failed"] if c.startswith("comparative_restated_in_later_deck:")]
    assert len(hits) == 1, r["checks_failed"]
    assert "fact_id=20629" in hits[0]
    assert "fact_id=20629" in (r.get("how") or "")


@pytest.mark.parametrize("run_dir,fids,expected", [
    (DEV60_RUN, [20629, 20630], 82.6343),   # C1 ULTRACEMCO restated comparative
    (EXAM2_RUN, [81366, 118821], 7.9662),   # C2 LATENTVIEW Cons. Revenue
    (DEV60_RUN, [35043, 13514], 33.6009),   # C3 LLOYDSME Parent Cons. EBITDA
    (DEV60_RUN, [28206, 943], -26.9204),    # C4 GRASIM Owners' PAT
])
def test_c1_to_c4_real_store_controls(run_dir, fids, expected):
    r = _run_store(run_dir, "pct_change", fids)
    assert r["refused"] is False and r["status"] == "answered", r
    assert r["value"] == pytest.approx(expected, abs=1e-4), r
