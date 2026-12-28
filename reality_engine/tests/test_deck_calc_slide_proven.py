"""Commit 2: a slide-proven actual tagged `nature="guidance"` in guidance ops.

Acceptance is narrow (see DECK_SECOND_ORDER.md): (i) the fact's own label/column heading
says actual/achieved/reported with no banned forward-looking word, or a completion-evidence
sentence in a period already ended; or (ii) period ended before the deck filing date AND the
same slide holds a separate target row/column for that metric. Always cautious, both cells
and headings returned. Everything else still hard-refuses.
"""

from __future__ import annotations

from pathlib import Path
import sqlite3
import zlib

import pytest

from reality_engine.scripts import deck_ask as da
from reality_engine.scripts import deck_store

SHA = "a" * 64
KNOWN = "2025-04-25T10:00:00"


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
    con.execute(
        "INSERT INTO deck(id, sha256, isin, company_name, symbol, exchange, sector, known_at, quarter, "
        "quarter_source, quarter_certain, group_id, duplicate, kind, title, pages, fact_lo, fact_hi, page_lo, page_hi) "
        "VALUES (1, ?, 'INE600L01024', 'Dr Lal Path Labs Ltd', 'LALPATHLAB', 'BSE', 'Healthcare', ?, "
        "'Q4FY25', 'title', 'yes', 'G1', 'no', 'results', 'Q4 FY25', 2, 1, 99, 1, 2)",
        (SHA, KNOWN),
    )
    txt = (
        "Actual FY25 and Target FY25 table. New labs actual 18 target 15. "
        "Waste per occupied bed actual 1.71 target 1.64. "
        "We strategically expanded our reach this year, adding 18 new labs. "
        "Renewable Energy mix actual 34.83 target 30."
    )
    for pid, pg, hd in ((1, 1, "Actual vs Target"), (2, 2, "Performance")):
        con.execute(
            "INSERT INTO page(id, deck_id, page, source, heading, slide_heading, text) VALUES(?,?,?,?,?,?,?)",
            (pid, 1, pg, "reader", hd, hd, zlib.compress(txt.encode())),
        )
        con.execute("INSERT INTO page_fts(rowid, body) VALUES(?, ?)", (pid, txt))
    # Sibling target row on page 1 (for route ii): same base metric as the manual actual.
    con.execute(
        "INSERT INTO fact(id, deck_id, page, metric, amount, unit, currency, period, period_type, period_end, "
        "basis_value, basis_source, scope_value, nature, reader_status, check_result, figure_seen, qualifiers) "
        "VALUES (50, 1, 1, 'Waste per occupied bed – target', '1.64', 'KG', 'INR', 'FY25', 'year', '2025-03-31', "
        "'consolidated', 'row', 'company', 'guidance', 'printed', 'passed', 'text', 'T – Target FY25')"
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
        "scope": "company", "currency": "",
    }
    base.update(kw)
    return base


def _guidance(**kw):
    return _in(metric=kw.pop("metric", "New labs"), amount=kw.pop("amount", "15"),
               unit=kw.pop("unit", "labs"), nature="guidance", **kw)


def _actual_guidance_tagged(**kw):
    return _in(metric=kw.pop("metric", "New labs"), amount=kw.pop("amount", "18"),
               unit=kw.pop("unit", "labs"), nature=kw.pop("nature", "guidance"), **kw)


def test_accepted_via_actual_label_stays_cautious_with_both_cells(db):
    r = _calc(db, "guidance_vs_actual", [
        _guidance(),
        _actual_guidance_tagged(metric="New labs – actual", qualifiers="Actual"),
    ], as_of="2025-04-25")
    assert r["comparable"] is True and r["max_confidence"] in ("cautious", "refused")
    assert "actual_tagged_guidance_slide_proven" in r["not_proven"]
    assert r["value"] == pytest.approx(3.0)
    assert r["guidance_cell"]["amount_raw"] == "15"
    assert r["actual_cell"]["amount_raw"] == "18"
    assert r["actual_cell"]["slide_heading"] == "Actual vs Target"
    assert r["slide_proven_actual"]["reason"] in (
        "label_actual", "completion_evidence_period_ended", "period_ended_with_target_sibling")


def test_accepted_via_qualifiers_actual_nh_style(db):
    r = _calc(db, "guidance_vs_actual", [
        _in(metric="Waste per occupied bed", amount="1.64", unit="KG", nature="guidance"),
        _in(metric="Waste per occupied bed", amount="1.71", unit="KG", nature="guidance",
            qualifiers="Per occupied bed; Actual",
            evidence="Boxed value '1.71 KG Per occupied bed (T 1.64)'"),
    ], as_of="2025-04-25")
    assert r["comparable"] is True and r["max_confidence"] in ("cautious", "refused")
    assert "actual_tagged_guidance_slide_proven" in r["not_proven"]


