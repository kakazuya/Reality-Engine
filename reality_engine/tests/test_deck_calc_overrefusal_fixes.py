"""Over-refusal fixes for `calculate`: issuer-name hints (a), operating-revenue labels (b),
unspaced amount+unit strings (c), and range inputs as intervals (d).

Each cause carries >=10 refusal-trap tests that MUST STILL REFUSE (parametrised items),
plus positive tests proving the newly-allowed cautious computations. Nothing here may
return more than cautious (`max_confidence: "cautious"`, never sure).
"""

from __future__ import annotations

import hashlib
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


def _sha(tag: str) -> str:
    return hashlib.sha256(tag.encode()).hexdigest()


def _make_db(path: Path) -> Path:
    con = sqlite3.connect(path)
    con.executescript(deck_store.SCHEMA)
    con.executescript(deck_store.INDEXES)
    cols = {r[1] for r in con.execute("PRAGMA table_info(fact)")}
    if "figure_seen" not in cols:
        con.execute("ALTER TABLE fact ADD COLUMN figure_seen TEXT")
    sha = "a" * 64
    con.execute(
        "INSERT INTO deck(id, sha256, isin, company_name, symbol, exchange, sector, known_at, quarter, "
        "quarter_source, quarter_certain, group_id, duplicate, kind, title, pages, fact_lo, fact_hi, page_lo, page_hi) "
        "VALUES (1, ?, 'INE111A01011', 'Alpha Turbines Ltd', 'ALPHATURB', 'BSE', 'Capital Goods', "
        "'2026-05-10T19:19:41', 'Q2FY26', 'title', 'yes', 'G1', 'no', 'results', 'Q2 FY26', 2, 1, 1, 1, 2)",
        (sha,),
    )
    txt = (
        "Alpha Q2 FY26 Revenue 5,062 Total Income 19,000 EBITDA 474 PAT 900 "
        "22 21.96 15 20 18 120 5.5 100 2005 -5 5 labs stores centres"
    )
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


def _manual(**kw):
    base = {
        "deck_sha256": "a" * 64, "page": 1, "period": "FY26", "period_type": "year",
        "period_start": "2025-04-01", "period_end": "2026-03-31", "basis": "consolidated",
        "scope": "company",
    }
    base.update(kw)
    return base


def _add_hint_fact(db_path, fid, company, symbol, isin, hint_name, hint_scope="company"):
    con = sqlite3.connect(db_path)
    sha = _sha(f"deck-{fid}-{company}-{hint_name}")
    con.execute(
        "INSERT INTO deck(id, sha256, isin, company_name, symbol, exchange, sector, known_at, quarter, "
        "quarter_source, quarter_certain, group_id, duplicate, kind, title, pages, fact_lo, fact_hi, page_lo, page_hi) "
        "VALUES (?, ?, ?, ?, ?, 'BSE', 'X', '2026-01-01T10:00:00', 'Q4FY26', 'title', 'yes', ?, 'no', 'results', 'T', 1, ?, ?, 1, 1)",
        (1000 + fid, sha, isin, company, symbol, f"G{fid}", fid, fid + 100),
    )
    con.execute(
        "INSERT INTO page(id, deck_id, page, source, heading, slide_heading, text) VALUES(?,?,?,?,?,?,?)",
        (1000 + fid, 1000 + fid, 1, "reader", "Financial Highlights", "Financial Highlights", zlib.compress(b"Consolidated Financial Results\nQ4 FY26\nRevenue from Operations\n5,500")),
    )
    base_cols = (
        "id, deck_id, page, metric, amount, unit, currency, period, period_type, period_end, "
        "period_status, basis_value, basis_source, basis_status, scope_value, scope_status, nature, "
        "reader_status, check_result, figure_seen"
    )
    con.execute(
        f"INSERT INTO fact({base_cols}, hint_scope_value, hint_scope_name) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'text',?,?)",
        (fid, 1000 + fid, 1, "Revenue from Operations", "5,500", "INR Mn", "INR", "Q4 FY26",
         "quarter", "2026-03-31", "settled", "consolidated", "row", "settled", None, "unsettled",
         "actual", "printed", "passed", hint_scope, hint_name),
    )
    con.execute(
        f"INSERT INTO fact({base_cols}) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'text')",
        (fid + 100, 1000 + fid, 1, "Revenue from Operations", "5,500", "INR Mn", "INR", "Q4 FY26",
         "quarter", "2026-03-31", "settled", "consolidated", "row", "settled", "company", "settled",
         "actual", "printed", "passed"),
    )
    con.commit()
    con.close()
    return fid, fid + 100


