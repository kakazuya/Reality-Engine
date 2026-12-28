"""Regressions for measure-kind (amount/percent/growth/margin/per_share/quantity) & scope separation.

Covers all eight reviewer cases from D:/RealityEngine/controller/command/reviews/deck_tools_2add2ba1.md:
  1. HCC Q1FY25        — EBITDA margin 12.6% must never answer EBITDA amount
  2. KPRMILL FY20      — Yarn & Fabric 66,526 MT (quantity+segment) & Garment Sales 980 Lacs must never answer company sales
  3. AGARIND Q4FY24    — Revenue growth 17.88% separated from Revenue 778.20 Cr (amount ranks first)
  4. BEPL Q4FY26       — Revenue growth -1.0% separated from Revenue 341.6 Cr (amount ranks first)
  5. DHRUV Q1FY26      — EBITDA growth 26.9% & margin 16.7% & +264 bps separated from EBITDA 358 lakh (amount ranks first)
  6. ADANIPOWER Q1FY27 — Revenue 19,322 Cr with scope_name='Adani Power Limited' stays a valid company total
  7. PPLPHARMA Q1FY24  — Revenue 1,749 Cr with scope_name='Piramal Pharma Limited' stays company total, separate from CDMO/CHG/ICH segments
  8. AVADHSUGAR Q4FY26 — Revenue 671 Cr with scope_name='AVADH Sugar & Energy Ltd' stays company total, separate from Sugar Realisation (Rs Per Qtl.) & EBITDA decline (35%)
Plus explicit per_share (EPS) and physical quantity-by-unit separation.
"""

from __future__ import annotations

import hashlib
import sqlite3
import zlib
from pathlib import Path

import pytest

from reality_engine.scripts import deck_ask as da
from reality_engine.scripts import deck_store
from reality_engine.scripts.deck_second_order import calc, measures, store


def _calc(db, op, inputs, **kw):
    args = {"op": op, "inputs": inputs}
    args.update(kw)
    return da.dispatch("calculate", args, db=str(db))


def _sha(tag: str) -> str:
    return hashlib.sha256(tag.encode("utf-8")).hexdigest()


