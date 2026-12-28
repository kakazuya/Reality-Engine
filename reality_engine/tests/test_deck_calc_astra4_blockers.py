"""Calculator never returns sure; contradictions refuse, raw operand differences are plain text.

Stored printed facts are used throughout. Every answer is `max_confidence: "cautious"` with
raw per-field `differences`; known qualifier/heading/measure contradictions still refuse.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import json
import re
import sqlite3
import zlib

import pytest

from reality_engine.scripts import deck_ask as da
from reality_engine.scripts import deck_store
from reality_engine.scripts.deck_second_order.calculate_tool import (
    DIFFERENCE_EXEMPTIONS,
    OPS,
)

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

    fact(1, 1, "EBITDA", "1,375", "scale from table unit note (₹ Mn)")
    fact(2, 1, "Revenue from Operations", "5,500", "scale from page heading")
    fact(5, 2, "EBITDA", "2,000", "scale from table heading ₹ Mn")
    fact(6, 2, "Revenue from Operations", "10,000", "unaudited; scale from page heading")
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


def test_real_provenance_variants_are_cautious_never_sure(db):
    r = _calc(db, "margin_delta", [{"fact_id": 1}, {"fact_id": 2}, {"fact_id": 5}, {"fact_id": 6}],
              as_of="2026-05-15")
    assert r["comparable"] is True and r["max_confidence"] == "cautious"
    assert "allow_sure" not in r and "printed_sure" not in json.dumps(r)
    assert r["value"] == pytest.approx(5.0)


# Refusals from the previous reviews remain strict.
@pytest.mark.parametrize("qa,qb", [
    ("scale from page heading, Plant 1", "scale from table header, Plant 2"),
    ("period from Q1 FY26", "period from Q4 FY26"),
    ("table header: Plant 1", "table header: Plant 2"),
])
def test_b1_margin_delta_trailing_semantics_refuse(db, qa, qb):
    r = _calc(db, "margin_delta", _legs(den_a_q=qa, den_b_q=qb), as_of="2026-05-15")
    assert r["comparable"] is False and r["max_confidence"] == "refused"
    assert any("qualifier_mismatch" in c for c in r["checks_failed"])


@pytest.mark.parametrize("qa,qb", [
    ("scale from page heading, continuing operations", "scale from table header, discontinued"),
    ("scale from page heading, constant currency", "scale from table header, reported"),
])
def test_b1_margin_pct_trailing_semantics_refuse(db, qa, qb):
    r = _calc(db, "margin_pct", [
        _man(metric="EBITDA", amount="1,375", qualifiers=qa),
        _man(metric="Revenue from Operations", amount="5,500", qualifiers=qb),
    ], as_of="2026-05-15")
    assert r["comparable"] is False and r["max_confidence"] == "refused"


def test_b3_delta_semantic_qualifier_contradiction_refuses(db):
    r = _calc(db, "delta", [
        _man(metric="EBITDA", amount="1,375", qualifiers="footnote (2); USA"),
        _man(metric="EBITDA", amount="2,000", qualifiers="footnote (2); China"),
    ], as_of="2026-05-15")
    assert r["comparable"] is False
    assert any("qualifier_mismatch" in c for c in r["checks_failed"])


def _op_inputs(db, op, qualifiers=None, amount_mark=None, metrics=None):
    """Insert stored printed facts shaped for `op` and return their fact_ids."""
    qs = list(qualifiers or [])
    specs = []
    base = dict(unit="INR Mn", currency="INR", period="Q4 FY26", period_type="quarter",
                period_start="2026-01-01", period_end="2026-03-31")
    if metrics:
        specs = [
            dict(deck_id=1, metric=metrics[0], amount="1,375"),
            dict(deck_id=1, metric=metrics[1], amount="2,000"),
        ]
    elif op in ("delta", "pct_change", "rank", "ratio", "days_ratio"):
        specs = [
            dict(deck_id=1, metric="EBITDA", amount="1,375"),
            dict(deck_id=1, metric="EBITDA", amount="2,000"),
        ]
    elif op == "spread_bps":
        specs = [
            dict(deck_id=1, metric="EBITDA margin", amount="25", unit="%", currency=""),
            dict(deck_id=1, metric="EBITDA margin", amount="20", unit="%", currency=""),
        ]
    elif op in ("guidance_vs_actual", "guidance_pct_diff"):
        specs = [
            dict(deck_id=1, metric="Revenue", amount="700", nature="guidance"),
            dict(deck_id=1, metric="Revenue", amount="720", nature="actual"),
        ]
    elif op == "margin_pct":
        specs = [
            dict(deck_id=1, metric="EBITDA", amount="1,375"),
            dict(deck_id=1, metric="Revenue from Operations", amount="5,500"),
        ]
    elif op == "subtract_subperiod":
        specs = [
            dict(deck_id=1, metric="Revenue from Operations", amount="5,500", period="FY26",
                 period_type="year", period_start="2025-04-01", period_end="2026-03-31"),
            dict(deck_id=1, metric="Revenue from Operations", amount="2,700", period="H1 FY26",
                 period_type="half", period_start="2025-04-01", period_end="2025-09-30"),
        ]
    elif op == "quarter_shift":
        specs = [
            dict(deck_id=1, metric="Revenue", amount="5,500", period="Q4 FY26",
                 period_type="quarter", period_start="2026-01-01", period_end="2026-03-31"),
            dict(deck_id=1, metric="Revenue", amount="5,500", period="Q1 FY27",
                 period_type="quarter", period_start="2026-04-01", period_end="2026-06-30"),
        ]
    elif op == "margin_delta":
        specs = [
            dict(deck_id=1, metric="EBITDA", amount="1,375"),
            dict(deck_id=1, metric="Revenue from Operations", amount="5,500"),
            dict(deck_id=2, metric="EBITDA", amount="2,000"),
            dict(deck_id=2, metric="Revenue from Operations", amount="10,000"),
        ]
    else:
        raise AssertionError(op)

    con = sqlite3.connect(db)
    ids = []
    for i, spec in enumerate(specs):
        row = {**base, **spec}
        if amount_mark and i == 0:
            row["amount"] = row["amount"] + amount_mark
        fid = (con.execute("SELECT COALESCE(MAX(id), 0) FROM fact").fetchone()[0] or 0) + 1
        con.execute(
            "INSERT INTO fact(id, deck_id, page, metric, amount, unit, currency, period, period_type, "
            "period_start, period_end, basis_value, basis_source, scope_value, nature, reader_status, "
            "check_result, figure_seen, qualifiers) "
            "VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, 'consolidated', 'row', 'company', ?, 'printed', "
            "'passed', 'text', ?)",
            (fid, row["deck_id"], row["metric"], row["amount"], row["unit"], row["currency"],
             row["period"], row["period_type"], row["period_start"], row["period_end"],
             row.get("nature", "actual"), qs[i] if i < len(qs) else None),
        )
        ids.append(fid)
    con.execute("UPDATE fact SET evidence = 'column ''Guidance''' WHERE nature = 'guidance' AND evidence IS NULL")
    con.commit()
    con.close()
    return ids


def _calc_ids(db, op, ids):
    return _calc(db, op, [{"fact_id": i} for i in ids], as_of="2026-05-15")


def _apply_qualifiers(op, ids, qa, qb):
    if op == "margin_delta":
        return [qa, qb, None, None]
    return [qa, qb]


def _has_sure_word(obj) -> bool:
    if isinstance(obj, str):
        return bool(re.search(r"(?<![A-Za-z])sure(?![A-Za-z])", obj, re.I))
    if isinstance(obj, dict):
        return any(_has_sure_word(str(k)) or _has_sure_word(v) for k, v in obj.items())
    if isinstance(obj, (list, tuple)):
        return any(_has_sure_word(v) for v in obj)
    return False


@pytest.mark.parametrize("op", OPS)
def test_calculate_never_returns_sure_anywhere_for_every_op(db, op):
    ids = _op_inputs(db, op)
    r = _calc_ids(db, op, ids)
    assert r["comparable"] is True and r["refused"] is False
    assert r["max_confidence"] == "cautious"
    assert not _has_sure_word(r)
    assert not re.search(r"(?<![A-Za-z])sure(?![A-Za-z])", json.dumps(r, ensure_ascii=False), re.I)


@pytest.mark.parametrize("op", OPS)
@pytest.mark.parametrize("qa,qb", [
    ("scale from page heading (continuing operations)",
     "scale from page heading (discontinued operations)"),
    ("scale from table header 'Plant 1'", "scale from table header 'Plant 2'"),
    ("scale from page heading (USD)", "scale from page heading (INR)"),
    ("scale from page heading (India)", "scale from page heading (China)"),
])
def test_review_contradictions_refuse_every_op(db, op, qa, qb):
    ids = _op_inputs(db, op, qualifiers=_apply_qualifiers(op, None, qa, qb))
    r = _calc_ids(db, op, ids)
    assert r["comparable"] is False and r["refused"] is True
    assert r["max_confidence"] == "refused" and "allow_sure" not in r
    assert any(("qualifier_mismatch" in c or "intra_leg_qualifier_mismatch" in c
                or "modifier_mismatch" in c or "exclusion_mismatch" in c)
               for c in r["checks_failed"])


@pytest.mark.parametrize("op", OPS)
@pytest.mark.parametrize("qa", [
    "constant currency",
    "Plant 1",
    "scale from page heading (continuing operations)",
    "scale from table header 'Plant 1'",
    "scale from table header (Particulars (Rs. Mn))",
])
def test_one_sided_unknown_qualifier_is_cautious_not_refused(db, op, qa):
    qs = [qa, None, None, None] if op == "margin_delta" else [qa, None]
    ids = _op_inputs(db, op, qualifiers=qs)
    r = _calc_ids(db, op, ids)
    if op == "spread_bps" and "Rs. Mn" in qa:
        assert r["comparable"] is False and r["refused"] is True
        assert any("unit_heading_contradiction" in c for c in r["checks_failed"])
        return
    assert r["comparable"] is True and r["refused"] is False
    assert r["max_confidence"] == "cautious" and "allow_sure" not in r
    assert any(qa in d for d in r["differences"])
    assert not any("qualifier_unproven" in n for n in r["not_proven"])


@pytest.mark.parametrize("op", OPS)
@pytest.mark.parametrize("qa", ["note [1]", "see note (a)", "footnote (2)", "note 1", "*"])
def test_note_markers_are_cautious_in_every_op(db, op, qa):
    qs = [qa, None, None, None] if op == "margin_delta" else [qa, None]
    ids = _op_inputs(db, op, qualifiers=qs)
    r = _calc_ids(db, op, ids)
    assert r["comparable"] is True and r["refused"] is False
    assert r["max_confidence"] == "cautious"
    assert any(qa in d for d in r["differences"])
    assert "footnote_qualifier_present" not in r["not_proven"]


@pytest.mark.parametrize("op", OPS)
@pytest.mark.parametrize("mark", ["*", "#", "†"])
def test_amount_mark_is_cautious_in_every_op(db, op, mark):
    ids = _op_inputs(db, op, amount_mark=mark)
    r = _calc_ids(db, op, ids)
    assert r["comparable"] is True and r["refused"] is False
    assert r["max_confidence"] == "cautious"
    assert not _has_sure_word(r)


@pytest.mark.parametrize("qa,qb", [
    ("scale from page heading", "scale from table header"),
    ("scale from table unit note (₹ Mn)", "scale from page heading"),
    ("scale from table heading ₹ Mn", "unaudited; scale from page heading"),
    ("table header: in INR Mn", "from text; bar"),
    ("scale from panel heading", "bullet"),
    ("scale from chart title", "logo"),
    ("scale from table heading (Rs. in Mn)", "scale from page heading (Rs. in Mn)"),
    ("all figures in Rs mn", "scale from page heading"),
])
@pytest.mark.parametrize("op", ["delta", "pct_change", "ratio", "margin_pct", "margin_delta",
                                "guidance_vs_actual", "rank", "spread_bps"])
def test_compatible_reader_notes_still_calculate_cautiously(db, op, qa, qb):
    if op == "spread_bps":
        return  # percent facts use %/bps units, not money notes
    qs = [qa, qa, qb, qb] if op == "margin_delta" else [qa, qb]
    ids = _op_inputs(db, op, qualifiers=qs)
    r = _calc_ids(db, op, ids)
    assert r["comparable"] is True and r["refused"] is False
    assert r["max_confidence"] == "cautious" and "allow_sure" not in r
    if qa != qb:
        assert any(qa in d for d in r["differences"])


@pytest.mark.parametrize("qa", [
    "constant currency",
    "Plant 1",
    "scale from page heading (continuing operations)",
    "scale from table header 'Particulars (Rs. Mn)'",
])
@pytest.mark.parametrize("op", ["delta", "pct_change", "ratio", "margin_pct", "margin_delta"])
def test_identical_unknown_clauses_across_inputs_are_cautious(db, op, qa):
    qs = [qa, qa, qa, qa] if op == "margin_delta" else [qa, qa]
    ids = _op_inputs(db, op, qualifiers=qs)
    r = _calc_ids(db, op, ids)
    assert r["comparable"] is True and r["refused"] is False
    assert r["max_confidence"] == "cautious" and "allow_sure" not in r
    assert not any(qa in d for d in r["differences"])


@pytest.mark.parametrize("qa,qb", [
    ("Guidance", "Actual"),
    ("guidance", "actual"),
    ("T – Target", "Actual"),
    ("Outlook", "Reported"),
    ("guidance; range", "Actual"),
    ("target; significant growth", "vs. 12 in the last year"),
])
def test_guidance_vs_actual_role_words_are_not_contradiction(db, qa, qb):
    ids = _op_inputs(db, "guidance_vs_actual", qualifiers=[qa, qb])
    r = _calc_ids(db, "guidance_vs_actual", ids)
    assert r["comparable"] is True and r["refused"] is False
    assert r["max_confidence"] == "cautious" and "allow_sure" not in r
    assert any(qa in d for d in r["differences"])
    assert not any("qualifier_unproven" in n for n in r["not_proven"])


def test_a_result_that_calls_itself_a_target_is_refused(db):
    r = _calc_ids(db, "guidance_vs_actual", _op_inputs(db, "guidance_vs_actual", qualifiers=["Guidance", "Target"]))
    assert r["comparable"] is False
    assert "second_operand_not_proved_to_be_a_result_of_an_ended_period" in r["checks_failed"]


@pytest.mark.parametrize("qa,qb", [
    ("scale from page heading (USA)", "scale from page heading (China)"),
    ("scale from table header 'Plant 1'", "scale from table header 'Plant 2'"),
    ("scale from page heading (continuing operations)",
     "scale from page heading (discontinued operations)"),
    ("scale from page heading (USD)", "scale from page heading (INR)"),
    ("Q1 FY26", "Q4 FY26"),
    ("standalone", "consolidated"),
    ("excluding excise", "ex-GST"),
    ("including X", "excluding X"),
])
@pytest.mark.parametrize("op", ["delta", "margin_pct", "margin_delta"])
def test_semantic_traps_inside_brackets_and_quotes_refuse(db, op, qa, qb):
    qs = [qa, qb, None, None] if op == "margin_delta" else [qa, qb]
    ids = _op_inputs(db, op, qualifiers=qs)
    r = _calc_ids(db, op, ids)
    assert r["comparable"] is False and r["refused"] is True
    assert r["max_confidence"] == "refused" and "allow_sure" not in r


@pytest.mark.parametrize("op", ["margin_pct", "margin_delta"])
def test_margin_legs_are_checked_independently(db, op):
    qa, qb = ("scale from page heading (USA)", "scale from page heading (China)")
    if op == "margin_delta":
        for qs in ([qa, qb, None, None], [None, None, qa, qb],
                   [qa, None, qb, None], [None, qa, None, qb]):
            ids = _op_inputs(db, op, qualifiers=qs)
            r = _calc_ids(db, op, ids)
            assert r["comparable"] is False and r["refused"] is True
            assert r["max_confidence"] == "refused"
    else:
        ids = _op_inputs(db, op, qualifiers=[qa, qb])
        r = _calc_ids(db, op, ids)
        assert r["comparable"] is False and r["refused"] is True
        assert any("intra_leg_qualifier_mismatch" in c for c in r["checks_failed"])


# New review: unit/heading contradictions refuse, differences are raw and plain.
@pytest.mark.parametrize("op", OPS)
@pytest.mark.parametrize("note", [
    "scale from page heading (USD Mn)",
    "table header: USD INR",
    "table header: INR crore",
])
def test_unit_heading_contradiction_refuses_every_op(db, op, note):
    qs = [note, None, None, None] if op == "margin_delta" else [note, None]
    ids = _op_inputs(db, op, qualifiers=qs)
    r = _calc_ids(db, op, ids)
    assert r["comparable"] is False and r["refused"] is True
    assert r["max_confidence"] == "refused" and "allow_sure" not in r
    assert any("unit_heading_contradiction" in c for c in r["checks_failed"])


@pytest.mark.parametrize("op", ["delta", "margin_pct", "margin_delta"])
@pytest.mark.parametrize("note", [
    "scale from page heading (Rs. Mn)",
    "table header: INR Mn",
    "table header: in INR million",
])
def test_unit_heading_matching_operand_is_cautious(db, op, note):
    qs = [note, None, None, None] if op == "margin_delta" else [note, None]
    ids = _op_inputs(db, op, qualifiers=qs)
    r = _calc_ids(db, op, ids)
    assert r["comparable"] is True and r["refused"] is False
    assert r["max_confidence"] == "cautious" and "allow_sure" not in r


def _insert_stored(db, **kw):
    row = {
        "deck_id": 1, "metric": "EBITDA", "amount": "1,375", "unit": "INR Mn", "currency": "INR",
        "period": "Q4 FY26", "period_type": "quarter", "period_start": "2026-01-01",
        "period_end": "2026-03-31", "basis_value": "consolidated", "scope_value": "company",
        "nature": "actual", "qualifiers": None,
    }
    base_keys = set(row)
    row.update(kw)
    con = sqlite3.connect(db)
    fid = (con.execute("SELECT COALESCE(MAX(id), 0) FROM fact").fetchone()[0] or 0) + 1
    con.execute(
        "INSERT INTO fact(id, deck_id, page, metric, amount, unit, currency, period, period_type, "
        "period_start, period_end, basis_value, basis_source, scope_value, nature, reader_status, "
        "check_result, figure_seen, qualifiers) "
        "VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'row', ?, ?, 'printed', 'passed', 'text', ?)",
        (fid, row["deck_id"], row["metric"], row["amount"], row["unit"], row["currency"],
         row["period"], row["period_type"], row["period_start"], row["period_end"],
         row["basis_value"], row["scope_value"], row["nature"], row["qualifiers"]),
    )
    extras = {k: v for k, v in kw.items() if k not in base_keys}
    if extras:
        cols = list(extras)
        con.execute(
            f"UPDATE fact SET {', '.join(f'{c}=?' for c in cols)} WHERE id=?",
            (*[extras[c] for c in cols], fid),
        )
    con.commit()
    con.close()
    return fid


def test_differences_plain_raw_sentences_and_missing_fields(db):
    a = _insert_stored(db, qualifiers="restated")
    b = _insert_stored(db, amount="2,000", qualifiers=None)
    r = _calc_ids(db, "delta", [a, b])
    assert r["comparable"] is True and r["max_confidence"] == "cautious"
    assert "qualifiers: operand 1 = 'restated'; operand 2 = not stored" in r["differences"]
    assert r["comparison"]
    assert "period" in r["comparison"].lower()

    # Outer blanks are folded; case is not.
    a2 = _insert_stored(db, qualifiers="  restated  ", amount="100")
    b2 = _insert_stored(db, qualifiers="restated", amount="200")
    r2 = _calc_ids(db, "delta", [a2, b2])
    assert not any("qualifiers:" in d for d in r2["differences"])
    a3 = _insert_stored(db, qualifiers="Restated", amount="100")
    b3 = _insert_stored(db, qualifiers="restated", amount="200")
    r3 = _calc_ids(db, "delta", [a3, b3])
    assert any("qualifiers:" in d and "Restated" in d and "restated" in d for d in r3["differences"])

    # Missing scope/period/basis are named per operand with both values and "not stored".
    missing = _insert_stored(db, scope_value=None, period="", basis_value=None, amount="1,000")
    present = _insert_stored(db, amount="1,200")
    r4 = _calc_ids(db, "delta", [missing, present])
    assert r4["refused"] and "basis_not_stated_against_explicit_basis" in r4["checks_failed"]
    for field in ("scope_value", "period", "basis_value"):
        assert any(d.startswith(f"{field}:") and "not stored" in d for d in r4["differences"]), (field, r4["differences"])


def test_event_labels_with_different_meanings_refuse(db):
    for ma, mb, code in [
        ("Coaches production", "Dispatches", "different_events"),
        ("Production", "Deliveries", "different_events"),
        ("Orders Received", "Order Book", "different_events"),
        ("Installed Capacity", "Capacity Utilisation", "different_events"),
        ("Sales", "Production", "different_events"),
    ]:
        ids = _op_inputs(db, "delta", metrics=[ma, mb])
        r = _calc_ids(db, "delta", ids)
        assert r["comparable"] is False and r["refused"] is True
        assert any(code in c for c in r["checks_failed"]), (ma, mb, r["checks_failed"])

    # Dispatch and deliveries describe the same event; result cautious with raw differences.
    same = _op_inputs(db, "delta", metrics=["Wagons delivered", "Wagon dispatches"])
    r = _calc_ids(db, "delta", same)
    assert r["comparable"] is True and r["max_confidence"] == "cautious"


def test_unknown_label_pair_returns_with_both_labels_in_differences(db):
    ids = _op_inputs(db, "delta", metrics=["Mystery output alpha", "Mystery output beta"])
    r = _calc_ids(db, "delta", ids)
    assert r["comparable"] is True and r["max_confidence"] == "cautious"
    assert any("Mystery output alpha" in d and "Mystery output beta" in d for d in r["differences"])


def test_operands_return_stored_raw_fields(db):
    ids = _op_inputs(db, "margin_delta")
    r = _calc_ids(db, "margin_delta", ids)
    assert r["comparable"] is True and r["max_confidence"] == "cautious"
    first = r["inputs"][0]
    assert first["metric"] == "EBITDA" and first["amount_raw"] == "1,375"
    assert first["unit_raw"] == "INR Mn" and first["currency_raw"] == "INR"
    assert first["period_raw"] == "Q4 FY26" and first["basis_raw"] == "consolidated"
    assert first["scope_value_raw"] == "company" and first["qualifiers_text"] is not None
    assert first["page"] == 1 and first["deck_sha256"] == SHA_A
    assert "allow_sure" not in first and "printed_sure" not in first and "reader_blocks_sure" not in first


def test_every_fact_column_difference_is_reported(db):
    base_id = _insert_stored(db, amount="100", qualifiers=None)
    con = sqlite3.connect(db)
    cols = [r[1] for r in con.execute("PRAGMA table_info(fact)")]
    base = dict(zip(cols, con.execute("SELECT * FROM fact WHERE id=?", (base_id,)).fetchone()))
    checked: set[str] = set()
    try:
        for col in cols:
            if col in DIFFERENCE_EXEMPTIONS:
                continue
            alt = "alternate value"
            row = dict(base)
            row["id"] = (con.execute("SELECT COALESCE(MAX(id), 0) FROM fact").fetchone()[0] or 0) + 1
            row[col] = alt
            con.execute(
                f"INSERT INTO fact ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
                tuple(row[c] for c in cols),
            )
            con.commit()
            b = row["id"]
            r = _calc_ids(db, "delta", [base_id, b])
            line = next((d for d in r["differences"] if d.startswith(f"{col}:")), None)
            assert line is not None, (col, r)
            assert alt in line, (col, line)
            checked.add(col)
    finally:
        con.close()
    assert checked == set(cols) - set(DIFFERENCE_EXEMPTIONS)


def test_new_store_column_shows_by_default(db):
    con = sqlite3.connect(db)
    con.execute("ALTER TABLE fact ADD COLUMN new_note TEXT")
    con.commit()
    con.close()
    a = _insert_stored(db, amount="100")
    b = _insert_stored(db, amount="200")
    con = sqlite3.connect(db)
    con.execute("UPDATE fact SET new_note=?", ("first note",))
    con.execute("UPDATE fact SET new_note=? WHERE id=?", ("second note", b))
    con.commit()
    con.close()
    r = _calc_ids(db, "delta", [a, b])
    assert any(d.startswith("new_note:") and "first note" in d and "second note" in d
               for d in r["differences"])


def test_dates_entity_scale_nature_basis_source_differences(db):
    a = _insert_stored(db, amount="100", period_start="2026-01-01", entity="Alpha", series="Series A",
                       region="India", scale="Mn", basis_source="row")
    b = _insert_stored(db, amount="200", period_start="2026-01-02", entity="Beta", series="Series B",
                       region="US", scale="Cr", basis_source="note")
    r = _calc_ids(db, "delta", [a, b])
    for field, va, vb in (("period_start", "2026-01-01", "2026-01-02"), ("entity", "Alpha", "Beta"),
                          ("series", "Series A", "Series B"), ("region", "India", "US"),
                          ("scale", "Mn", "Cr"), ("basis_source", "row", "note")):
        assert any(d.startswith(f"{field}:") and va in d and vb in d for d in r["differences"]), field
    c = _insert_stored(db, amount="300", period_start=None)
    rc = _calc_ids(db, "delta", [a, c])
    assert any(d.startswith("period_start:") and "not stored" in d and "2026-01-01" in d
               for d in rc["differences"])

    g = _insert_stored(db, metric="Revenue", amount="700", nature="guidance", period="FY26",
                       period_type="year", period_start="2025-04-01", period_end="2026-03-31")
    act = _insert_stored(db, metric="Revenue", amount="720", nature="actual", period="FY26",
                         period_type="year", period_start="2025-04-01", period_end="2026-03-31")
    with sqlite3.connect(db) as con:  # the target says so on its column
        con.execute("UPDATE fact SET evidence = 'column ''Guidance''' WHERE id = ?", (g,))
        con.commit()
    rg = _calc_ids(db, "guidance_vs_actual", [g, act])
    assert rg["comparable"] is True
    assert any(d.startswith("nature:") and "'guidance'" in d and "'actual'" in d
               for d in rg["differences"])


def test_event_label_specificity_and_common_variants(db):
    for ma, mb in (
        ("Installed production capacity", "Installed capacity"),
        ("Dispatch", "Dispatch units"),
        ("Despatch", "Dispatches"),
        ("Manufactured units", "Production"),
        ("Iron ore production (LT)", "Iron ore production"),
    ):
        ids = _op_inputs(db, "delta", metrics=[ma, mb])
        r = _calc_ids(db, "delta", ids)
        assert r["comparable"] is True and r["refused"] is False, (ma, mb, r["checks_failed"])
        assert any(ma in d and mb in d for d in r["differences"])

    for ma, mb in (
        ("Production", "Despatches"),
        ("Manufactured units", "Dispatches"),
        ("Production", "Dispatch"),
    ):
        ids = _op_inputs(db, "delta", metrics=[ma, mb])
        r = _calc_ids(db, "delta", ids)
        assert r["comparable"] is False and r["refused"] is True, (ma, mb, r)
        assert any("different_events" in c for c in r["checks_failed"])

    # Unsure pair (one event known, one unknown): calculate and show both labels.
    ids = _op_inputs(db, "delta", metrics=["Production", "Mystery output beta"])
    r = _calc_ids(db, "delta", ids)
    assert r["comparable"] is True and r["max_confidence"] == "cautious"
    assert any("Production" in d and "Mystery output beta" in d for d in r["differences"])


def _eval_formula(formula: str) -> tuple[Decimal, str]:
    assert " = " in formula, formula
    left, right = formula.rsplit(" = ", 1)
    cleaned = re.sub(r"[A-Za-z%]+", " ", left)
    cleaned = cleaned.replace(",", "")
    assert re.fullmatch(r"[0-9eE+\-*/().\s]+", cleaned), (formula, cleaned)
    value = eval(cleaned, {"__builtins__": {}}, {})  # noqa: S307 - test-only numeric check
    return Decimal(str(value)), right


@pytest.mark.parametrize("op", OPS)
def test_printed_formula_recomputes_to_result_for_every_operation(db, op):
    ids = _op_inputs(db, op)
    r = _calc_ids(db, op, ids)
    assert r["comparable"] is True and r["refused"] is False, (op, r)
    formula = r["formula"]
    if op == "rank":
        assert all(row["label"] in formula for row in r["ranking"])
        assert formula.count(" > ") == len(r["ranking"]) - 1
        return
    evaluated, right = _eval_formula(formula)
    printed = Decimal(str(r["value"]))
    right_num = Decimal(re.search(r"[-+]?\d+(?:\.\d+)?(?:e[-+]?\d+)?", right, re.I).group(0))
    assert right_num == pytest.approx(printed, rel=1e-9, abs=1e-12)
    if abs(printed) < Decimal("0.01"):
        assert evaluated == pytest.approx(printed, rel=1e-9, abs=1e-12)
    else:
        places = 2 if op in ("spread_bps",) else 4
        assert round(evaluated, places) == round(printed, places), (formula, evaluated, printed)
    assert " = " in formula


def test_formula_rescales_operands_to_result_unit(db):
    a = _insert_stored(db, metric="Domestic operating EBITDA/Mt", amount="10", unit="INR per tonne",
                       currency="INR")
    b = _insert_stored(db, metric="Domestic operating EBITDA/Mt", amount="20", unit="INR per tonne",
                       currency="INR")
    r = _calc_ids(db, "delta", [a, b])
    assert r["comparable"] is True and r["unit"] == "INR per MT" and r["value"] == pytest.approx(10.0)
    assert "0.00000" not in r["formula"]
    assert "20 INR per MT - 10 INR per MT" in r["formula"]
    evaluated, _right = _eval_formula(r["formula"])
    assert evaluated == Decimal("10")


def test_rank_shows_ties_as_equal_and_tells_close_values_apart(db):
    tie = _calc_ids(db, "rank", [_insert_stored(db, amount="100"), _insert_stored(db, deck_id=2, amount="100")])
    assert tie["comparable"] is True, tie
    assert " = " in tie["formula"] and ">" not in tie["formula"]
    assert [x["rank"] for x in tie["ranking"]] == [1, 1]

    close = _calc_ids(db, "rank", [_insert_stored(db, amount="100"), _insert_stored(db, deck_id=2, amount="100.0001")])
    left, right = close["formula"].split(" > ")
    assert left.split("(")[-1] != right.split("(")[-1]
    assert [x["rank"] for x in close["ranking"]] == [1, 2]
    assert "value_exact" in close["ranking"][0]


def test_unchecked_figures_stay_visible(db):
    ok = _insert_stored(db, amount="100")
    for other in ("unchecked", None):
        r = _calc_ids(db, "delta", [ok, _insert_stored(db, amount="200", check_result=other)])
        assert [t["check_result"] for t in r["inputs_trust"]] == ["passed", other or "not stored"]
        assert any(d.startswith("check_result:") for d in r["differences"])
    both = _calc_ids(db, "delta", [_insert_stored(db, amount=a, check_result="unchecked") for a in ("100", "200")])
    assert [t["check_result"] for t in both["inputs_trust"]] == ["unchecked"] * 2


def test_differences_put_meaning_first(db):
    r = _calc_ids(db, "delta", [_insert_stored(db, metric="Total Income", amount="100"),
                                _insert_stored(db, metric="Revenue from operations", amount="200")])
    if r["comparable"]:
        assert r["differences"][0].startswith("metric:")


@pytest.mark.parametrize("field", ["scope_value", "basis_value"])
def test_stored_scope_and_basis_come_before_derivation_details(db, field):
    r = _calc_ids(db, "delta", [_insert_stored(db, amount="12"),
                                _insert_stored(db, amount="25", period_source="header", **{field: None})])
    names = [d.split(":")[0] for d in r["differences"]]
    assert names.index(field) < names.index("period_source")
    assert names.index(field) < names.index("amount")


def test_refusals_carry_the_same_trust_record(db):
    r = _calc_ids(db, "delta", [_insert_stored(db, metric="Dispatches", check_result="unchecked"),
                                _insert_stored(db, metric="Production", check_result="failed")])
    assert r["refused"] is True
    assert [t["check_result"] for t in r["inputs_trust"]] == ["unchecked", "failed"]
    ok = _calc_ids(db, "delta", [_insert_stored(db, amount="1"), _insert_stored(db, amount="2")])
    assert set(ok["inputs_trust"][0]) == set(r["inputs_trust"][0])
