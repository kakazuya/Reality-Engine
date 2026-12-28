"""Tests for `deck_ask.calculate` (the fifth tool) + compact `read_slides`.

Migrated from the retired `deck_tools_thin` tests. Semantics are contradiction-only:
hard refusals only on contradictions/invalid math; everything merely unconfirmed
calculates with `not_proven` flags, plain `differences`, and `max_confidence: "cautious"`
(never sure).
"""

from __future__ import annotations

import io
import json
from pathlib import Path
import sqlite3
import zlib

import pytest

from reality_engine.scripts import deck_ask as da
from reality_engine.scripts import deck_store


def _calc(db, op, inputs, **kw):
    # a target is proved by its own words (refusals_p4): give a hand-made target row the column name a slide carries
    if op.startswith("guidance_") and inputs and isinstance(inputs[0], dict) and inputs[0].get("nature") == "guidance":
        said = str(inputs[0].get("evidence") or "")
        inputs = [{**inputs[0], "evidence": (said + "; " if said else "") + "column 'Guidance'"}, *inputs[1:]]
    args = {"op": op, "inputs": inputs}
    args.update(kw)
    return da.dispatch("calculate", args, db=str(db))


def _read(db, sha, pages, **kw):
    args = {"sha256": sha, "slides": pages}
    args.update(kw)
    return da.dispatch("read_slides", args, db=str(db))


def _make_decks_db(path: Path, *, with_figure_seen: bool = True) -> Path:
    con = sqlite3.connect(path)
    con.executescript(deck_store.SCHEMA)
    con.executescript(deck_store.INDEXES)
    existing_cols = {r[1] for r in con.execute("PRAGMA table_info(fact)").fetchall()}
    if with_figure_seen and "figure_seen" not in existing_cols:
        con.execute("ALTER TABLE fact ADD COLUMN figure_seen TEXT")

    # Deck 1: Q2 FY26 (filed 2025-11-10T19:19:41)
    con.execute(
        "INSERT INTO deck(id, sha256, isin, company_name, symbol, exchange, sector, known_at, quarter, quarter_source, quarter_certain, group_id, duplicate, kind, title, pages, fact_lo, fact_hi, page_lo, page_hi) "
        "VALUES (1, ?, 'INE111A01011', 'Alpha Turbines Ltd', 'ALPHATURB', 'BSE', 'Capital Goods', '2025-11-10T19:19:41', 'Q2FY26', 'title', 'yes', 'G1', 'no', 'results', 'Q2 FY26 Investor Presentation', 2, 1, 10, 1, 2)",
        ("a" * 64,),
    )
    # Deck 2: Q4 FY26 (filed 2026-05-15T18:00:00); fact_lo..fact_hi spans all Deck 2 facts (11..25, excl. 21 on Deck 3)
    con.execute(
        "INSERT INTO deck(id, sha256, isin, company_name, symbol, exchange, sector, known_at, quarter, quarter_source, quarter_certain, group_id, duplicate, kind, title, pages, fact_lo, fact_hi, page_lo, page_hi) "
        "VALUES (2, ?, 'INE111A01011', 'Alpha Turbines Ltd', 'ALPHATURB', 'BSE', 'Capital Goods', '2026-05-15T18:00:00', 'Q4FY26', 'title', 'yes', 'G2', 'no', 'results', 'Q4 FY26 Investor Presentation', 2, 11, 25, 3, 4)",
        ("b" * 64,),
    )
    # Deck 3: Future Q1 FY27 (filed 2026-08-10T18:00:00)
    con.execute(
        "INSERT INTO deck(id, sha256, isin, company_name, symbol, exchange, sector, known_at, quarter, quarter_source, quarter_certain, group_id, duplicate, kind, title, pages, fact_lo, fact_hi, page_lo, page_hi) "
        "VALUES (3, ?, 'INE111A01011', 'Alpha Turbines Ltd', 'ALPHATURB', 'BSE', 'Capital Goods', '2026-08-10T18:00:00', 'Q1FY27', 'title', 'yes', 'G3', 'no', 'results', 'Q1 FY27 Investor Presentation', 1, 21, 21, 5, 5)",
        ("c" * 64,),
    )
    # Deck 4: Superseded original of Deck 2 (filed 2026-05-14T18:00:00, replaced by b*64 on 2026-05-15T18:00:00)
    con.execute(
        "INSERT INTO deck(id, sha256, isin, company_name, symbol, exchange, sector, known_at, quarter, quarter_source, quarter_certain, group_id, duplicate, kind, title, pages, fact_lo, fact_hi, page_lo, page_hi) "
        "VALUES (4, ?, 'INE111A01011', 'Alpha Turbines Ltd', 'ALPHATURB', 'BSE', 'Capital Goods', '2026-05-14T18:00:00', 'Q4FY26', 'title', 'yes', 'G2', 'no', 'results', 'Q4 FY26 Original Presentation', 1, 26, 26, 6, 6)",
        ("d" * 64,),
    )
    con.execute(
        "INSERT INTO replaced_by VALUES (?, ?, '2026-05-15T18:00:00', 'revised filing')",
        ("d" * 64, "b" * 64),
    )

    pages = [
        (1, 1, 1, "reader", "Cover", "Alpha Turbines Q2 FY26", "Cover slide"),
        (2, 1, 2, "reader", "Performance Summary", "Consolidated Performance Summary Q2 & H1 FY26",
         "Consolidated Revenue Q2 FY26 5,062 Mn H1 FY26 8,775 Mn Guidance FY26 18,000 Mn"),
        (3, 2, 1, "reader", "Q4 Highlights", "Consolidated P&L Q4 & FY26",
         "Alpha Turbines Limited Consolidated Financial Performance Summary: Revenue FY26 18,562 Mn Q4 FY26 5,500 Mn EBITDA 1,375 Mn Margin 25.0%"),
        (4, 2, 2, "reader", "Segment Update", "Chemicals Segment Results",
         "Segment EBIT Margin 32.0% ADS Segment Revenue 3,155 Mn"),
        (5, 3, 1, "reader", "Q1 FY27 Highlights", "Q1 FY27 Future Revenue", "Future Q1 FY27 Revenue 6,000 Mn"),
        (6, 4, 1, "reader", "Old Original", "Original Q4 FY26", "Superseded revenue 9,999 Mn"),
    ]
    for pid, did, pg, src, hd, sh, txt in pages:
        con.execute(
            "INSERT INTO page(id, deck_id, page, source, heading, slide_heading, text) VALUES(?,?,?,?,?,?,?)",
            (pid, did, pg, src, hd, sh, zlib.compress(txt.encode("utf-8"))),
        )
        con.execute("INSERT INTO page_fts(rowid, body) VALUES(?, ?)", (pid, f"{sh} {txt}"))

    def add_fact(fid, did, pg, metric, amount, unit, currency, period, ptype, pend, bval, bsrc, sval, sname, nature,
                 qualifiers=None, figure_seen="text", figure_kind=None, reader_status="printed", uncertainty=None):
        cols = ["id", "deck_id", "page", "metric", "amount", "unit", "currency", "period",
                "period_type", "period_end", "basis_value", "basis_source", "scope_value", "scope_name",
                "nature", "qualifiers", "figure_kind", "reader_status", "uncertainty", "check_result"]
        vals = [fid, did, pg, metric, amount, unit, currency, period, ptype, pend, bval, bsrc, sval, sname,
                nature, qualifiers, figure_kind, reader_status, uncertainty, "passed"]
        if with_figure_seen:
            cols.append("figure_seen")
            vals.append(figure_seen)
        con.execute(f"INSERT INTO fact({','.join(cols)}) VALUES({','.join('?' * len(cols))})", vals)
        con.execute("INSERT INTO fact_fts(rowid, body) VALUES(?, ?)", (fid, f"{metric} {period} {bval or ''} {sname or ''}"))

    # Q2 & H1 FY26 on Deck 1 p2 (tests Q024-style 6M vs 3M duration trap)
    add_fact(1, 1, 2, "Revenue from Operations", "5,062", "INR Mn", "INR", "Q2 FY26", "quarter", "2025-09-30", "consolidated", "row", "company", None, "actual")
    add_fact(2, 1, 2, "Revenue from Operations", "8,775", "INR Mn", "INR", "H1 FY26", "half", "2025-09-30", "consolidated", "row", "company", None, "actual")
    # Guidance on Deck 1 p2 (18,000 Mn consolidated vs 18,562 Mn actual on Deck 2 p1)
    add_fact(3, 1, 2, "Revenue from Operations", "18,000", "INR Mn", "INR", "FY26", "year", "2026-03-31", "consolidated", "row", "company", None, "guidance")
    # Unstated-basis segment revenue guidance (Q042-style trap)
    add_fact(4, 1, 2, "ADS Segment Revenue", "3,100", "INR Mn", "INR", "FY26", "year", "2026-03-31", None, None, "segment", "ADS", "guidance")
    # Adjusted EBITDA excluding prior-period incentive (Q018-style trap)
    add_fact(5, 1, 2, "EBITDA", "474", "INR Cr", "INR", "Q1 FY26", "quarter", "2025-06-30", "consolidated", "row", "company", None, "actual",
             qualifiers="excluding prior period incentive income of Rs 69 Cr")

    # Deck 2 p1 (Q4 & FY26)
    add_fact(11, 2, 1, "Revenue from Operations", "18,562", "INR Mn", "INR", "FY26", "year", "2026-03-31", "consolidated", "row", "company", None, "actual")
    add_fact(12, 2, 1, "Revenue from Operations", "5,500", "INR Mn", "INR", "Q4 FY26", "quarter", "2026-03-31", "consolidated", "row", "company", None, "actual")
    add_fact(13, 2, 1, "EBITDA", "1,375", "INR Mn", "INR", "Q4 FY26", "quarter", "2026-03-31", "consolidated", "row", "company", None, "actual")
    add_fact(14, 2, 1, "EBITDA Margin", "25.0", "%", "", "Q4 FY26", "quarter", "2026-03-31", "consolidated", "row", "company", None, "actual")
    add_fact(15, 2, 1, "EBITDA", "603", "INR Cr", "INR", "Q4 FY26", "quarter", "2026-03-31", "consolidated", "row", "company", None, "actual")
    # Picture-only fact (War Room ruling: resting on picture -> NEVER sure!)
    add_fact(16, 2, 1, "PAT", "900", "INR Mn", "INR", "Q4 FY26", "quarter", "2026-03-31", "consolidated", "row", "company", None, "actual",
             figure_seen="picture")
    # Unstated basis that will be overlaid by basis_match.db (PIT gated)
    add_fact(17, 2, 1, "Total Income", "19,000", "INR Mn", "INR", "FY26", "year", "2026-03-31", None, None, "company", None, "actual")

    # Deck 2 p2 (segment EBIT margin & unstated-basis ADS actual)
    add_fact(18, 2, 2, "Segment EBIT Margin", "32.0", "%", "", "Q4 FY26", "quarter", "2026-03-31", "consolidated", "row", "segment", "Chemicals", "actual")
    add_fact(19, 2, 2, "ADS Segment Revenue", "3,155", "INR Mn", "INR", "FY26", "year", "2026-03-31", None, None, "segment", "ADS", "actual")
    # Negative base PAT and positive PAT (for negative-base pct_change test)
    add_fact(20, 2, 1, "PAT", "-304", "INR Cr", "INR", "Q4 FY25", "quarter", "2025-03-31", "consolidated", "row", "company", None, "actual")
    add_fact(22, 2, 1, "PAT", "1,041", "INR Cr", "INR", "Q4 FY26", "quarter", "2026-03-31", "consolidated", "row", "company", None, "actual")
    # USD revenue for cross-currency rank rejection
    add_fact(23, 2, 1, "Revenue from Operations", "150", "USD Mn", "USD", "Q4 FY26", "quarter", "2026-03-31", "consolidated", "row", "company", None, "actual")
    # Bar-height reader estimate (Polyplex-style: "~25", status=estimate, bar with no printed value) -> MUST block calc & never sure!
    add_fact(24, 2, 1, "EBITDA Margin", "~25", "%", "", "Q4 FY26", "quarter", "2026-03-31", "consolidated", "row", "company", None, "actual",
             figure_seen="picture", reader_status="estimate",
             uncertainty="range about 24-26; visual comparison of the bar height, light blue bar with no printed value")
    # Company-printed estimate (number IS printed on slide text and no visual-estimate uncertainty)
    add_fact(25, 2, 1, "EBITDA Margin", "25.0", "%", "", "Q4 FY26", "quarter", "2026-03-31", "consolidated", "row", "company", None, "actual",
             figure_seen="text", reader_status="estimate", uncertainty="company slide says Est. 25.0%")

    # Deck 3 p1 (Future Q1 FY27 — must be hidden when as_of=2026-05-15)
    add_fact(21, 3, 1, "Revenue from Operations", "6,000", "INR Mn", "INR", "Q1 FY27", "quarter", "2026-06-30", "consolidated", "row", "company", None, "actual")

    # Deck 4 p1 (Superseded original)
    add_fact(26, 4, 1, "Revenue from Operations", "9,999", "INR Mn", "INR", "Q4 FY26", "quarter", "2026-03-31", "consolidated", "row", "company", None, "actual")

    con.commit()
    con.close()
    return path