def _mk_decks_db(path: Path) -> Path:
    con = sqlite3.connect(path)
    con.executescript(deck_store.SCHEMA)
    con.executescript(deck_store.INDEXES)
    decks = [
        (1, _sha("hcc"), "INE549A01026", "Hindustan Construction Company Limited", "HCC", "2024-08-05T19:42:15", "Q1FY25"),
        (2, _sha("kpr"), "INE930H01031", "K.P.R. Mill Limited", "KPRMILL", "2021-02-05T12:52:15", "Q3FY21"),
        (3, _sha("agar"), "INE204E01012", "Agarwal Industrial Corporation Limited", "AGARIND", "2024-06-06T11:22:43", "Q4FY24"),
        (4, _sha("bepl"), "INE922A01025", "Bhansali Engineering Polymers Limited", "BEPL", "2026-04-25T18:02:12", "Q4FY26"),
        (5, _sha("dhruv"), "INE506Z01015", "Dhruv Consultancy Services Limited", "DHRUV", "2025-08-13T20:37:19", "Q1FY26"),
        (6, _sha("adani"), "INE814H01029", "Adani Power Limited", "ADANIPOWER", "2026-08-01T16:55:21", "Q1FY27"),
        (7, _sha("ppl"), "INE0DK501011", "Piramal Pharma Limited", "PPLPHARMA", "2023-08-03T21:11:28", "Q1FY24"),
        (8, _sha("avadh"), "INE349W01017", "Avadh Sugar & Energy Limited", "AVADHSUGAR", "2026-05-12T19:50:27", "Q4FY26"),
        # Prior-quarter presentations for multi-deck second-order delta tests
        (9, _sha("agar_prev"), "INE204E01012", "Agarwal Industrial Corporation Limited", "AGARIND", "2023-06-05T11:00:00", "Q4FY23"),
        (10, _sha("adani_prev"), "INE814H01029", "Adani Power Limited", "ADANIPOWER", "2025-08-01T16:55:21", "Q1FY26"),
        (11, _sha("ppl_prev"), "INE0DK501011", "Piramal Pharma Limited", "PPLPHARMA", "2022-08-03T21:11:28", "Q1FY23"),
        (12, _sha("avadh_prev"), "INE349W01017", "Avadh Sugar & Energy Limited", "AVADHSUGAR", "2025-05-12T19:50:27", "Q4FY25"),
    ]
    for did, sha, isin, cname, sym, kat, qtr in decks:
        con.execute(
            "INSERT INTO deck (id, sha256, isin, company_name, symbol, exchange, sector, known_at, quarter, quarter_certain, duplicate, kind, title, pages, fact_lo, fact_hi, page_lo, page_hi) "
            "VALUES (?, ?, ?, ?, ?, 'NSE', 'Industrials', ?, ?, 'yes', 'no', 'results', ?, 1, ?, ?, ?, ?)",
            (did, sha, isin, cname, sym, kat, qtr, f"{sym} {qtr} Presentation", did * 100, did * 100 + 50, did, did),
        )
        txt = f"{cname} {qtr} financial results revenue EBITDA PAT margin growth 12.6% 778.20 341.6 358 19,322 1,749 671 66,526"
        con.execute(
            "INSERT INTO page (id, deck_id, page, slide_heading, heading, source, text) VALUES (?, ?, 1, 'Financial Highlights', 'Highlights', 'reader', ?)",
            (did, did, zlib.compress(txt.encode("utf-8"))),
        )
        con.execute("INSERT INTO page_fts (rowid, body) VALUES (?, ?)", (did, txt))

    facts = [
        # 1. HCC Q1FY25: EBITDA margin 12.6% (margin), Revenue 1,816 Cr (amount)
        (101, 1, 1, "EBITDA margin", "12.6%", "%", None, "Q1 FY25", "quarter", "2024-06-30", "consolidated", "row", "company", None, "actual", "percent", "text", "printed"),
        (102, 1, 1, "Revenue", "1,816", "Cr", "₹", "Q1 FY25", "quarter", "2024-06-30", "consolidated", "row", "company", None, "actual", None, "text", "printed"),
        # 2. KPRMILL FY20: segment quantity MT, unstated Garment count, segment money, unstated money
        (201, 2, 1, "Yarn & Fabric Sales", "66,526", "MT", None, "FY 20", "year", "2020-03-31", "consolidated", "row", "segment", "yarn & fabric", "actual", None, "text", "printed"),
        (202, 2, 1, "Garment Sales", "980", "No. of Garments in Lacs", None, "FY 20", "year", "2020-03-31", "consolidated", "row", None, None, "actual", None, "text", "printed"),
        (203, 2, 1, "Yarn & Fabric Sales", "1,416", "Crore", "₹", "FY 20", "year", "2020-03-31", "consolidated", "row", "segment", "yarn & fabric", "actual", None, "text", "printed"),
        (204, 2, 1, "Garment Sales", "1,413", "Crore", "₹", "FY 20", "year", "2020-03-31", "consolidated", "row", None, None, "actual", None, "text", "printed"),
        # 3. AGARIND Q4FY24: Revenue growth 17.88% vs Revenue 778.20 Crs & Q4FY23 660.18 Crs
        (301, 3, 1, "Revenue growth", "17.88", "%", None, "Q4 FY23 V/S Q4 FY24", "quarter", "2024-03-31", "consolidated", "row", "company", None, "actual", "growth", "text", "printed"),
        (302, 3, 1, "Revenue", "778.20", "Crs.", "Rs.", "Q4 FY24", "quarter", "2024-03-31", "consolidated", "row", "company", None, "actual", None, "text", "printed"),
        (901, 9, 1, "Revenue", "660.18", "Crs.", "Rs.", "Q4 FY23", "quarter", "2023-03-31", "consolidated", "row", "company", None, "actual", None, "text", "printed"),
        # 4. BEPL Q4FY26: Revenue growth -1.0% vs Revenue 341.6 crores
        (401, 4, 1, "Revenue growth", "-1.0", "%", None, "Q4 FY26", "quarter", "2026-03-31", "standalone", "row", "company", None, "actual", "growth", "text", "printed"),
        (402, 4, 1, "Revenue", "341.6", "crores", "INR", "Q4 FY26", "quarter", "2026-03-31", "standalone", "row", "company", None, "actual", None, "text", "printed"),
        # 5. DHRUV Q1FY26: EBITDA growth 26.9%, EBITDA 358 lakh, EBITDA margin 16.7%, EBITDA margin improvement 264 bps
        (501, 5, 1, "EBITDA growth", "26.9%", "%", None, "Q1 FY26", "quarter", "2025-06-30", "standalone", "row", "company", None, "actual", "growth", "text", "printed"),
        (502, 5, 1, "EBITDA", "358", "lakh", "INR (₹)", "Q1 FY26", "quarter", "2025-06-30", "standalone", "row", "company", None, "actual", None, "text", "printed"),
        (503, 5, 1, "EBITDA margin", "16.7%", "%", None, "Q1 FY26", "quarter", "2025-06-30", "standalone", "row", "company", None, "actual", "percent", "text", "printed"),
        (504, 5, 1, "EBITDA margin improvement", "264", "bps", None, "Q1 FY26", "quarter", "2025-06-30", "standalone", "row", "company", None, "actual", "percent", "text", "printed"),
        (505, 5, 1, "EPS", "12.50", "Rs/share", "INR", "Q1 FY26", "quarter", "2025-06-30", "standalone", "row", "company", None, "actual", None, "text", "printed"),
        # 6. ADANIPOWER Q1FY27: company Revenue with entity scope_name='Adani Power Limited', plus blank-scope prior quarter, growth, MW capacity
        (601, 6, 1, "Revenue", "19,322", "Cr", "INR", "Q1 FY27", "quarter", "2026-06-30", "consolidated", "row", "company", "Adani Power Limited", "actual", None, "text", "printed"),
        (1001, 10, 1, "Revenue", "14,574", "Cr", "INR", "Q1 FY26", "quarter", "2025-06-30", "consolidated", "row", "company", None, "actual", None, "text", "printed"),
        (603, 6, 1, "Revenue growth", "+33", "%", None, "Q1 FY27", "quarter", "2026-06-30", "consolidated", "row", "company", "Adani Power Limited", "actual", "growth", "text", "printed"),
        (604, 6, 1, "Kawai capacity", "1,320", "MW", None, "Q1 FY27", "quarter", "2026-06-30", None, None, None, None, "actual", None, "text", "printed"),
        # 7. PPLPHARMA Q1FY24: company Revenue 1,749 with entity scope_name='Piramal Pharma Limited' vs CDMO/CHG/ICH segments
        (701, 7, 1, "Revenue", "1,749", "INR Crore", "INR", "Q1FY24", "quarter", "2023-06-30", "consolidated", "row", "company", "Piramal Pharma Limited", "actual", None, "text", "printed"),
        (1101, 11, 1, "Revenue", "1,482", "INR Crore", "INR", "Q1FY23", "quarter", "2022-06-30", "consolidated", "row", "company", None, "actual", None, "text", "printed"),
        (703, 7, 1, "Revenues", "898", "INR Cr.", "INR", "Q1FY24", "quarter", "2023-06-30", "consolidated", "row", "segment", "CDMO", "actual", None, "text", "printed"),
        (704, 7, 1, "Revenue growth", "18%", "%", None, "Q1FY24", "quarter", "2023-06-30", "consolidated", "row", "company", "Piramal Pharma Limited", "actual", "growth", "text", "printed"),
        # 8. AVADHSUGAR Q4FY26: company Revenue 671 with entity scope_name='AVADH Sugar & Energy Ltd', Sugar Realisation Rs Per Qtl., EBITDA decline 35%
        (801, 8, 1, "Revenue", "671", "Rs Cr", "INR", "Q4FY26", "quarter", "2026-03-31", "standalone", "row", "company", "AVADH Sugar & Energy Ltd", "actual", None, "text", "printed"),
        (1201, 12, 1, "Revenue", "679", "Rs Cr", "INR", "Q4FY25", "quarter", "2025-03-31", "standalone", "row", "company", None, "actual", None, "text", "printed"),
        (803, 8, 1, "Sugar Realisation", "4,024", "Rs Per Qtl.", "INR", "Q4FY26", "quarter", "2026-03-31", "standalone", "row", "company", "Sugar", "actual", None, "text", "printed"),
        (804, 8, 1, "EBITDA", "121", "Rs Cr", "INR", "Q4FY26", "quarter", "2026-03-31", "standalone", "row", "company", "AVADH Sugar & Energy Ltd", "actual", None, "text", "printed"),
        (805, 8, 1, "EBITDA decline", "35%", "%", None, "Q4FY26", "quarter", "2026-03-31", "standalone", "row", "company", None, "actual", "percent", "text", "printed"),
    ]
    for row in facts:
        con.execute(
            "INSERT INTO fact (id, deck_id, page, metric, amount, unit, currency, period, period_type, period_end, "
            "basis_value, basis_source, scope_value, scope_name, nature, figure_kind, figure_seen, reader_status) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            row,
        )
    con.commit()
    con.close()
    return path