# ---------------------------------------------------------------- (a) issuer hints

A_TRAPS = [
    ("Anupam Rasayan India Limited", "ANUPAM", "Anupam Europe"),
    ("Gland Pharma Limited", "GLAND", "Gland US"),
    ("Grasim Industries Limited", "GRASIM", "Grasim Paints"),
    ("Narayana Hrudayalaya Limited", "NH", "Narayana Clinics"),
    ("Tega Industries Limited", "TEGA", "Tega Equipments"),
    ("Adani Enterprises Limited", "ADANIENT", "Adani Airports"),
    ("UltraTech Cement Limited", "ULTRACEMCO", "UltraTech RMC"),
    ("Tata Chemicals Limited", "TATACHEM", "Tata Chemicals Europe"),
    ("Hindalco Industries Limited", "HINDALCO", "Hindalco Novelis"),
    ("Titagarh Rail Systems Limited", "TITAGARH", "Titagarh Freight"),
    ("Anupam Rasayan India Limited", "ANUPAM", "Anupam Rasayan Europe"),
    ("Adani Enterprises Limited", "ADANIENT", "Adani Enterprises Airports"),
]


@pytest.mark.parametrize("company,symbol,part", A_TRAPS)
def test_a_trap_subsidiary_or_segment_sharing_issuer_word_refuses(db, company, symbol, part):
    hint_id, settled_id = _add_hint_fact(db, 10, company, symbol, "INE999X01019", part)
    r = _calc(db, "delta", [{"fact_id": hint_id}, {"fact_id": settled_id}], as_of="2026-05-15")
    assert r["comparable"] is False and r["refused"] is True and r["max_confidence"] in ("cautious", "refused")
    assert any("unconfirmed_part" in c for c in r["checks_failed"])


@pytest.mark.parametrize("company,symbol,part", [
    ("Anupam Rasayan India Limited", "ANUPAM", "Anupam Rasayan India Limited"),
    ("Anupam Rasayan India Limited", "ANUPAM", "Anupam"),
    ("Adani Enterprises Limited", "ADANIENT", "Adani Enterprises"),
    ("Adani Enterprises Limited", "ADANIENT", "ADANIENT"),
    ("Narayana Health City Limited", "NH", "Narayana Health"),
    ("Narayana Health City Limited", "NH", "NH"),
    ("Lloyds Metals Limited", "LLOYDSME", "Lloyds Metals"),
    ("Lloyds Metals Limited", "LLOYDSME", "Lloyds"),
])
def test_a_positive_issuer_own_name_hint_is_whole_company_cautious(db, company, symbol, part):
    hint_id, settled_id = _add_hint_fact(db, 20, company, symbol, "INE888Y01018", part)
    r = _calc(db, "delta", [{"fact_id": hint_id}, {"fact_id": settled_id}], as_of="2026-05-15")
    assert r["comparable"] is True and r["max_confidence"] in ("cautious", "refused")
    assert "unconfirmed_part_matched_issuer" in r["not_proven"]
    assert not any("unconfirmed_part" in c for c in r.get("checks_failed", []))


# ---------------------------------------------------------------- (b) operating revenue

B_TRAPS = [
    ("Total Income", "Revenue from Operations"),
    ("Total Income", "Revenue"),
    ("Gross Revenue", "Revenue from Operations"),
    ("Gross Revenue", "Net Revenue"),
    ("Other Income", "Revenue"),
    ("EBITDA", "Revenue"),
    ("PAT", "Revenue"),
    ("Operating Profit", "Revenue from Operations"),
    ("Interest Income", "Revenue"),
    ("Export Revenue", "Revenue"),
    ("Segment Revenue", "Company Revenue"),
    ("Total Income", "Net Sales"),
]


@pytest.mark.parametrize("ma,mb", B_TRAPS)
def test_b_trap_non_operating_or_different_measure_refuses(db, ma, mb):
    r = _calc(db, "delta", [
        _manual(metric=ma, amount="100", unit="INR Mn", currency="INR"),
        _manual(metric=mb, amount="100", unit="INR Mn", currency="INR"),
    ], as_of="2026-05-15")
    assert r["comparable"] is False and r["refused"] is True and r["max_confidence"] in ("cautious", "refused")
    assert any("measure" in c for c in r["checks_failed"])