def _make_basis_db(path: Path) -> Path:
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE basis_match_fact(fact_id INTEGER PRIMARY KEY, deck_sha256 TEXT, page INTEGER, basis_value TEXT, filing_date TEXT)")
    con.execute("INSERT INTO basis_match_fact VALUES (17, ?, 1, 'consolidated', '2026-05-15T22:00:00')", ("b" * 64,))
    con.commit()
    con.close()
    return path


def test_dev60_traps_and_reader_gates(tmp_path: Path):
    db = _make_decks_db(tmp_path / "decks.db")

    # D051: Q2 (quarter) vs H1 (half) pct_change -> period-length contradiction refuses.
    r = _calc(db, "pct_change", [{"fact_id": 1}, {"fact_id": 2}], as_of="2026-05-15")
    assert r["comparable"] is False and r["refused"] is True and "value" not in r
    assert any("period_type_mismatch" in c for c in r["checks_failed"])

    # Even matching ADS labels cannot override the Chemicals Segment page on just one side.
    r = _calc(db, "guidance_vs_actual", [{"fact_id": 4}, {"fact_id": 19}], as_of="2026-05-15")
    assert r["refused"] and any(c.startswith("heading_scope_mismatch:") for c in r["checks_failed"])
    assert "basis_not_stated" in r["not_proven"]

    # D054-shape: segment EBIT margin vs company EBITDA margin -> scope + measure contradiction.
    r = _calc(db, "spread_bps", [{"fact_id": 18}, {"fact_id": 14}], as_of="2026-05-15")
    assert r["comparable"] is False
    assert any("scope_mismatch" in c for c in r["checks_failed"])
    assert any("measure_mismatch" in c for c in r["checks_failed"])

    # D055-shape: adjusted (excluding prior-period incentive) vs reported -> nature contradiction.
    r = _calc(db, "pct_change", [{"fact_id": 5}, {"fact_id": 15}], as_of="2026-05-15")
    assert r["comparable"] is False
    assert "nature_mismatch:adjusted_vs_actual" in r["checks_failed"]

    # D056: both PAT facts on the company page, so the only fault is the negative base.
    r = _calc(db, "pct_change", [{"fact_id": 20}, {"fact_id": 22}], as_of="2026-05-15")
    assert r["comparable"] is False and "non_positive_base_pct" in r["checks_failed"]
    assert r["absolute_delta"] == pytest.approx(1345.0)

    # Cross-currency rank refuses without FX; computes with explicit fx_rates.
    r = _calc(db, "rank", [{"fact_id": 12}, {"fact_id": 23}], as_of="2026-05-15")
    assert r["comparable"] is False and any("currency_mismatch" in c for c in r["checks_failed"])
    r = _calc(db, "rank", [{"fact_id": 12}, {"fact_id": 23}], as_of="2026-05-15", fx_rates={"USD/INR": 83})
    # USD 150 mn at 83 = 1,245 INR Cr, ahead of INR 5,500 Mn = 55 INR Cr.
    assert r["comparable"] is True and r["ranking"][0]["value"] == pytest.approx(1245.0, rel=1e-4)

    # PIT: future deck fact refuses; superseded deck fact refuses.
    r = _calc(db, "pct_change", [{"fact_id": 12}, {"fact_id": 21}], as_of="2026-05-15")
    assert r["comparable"] is False and any("pit_deck_after_as_of" in c for c in r["checks_failed"])
    r = _calc(db, "delta", [{"fact_id": 12}, {"fact_id": 26}], as_of="2026-05-15")
    assert r["comparable"] is False and any("deck_superseded" in c for c in r["checks_failed"])

    # Bar-height estimate and company-printed estimate readings never calculate.
    for fid in (24, 25):
        r = _calc(db, "spread_bps", [{"fact_id": fid}, {"fact_id": 14}], as_of="2026-05-15")
        assert r["comparable"] is False and r["max_confidence"] in ("cautious", "refused")
        assert any("unprinted_or_estimated_reading" in c for c in r["checks_failed"])