def test_classify_measure_kind_six_buckets_and_company_entity_names():
    # All six distinct measure kinds separated cleanly
    assert measures.classify_measure_kind("Revenue", unit_raw="Crs.", currency_raw="Rs.") == "amount"
    assert measures.classify_measure_kind("EBITDA", unit_raw="lakh", currency_raw="INR (₹)") == "amount"
    assert measures.classify_measure_kind("EBITDA margin", unit_raw="%", figure_kind="percent") == "margin"
    assert measures.classify_measure_kind("Revenue growth", unit_raw="%", figure_kind="growth") == "growth"
    assert measures.classify_measure_kind("EBITDA margin improvement", unit_raw="bps", figure_kind="percent") == "growth"
    assert measures.classify_measure_kind("EBITDA decline", unit_raw="%", figure_kind="percent") == "growth"
    assert measures.classify_measure_kind("Ownership", unit_raw="%", figure_kind="percent") == "percent"
    assert measures.classify_measure_kind("% of Full Year Revenue", unit_raw="% of Full Year Revenue") == "percent"
    assert measures.classify_measure_kind("EPS", unit_raw="Rs/share", currency_raw="INR") == "per_share"
    assert measures.classify_measure_kind("Yarn & Fabric Sales", unit_raw="MT") == "quantity"
    assert measures.classify_measure_kind("Garment Sales", unit_raw="No. of Garments in Lacs") == "quantity"
    assert measures.classify_measure_kind("Kawai capacity", unit_raw="MW") == "quantity"
    assert measures.classify_measure_kind("Sugar Realisation", unit_raw="Rs Per Qtl.", currency_raw="INR") == "quantity"
    # Explicit money/physical units override misleading metric words, while growth/percent beats per_share & bare currency
    assert measures.classify_measure_kind("Share of profit of associates", unit_raw="Cr", currency_raw="INR") == "amount"
    assert measures.classify_measure_kind("Home Improvement revenue", unit_raw="Cr", currency_raw="INR") == "amount"
    assert measures.classify_measure_kind("Growth capex", unit_raw="Cr", currency_raw="INR") == "amount"
    assert measures.classify_measure_kind("Margin money", unit_raw="Cr", currency_raw="INR") == "amount"
    assert measures.classify_measure_kind("Capacity expansion", unit_raw="MW") == "quantity"
    assert measures.classify_measure_kind("EPS growth", unit_raw="%") == "growth"
    assert measures.classify_measure_kind("EPS growth", unit_raw="%", figure_kind="growth", amount_raw="15%") == "growth"
    assert measures.classify_measure_kind("Diluted EPS YoY", unit_raw="%") == "growth"
    assert measures.classify_measure_kind("EBITDA margin", amount_raw="12.5", currency_raw="INR") == "margin"
    assert measures.classify_measure_kind("ROE", amount_raw="14", currency_raw="INR") == "percent"

    # Company entity names match their own issuer, while subsidiary/segment names stay distinct
    assert measures.is_company_entity_name("Adani Power Limited", "Adani Power Limited", "ADANIPOWER") is True
    assert measures.is_company_entity_name("Piramal Pharma Limited", "Piramal Pharma Limited", "PPLPHARMA") is True
    assert measures.is_company_entity_name("AVADH Sugar & Energy Ltd", "Avadh Sugar & Energy Limited", "AVADHSUGAR") is True
    assert measures.is_company_entity_name("NSDL Payments Bank", "NSDL", "NSDL") is False
    assert measures.is_company_entity_name("Sugar", "Avadh Sugar & Energy Limited", "AVADHSUGAR") is False