@pytest.mark.parametrize("ma,mb", [
    ("Revenue", "Revenue from Operations"),
    ("Total operating revenue", "Revenue from Operations"),
    ("Net Sales", "Revenue from Operations"),
    ("Revenue from contracts with customers", "Revenue"),
    ("Revenue", "Total operating revenue"),
])
def test_b_positive_operating_revenue_labels_compare_cautiously(db, ma, mb):
    r = _calc(db, "delta", [
        _manual(metric=ma, amount="100", unit="INR Mn", currency="INR"),
        _manual(metric=mb, amount="110", unit="INR Mn", currency="INR"),
    ], as_of="2026-05-15")
    assert r["comparable"] is True and r["max_confidence"] in ("cautious", "refused")
    assert r["value"] == pytest.approx(1.0)
    hits = [n for n in r["not_proven"] if n.startswith("measure_labels_differ_unproven")]
    assert hits and ma in hits[0] and mb in hits[0]


def test_b_positive_measure_ids_revenue_vs_revenue_ops(db):
    r = _calc(db, "delta", [
        _manual(metric="Revenue", measure_id="revenue", amount="100", unit="INR Mn", currency="INR"),
        _manual(metric="Revenue", measure_id="revenue_ops", amount="110", unit="INR Mn", currency="INR"),
    ], as_of="2026-05-15")
    assert r["comparable"] is True and r["max_confidence"] in ("cautious", "refused")
    assert any(n.startswith("measure_labels_differ_unproven") for n in r["not_proven"])


def test_b_trap_total_income_measure_id_refuses(db):
    r = _calc(db, "rank", [
        _manual(metric="Total Income", measure_id="total_income", amount="100", unit="INR Mn", currency="INR"),
        _manual(metric="Revenue from Operations", measure_id="revenue_ops", amount="110", unit="INR Mn", currency="INR"),
    ], as_of="2026-05-15")
    assert r["comparable"] is False and any("measure_mismatch" in c for c in r["checks_failed"])


# ---------------------------------------------------------------- (c) unspaced units

C_TRAPS = [
    ({"amount": "22M"}, {"amount": "22MT", "unit": "MT"}),
    ({"amount": "22 Mn"}, {"amount": "22 MnT"}),
    ({"amount": "22M", "currency": ""}, {"amount": "22", "unit": "INR Cr", "currency": "INR"}),
    ({"amount": "22m", "metric": "Cable Length"}, {"amount": "22Mn", "metric": "Cable Length"}),
    ({"amount": "22XCG"}, {"amount": "22INR", "currency": "INR"}),
    ({"amount": "22MT", "unit": "MnT"}, {"amount": "21.96", "unit": "MnT"}),
    ({"amount": "22MT", "unit": "INR Cr", "currency": "INR"}, {"amount": "22", "unit": "INR Cr", "currency": "INR"}),
    ({"amount": "22KTPA", "metric": "Capacity"}, {"amount": "22MT", "unit": "MT", "metric": "Capacity"}),
    ({"amount": "22T"}, {"amount": "22MT", "unit": "MT"}),
    ({"amount": "22..5MnT"}, {"amount": "21.96MnT"}),
    ({"amount": "22USD"}, {"amount": "22INR", "currency": "INR"}),
    ({"amount": "22Mn"}, {"amount": "22MnT"}),
]


@pytest.mark.parametrize("a,b", C_TRAPS)
def test_c_trap_ambiguous_or_conflicting_unspaced_refuses(db, a, b):
    ia = _manual(metric=a.pop("metric", "Iron Ore Production"), unit=a.pop("unit", ""), currency=a.pop("currency", ""), **a)
    ib = _manual(metric=b.pop("metric", "Iron Ore Production"), unit=b.pop("unit", ""), currency=b.pop("currency", ""), **b)
    r = _calc(db, "delta", [ia, ib], as_of="2026-05-15")
    assert r["comparable"] is False and r["refused"] is True and r["max_confidence"] in ("cautious", "refused")


def test_c_positive_22mnt_vs_spaced(db):
    r = _calc(db, "guidance_vs_actual", [
        _manual(metric="Iron Ore Production", amount="22MnT", unit="", currency="", nature="guidance"),
        _manual(metric="Iron Ore Production", amount="21.96", unit="MnT", currency="", nature="actual"),
    ], as_of="2026-05-15")
    assert r["comparable"] is True and r["unit"] == "MT"
    assert r["value"] == pytest.approx(-40000.0)