def test_manual_probes_contradictions(tmp_path: Path):
    db = _make_decks_db(tmp_path / "decks.db")
    sha_b = "b" * 64
    base = {"deck_sha256": sha_b, "page": 1, "unit": "INR Mn", "currency": "INR",
            "period_type": "quarter", "period_end": "2026-03-31", "basis": "consolidated"}

    # Steel segment revenue vs Oil segment PAT: scope_name + measure contradiction.
    r1 = _calc(db, "delta", [
        {**base, "metric": "Steel Revenue", "amount": "5,500", "scope": "segment", "scope_name": "Steel"},
        {**base, "metric": "Oil PAT", "amount": "1,375", "scope": "segment", "scope_name": "Oil"},
    ], as_of="2026-05-15")
    assert r1["comparable"] is False
    assert any("scope_name_mismatch" in c for c in r1["checks_failed"])
    assert any("measure_mismatch" in c for c in r1["checks_failed"])

    # Adjusted vs reported (unstated nature) -> refuse.
    r2 = _calc(db, "delta", [
        {**base, "metric": "EBITDA", "amount": "1,375", "scope": "company", "nature": "adjusted"},
        {**base, "metric": "EBITDA", "amount": "1,375", "scope": "company"},
    ], as_of="2026-05-15")
    assert r2["comparable"] is False and "nature_mismatch:adjusted_vs_actual" in r2["checks_failed"]

    # Revenue guidance vs PAT actual -> measure contradiction.
    r3 = _calc(db, "guidance_vs_actual", [
        {**base, "metric": "Revenue", "amount": "5,500", "scope": "company", "nature": "guidance"},
        {**base, "metric": "PAT", "amount": "1,375", "scope": "company", "nature": "actual"},
    ], as_of="2026-05-15")
    assert r3["comparable"] is False and any("measure_mismatch" in c for c in r3["checks_failed"])

    # Revenue / Revenue is not a margin.
    r4 = _calc(db, "margin_pct", [{"fact_id": 12}, {"fact_id": 12}], as_of="2026-05-15")
    assert r4["comparable"] is False and any("invalid_margin_measures" in c for c in r4["checks_failed"])

    # Basis filing date after as_of -> PIT refusal.
    r5 = _calc(db, "delta", [
        {**base, "metric": "EBITDA", "amount": "1,375", "basis_source": "matched to filing",
         "basis_filing_date": "2026-05-20T18:00:00", "scope": "company"},
        {"fact_id": 13},
    ], as_of="2026-05-15")
    assert r5["comparable"] is False and any("pit_basis_after_as_of" in c for c in r5["checks_failed"])

    # Manual amount not printed on the slide cannot forge figure_seen="text": computes, never sure.
    r6 = _calc(db, "delta", [
        {**base, "metric": "EBITDA", "amount": "9,876", "scope": "company", "figure_seen": "text"},
        {"fact_id": 13},
    ], as_of="2026-05-15")
    assert r6["comparable"] is True and r6["max_confidence"] == "cautious" and "allow_sure" not in r6
    assert r6["inputs_trust"][0]["figure_seen"] == "picture"
    assert "figure_not_seen_in_text" in r6["not_proven"]


def test_valid_ops_sure_and_picture_cautious(tmp_path: Path):
    db = _make_decks_db(tmp_path / "decks.db")

    r_gva = _calc(db, "guidance_vs_actual", [{"fact_id": 3}, {"fact_id": 11}], as_of="2026-05-15")
    assert r_gva["comparable"] is True and r_gva["max_confidence"] == "cautious"
    assert r_gva["not_proven"] == []
    assert r_gva["value"] == pytest.approx(56.2, rel=1e-4) and r_gva["unit"] == "INR Cr"

    r_m = _calc(db, "margin_pct", [{"fact_id": 13}, {"fact_id": 12}], as_of="2026-05-15")
    assert r_m["comparable"] is True and r_m["max_confidence"] == "cautious" and "allow_sure" not in r_m
    assert r_m["value"] == pytest.approx(25.0, rel=1e-4)

    # Picture-only input: computes but never sure.
    r_pic = _calc(db, "margin_pct", [{"fact_id": 16}, {"fact_id": 12}], as_of="2026-05-15")
    assert r_pic["comparable"] is True and r_pic["max_confidence"] == "cautious" and "allow_sure" not in r_pic
    assert "figure_not_seen_in_text" in r_pic["not_proven"]


def test_basis_overlay_identity_and_read_slides(tmp_path: Path):
    db = _make_decks_db(tmp_path / "decks.db")
    bdb = _make_basis_db(tmp_path / "basis.db")

    # Overlay applies in read_slides only once the filing is known at as_of.
    rs = _read(db, "b" * 64, [1], as_of="2026-05-15T18:30:00", basis_db=str(bdb))
    f17 = next(f for f in rs["slides"][0]["facts"] if f["fact_id"] == 17)
    assert f17["basis"] == "not confirmed"
    rs = _read(db, "b" * 64, [1], as_of="2026-05-15T23:00:00", basis_db=str(bdb))
    f17 = next(f for f in rs["slides"][0]["facts"] if f["fact_id"] == 17)
    assert f17["basis"] == "consolidated" and f17["basis_source"] == "matched to filing"

    # Wrong-sha / null-identity overlays never apply.
    for name, sql in (
        ("wrong_sha", "CREATE TABLE basis_match_fact (fact_id INT, sha256 TEXT, page INT, basis_value TEXT, filing_date TEXT); "
                      f"INSERT INTO basis_match_fact VALUES (17, '{'9' * 64}', 1, 'standalone', '2026-05-15T10:00:00');"),
        ("null_sha", "CREATE TABLE basis_match_fact (fact_id INT, sha256 TEXT, page INT, basis_value TEXT, filing_date TEXT); "
                     "INSERT INTO basis_match_fact VALUES (17, NULL, 1, 'standalone', '2026-05-15T10:00:00');"),
        ("null_page", "CREATE TABLE basis_match_fact (fact_id INT, sha256 TEXT, page INT, basis_value TEXT, filing_date TEXT); "
                      f"INSERT INTO basis_match_fact VALUES (17, '{'b' * 64}', NULL, 'standalone', '2026-05-15T10:00:00');"),
        ("no_cols", "CREATE TABLE basis_match_fact (fact_id INT, basis_value TEXT, filing_date TEXT); "
                    "INSERT INTO basis_match_fact VALUES (17, 'standalone', '2026-05-15T10:00:00');"),
    ):
        bad = tmp_path / f"bad_{name}.db"
        bcon = sqlite3.connect(bad)
        bcon.executescript(sql)
        bcon.commit()
        bcon.close()
        rs = _read(db, "b" * 64, [1], as_of="2026-05-15T23:00:00", basis_db=str(bad))
        f17 = next(f for f in rs["slides"][0]["facts"] if f["fact_id"] == 17)
        assert f17["basis"] == "not confirmed", name

    # Unstated vs explicit basis refuses even on the same page.
    manual = {"deck_sha256": "b" * 64, "page": 1, "metric": "Total Income", "amount": "19,000",
              "unit": "INR Mn", "currency": "INR", "period": "FY26", "period_type": "year",
              "period_start": "2025-04-01", "period_end": "2026-03-31", "basis": "consolidated",
              "scope": "company"}
    r = _calc(db, "delta", [manual, {"fact_id": 17}], as_of="2026-05-15")
    assert r["refused"] and "basis_not_stated_against_explicit_basis" in r["checks_failed"]


def test_range_and_bound_guidance(tmp_path: Path):
    db = _make_decks_db(tmp_path / "decks.db")
    sha_b = "b" * 64
    guide = {"deck_sha256": sha_b, "page": 1, "metric": "Revenue from Operations", "unit": "INR Mn",
             "currency": "INR", "period": "FY26", "period_type": "year", "period_start": "2025-04-01",
             "period_end": "2026-03-31", "basis": "consolidated", "scope": "company", "nature": "guidance"}

    # Range guidance 18,000-19,000 vs actual 18,562 -> within_range; the answer stays a range
    # (actual 1,856.2 Cr minus guidance [1,800, 1,900] Cr = [-43.8, 56.2] Cr), never a midpoint.
    r = _calc(db, "guidance_vs_actual", [{**guide, "amount": "18,000-19,000"}, {"fact_id": 11}], as_of="2026-05-15")
    assert r["comparable"] is True and r["range_relation"] == "within_range" and r["threshold_met"] is True
    assert r["value"] is None and r["is_range_result"] is True
    assert r["result_range"] == pytest.approx([-43.8, 56.2], rel=1e-4)

    # Bound guidance "< 19,000" vs actual 18,562 -> meets_threshold; "< 18,000" -> above_threshold.
    r = _calc(db, "guidance_vs_actual", [{**guide, "amount": "< 19,000"}, {"fact_id": 11}], as_of="2026-05-15")
    assert r["comparable"] is True and r["threshold_met"] is True and r["range_relation"] == "meets_threshold"
    r = _calc(db, "guidance_vs_actual", [{**guide, "amount": "< 18,000"}, {"fact_id": 11}], as_of="2026-05-15")
    assert r["comparable"] is True and r["threshold_met"] is False and r["range_relation"] == "above_threshold"