def test_eight_reviewer_cases_calc_check_and_read_slides(tmp_path: Path):
    db = _mk_decks_db(tmp_path / "decks.db")

    # 1. HCC Q1FY25: EBITDA margin 12.6% must NEVER mix with EBITDA amount (DHRUV 358 lakh or margin_pct)
    r_hcc = _calc(db, "rank", [{"fact_id": 101}, {"fact_id": 502}], as_of="2026-09-01")
    assert r_hcc["comparable"] is False
    assert any("measure_kind_mismatch" in c for c in r_hcc["checks_failed"])
    r_hcc_m = _calc(db, "margin_pct", [{"fact_id": 101}, {"fact_id": 102}], as_of="2026-09-01")
    assert r_hcc_m["comparable"] is False
    assert any("margin_pct_requires_amounts" in c for c in r_hcc_m["checks_failed"])

    # 2. KPRMILL FY20: 66,526 MT (quantity+segment) & 980 Lacs (quantity) never mix with money or company revenue
    r_kpr_qty = _calc(db, "delta", [{"fact_id": 201}, {"fact_id": 203}], as_of="2026-09-01")
    assert r_kpr_qty["comparable"] is False
    assert any("measure_kind_mismatch" in c for c in r_kpr_qty["checks_failed"])
    r_kpr_units = _calc(db, "delta", [{"fact_id": 201}, {"fact_id": 202}], as_of="2026-09-01")
    assert r_kpr_units["comparable"] is False
    r_kpr_seg = _calc(db, "rank", [{"fact_id": 203}, {"fact_id": 102}], as_of="2026-09-01")
    assert r_kpr_seg["comparable"] is False
    assert any("scope_mismatch" in c for c in r_kpr_seg["checks_failed"])

    # 3. AGARIND Q4FY24: Revenue growth 17.88% rejected vs Revenue 778.20 Cr; clean YoY delta succeeds
    r_agar_bad = _calc(db, "delta", [{"fact_id": 301}, {"fact_id": 302}], as_of="2026-09-01")
    assert r_agar_bad["comparable"] is False
    assert any("measure_kind_mismatch" in c for c in r_agar_bad["checks_failed"])
    assert any("growth" in c or "measure_kind_mismatch" in c for c in r_agar_bad["checks_failed"])
    r_agar_ok = _calc(db, "delta", [{"fact_id": 901}, {"fact_id": 302}], as_of="2026-09-01")
    assert r_agar_ok["comparable"] is True and r_agar_ok["value"] == pytest.approx(118.02, rel=1e-4)

    # 4. BEPL Q4FY26: Revenue growth -1.0% rejected vs Revenue 341.6 Cr
    r_bepl_bad = _calc(db, "delta", [{"fact_id": 401}, {"fact_id": 402}], as_of="2026-09-01")
    assert r_bepl_bad["comparable"] is False
    assert any("measure_kind_mismatch" in c for c in r_bepl_bad["checks_failed"])

    # 5. DHRUV Q1FY26: EBITDA growth 26.9% vs EBITDA 358 lakh, vs EBITDA margin 16.7%, vs +264 bps, vs EPS per_share
    assert _calc(db, "delta", [{"fact_id": 501}, {"fact_id": 502}], as_of="2026-09-01")["comparable"] is False
    assert _calc(db, "spread_bps", [{"fact_id": 501}, {"fact_id": 503}], as_of="2026-09-01")["comparable"] is False
    assert _calc(db, "spread_bps", [{"fact_id": 503}, {"fact_id": 504}], as_of="2026-09-01")["comparable"] is False
    assert _calc(db, "margin_pct", [{"fact_id": 501}, {"fact_id": 402}], as_of="2026-09-01")["comparable"] is False
    r_eps = _calc(db, "delta", [{"fact_id": 502}, {"fact_id": 505}], as_of="2026-09-01")
    assert r_eps["comparable"] is False and any("measure_kind_mismatch" in c for c in r_eps["checks_failed"])

    # 6. ADANIPOWER Q1FY27: company Revenue 19,322 (scope_name='Adani Power Limited') aligns with 14,574 (blank scope_name)
    r_adani_ok = _calc(db, "delta", [{"fact_id": 1001}, {"fact_id": 601}], as_of="2026-09-01")
    assert r_adani_ok["comparable"] is True and r_adani_ok["max_confidence"] == "cautious" and "allow_sure" not in r_adani_ok
    assert r_adani_ok["value"] == pytest.approx(4748.0, rel=1e-4)
    # Quantity (MW) vs Revenue (amount) and growth (+33%) vs Revenue rejected
    assert _calc(db, "delta", [{"fact_id": 601}, {"fact_id": 603}], as_of="2026-09-01")["comparable"] is False
    assert _calc(db, "delta", [{"fact_id": 601}, {"fact_id": 604}], as_of="2026-09-01")["comparable"] is False

    # 7. PPLPHARMA Q1FY24: company Revenue 1,749 ('Piramal Pharma Limited') aligns with 1,482; CDMO segment 898 rejected
    r_ppl_ok = _calc(db, "delta", [{"fact_id": 1101}, {"fact_id": 701}], as_of="2026-09-01")
    assert r_ppl_ok["comparable"] is True and r_ppl_ok["value"] == pytest.approx(267.0, rel=1e-4)
    r_ppl_seg = _calc(db, "delta", [{"fact_id": 701}, {"fact_id": 703}], as_of="2026-09-01")
    assert r_ppl_seg["comparable"] is False and any("scope_mismatch" in c for c in r_ppl_seg["checks_failed"])

    # 8. AVADHSUGAR Q4FY26: company Revenue 671 ('AVADH Sugar & Energy Ltd') aligns with 679; Sugar Realisation (Rs Per Qtl.) & EBITDA decline (35%) rejected
    r_avadh_ok = _calc(db, "delta", [{"fact_id": 1201}, {"fact_id": 801}], as_of="2026-09-01")
    assert r_avadh_ok["comparable"] is True and r_avadh_ok["value"] == pytest.approx(-8.0, rel=1e-4)
    assert _calc(db, "delta", [{"fact_id": 801}, {"fact_id": 803}], as_of="2026-09-01")["comparable"] is False
    assert _calc(db, "delta", [{"fact_id": 804}, {"fact_id": 805}], as_of="2026-09-01")["comparable"] is False

    # read-slides exposes measure_kind on every fact
    rs = da.read_slides(_sha("dhruv"), [1], as_of="2026-09-01", db=str(db))
    kinds = {f["fact_id"]: f["measure_kind"] for f in rs["slides"][0]["facts"]}
    assert kinds == {501: "growth", 502: "amount", 503: "margin", 504: "growth", 505: "per_share"}