def test_accepted_via_period_ended_plus_sibling_target_route_ii(db):
    # No actual word on the candidate; period ended 2025-03-31 < filed 2025-04-25 and the
    # same slide (page 1) holds the sibling target fact 50 for the same base metric.
    r = _calc(db, "guidance_vs_actual", [
        _in(metric="Waste per occupied bed", amount="1.64", unit="KG", nature="guidance"),
        _in(metric="Waste per occupied bed", amount="1.71", unit="KG", nature="guidance"),
    ], as_of="2025-04-25")
    assert r["comparable"] is True and r["max_confidence"] in ("cautious", "refused")
    assert r["slide_proven_actual"]["reason"] == "period_ended_with_target_sibling"


def test_accepted_via_completed_evidence_period_ended_lal_style(db):
    r = _calc(db, "guidance_vs_actual", [
        _guidance(amount="15-20"),
        _actual_guidance_tagged(
            metric="new labs", period="this year", period_type=None, period_start=None,
            evidence="We strategically expanded our reach this year, adding 18 new labs"),
    ], as_of="2025-04-25")
    assert r["comparable"] is True and r["max_confidence"] in ("cautious", "refused")
    assert "actual_tagged_guidance_slide_proven" in r["not_proven"]
    assert r["result_range"] == pytest.approx([18 - 20, 18 - 15])


_TRAPS = [
    # (actual-side kwargs, why it must refuse)
    ({"metric": "New labs – revised target", "qualifiers": "revised target"}, "revised target"),
    ({"metric": "New labs estimate"}, "estimate"),
    ({"metric": "New labs estimated"}, "estimated"),
    ({"metric": "New labs (provisional)"}, "provisional"),
    ({"metric": "New labs projected"}, "projected"),
    ({"metric": "New labs forecast"}, "forecast"),
    ({"metric": "New labs budget"}, "budget"),
    ({"metric": "New labs outlook"}, "outlook"),
    ({"metric": "New labs expected"}, "expected"),
    ({"metric": "New labs target"}, "target word only"),
    ({"metric": "New labs", "period_end": "2027-03-31", "period": "FY27", "period_type": "year",
      "period_start": "2026-04-01"}, "period not ended, no actual heading"),
    ({"metric": "New labs", "page": 2}, "single column, no heading/sibling on page 2"),
]


@pytest.mark.parametrize("kw,_why", _TRAPS)
def test_traps_still_refuse(db, kw, _why):
    r = _calc(db, "guidance_vs_actual", [_guidance(), _actual_guidance_tagged(**kw)], as_of="2025-04-25")
    assert r["comparable"] is False and r["refused"] is True and r["max_confidence"] in ("cautious", "refused")
    assert any("guidance_vs_actual_nature_mismatch" in c or "unit_error" in c or "amount_unparseable" in c
               for c in r["checks_failed"])


def test_trap_ytd_actual_vs_full_year_guidance_refuses(db):
    r = _calc(db, "guidance_vs_actual", [
        _guidance(period="FY26", period_type="year", period_start="2025-04-01", period_end="2026-03-31"),
        _actual_guidance_tagged(metric="New labs – actual", qualifiers="Actual",
                                period="9M FY26", period_type="nine_months",
                                period_start="2025-04-01", period_end="2025-12-31"),
    ], as_of="2026-06-01")
    assert r["comparable"] is False


def test_trap_reader_estimate_bar_height_refuses(db):
    r = _calc(db, "guidance_vs_actual", [
        _guidance(),
        _actual_guidance_tagged(metric="New labs – actual", qualifiers="Actual",
                                reader_status="estimate", figure_seen="picture"),
    ], as_of="2025-04-25")
    assert r["comparable"] is False and r["max_confidence"] in ("cautious", "refused")
    assert any("unprinted_or_estimated_reading" in c for c in r["checks_failed"])


def test_trap_guidance_side_must_be_guidance(db):
    r = _calc(db, "guidance_vs_actual", [
        _actual_guidance_tagged(metric="New labs – actual", qualifiers="Actual", nature="actual"),
        _actual_guidance_tagged(metric="New labs – actual", qualifiers="Actual"),
    ], as_of="2025-04-25")
    assert r["comparable"] is False
    assert any("guidance_vs_actual_nature_mismatch" in c for c in r["checks_failed"])