def test_subperiod_quarter_shift_days_and_point_ratio(tmp_path: Path):
    db = _make_decks_db(tmp_path / "decks.db")
    sha_b = "b" * 64

    # subtract_subperiod: FY26 revenue fact (year) minus manual 9M FY26 revenue.
    nine_m = {"deck_sha256": sha_b, "page": 1, "metric": "Revenue from Operations", "amount": "13,000",
              "unit": "INR Mn", "currency": "INR", "period": "9M FY26", "period_type": "nine_months",
              "period_start": "2025-04-01", "period_end": "2025-12-31", "basis": "consolidated",
              "scope": "company"}
    r = _calc(db, "subtract_subperiod", [{"fact_id": 11}, nine_m], as_of="2026-05-15")
    assert r["comparable"] is True and r["value"] == pytest.approx(556.2, rel=1e-4)  # INR Cr
    assert "subperiod_difference" in r["not_proven"]

    # quarter_shift: Q4FY26 -> Q3FY27 is +3 quarters.
    q_a = {"deck_sha256": sha_b, "page": 1, "metric": "Revenue", "amount": "5,500", "unit": "INR Mn",
           "currency": "INR", "period": "Q4 FY26", "period_type": "quarter",
           "period_start": "2026-01-01", "period_end": "2026-03-31", "basis": "consolidated",
           "scope": "company", "nature": "guidance"}
    q_b = {**q_a, "amount": "6,000", "period": "Q3 FY27", "period_start": "2026-10-01",
           "period_end": "2026-12-31", "nature": "actual"}
    r = _calc(db, "quarter_shift", [q_a, q_b], as_of="2026-05-15")
    assert r["comparable"] is True and r["value"] == pytest.approx(3.0) and r["unit"] == "quarters"

    # ratio/days_ratio: point-in-time numerator against the year flow ending the same date.
    point = {"deck_sha256": sha_b, "page": 1, "metric": "Inventory", "amount": "927.5", "unit": "INR Mn",
             "currency": "INR", "period": "31 Mar 2026", "period_type": "point",
             "period_start": "2026-03-31", "period_end": "2026-03-31", "basis": "consolidated",
             "scope": "company"}
    r = _calc(db, "ratio", [point, {"fact_id": 11}], as_of="2026-05-15")
    assert r["comparable"] is True and "point_against_period" in r["not_proven"]
    r = _calc(db, "days_ratio", [point, {"fact_id": 11}], as_of="2026-05-15")
    assert r["comparable"] is True and r["unit"] == "days"
    assert r["value"] == pytest.approx(927.5 / 18562.0 * 365, rel=1e-4)


def test_short_company_name_flagged_but_subsidiary_refused(tmp_path: Path):
    db = _make_decks_db(tmp_path / "decks.db")
    sha_b = "b" * 64
    base = {"deck_sha256": sha_b, "page": 1, "metric": "EBITDA", "amount": "1,000", "unit": "INR Mn",
            "currency": "INR", "period_type": "quarter", "period_start": "2026-01-01",
            "period_end": "2026-03-31", "basis": "consolidated", "scope": "company"}

    # "Alpha" is a leading-prefix short name of Alpha Turbines Ltd: computes, flagged.
    r = _calc(db, "delta", [{**base, "scope_name": "Alpha"}, {"fact_id": 13}], as_of="2026-05-15")
    assert r["comparable"] is True and "short_company_name_matched" in r["not_proven"]

    # "Alpha Turbines Payments Bank" carries extra tokens: a non-issuer part, refused.
    r = _calc(db, "delta", [{**base, "scope_name": "Alpha Turbines Payments Bank"}, {"fact_id": 13}],
              as_of="2026-05-15")
    assert r["comparable"] is False
    assert any("company_scope_name_mismatch" in c for c in r["checks_failed"])