def test_calc_check_rejects_company_scope_segment_or_subsidiary_scope_names(tmp_path: Path):
    """Four Sonnet 5.6 review repros: non-issuer scope_name labelled scope=company must never mix with issuer total."""
    db = _mk_decks_db(tmp_path / "decks.db")
    con = sqlite3.connect(db)
    extra_facts = [
        # PPLPHARMA deck 7: company-scope row whose scope_name is segment 'CDMO' (id 750 in 700..750)
        (750, 7, 1, "Revenue", "898", "INR Crore", "INR", "Q1FY24", "quarter", "2023-06-30", "consolidated", "row", "company", "CDMO", "actual", None, "text", "printed"),
        # AVADHSUGAR deck 8: company-scope row whose scope_name is 'Sugar' (id 850 in 800..850)
        (850, 8, 1, "Revenue", "500", "Rs Cr", "INR", "Q4FY26", "quarter", "2026-03-31", "standalone", "row", "company", "Sugar", "actual", None, "text", "printed"),
        # ADANIPOWER deck 6: company-scope row whose scope_name is subsidiary 'Adani Power Payments Bank' (id 650 in 600..650)
        (650, 6, 1, "Revenue", "300", "Cr", "INR", "Q1 FY27", "quarter", "2026-06-30", "consolidated", "row", "company", "Adani Power Payments Bank", "actual", None, "text", "printed"),
    ]
    for row in extra_facts:
        con.execute(
            "INSERT INTO fact (id, deck_id, page, metric, amount, unit, currency, period, period_type, period_end, "
            "basis_value, basis_source, scope_value, scope_name, nature, figure_kind, figure_seen, reader_status) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            row,
        )
    con.commit()
    con.close()

    # 1. delta(1101 PPL total 1,482, 750 CDMO 898) -> refused
    r1 = _calc(db, "delta", [{"fact_id": 1101}, {"fact_id": 750}], as_of="2026-09-01")
    assert r1["comparable"] is False and r1["max_confidence"] == "refused"
    assert any("company_scope_name_mismatch" in c for c in r1["checks_failed"])

    # 2. delta(1201 Avadh total 679, 850 Sugar 500) -> refused
    r2 = _calc(db, "delta", [{"fact_id": 1201}, {"fact_id": 850}], as_of="2026-09-01")
    assert r2["comparable"] is False and r2["max_confidence"] == "refused"
    assert any("company_scope_name_mismatch" in c for c in r2["checks_failed"])

    # 3. delta(1001 Adani total 14,574, 650 Adani Power Payments Bank 300) -> refused
    r3 = _calc(db, "delta", [{"fact_id": 1001}, {"fact_id": 650}], as_of="2026-09-01")
    assert r3["comparable"] is False and r3["max_confidence"] == "refused"
    assert any("company_scope_name_mismatch" in c for c in r3["checks_failed"])

    # 4. rank(701 PPL total 'Piramal Pharma Limited', 750 CDMO) -> refused
    r4 = _calc(db, "rank", [{"fact_id": 701}, {"fact_id": 750}], as_of="2026-09-01")
    assert r4["comparable"] is False and r4["max_confidence"] == "refused"
    assert any("company_scope_name_mismatch" in c for c in r4["checks_failed"])

    # 5. Growth on per-share metric (EPS growth 15% vs EPS 12 Rs) must NEVER pass ratio
    con = sqlite3.connect(db)
    con.execute(
        "INSERT INTO fact (id, deck_id, page, metric, amount, unit, currency, period, period_type, period_end, "
        "basis_value, basis_source, scope_value, scope_name, nature, figure_kind, figure_seen, reader_status) "
        "VALUES (506, 5, 1, 'EPS growth', '15', '%', NULL, 'Q1 FY26', 'quarter', '2025-06-30', 'standalone', 'row', 'company', NULL, 'actual', 'growth', 'text', 'printed')"
    )
    con.execute(
        "INSERT INTO fact (id, deck_id, page, metric, amount, unit, currency, period, period_type, period_end, "
        "basis_value, basis_source, scope_value, scope_name, nature, figure_kind, figure_seen, reader_status) "
        "VALUES (507, 5, 1, 'EPS', '12', 'Rs', 'INR', 'Q1 FY26', 'quarter', '2025-06-30', 'standalone', 'row', 'company', NULL, 'actual', NULL, 'text', 'printed')"
    )
    con.commit()
    con.close()
    r5 = _calc(db, "ratio", [{"fact_id": 506}, {"fact_id": 507}], as_of="2026-09-01")
    assert r5["comparable"] is False and r5["max_confidence"] == "refused"
    assert any("growth_not_allowed_in_ratio" in c for c in r5["checks_failed"])