def test_c_positive_22mnt_vs_plain_mt(db):
    r = _calc(db, "guidance_vs_actual", [
        _manual(metric="Iron Ore Production", amount="22MnT", unit="", currency="", nature="guidance"),
        _manual(metric="Iron Ore Production", amount="21,960,000", unit="MT", currency="", nature="actual"),
    ], as_of="2026-05-15")
    assert r["comparable"] is True and r["value"] == pytest.approx(-40000.0)


def test_c_positive_distinctions_m_mn_mt_mnt(db):
    # 22MT is 22 MT (not 22,000,000); 22M / 22 Mn are million-scale counts, never mass.
    r = _calc(db, "delta", [
        _manual(metric="Production", amount="22MT", unit="", currency=""),
        _manual(metric="Production", amount="22", unit="MT", currency=""),
    ], as_of="2026-05-15")
    assert r["comparable"] is True and r["value"] == pytest.approx(0.0)
    r = _calc(db, "delta", [
        _manual(metric="Production", amount="22M", unit="", currency=""),
        _manual(metric="Production", amount="22 Mn", unit="", currency=""),
    ], as_of="2026-05-15")
    assert r["comparable"] is True and r["value"] == pytest.approx(0.0)


@pytest.mark.parametrize("amt,unit,other_amt,other_unit", [
    ("~22MnT", "", "22", "MnT"),
    (">22MnT", "", "22", "MnT"),
    ("5.5MTPA", "", "5.5", "MTPA"),
    ("120KTPA", "", "120000", "MTPA"),
    ("21.96MnT", "", "21.96", "MnT"),
])
def test_c_positive_unspaced_variants(db, amt, unit, other_amt, other_unit):
    r = _calc(db, "delta", [
        _manual(metric="Production", amount=amt, unit=unit, currency=""),
        _manual(metric="Production", amount=other_amt, unit=other_unit, currency=""),
    ], as_of="2026-05-15")
    assert r["comparable"] is True and r["value"] == pytest.approx(0.0) and r["max_confidence"] in ("cautious", "refused")


# ---------------------------------------------------------------- (d) ranges

def _labs(amount, metric="New labs added"):
    return _manual(metric=metric, amount=amount, unit="", currency="")


def test_d_positive_guidance_vs_actual_range_interval(db):
    r = _calc(db, "guidance_vs_actual", [
        {**_labs("15-20"), "nature": "guidance"},
        {**_labs("18"), "nature": "actual"},
    ], as_of="2026-05-15")
    assert r["comparable"] is True and r["max_confidence"] in ("cautious", "refused")
    assert r["value"] is None and r["result"] is None
    assert r["result_range"] == pytest.approx([-2.0, 3.0])
    assert r["is_range_result"] is True
    assert "range_input" in r["not_proven"] and "unit_inferred_from_metric" in r["not_proven"]
    assert r["value"] != 0.5


def test_d_positive_guidance_pct_diff_range_interval(db):
    r = _calc(db, "guidance_pct_diff", [
        {**_labs("15-20"), "nature": "guidance"},
        {**_labs("18"), "nature": "actual"},
    ], as_of="2026-05-15")
    assert r["comparable"] is True and r["max_confidence"] in ("cautious", "refused")
    assert r["result_range"] == pytest.approx([-10.0, 20.0])


def test_d_guidance_under_another_name_is_not_the_same_measure(db):
    r = _calc(db, "guidance_vs_actual", [
        {**_labs("15-20"), "nature": "guidance"},
        {**_labs("18", "Labs added"), "nature": "actual"},
    ], as_of="2026-05-15")
    assert r["comparable"] is False
    assert "guidance_and_result_not_proved_the_same_measure" in r["checks_failed"]


@pytest.mark.parametrize("op,first,second,expected", [
    ("delta", "10-20", "30", [10.0, 20.0]),
    ("pct_change", "10-20", "30", [50.0, 200.0]),
])
def test_d_positive_other_ops_interval(db, op, first, second, expected):
    a = _manual(metric="Volume", amount=first, unit="MT", currency="", period="FY26", period_type="year")
    b = _manual(metric="Volume", amount=second, unit="MT", currency="", period="FY26", period_type="year")
    r = _calc(db, op, [a, b], as_of="2026-05-15")
    assert r["comparable"] is True and r["max_confidence"] in ("cautious", "refused")
    assert r["is_range_result"] is True and r["result_range"] == pytest.approx(expected)