def test_compact_read_slides_and_trace_cli(tmp_path: Path, capsys, monkeypatch):
    db = _make_decks_db(tmp_path / "decks.db")

    full = _read(db, "b" * 64, [1], as_of="2026-05-15")
    full_bytes = len(json.dumps(full, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    assert all(f.get("fact_id") is not None for f in full["slides"][0]["facts"])

    comp = _read(db, "b" * 64, [1], as_of="2026-05-15", compact=True, words=["Revenue"])
    comp_bytes = len(json.dumps(comp, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    assert comp_bytes < full_bytes
    slide = comp["slides"][0]
    assert "sha256" not in slide and "date" not in slide and "period" not in slide
    assert slide["facts"] and all("printed_sure" not in f for f in slide["facts"])
    assert all(f.get("fact_id") is not None for f in slide["facts"])
    assert slide["facts_total"] > slide["facts_shown"] and "facts_truncated" in slide
    assert len(slide["text"]) <= 2000

    # Text bounding with explicit continuation.
    bounded = _read(db, "b" * 64, [1], as_of="2026-05-15", compact=True, text_max_chars=40)
    assert bounded["slides"][0]["text_truncated"] is True
    assert bounded["slides"][0]["text_next_from"] == 40

    # CLI trace logging + stdin JSON args (PowerShell-safe) + env-var trace defaults.
    trace = tmp_path / "trace.jsonl"
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(
        {"op": "margin_pct", "inputs": [{"fact_id": 13}, {"fact_id": 12}],
         "as_of": "2026-05-15", "db": str(db)})))
    rc = da.main(["--trace-log", str(trace), "--question-id", "D001", "calculate", "-"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["comparable"] is True and out["value"] == pytest.approx(25.0, rel=1e-4)
    lines = [json.loads(ln) for ln in trace.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) == 1 and lines[0]["question_id"] == "D001" and lines[0]["tool"] == "calculate"
    assert lines[0]["output_bytes"] > 0 and lines[0]["est_tokens"] >= 1 and "ts" in lines[0]

    monkeypatch.setenv("DECK_ASK_TRACE_LOG", str(trace))
    monkeypatch.setenv("DECK_ASK_QUESTION_ID", "D002")
    args_file = tmp_path / "args.json"
    args_file.write_text(json.dumps({"sha256": "b" * 64, "slides": [1], "as_of": "2026-05-15",
                                     "db": str(db), "compact": True}), encoding="utf-8")
    rc = da.main(["read_slides", f"@{args_file}"])
    assert rc == 0
    lines = [json.loads(ln) for ln in trace.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert lines[-1]["question_id"] == "D002" and lines[-1]["tool"] == "read_slides"


def test_ab_compare_tools_brief_and_report_confident_wrong_first(tmp_path: Path):
    from reality_engine.scripts.deck_second_order import ab_compare, exam_eval

    n = 60
    blind_rows = [
        {"id": f"D{i:03d}", "family": "peer_compare" if i <= 20 else ("guidance_vs_actual" if i <= 35 else ("ratio_or_trend" if i <= 50 else "refusal_traps")),
         "question": f"Question {i}", "as_of": "2026-06-01", "isins": ["INE111A01011"]}
        for i in range(1, n + 1)
    ]
    blind = tmp_path / "blind.json"
    blind.write_text(json.dumps(blind_rows), encoding="utf-8")
    man = ab_compare.write_tools_brief(blind, tmp_path / "decks.db", tmp_path / "tools", batch_size=25)
    assert len(man["batches"]) == 3 and len(man["batches"][0]) == 25
    brief_txt = Path(man["batch_files"][0]["brief"]).read_text(encoding="utf-8")
    assert "deck_ask" in brief_txt and "calculate" in brief_txt and "compact" in brief_txt
    assert "--trace-log" in brief_txt and "not_proven" in brief_txt

    key_rows = [
        {"id": q["id"], "family": q["family"], "question": q["question"], "as_of": q["as_of"], "isins": q["isins"],
         "expected_status": "not_comparable" if q["family"] == "refusal_traps" else "answered",
         "expected_value": None if q["family"] == "refusal_traps" else 100.0,
         "depends_on_totals_check": False}
        for q in blind_rows
    ]
    key_path = tmp_path / "key.json"
    key_path.write_text(json.dumps(key_rows), encoding="utf-8")
    ans_rows = [
        {"id": q["id"], "asked_measure": "Revenue", "asked_period": "Q4FY26", "asked_basis": "consolidated", "asked_scope": "company",
         "status": "not_comparable" if q["family"] == "refusal_traps" else "answered",
         "confidence": "refused" if q["family"] == "refusal_traps" else "sure",
         "value": None if q["family"] == "refusal_traps" else 100.0, "unit": "INR Cr", "formula": "100", "notes": "",
         "citations": [] if q["family"] == "refusal_traps" else [{"deck_sha256": "b" * 64, "page": 1, "filed_date": "2026-05-15"}]}
        for q in blind_rows
    ]
    ans_path = tmp_path / "ans.json"
    ans_path.write_text(json.dumps(ans_rows), encoding="utf-8")

    def _verdicts(path: Path, outcomes: dict[str, str]):
        rows = [
            {"id": q["id"], "outcome": outcomes.get(q["id"], "correct"),
             "provenance_exact": None if q["family"] == "refusal_traps" else True,
             "refusal_class_exact": True if q["family"] == "refusal_traps" else None,
             "needs_slide_image": False, "notes": ""}
            for q in blind_rows
        ]
        path.write_text(json.dumps(rows), encoding="utf-8")
        return path

    va = _verdicts(tmp_path / "va.json", {f"D{i:03d}": "sure_wrong" for i in range(1, 8)})
    vb = _verdicts(tmp_path / "vb.json", {"D059": "honest_miss", "D060": "honest_miss"})
    out_sa = tmp_path / "score_a"
    out_sb = tmp_path / "score_b"
    exam_eval.score_answers(key_path, ans_path, va, grader2_path=va, out_dir=out_sa)
    exam_eval.score_answers(key_path, ans_path, vb, grader2_path=vb, out_dir=out_sb)

    ev_dir = tmp_path / "arm_a_ev"
    ev_dir.mkdir()
    for q in blind_rows:
        (ev_dir / f"{q['id']}.txt").write_text("x" * 10000, encoding="utf-8")
    trace = tmp_path / "trace.jsonl"
    trace.write_text(
        "\n".join(json.dumps({"question_id": f"D{i:03d}", "tool": "calculate", "elapsed_ms": 4.0, "output_bytes": 800}) for i in range(1, 60)) + "\n",
        encoding="utf-8",
    )
    res = ab_compare.compare_arms(
        out_sa / "score_report.json", out_sb / "score_report.json", tmp_path / "cmp",
        arm_a_evidence_dir=ev_dir, arm_b_traces=[trace], blind_path=blind,
    )
    assert res["arm_a_fixed_packet"]["metrics"]["sure_wrong"] == 7
    assert res["arm_b_typed_tools"]["metrics"]["sure_wrong"] == 0
    assert res["arm_b_typed_tools"]["cost"]["untraced_question_ids"] == ["D060"]
    assert res["verdict"] == "DROP_FIXED_PACKETS_USE_TOOLS"
    md = (tmp_path / "cmp" / "ab_comparison.md").read_text(encoding="utf-8")
    assert md.index("Confident Wrong") < md.index("Accuracy") < md.index("Calls & Estimated Output Tokens")


def test_review_regressions_all_six_blockers_and_should_fixes(tmp_path: Path):
    """Regressions for all 6 blockers + 3 should-fixes from the independent review of a6732161d."""
    db = _make_decks_db(tmp_path / "decks.db")
    sha_b = "b" * 64
    base = {
        "deck_sha256": sha_b, "page": 1, "unit": "INR Mn", "currency": "INR",
        "basis": "consolidated", "scope": "company",
    }

    # B1: subtract_subperiod must refuse out-of-range, non-boundary, and missing-period_type pairs.
    # H1 FY26 (fact 2) minus Q4 FY26 (fact 12) -> refuse.
    r = _calc(db, "subtract_subperiod", [{"fact_id": 2}, {"fact_id": 12}], as_of="2026-05-15")
    assert r["comparable"] is False and "subtract_subperiod_periods_unrelated" in r["checks_failed"]

    # H1 FY26 minus Q3 FY26 with full dates -> refuse (same FY label never overrides dates).
    h1_full = {**base, "metric": "Revenue from Operations", "amount": "8,775", "period": "H1 FY26",
               "period_type": "half", "period_start": "2025-04-01", "period_end": "2025-09-30"}
    q3_full = {**base, "metric": "Revenue from Operations", "amount": "4,200", "period": "Q3 FY26",
               "period_type": "quarter", "period_start": "2025-10-01", "period_end": "2025-12-31"}
    r = _calc(db, "subtract_subperiod", [h1_full, q3_full], as_of="2026-05-15")
    assert r["comparable"] is False and "subtract_subperiod_periods_unrelated" in r["checks_failed"]

    # FY26 minus Q2 FY26 (no shared boundary) -> refuse.
    fy_full = {**base, "metric": "Revenue from Operations", "amount": "18,562", "period": "FY26",
               "period_type": "year", "period_start": "2025-04-01", "period_end": "2026-03-31"}
    q2_full = {**base, "metric": "Revenue from Operations", "amount": "5,062", "period": "Q2 FY26",
               "period_type": "quarter", "period_start": "2025-07-01", "period_end": "2025-09-30"}
    r = _calc(db, "subtract_subperiod", [fy_full, q2_full], as_of="2026-05-15")
    assert r["comparable"] is False and "subtract_subperiod_periods_unrelated" in r["checks_failed"]

    # Two inputs with missing period_type and unlabelled periods -> refuse.
    r = _calc(db, "subtract_subperiod", [
        {**base, "metric": "Revenue from Operations", "amount": "18,562", "period": "Current"},
        {**base, "metric": "Revenue from Operations", "amount": "5,500", "period": "Prior"},
    ], as_of="2026-05-15")
    assert r["comparable"] is False
    assert any("subtract_subperiod_requires_known_flow_period_types" in c for c in r["checks_failed"])

    # Valid contained shared-boundary pair: H1 FY26 minus Q1 FY26 -> computes.
    q1_full = {**base, "metric": "Revenue from Operations", "amount": "3,713", "period": "Q1 FY26",
               "period_type": "quarter", "period_start": "2025-04-01", "period_end": "2025-06-30"}
    r = _calc(db, "subtract_subperiod", [h1_full, q1_full], as_of="2026-05-15")
    assert r["comparable"] is True and r["max_confidence"] in ("cautious", "refused")
    assert r["value"] == pytest.approx(506.2, rel=1e-4)  # INR Cr

    # B2: Adjusted guidance vs reported actual must refuse (never sure).
    adj_guide = {**base, "metric": "Adjusted EBITDA", "amount": "1,500", "period": "Q4 FY26",
                 "period_type": "quarter", "period_start": "2026-01-01", "period_end": "2026-03-31",
                 "nature": "guidance"}
    r = _calc(db, "guidance_vs_actual", [adj_guide, {"fact_id": 13}], as_of="2026-05-15")
    assert r["comparable"] is False and "nature_mismatch:adjusted_vs_actual" in r["checks_failed"]

    # Adjusted guidance vs Adjusted actual -> allowed (manual input stays cautious).
    adj_act = {**adj_guide, "amount": "1,375", "nature": "actual"}
    r = _calc(db, "guidance_vs_actual", [adj_guide, adj_act], as_of="2026-05-15")
    assert r["comparable"] is True and r["max_confidence"] in ("cautious", "refused")
    assert "manual_labels_unverified" in r["not_proven"]

    # B3: pct_change with Q2 FY26 vs H1 FY26 and omitted period_type/dates -> refuse.
    r = _calc(db, "pct_change", [
        {**base, "metric": "Revenue from Operations", "amount": "5,062", "period": "Q2 FY26"},
        {**base, "metric": "Revenue from Operations", "amount": "8,775", "period": "H1 FY26"},
    ], as_of="2026-05-15")
    assert r["comparable"] is False and any("period_type_mismatch" in c for c in r["checks_failed"])

    # Contradictory period_type vs period label -> refuse.
    r = _calc(db, "delta", [
        {**base, "metric": "Revenue from Operations", "amount": "5,062", "period": "Q2 FY26", "period_type": "half"},
        {"fact_id": 12},
    ], as_of="2026-05-15")
    assert r["comparable"] is False and any("period_type_contradicts_label" in c for c in r["checks_failed"])

    # B4: quarter_shift on year rows (FY26 vs FY26) -> refuse; Q5 -> refuse.
    r = _calc(db, "quarter_shift", [{"fact_id": 11}, {"fact_id": 3}], as_of="2026-05-15")
    assert r["comparable"] is False
    assert any("quarter_shift_requires_quarter_period" in c for c in r["checks_failed"])
    r = _calc(db, "quarter_shift", [
        {**base, "metric": "Revenue", "amount": "5,500", "period": "Q5 FY26", "period_type": "quarter"},
        {"fact_id": 12},
    ], as_of="2026-05-15")
    assert r["comparable"] is False

    # B5: Man Infra short issuer prefix matches Man Infraconstruction Ltd without identity_db,
    # while Man Infra Projects / Payments Bank / CDMO / Sugar stay refused.
    con = sqlite3.connect(db)
    con.execute(
        "INSERT INTO deck(id, sha256, isin, company_name, symbol, exchange, sector, known_at, quarter, "
        "quarter_source, quarter_certain, group_id, duplicate, kind, title, pages, fact_lo, fact_hi, page_lo, page_hi) "
        "VALUES (5, ?, 'INE949H01023', 'Man Infraconstruction Limited', 'MANINFRA', 'BSE', 'Realty', "
        "'2026-05-13T16:26:11', 'Q4FY26', 'title', 'yes', 'G5', 'no', 'results', 'Q4 FY26 Presentation', 1, 30, 31, 7, 7)",
        ("e" * 64,),
    )
    con.execute(
        "INSERT INTO page(id, deck_id, page, source, heading, slide_heading, text) VALUES(7, 5, 1, 'reader', 'P&L', 'Consolidated', ?)",
        (zlib.compress(b"Man Infra Consolidated Revenue 1,000 Cr vs 1,200 Cr"),),
    )
    con.execute(
        "INSERT INTO fact(id, deck_id, page, metric, amount, unit, currency, period, period_type, period_end, "
        "basis_value, basis_source, scope_value, scope_name, nature, reader_status, check_result, figure_seen) "
        "VALUES (30, 5, 1, 'Revenue', '1,000', 'INR Cr', 'INR', 'Q3 FY26', 'quarter', '2025-12-31', "
        "'consolidated', 'row', 'company', 'Man Infra', 'actual', 'printed', 'passed', 'text')",
    )
    con.execute(
        "INSERT INTO fact(id, deck_id, page, metric, amount, unit, currency, period, period_type, period_end, "
        "basis_value, basis_source, scope_value, scope_name, nature, reader_status, check_result, figure_seen) "
        "VALUES (31, 5, 1, 'Revenue', '1,200', 'INR Cr', 'INR', 'Q4 FY26', 'quarter', '2026-03-31', "
        "'consolidated', 'row', 'company', NULL, 'actual', 'printed', 'passed', 'text')",
    )
    con.commit()
    con.close()

    r = _calc(db, "delta", [{"fact_id": 30}, {"fact_id": 31}], as_of="2026-05-15")
    assert r["comparable"] is True and r["value"] == pytest.approx(200.0)
    assert "allow_sure" not in r and r["max_confidence"] in ("cautious", "refused") and "short_company_name_matched" in r["not_proven"]

    r = _calc(db, "delta", [
        {"deck_sha256": "e" * 64, "page": 1, "metric": "Revenue", "amount": "1,000", "unit": "INR Cr",
         "currency": "INR", "period": "Q3 FY26", "period_type": "quarter", "period_end": "2025-12-31",
         "basis": "consolidated", "scope": "company", "scope_name": "Man Infra Projects"},
        {"fact_id": 31},
    ], as_of="2026-05-15")
    assert r["comparable"] is False and any("company_scope_name_mismatch" in c for c in r["checks_failed"])

    # B6: KTPA minus MTPA converts to MTPA as quantity; MTPA vs TPD still refused.
    r = _calc(db, "delta", [
        {**base, "metric": "Capacity", "amount": "5,500", "unit": "KTPA", "currency": "",
         "period": "FY25", "period_type": "year", "period_end": "2025-03-31"},
        {**base, "metric": "Capacity", "amount": "1,375", "unit": "MTPA", "currency": "",
         "period": "FY26", "period_type": "year", "period_end": "2026-03-31"},
    ], as_of="2026-05-15")
    assert r["comparable"] is True and r["unit"] == "MTPA"
    assert r["value"] == pytest.approx(1375.0 - 5500000.0, rel=1e-4)  # 5,500 KTPA = 5,500,000 MTPA
    assert "allow_sure" not in r and r["max_confidence"] in ("cautious", "refused") and "mtpa_metric_vs_million_ambiguous" in r["not_proven"]

    r = _calc(db, "delta", [
        {**base, "metric": "Capacity", "amount": "1,375", "unit": "MTPA", "currency": "",
         "period": "FY25", "period_type": "year", "period_end": "2025-03-31"},
        {**base, "metric": "Capacity", "amount": "5,500", "unit": "TPD", "currency": "",
         "period": "FY26", "period_type": "year", "period_end": "2026-03-31"},
    ], as_of="2026-05-15")
    assert r["comparable"] is False and any("unit_dimension_mismatch" in c for c in r["checks_failed"])

    # SF1: Manual inputs are never more than cautious on caller claims alone.
    r = _calc(db, "delta", [
        {**base, "metric": "EBITDA", "amount": "1,375", "period": "Q4 FY26", "period_type": "quarter",
         "period_start": "2026-01-01", "period_end": "2026-03-31", "reader_status": "printed"},
        {"fact_id": 13},
    ], as_of="2026-05-15")
    assert r["comparable"] is True and r["max_confidence"] in ("cautious", "refused")
    assert "manual_labels_unverified" in r["not_proven"]

    # SF2: read_slides facts_total never under-reports with fact_from + compact + words.
    rs_full = _read(db, sha_b, [1], as_of="2026-05-15")
    true_total = rs_full["slides"][0]["facts_total"]
    assert true_total > 6
    rs_comp = _read(db, sha_b, [1], as_of="2026-05-15", compact=True, fact_from=2, words=["Revenue", "EBITDA"])
    assert rs_comp["slides"][0]["facts_total"] == true_total
    assert rs_comp["slides"][0]["facts_shown"] <= 6
    assert "facts_truncated" in rs_comp["slides"][0]
    assert rs_comp["slides"][0]["facts_truncated"]["total"] == true_total


def test_astra_rereview_regressions_fiscal_ranges_cy_ordinals_and_boundaries(tmp_path: Path):
    """Regressions for all 4 blockers + partial B2 from Astra Medium's adversarial re-review of f26a2115c."""
    db = _make_decks_db(tmp_path / "decks.db")
    sha_b = "b" * 64
    base = {
        "deck_sha256": sha_b, "page": 1, "unit": "INR Mn", "currency": "INR",
        "basis": "consolidated", "scope": "company",
    }

    # 1. Partial-date boundary contradiction: FY26 (end 2026-03-31) minus Q4 FY26 (end 2025-12-31), starts omitted -> refuse.
    r = _calc(db, "subtract_subperiod", [
        {**base, "metric": "Revenue from Operations", "amount": "18,562", "period": "FY26",
         "period_type": "year", "period_end": "2026-03-31"},
        {**base, "metric": "Revenue from Operations", "amount": "5,500", "period": "Q4 FY26",
         "period_type": "quarter", "period_end": "2025-12-31"},
    ], as_of="2026-05-15")
    assert r["comparable"] is False and "subtract_subperiod_periods_unrelated" in r["checks_failed"]

    # Shared-start gap mismatch: FY26 (end 2026-03-31) minus 9M FY26 with wrong end 2025-09-30 -> refuse.
    r = _calc(db, "subtract_subperiod", [
        {**base, "metric": "Revenue from Operations", "amount": "18,562", "period": "FY26",
         "period_type": "year", "period_end": "2026-03-31"},
        {**base, "metric": "Revenue from Operations", "amount": "8,775", "period": "9M FY26",
         "period_type": "nine_months", "period_end": "2025-09-30"},
    ], as_of="2026-05-15")
    assert r["comparable"] is False and "subtract_subperiod_periods_unrelated" in r["checks_failed"]

    # Valid shared-end partial dates: FY26 (end 2026-03-31) minus Q4 FY26 (end 2026-03-31) -> computes 9M residual.
    r = _calc(db, "subtract_subperiod", [
        {**base, "metric": "Revenue from Operations", "amount": "18,562", "period": "FY26",
         "period_type": "year", "period_end": "2026-03-31"},
        {**base, "metric": "Revenue from Operations", "amount": "5,500", "period": "Q4 FY26",
         "period_type": "quarter", "period_end": "2026-03-31"},
    ], as_of="2026-05-15")
    assert r["comparable"] is True and r["value"] == pytest.approx(1306.2, rel=1e-4)

    # 2. Fiscal-year range parsing: H1 FY2025-26 (= FY26) subtracted from FY25 -> different fiscal years, refuse!
    r = _calc(db, "subtract_subperiod", [
        {**base, "metric": "Revenue from Operations", "amount": "18,562", "period": "FY25", "period_type": "year"},
        {**base, "metric": "Revenue from Operations", "amount": "8,775", "period": "H1 FY2025-26", "period_type": "half"},
    ], as_of="2026-05-15")
    assert r["comparable"] is False and "subtract_subperiod_periods_unrelated" in r["checks_failed"]

    # Fiscal-year range in quarter_shift: Q1 FY2025-26 vs Q1 FY26 -> same quarter (0 shift), not 4!
    r = _calc(db, "quarter_shift", [
        {**base, "metric": "Revenue", "amount": "5,500", "period": "Q1 FY2025-26", "period_type": "quarter"},
        {**base, "metric": "Revenue", "amount": "5,500", "period": "Q1 FY26", "period_type": "quarter"},
    ], as_of="2026-05-15")
    assert r["comparable"] is True and r["value"] == pytest.approx(0.0)

    # 3. CY quarter ordinal alignment: dated Q1 CY26 (2026-03-31) vs undated Q1 CY26 -> 0 quarters (not 1!).
    r = _calc(db, "quarter_shift", [
        {**base, "metric": "Revenue", "amount": "5,500", "period": "Q1 CY26", "period_type": "quarter",
         "period_end": "2026-03-31"},
        {**base, "metric": "Revenue", "amount": "5,500", "period": "Q1 CY26", "period_type": "quarter"},
    ], as_of="2026-05-15")
    assert r["comparable"] is True and r["value"] == pytest.approx(0.0)

    # 4. Compact invalid quarter Q5FY26 (even with explicit period_type & period_end) -> refuse!
    r = _calc(db, "quarter_shift", [
        {**base, "metric": "Revenue", "amount": "5,500", "period": "Q5FY26", "period_type": "quarter",
         "period_end": "2026-03-31"},
        {**base, "metric": "Revenue", "amount": "5,500", "period": "Q1 FY26", "period_type": "quarter"},
    ], as_of="2026-05-15")
    assert r["comparable"] is False and any("invalid_period_label" in c for c in r["checks_failed"])

    # Compact invalid half H3FY26 -> refuse!
    r = _calc(db, "delta", [
        {**base, "metric": "Revenue", "amount": "5,500", "period": "H3FY26", "period_type": "half"},
        {"fact_id": 12},
    ], as_of="2026-05-15")
    assert r["comparable"] is False and any("invalid_period_label" in c for c in r["checks_failed"])

    # 5. Qualifier "excluding other income" vs reported EBITDA -> refuse as adjusted_vs_actual!
    r = _calc(db, "delta", [
        {**base, "metric": "EBITDA", "amount": "1,375", "period": "Q4 FY26", "period_type": "quarter",
         "period_end": "2026-03-31", "qualifiers": "excluding other income"},
        {"fact_id": 13},
    ], as_of="2026-05-15")
    assert r["comparable"] is False and "nature_mismatch:adjusted_vs_actual" in r["checks_failed"]

    # 6. Real BOM-prefixed @file CLI invocation with literal ₹ symbol succeeds cleanly.
    import subprocess, sys
    args_bom = tmp_path / "bom_args.json"
    args_bom.write_bytes(
        b"\xef\xbb\xbf" + json.dumps({
            "op": "delta",
            "inputs": [
                {**base, "metric": "EBITDA", "amount": "₹1,375", "period": "Q4 FY26",
                 "period_type": "quarter", "period_end": "2026-03-31"},
                {"fact_id": 13},
            ],
            "as_of": "2026-05-15",
            "db": str(db),
        }, ensure_ascii=False).encode("utf-8")
    )
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "reality_engine.scripts.deck_ask", "calculate", f"@{args_bom}"],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert proc.returncode == 0, proc.stderr
    cli_out = json.loads(proc.stdout)
    assert cli_out["comparable"] is True and cli_out["value"] == pytest.approx(0.0)
    assert cli_out["max_confidence"] == "cautious" and "allow_sure" not in cli_out and "manual_labels_unverified" in cli_out["not_proven"]

    # 7. Astra round-3 adversarial cases:
    # (a) Shared-end partial duration: FY26 (2025-04-01..2026-03-31) minus Q4 FY26 starting 2025-07-01 (end omitted) -> refuse!
    r = _calc(db, "subtract_subperiod", [
        {**base, "metric": "Revenue from Operations", "amount": "18,562", "period": "FY26",
         "period_type": "year", "period_start": "2025-04-01", "period_end": "2026-03-31"},
        {**base, "metric": "Revenue from Operations", "amount": "5,500", "period": "Q4 FY26",
         "period_type": "quarter", "period_start": "2025-07-01"},
    ], as_of="2026-05-15")
    assert r["comparable"] is False and "subtract_subperiod_periods_unrelated" in r["checks_failed"]

    # (b) Unicode en-dash fiscal ranges: Q1 FY2025–26 vs Q1 FY26 -> 0; FY25 minus H1 FY2025–26 -> refuse!
    r = _calc(db, "quarter_shift", [
        {**base, "metric": "Revenue", "amount": "5,500", "period": "Q1 FY2025\u201326", "period_type": "quarter"},
        {**base, "metric": "Revenue", "amount": "5,500", "period": "Q1 FY26", "period_type": "quarter"},
    ], as_of="2026-05-15")
    assert r["comparable"] is True and r["value"] == pytest.approx(0.0)
    r = _calc(db, "subtract_subperiod", [
        {**base, "metric": "Revenue from Operations", "amount": "18,562", "period": "FY25", "period_type": "year"},
        {**base, "metric": "Revenue from Operations", "amount": "8,775", "period": "H1 FY2025\u201326", "period_type": "half"},
    ], as_of="2026-05-15")
    assert r["comparable"] is False and "subtract_subperiod_periods_unrelated" in r["checks_failed"]

    # (c) Contradictory CY label vs end date: Q1 CY26 ending 2026-06-30 vs undated Q1 CY26 -> refuse!
    r = _calc(db, "quarter_shift", [
        {**base, "metric": "Revenue", "amount": "5,500", "period": "Q1 CY26", "period_type": "quarter",
         "period_end": "2026-06-30"},
        {**base, "metric": "Revenue", "amount": "5,500", "period": "Q1 CY26", "period_type": "quarter"},
    ], as_of="2026-05-15")
    assert r["comparable"] is False and any("period_end_contradicts_label" in c for c in r["checks_failed"])

    # (d) Compact hyphenated ex-ESOP / ex-exceptional qualifiers -> refuse vs reported EBITDA!
    for qual in ("ex-ESOP", "ex-exceptional"):
        r = _calc(db, "delta", [
            {**base, "metric": "EBITDA", "amount": "1,375", "period": "Q4 FY26", "period_type": "quarter",
             "period_end": "2026-03-31", "qualifiers": qual},
            {"fact_id": 13},
        ], as_of="2026-05-15")
        assert r["comparable"] is False and "nature_mismatch:adjusted_vs_actual" in r["checks_failed"], qual


def test_labels3_unsettled_and_point_or_unknown_never_proven(tmp_path: Path):
    """labels3 round 6 integration: unsettled labels and end-only (point or unknown) dates are never proven."""
    db = _make_decks_db(tmp_path / "decks.db")
    con = sqlite3.connect(db)
    # 40: period_status='unsettled' -> must NOT be proven (cautious, hint_label_unconfirmed + period_not_stated)
    con.execute(
        "INSERT INTO fact(id, deck_id, page, metric, amount, unit, currency, period, period_type, period_end, "
        "period_status, basis_value, basis_source, basis_status, scope_value, scope_status, nature, "
        "reader_status, check_result, figure_seen) "
        "VALUES (40, 2, 1, 'Revenue from Operations', '5,500', 'INR Mn', 'INR', 'Q4 FY26', 'quarter', '2026-03-31', "
        "'unsettled', 'consolidated', 'row', 'settled', 'company', 'settled', 'actual', 'printed', 'passed', 'text')"
    )
    # 41: period_reason='point or unknown' on flow Revenue -> length not proven, NEVER inferred as quarter/year!
    con.execute(
        "INSERT INTO fact(id, deck_id, page, metric, amount, unit, currency, period, period_type, period_end, "
        "period_reason, period_status, basis_value, basis_source, basis_status, scope_value, scope_status, nature, "
        "reader_status, check_result, figure_seen) "
        "VALUES (41, 2, 1, 'Revenue from Operations', '5,500', 'INR Mn', 'INR', '31 Mar 2026', 'point', '2026-03-31', "
        "'point or unknown', 'settled', 'consolidated', 'row', 'settled', 'company', 'settled', 'actual', 'printed', 'passed', 'text')"
    )
    # 42: basis_status='unsettled' -> basis cleared, refuses against a settled label
    con.execute(
        "INSERT INTO fact(id, deck_id, page, metric, amount, unit, currency, period, period_type, period_end, "
        "period_status, basis_value, basis_source, basis_status, scope_value, scope_status, nature, "
        "reader_status, check_result, figure_seen) "
        "VALUES (42, 2, 1, 'Revenue from Operations', '5,500', 'INR Mn', 'INR', 'Q4 FY26', 'quarter', '2026-03-31', "
        "'settled', 'consolidated', 'unsettled:heading', 'unsettled', 'company', 'settled', 'actual', 'printed', 'passed', 'text')"
    )
    # 43: scope_status='unsettled' -> scope cleared, refuses against a settled label
    con.execute(
        "INSERT INTO fact(id, deck_id, page, metric, amount, unit, currency, period, period_type, period_end, "
        "period_status, basis_value, basis_source, basis_status, scope_value, scope_status, nature, "
        "reader_status, check_result, figure_seen) "
        "VALUES (43, 2, 1, 'Revenue from Operations', '5,500', 'INR Mn', 'INR', 'Q4 FY26', 'quarter', '2026-03-31', "
        "'settled', 'consolidated', 'row', 'settled', 'company', 'unsettled', 'actual', 'printed', 'passed', 'text')"
    )
    con.execute("UPDATE deck SET fact_hi = 43 WHERE id = 2")
    con.commit()
    con.close()

    r = _calc(db, "delta", [{"fact_id": 40}, {"fact_id": 12}], as_of="2026-05-15")
    assert r["comparable"] is True and r["max_confidence"] in ("cautious", "refused")
    assert "hint_label_unconfirmed" in r["not_proven"] and "period_not_stated" in r["not_proven"]

    r = _calc(db, "delta", [{"fact_id": 41}, {"fact_id": 12}], as_of="2026-05-15")
    assert r["comparable"] is True and r["max_confidence"] in ("cautious", "refused")
    assert "period_length_not_proven" in r["not_proven"]
    # End-only flow date cannot enter subtract_subperiod or quarter_shift as a proven flow/quarter.
    r_sub = _calc(db, "subtract_subperiod", [{"fact_id": 11}, {"fact_id": 41}], as_of="2026-05-15")
    assert r_sub["comparable"] is False
    r_qs = _calc(db, "quarter_shift", [{"fact_id": 41}, {"fact_id": 12}], as_of="2026-05-15")
    assert r_qs["comparable"] is False

    r = _calc(db, "delta", [{"fact_id": 42}, {"fact_id": 12}], as_of="2026-05-15")
    assert r["refused"] and any(c.startswith("basis_not_stated_against_explicit_basis") for c in r["checks_failed"])
    assert "hint_label_unconfirmed" in r["not_proven"]

    r = _calc(db, "delta", [{"fact_id": 43}, {"fact_id": 12}], as_of="2026-05-15")
    assert r["refused"] and any(c.startswith("scope_kind_mismatch:") for c in r["checks_failed"])
    assert "hint_label_unconfirmed" in r["not_proven"]

    # 44/45: unconfirmed part hints (hint_scope_name without settled scope_value) must show part_unconfirmed,
    # never mix with company scope, and refuse differing unconfirmed parts.
    con = sqlite3.connect(db)
    con.execute(
        "INSERT INTO fact(id, deck_id, page, metric, amount, unit, currency, period, period_type, period_end, "
        "period_status, basis_value, basis_source, basis_status, scope_value, scope_status, "
        "hint_scope_value, hint_scope_name, nature, reader_status, check_result, figure_seen) "
        "VALUES (44, 2, 1, 'Revenue from Operations', '5,500', 'INR Mn', 'INR', 'Q4 FY26', 'quarter', '2026-03-31', "
        "'settled', 'consolidated', 'row', 'settled', NULL, 'unsettled', 'segment', 'Chemicals', "
        "'actual', 'printed', 'passed', 'text')"
    )
    con.execute(
        "INSERT INTO fact(id, deck_id, page, metric, amount, unit, currency, period, period_type, period_end, "
        "period_status, basis_value, basis_source, basis_status, scope_value, scope_status, "
        "hint_scope_value, hint_scope_name, nature, reader_status, check_result, figure_seen) "
        "VALUES (45, 2, 1, 'Revenue from Operations', '1,375', 'INR Mn', 'INR', 'Q4 FY26', 'quarter', '2026-03-31', "
        "'settled', 'consolidated', 'row', 'settled', NULL, 'unsettled', 'segment', 'Pharma', "
        "'actual', 'printed', 'passed', 'text')"
    )
    con.execute("UPDATE deck SET fact_hi = 45 WHERE id = 2")
    con.commit()
    con.close()

    r = _calc(db, "delta", [{"fact_id": 44}, {"fact_id": 12}], as_of="2026-05-15")
    assert r["comparable"] is False and "unconfirmed_part_vs_company_scope" in r["checks_failed"]
    r = _calc(db, "delta", [{"fact_id": 44}, {"fact_id": 45}], as_of="2026-05-15")
    assert r["comparable"] is False and any("unconfirmed_part_mismatch" in c for c in r["checks_failed"])

    # Standard MnT mass unit + general contradiction-only custom count nouns (coaches vs coaches OK, coaches vs wagons REFUSED).
    sha_b = "b" * 64
    base = {"deck_sha256": sha_b, "page": 1, "scope": "company", "period": "FY26", "period_type": "year", "period_end": "2026-03-31"}
    r = _calc(db, "guidance_vs_actual", [
        {**base, "metric": "Iron Ore Production", "amount": "22", "unit": "MnT", "nature": "guidance"},
        {**base, "metric": "Iron Ore Production", "amount": "21.96", "unit": "MnT", "nature": "actual"},
    ], as_of="2026-05-15")
    assert r["comparable"] is True and r["unit"] == "MT" and r["value"] == pytest.approx(-40000.0, rel=1e-4)

    r = _calc(db, "guidance_vs_actual", [
        {**base, "metric": "Coach Dispatches", "amount": "120", "unit": "coaches", "nature": "guidance"},
        {**base, "metric": "Coach Dispatches", "amount": "64", "unit": "coaches", "nature": "actual"},
    ], as_of="2026-05-15")
    assert r["comparable"] is True and r["unit"] == "coaches" and r["value"] == pytest.approx(-56.0)

    r = _calc(db, "delta", [
        {**base, "metric": "Fleet", "amount": "120", "unit": "coaches"},
        {**base, "metric": "Fleet", "amount": "64", "unit": "wagons"},
    ], as_of="2026-05-15")
    assert r["comparable"] is False and any("unit_dimension_mismatch" in c for c in r["checks_failed"])

    # Astra final-approval regressions (3 blockers + 1 gap on 0ab9e8e61):
    con = sqlite3.connect(db)
    # 46/47: Capital expenditure with period_type='point' and period_reason='point or unknown' -> flow metric, NEVER sure!
    con.execute(
        "INSERT INTO fact(id, deck_id, page, metric, amount, unit, currency, period, period_type, period_end, "
        "period_reason, period_status, basis_value, basis_source, basis_status, scope_value, scope_status, nature, "
        "reader_status, check_result, figure_seen) "
        "VALUES (46, 2, 1, 'Capital expenditure', '100', 'INR Cr', 'INR', '31 Mar 2025', 'point', '2025-03-31', "
        "'point or unknown', 'settled', 'consolidated', 'row', 'settled', 'company', 'settled', 'actual', 'printed', 'passed', 'text')"
    )
    con.execute(
        "INSERT INTO fact(id, deck_id, page, metric, amount, unit, currency, period, period_type, period_end, "
        "period_reason, period_status, basis_value, basis_source, basis_status, scope_value, scope_status, nature, "
        "reader_status, check_result, figure_seen) "
        "VALUES (47, 2, 1, 'Capital expenditure', '50', 'INR Cr', 'INR', '31 Mar 2026', 'point', '2026-03-31', "
        "'point or unknown', 'settled', 'consolidated', 'row', 'settled', 'company', 'settled', 'actual', 'printed', 'passed', 'text')"
    )
    # 48: Settled segment 'Cement' vs hinted segment 'Chemicals' (id 44) -> must refuse across both groups!
    con.execute(
        "INSERT INTO fact(id, deck_id, page, metric, amount, unit, currency, period, period_type, period_end, "
        "period_status, basis_value, basis_source, basis_status, scope_value, scope_name, scope_status, nature, "
        "reader_status, check_result, figure_seen) "
        "VALUES (48, 2, 1, 'Revenue from Operations', '1,375', 'INR Mn', 'INR', 'Q4 FY26', 'quarter', '2026-03-31', "
        "'settled', 'consolidated', 'row', 'settled', 'segment', 'Cement', 'settled', 'actual', 'printed', 'passed', 'text')"
    )
    con.execute("UPDATE deck SET fact_hi = 48 WHERE id = 2")
    con.commit()
    con.close()

    # B1: Capital expenditure point_or_unknown -> period_length_not_proven, cautious!
    r = _calc(db, "delta", [{"fact_id": 46}, {"fact_id": 47}], as_of="2026-05-15")
    assert r["comparable"] is True and r["max_confidence"] in ("cautious", "refused")
    assert "period_length_not_proven" in r["not_proven"]

    # B2: Rs/coach vs Rs/wagon must preserve denominator identity and refuse (never collapse to count)!
    r = _calc(db, "delta", [
        {**base, "metric": "Cost", "amount": "100000000", "unit": "Rs/coach"},
        {**base, "metric": "Cost", "amount": "50000000", "unit": "Rs/wagon"},
    ], as_of="2026-05-15")
    assert r["comparable"] is False and any("unit_mismatch" in c for c in r["checks_failed"])

    # B3: Currency-bearing custom units (HKD widgets vs HKD widget) must be rejected by custom fallback!
    r = _calc(db, "delta", [
        {**base, "metric": "Inventory", "amount": "100", "unit": "HKD widgets"},
        {**base, "metric": "Inventory", "amount": "50", "unit": "HKD widget"},
    ], as_of="2026-05-15")
    assert r["comparable"] is False and any("unit_error_input" in c for c in r["checks_failed"])

    # Gap: Hinted segment (Chemicals, id 44) vs settled segment (Cement, id 48) -> refuse!
    r = _calc(db, "delta", [{"fact_id": 44}, {"fact_id": 48}], as_of="2026-05-15")
    assert r["comparable"] is False and any("unconfirmed_part_mismatch" in c for c in r["checks_failed"])

    # Plural flow metrics (Cash inflows, Cash outflows, Debt repayments) with point_or_unknown -> never sure!
    con = sqlite3.connect(db)
    for fid_a, fid_b, met in ((49, 50, "Cash inflows"), (51, 52, "Cash outflows"), (53, 54, "Debt repayments")):
        con.execute(
            "INSERT INTO fact(id, deck_id, page, metric, amount, unit, currency, period, period_type, period_end, "
            "period_reason, period_status, basis_value, basis_source, basis_status, scope_value, scope_status, nature, "
            "reader_status, check_result, figure_seen) "
            "VALUES (?, 2, 1, ?, '100', 'INR Cr', 'INR', '31 Mar 2025', 'point', '2025-03-31', "
            "'point or unknown', 'settled', 'consolidated', 'row', 'settled', 'company', 'settled', 'actual', 'printed', 'passed', 'text')",
            (fid_a, met),
        )
        con.execute(
            "INSERT INTO fact(id, deck_id, page, metric, amount, unit, currency, period, period_type, period_end, "
            "period_reason, period_status, basis_value, basis_source, basis_status, scope_value, scope_status, nature, "
            "reader_status, check_result, figure_seen) "
            "VALUES (?, 2, 1, ?, '50', 'INR Cr', 'INR', '31 Mar 2026', 'point', '2026-03-31', "
            "'point or unknown', 'settled', 'consolidated', 'row', 'settled', 'company', 'settled', 'actual', 'printed', 'passed', 'text')",
            (fid_b, met),
        )
    con.execute("UPDATE deck SET fact_hi = 54 WHERE id = 2")
    con.commit()
    con.close()
    for fid_a, fid_b in ((49, 50), (51, 52), (53, 54)):
        r = _calc(db, "delta", [{"fact_id": fid_a}, {"fact_id": fid_b}], as_of="2026-05-15")
        assert r["comparable"] is True and r["max_confidence"] in ("cautious", "refused")
        assert "period_length_not_proven" in r["not_proven"]

    # Full ISO-4217 currency guard on custom units and per-unit denominators (KZT, MUR, XCG, XAD -> refused; MnT still works!).
    for cur_code in ("KZT", "MUR", "xcg", "XCG", "XAD"):
        r = _calc(db, "delta", [
            {**base, "metric": "Inventory", "amount": "100", "unit": f"{cur_code} widgets"},
            {**base, "metric": "Inventory", "amount": "50", "unit": f"{cur_code} widget"},
        ], as_of="2026-05-15")
        assert r["comparable"] is False and any("unit_error_input" in c for c in r["checks_failed"]), cur_code
    r = _calc(db, "delta", [
        {**base, "metric": "FX", "amount": "100", "unit": "INR/XCG"},
        {**base, "metric": "FX", "amount": "50", "unit": "INR/XCG"},
    ], as_of="2026-05-15")
    assert r["comparable"] is False and any("unit_error_input" in c for c in r["checks_failed"])