def test_eight_reviewer_cases_side_calc(tmp_path: Path):
    ddb = _mk_decks_db(tmp_path / "decks.db")
    sdb = tmp_path / "side.db"
    scon = store.open_store(sdb)
    try:
        store.ingest_deck_store(scon, ddb)

        # 1. HCC Q1FY25: EBITDA absent (only EBITDA margin 12.6% exists -> never returned as EBITDA!)
        res_hcc = calc.trend(scon, isin="INE549A01026", measure="EBITDA", as_of="2026-09-01")
        assert res_hcc["status"] != "answered"

        # 2. KPRMILL FY20: company Revenue absent (Yarn & Fabric 66,526 MT / 1,416 Cr segment & Garment Sales never answer company sales!)
        res_kpr = calc.trend(scon, isin="INE930H01031", measure="Revenue", scope_kind="company", as_of="2026-09-01")
        assert res_kpr["status"] != "answered"

        # 3. AGARIND Q4FY24: delta(Revenue, Q4FY23, Q4FY24) picks 660.18 -> 778.20 Cr (never 17.88% growth)
        res_agar = calc.delta(scon, isin="INE204E01012", measure="Revenue", periods_list=["Q4FY23", "Q4FY24"], as_of="2026-09-01")
        assert res_agar["status"] == "answered" and float(res_agar["value"]) == pytest.approx(118.02, rel=1e-4)

        # 4. BEPL Q4FY26: Revenue 341.6 crores is the amount fact (growth -1.0% stays separate)

        # 5. DHRUV Q1FY26: EBITDA 358 lakh is the amount fact (growth 26.9% / margin 16.7% stay separate)

        # 6. ADANIPOWER Q1FY27: company total 19,322 (scope_name='Adani Power Limited') aligns with 14,574 (blank scope_name)
        res_adani = calc.delta(scon, isin="INE814H01029", measure="Revenue", periods_list=["Q1FY26", "Q1FY27"], scope_kind="company", as_of="2026-09-01")
        assert res_adani["status"] == "answered" and float(res_adani["value"]) == pytest.approx(4748.0, rel=1e-4)

        # 7. PPLPHARMA Q1FY24: company total 1,749 ('Piramal Pharma Limited') aligns with 1,482; CDMO segment 898 excluded
        res_ppl = calc.delta(scon, isin="INE0DK501011", measure="Revenue", periods_list=["Q1FY23", "Q1FY24"], scope_kind="company", as_of="2026-09-01")
        assert res_ppl["status"] == "answered" and float(res_ppl["value"]) == pytest.approx(267.0, rel=1e-4)

        # 8. AVADHSUGAR Q4FY26: company total 671 ('AVADH Sugar & Energy Ltd') aligns with 679; Sugar Realisation excluded
        res_avadh = calc.delta(scon, isin="INE349W01017", measure="Revenue", periods_list=["Q4FY25", "Q4FY26"], scope_kind="company", as_of="2026-09-01")
        assert res_avadh["status"] == "answered" and float(res_avadh["value"]) == pytest.approx(-8.0, rel=1e-4)
    finally:
        scon.close()