def test_d_positive_range_to_and_scalar_labs_inference(db):
    r = _calc(db, "guidance_vs_actual", [
        {**_labs("15 to 20"), "nature": "guidance"},
        {**_labs("18"), "nature": "actual"},
    ], as_of="2026-05-15")
    assert r["comparable"] is True and r["result_range"] == pytest.approx([-2.0, 3.0])
    r = _calc(db, "delta", [_labs("15"), _labs("18", "Labs added")], as_of="2026-05-15")
    assert r["comparable"] is True and r["value"] == pytest.approx(3.0)
    assert "unit_inferred_from_metric" in r["not_proven"] and r["max_confidence"] in ("cautious", "refused")


D_TRAPS = [
    # labs vs stores: differing count nouns never infer.
    ("guidance_vs_actual", {**_labs("15-20"), "nature": "guidance"}, {**_labs("18", "Stores added"), "nature": "actual"}),
    # labs vs centres.
    ("guidance_vs_actual", {**_labs("15-20"), "nature": "guidance"}, {**_labs("18", "Centres added"), "nature": "actual"}),
    # percent range vs currency amount.
    ("delta", _manual(metric="Growth", amount="15-20%", unit="%", currency=""),
     _manual(metric="Revenue", amount="18", unit="INR Cr", currency="INR")),
    # inverted range.
    ("delta", _labs("20-15"), _labs("18", "Labs added")),
    # ratio with zero-crossing denominator range.
    ("ratio", _manual(metric="EBITDA", amount="100", unit="INR Mn", currency="INR"),
     _manual(metric="Revenue", amount="-5 to 5", unit="INR Mn", currency="INR")),
    # pct_change with zero-crossing base range.
    ("pct_change", _manual(metric="PAT", amount="-5 to 5", unit="INR Mn", currency="INR"),
     _manual(metric="PAT", amount="10", unit="INR Mn", currency="INR")),
    # FY range is not a numeric range.
    ("delta", _labs("2025-26"), _labs("18", "Labs added")),
    # quarter span is not a numeric range.
    ("delta", _labs("Q1-Q2"), _labs("18", "Labs added")),
    # blank unit on financial metric: never infer.
    ("delta", _manual(metric="Revenue", amount="15-20", unit="", currency=""),
     _manual(metric="Revenue", amount="18", unit="", currency="")),
    # blank unit range vs explicit conflicting currency unit.
    ("guidance_vs_actual", {**_labs("15-20"), "nature": "guidance"},
     _manual(metric="Labs added", amount="18", unit="INR Cr", currency="INR", nature="actual")),
    # rank with overlapping ranges never asserts a strict winner.
    ("rank", _labs("15-20"), _labs("18", "Labs added")),
    # margin_pct with zero-crossing denominator range.
    ("margin_pct", _manual(metric="EBITDA", amount="100", unit="INR Mn", currency="INR"),
     _manual(metric="Revenue from Operations", amount="-5 to 5", unit="INR Mn", currency="INR")),
]


@pytest.mark.parametrize("op,a,b", D_TRAPS)
def test_d_trap_range_refusals(db, op, a, b):
    r = _calc(db, op, [a, b], as_of="2026-05-15")
    assert r["comparable"] is False and r["refused"] is True and r["max_confidence"] in ("cautious", "refused")
    assert r.get("value") is None


def test_d_positive_inference_when_other_side_states_same_count_unit(db):
    r = _calc(db, "delta", [
        _labs("15-20"),
        _manual(metric="Labs added", amount="18", unit="labs", currency=""),
    ], as_of="2026-05-15")
    assert r["comparable"] is True and r["result_range"] == pytest.approx([-2.0, 3.0])
    assert "unit_inferred_from_metric" in r["not_proven"] and r["max_confidence"] in ("cautious", "refused")


def test_d_trap_negative_scalar_is_not_a_range(db):
    r = _calc(db, "delta", [_labs("-15"), _labs("-18", "Labs added")], as_of="2026-05-15")
    assert r["comparable"] is True and r["value"] == pytest.approx(-3.0)
    assert not r.get("is_range_result") and "result_range" not in r


def test_d_trap_range_never_sure_or_midpoint(db):
    r = _calc(db, "guidance_pct_diff", [
        {**_labs("15-20"), "nature": "guidance"},
        {**_labs("18"), "nature": "actual"},
    ], as_of="2026-05-15")
    assert "allow_sure" not in r and r["max_confidence"] in ("cautious", "refused") and "range_input" in r["not_proven"]
    assert r["value"] is None and r["value"] != 0.5
