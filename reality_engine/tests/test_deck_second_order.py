"""Tests for the second-order deck alignment and calculation layer (side SQLite store only).

Run: python -B -m pytest -q reality_engine/tests/test_deck_second_order.py
"""

from __future__ import annotations

import csv
import itertools
import json
import sqlite3
from collections import Counter
from decimal import Decimal
from pathlib import Path

import pytest

from reality_engine.scripts.deck_second_order import align, calc, measures, periods, store, units
from reality_engine.scripts.deck_second_order import cli, to_jsonable

ISIN_A = "INE144J01027"
ISIN_B = "INE253B01015"
ISIN_C = "INE466L01038"
SHA = {k: (c * 64) for k, c in zip("abcdef", "abcdef")}
SAMPLE_JSONL = Path("D:/RealityEngine/experiments/deck_trial_20261222/followup/labels/labelled.jsonl")
ANS2_DB = Path("D:/RealityEngine/experiments/deck_trial_20261222/ans2/ans2.db")

APPROVED_ROWS = [
    ("Revenue", "revenue.value", "money", "id", "same", ""),
    ("EBITDA", "ebitda", "money", "id", "same", ""),
    ("PAT", "pat", "money", "id", "same", ""),
    ("Net Profit", "pat", "money", "judged", "same", ""),
    ("Capex", "capex", "money", "id", "same", ""),
    ("EBITDA Margin", "ebitda_margin", "percent", "id", "same", ""),
    ("EBITDA margin (%)", "ebitda_margin", "percent", "id", "same", ""),
    ("Installed Capacity", "capacity.total", "capacity", "id", "same", ""),
    ("Employees", "count.employees", "count", "id", "same", ""),
    ("Depreciation", "depreciation_and_amortisation_expense", "money", "judged", "near",
     "may exclude amortisation; not safe for calculations"),
    ("Operating Profit", "", "", "judged", "own", "ambiguous across decks"),
    ("(Increase)/Decrease in Inventory", "changes_in_inventories", "money", "judged", "same", ""),
    ("(Increase)/Decrease in Stocks", "changes_in_inventories", "money", "judged", "same", ""),
    ("Net Inc/(Dec) in Cash and Cash Equivalent", "cash_flow.net_change", "money", "judged", "same", ""),
    ("Exceptional Item (Gain) / Loss", "exceptional_items", "money", "judged", "near", "sign convention differs"),
    ("Scrip Code", "", "", "not_a_measure", "not_a_measure", ""),
]


@pytest.fixture(scope="session")
def approved_csv(tmp_path_factory):
    path = tmp_path_factory.mktemp("approved") / "approved_names.csv"
    lines = ["printed_name,measure_id,unit_family,how,decks,figures,match,note"]
    for name, mid, fam, how, match, note in APPROVED_ROWS:
        lines.append(f'"{name}",{mid},{fam},{how},10,100,{match},"{note}"')
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


class Harness:
    def __init__(self, tmp_path: Path, approved: Path):
        self.tmp_path = tmp_path
        self.approved = approved
        self.path = tmp_path / "side.db"
        self.con = store.open_store(self.path)

    def ingest(self, rows, decks=None, pages=None, resolver=None, replace=True):
        return store.ingest_rows(self.con, rows, decks=decks, pages=pages, approved_path=self.approved,
                                 resolver=resolver, replace=replace)

    def close(self):
        self.con.close()


@pytest.fixture
def db(tmp_path, approved_csv):
    h = Harness(tmp_path, approved_csv)
    yield h
    h.close()


def make_row(sha, page, metric, amount, *, unit="Rs crore", currency="INR", ptype="quarter",
             start="2024-10-01", end="2024-12-31", psource="column", basis="consolidated",
             bsource="column", scope="company", scope_name="", ssource="row", nature="actual",
             nsource="row", scale=None, sscale=None, heading="Financials", read_source="reader",
             not_a_fact=None, is_doubtful=0, qualifiers="", **extra):
    """Build a deck-labels-shaped JSONL row (nested `labels`)."""
    labels = {
        "period": {"type": ptype, "start": start, "end": end, "source": psource},
        "basis": {"value": basis, "source": bsource},
        "scope": {"value": scope, "name": scope_name, "source": ssource},
        "nature": {"value": nature, "source": nsource},
        "scale": {"value": scale if scale is not None else (unit or None),
                  "source": sscale if sscale is not None else ("row" if unit else None)},
    }
    row = {
        "sha": sha, "page": page, "heading": heading, "metric": metric, "amount": str(amount),
        "unit": unit, "currency": currency, "basis": basis or "", "period": "", "qualifiers": qualifiers,
        "symbol": "20MICRONS", "company": "20 Microns Limited", "filed": "2025-05-01T10:00:00",
        "read_source": read_source, "labels": labels, "is_doubtful": is_doubtful,
    }
    if not_a_fact is not None:
        row["not_a_fact"] = not_a_fact
    row.update(extra)
    return row


def make_deck(sha, *, isin=ISIN_A, filed="2025-05-01", header="Results presentation",
              company="20 Microns Limited", symbol="20MICRONS", **extra):
    d = {"sha256": sha, "isin": isin, "company_name": company, "symbol": symbol,
         "filed_date": filed, "deck_header": header}
    d.update(extra)
    return d


def two_decks(db, rows_a, rows_b, *, filed_a="2025-01-15", filed_b="2025-04-20",
              sha_a=SHA["a"], sha_b=SHA["b"], pages=None, **kw):
    """Ingest rows_a/rows_b into two decks; defaults to Q3FY25 and Q4FY25 revenue values."""
    rows = list(rows_a) + list(rows_b)
    decks = [make_deck(sha_a, filed=filed_a, header="Deck A", **kw.get("deck_a", {})),
             make_deck(sha_b, filed=filed_b, header="Deck B", **kw.get("deck_b", {}))]
    return db.ingest(rows, decks=decks, pages=pages)


# ============================================================================================= store / loader

def test_default_side_db_path_and_production_guard(tmp_path):
    assert "deck_second_order_20261222" in str(store.DEFAULT_DB).replace("\\", "/")
    assert str(store.DEFAULT_DB).replace("\\", "/").endswith("calc_db/second_order.db")
    with pytest.raises(ValueError):
        store.open_store(store.PRODUCTION_DATA_DIR / "equity_intelligence.db")


def test_schema_contains_required_tables_and_columns(db):
    tables = {r["name"] for r in store.query(db.con, "SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"deck", "labeled_fact", "page_text", "page_text_fts", "approved_measure"} <= tables
    deck_cols = {r["name"] for r in store.query(db.con, "PRAGMA table_info(deck)")}
    assert {"sha256", "isin", "company_name", "symbol", "filed_date", "deck_header", "default_period",
            "default_basis", "default_scale", "default_currency", "source_path"} <= deck_cols
    fact_cols = {r["name"] for r in store.query(db.con, "PRAGMA table_info(labeled_fact)")}
    required = {"id", "sha256", "page", "slide_heading", "read_source", "metric_raw", "measure_id",
                "unit_family", "amount_raw", "amount_dec", "unit_raw", "currency_raw", "period_raw",
                "period_type", "period_start", "period_end", "period_base", "period_source", "basis",
                "basis_source", "scope_kind", "scope_name", "scope_source", "nature", "nature_source",
                "is_not_a_fact", "is_doubtful", "qualifiers"}
    assert required <= fact_cols
    page_cols = {r["name"] for r in store.query(db.con, "PRAGMA table_info(page_text)")}
    assert {"sha256", "page", "slide_heading", "read_source", "text"} <= page_cols


def test_nested_labels_adapter_symbol_resolution_defaults_and_page_fts(db, tmp_path):
    csv_path = tmp_path / "companies.csv"
    csv_path.write_text("isin,nse_symbol,bse_code,company_name,sector,industry\n"
                        f"{ISIN_A},20MICRONS,533022,20 Microns Limited,Chemicals,Chemicals\n", encoding="utf-8")
    resolver = store.ISINResolver(csv_path=csv_path)
    row = make_row(SHA["a"], 7, "Revenue", "1,23,456.5", unit="Rs lakh", ptype="year", start="2024-04-01",
                   end="2025-03-31", psource="table heading", basis="consolidated",
                   bsource="table heading", scope="geography", scope_name="India", ssource="column",
                   nature="actual", nsource="none said", scale="Rs lakh", sscale="row")
    row["filed"] = "2024-05-22T18:05:00"
    deck = {"sha256": SHA["a"], "symbol": "20MICRONS", "company_name": "20 Microns Limited",
            "context": {"reporting_period": {"type": "quarter", "start": "2024-01-01", "end": "2024-03-31"},
                        "default_basis": {"value": "consolidated", "slide": 2},
                        "default_scale": {"value": "lakh", "slide": 3}},
            "deck_header": "Investor Presentation Q4FY24"}
    pages = [{"sha256": SHA["a"], "page": 7, "slide_heading": "Financials",
              "read_source": "reader", "text": "India geography revenue grew sharply in the highway business"}]
    counts = db.ingest([row], decks=[deck], pages=pages, resolver=resolver)
    assert counts["decks"] == 1 and counts["facts"] == 1 and counts["pages"] == 1
    d = store.query(db.con, "SELECT * FROM deck")[0]
    assert d["isin"] == ISIN_A and d["filed_date"] == "2024-05-22T18:05:00"
    assert d["deck_header"] == "Investor Presentation Q4FY24"
    assert d["default_period"] == "Q4FY24" and d["default_basis"] == "consolidated"
    assert d["default_scale"] == "lakh" and d["default_currency"] == "INR"
    f = store.query(db.con, "SELECT * FROM labeled_fact")[0]
    assert f["period_type"] == "year" and f["period_start"] == "2024-04-01" and f["period_end"] == "2025-03-31"
    assert f["period_source"] == "table heading"
    assert f["basis"] == "consolidated" and f["basis_source"] == "table heading"
    assert f["scope_kind"] == "geography" and f["scope_name"] == "india"
    assert f["nature"] == "actual" and f["nature_source"] == "none said"
    assert f["amount_dec"] == "123456.5" and f["unit_raw"] == "Rs lakh"
    assert f["measure_id"] == "revenue.value" and f["measure_match"] == "same" and f["measure_allowed"] == 1
    assert f["metric_raw"] == "Revenue"
    hits = store.search_page_text(db.con, [SHA["a"]], "highway business", limit=3)
    assert hits and hits[0]["page"] == 7 and "highway" in hits[0]["snippet"].lower()


def test_flat_dict_rows_accepted_deck_dedup_and_replace(db):
    flat = {
        "sha256": SHA["a"], "page": 3, "slide_heading": "Results", "read_source": "reader",
        "metric_raw": "Revenue", "amount_raw": "100", "unit_raw": "Rs crore", "currency_raw": "INR",
        "period_raw": "FY25", "period_type": "year", "period_start": "2024-04-01", "period_end": "2025-03-31",
        "period_source": "slide heading", "basis": "consolidated", "basis_source": "slide heading",
        "scope_kind": "company", "scope_name": "", "scope_source": "metric", "nature": "actual",
        "nature_source": "row", "qualifiers": "",
    }
    decks = [make_deck(SHA["a"], filed="2025-05-01")]
    db.ingest([flat], decks=decks)
    assert store.stats(db.con)["decks"] == 1 and store.stats(db.con)["facts"] == 1
    # Re-ingesting the same deck replaces its facts (sha256 dedup) instead of duplicating.
    flat2 = {**flat, "amount_raw": "150"}
    db.ingest([flat2], decks=decks)
    assert store.stats(db.con)["decks"] == 1 and store.stats(db.con)["facts"] == 1
    assert store.query(db.con, "SELECT amount_dec FROM labeled_fact")[0]["amount_dec"] == "150"
    assert store.query(db.con, "SELECT page, period_end FROM labeled_fact")[0] == {"page": 3, "period_end": "2025-03-31"}


def test_not_a_fact_and_doubtful_flags(db):
    rows = [
        make_row(SHA["a"], 1, "Page number", 7),
        make_row(SHA["a"], 2, "Revenue", "100", not_a_fact="no figure"),
        make_row(SHA["a"], 3, "Revenue", "999", is_doubtful=1),
        make_row(SHA["a"], 4, "Revenue", "50"),
    ]
    db.ingest(rows, decks=[make_deck(SHA["a"])])
    facts = store.query(db.con, "SELECT page, is_not_a_fact, is_doubtful, not_a_fact_reason FROM labeled_fact ORDER BY page")
    assert facts[0]["is_not_a_fact"] == 1 and facts[0]["not_a_fact_reason"]
    assert facts[1]["is_not_a_fact"] == 1 and facts[1]["not_a_fact_reason"] == "no figure"
    assert facts[2]["is_doubtful"] == 1
    assert facts[3]["is_not_a_fact"] == 0 and facts[3]["is_doubtful"] == 0
    stats = store.stats(db.con)
    assert stats["facts_not_a_fact"] == 2 and stats["facts_doubtful"] == 1 and stats["facts_usable"] == 1


def test_real_labeled_sample_adapter_readonly(tmp_path):
    if not SAMPLE_JSONL.exists():
        pytest.skip("real labelled sample not present")
    rows = []
    with SAMPLE_JSONL.open(encoding="utf-8") as handle:
        for line in itertools.islice(handle, 300):
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    if not rows:
        pytest.skip("real labelled sample unreadable")
    con = store.open_store(tmp_path / "sample_side.db")
    try:
        # Use the real approved list path (read-only) used in production.
        counts = store.ingest_rows(con, rows, source_path=str(SAMPLE_JSONL),
                                   approved_path=measures.DEFAULT_APPROVED_CSV
                                   if measures.DEFAULT_APPROVED_CSV.exists() else None)
        assert counts["facts"] == len(rows)
        shipped_nf = sum(1 for r in rows if str(r.get("not_a_fact") or "").strip())
        assert counts["not_a_fact"] == shipped_nf
        decks = {r["sha256"]: r for r in store.query(con, "SELECT * FROM deck")}
        assert decks
        first_sha = rows[0]["sha"]
        assert first_sha in decks and decks[first_sha]["symbol"] == rows[0].get("symbol")
        assert decks[first_sha]["filed_date"] == store.normalize_timestamp(rows[0].get("filed"))
        if rows[0].get("company"):
            assert decks[first_sha]["company_name"] == rows[0]["company"]
        facts = store.query(con, "SELECT * FROM labeled_fact")
        assert len(facts) == len(rows)
        # Check label-source fidelity on every ingested row.
        by_page = {}
        for r, f in zip(rows, facts):
            labels = r.get("labels") or {}
            if (labels.get("period") or {}).get("source") == "deck_default":
                assert f["period_type"] is None and f["period_source"] == "deck_default"
            else:
                api = labels.get("period") or {}
                assert f["period_type"] == api.get("type")
                assert f["period_end"] == api.get("end")
            if (labels.get("basis") or {}).get("source") == "deck_default":
                assert f["basis"] is None and f["basis_source"] == "deck_default"
            else:
                assert f["basis"] == (labels.get("basis") or {}).get("value")
            assert f["scope_kind"] == store.normalize_scope_kind((labels.get("scope") or {}).get("value"))
            assert f["nature"] == (labels.get("nature") or {}).get("value")
            if (labels.get("scale") or {}).get("source") == "deck_default":
                assert f["scale_value"] is None and f["scale_source"] == "deck_default"
        # Any sample fact with a valid approved same measure is marked allowed for calculation.
        assert any(f["measure_match"] == "same" and f["measure_allowed"] == 1 for f in facts)
    finally:
        con.close()


def test_ans2_smoke_readonly(tmp_path):
    if not ANS2_DB.exists():
        pytest.skip("trial ans2.db not present")
    con = store.open_store(tmp_path / "ans2_side.db")
    try:
        counts = store.ingest_ans2(con, ANS2_DB, max_facts=40, max_pages=40)
        assert counts["facts"] > 0 and counts["pages"] > 0 and counts["decks"] >= 1
        stats = store.stats(con)
        assert stats["facts"] > 0 and stats["pages"] > 0
        # page_text_fts stays in step with page_text
        fts_count = con.execute("SELECT COUNT(*) FROM page_text_fts").fetchone()[0]
        assert fts_count == stats["pages"]
        # raw rows with missing labels are never allowed to align silently
        f = store.query(con, "SELECT measure_id, period_type, scope_kind, nature FROM labeled_fact LIMIT 1")[0]
        assert f["period_type"] is None and f["scope_kind"] is None and f["nature"] is None
    finally:
        con.close()


# ============================================================================================= units / periods

def test_inr_scale_conversions_to_crore():
    cases = [
        ("1,00,00,000", "Rs", "1"), ("10000", "Rs thousand", "1"), ("100", "Rs Lakh", "1"),
        ("10", "Rs mn", "1"), ("1", "Rs Crore", "1"), ("0.01", "Rs bn", "1"),
        ("5", "INR Cr", "5"), ("2", "crore", "2"), ("1000", "Rs", "0.0001"),
    ]
    for amt, unit_text, expected in cases:
        got = units.normalize_value(units.parse_decimal(amt), unit_text, "money", currency_hint="INR")
        assert got["unit"] == "INR Cr" and got["unit_family"] == "money"
        assert got["value"] == Decimal(expected), (amt, unit_text, got)


def test_percent_bps_ratio_and_currency_conversions():
    assert units.normalize_value(Decimal("180"), "bps", "percent")["value"] == Decimal("1.80")
    assert units.normalize_value(Decimal("18"), "%", "bps")["value"] == Decimal("1800")
    assert units.normalize_value(Decimal("18"), "%", "percent")["unit"] == "%"
    assert units.normalize_value(Decimal("18"), "%", "ratio")["value"] == Decimal("0.18")
    assert units.normalize_value(Decimal("180"), "bps", "ratio")["value"] == Decimal("0.0180")
    assert units.normalize_value(Decimal("12"), "times", "ratio")["unit"] == "x"
    assert units.normalize_value(Decimal("18"), "%", None)["unit_family"] == "percent"
    assert units.normalize_value(Decimal("180"), "bps", None)["unit_family"] == "bps"


def test_physical_si_units_and_per_unit_units():
    def n(amount, unit_text, family=None):
        return units.normalize_value(Decimal(amount), unit_text, family)

    assert (n("5000", "MT")["value"], n("5000", "MT")["unit"]) == (Decimal("5000"), "MT")
    assert n("5000", "KT")["value"] == Decimal("5000000")
    assert n("5000", "MMT")["value"] == Decimal("5000000000")
    assert n("5", "million tonnes")["value"] == Decimal("5000000")
    assert n("2", "MW", "capacity")["unit"] == "MW"
    assert n("2", "GW", "capacity")["value"] == Decimal("2000")
    assert n("1000", "kW")["value"] == Decimal("1")
    assert n("1", "GWh")["value"] == Decimal("1000") and n("1", "GWh")["unit"] == "MWh"
    assert n("1", "sq ft")["value"] == Decimal("0.09290304")
    assert n("1", "hectares")["value"] == Decimal("10000")
    assert n("1", "km")["value"] == Decimal("1000")
    assert n("1", "KL")["unit"] == "litres" and n("1", "KL")["value"] == Decimal("1000")
    assert n("5000", "Rs/MT")["unit"] == "INR Cr per MT"
    assert n("5000", "Rs per kg")["value"] == Decimal("0.5")
    assert n("2", "Rs crore per MT")["value"] == Decimal("2")
    assert n("100", "nos")["unit"] == "count"
    assert n("5", "plots", "count")["value"] == Decimal("5")
    assert n("5", "years")["unit"] == "years"
    assert n("12", "months")["value"] == Decimal("1")
    with pytest.raises(units.UnitError) as exc:
        n("5", "MT", "area")
    assert exc.value.code == "unit_family_mismatch"
    with pytest.raises(units.UnitError):
        n("5", "crore", None)  # currency hint absent
    assert n("5", "Rs crore", None)["unit"] == "INR Cr"


def test_currency_conversion_requires_explicit_rate():
    assert units.convert_money(Decimal("10"), "USD", "INR", {"USD/INR": "83"}) == Decimal("83")
    assert units.convert_money(Decimal("10"), "USD", "INR", {"USD/INR": "83"}) == Decimal("83.0")
    assert units.convert_money(Decimal("10"), "USD", "INR", None) is None
    assert units.convert_money(Decimal("830"), "INR", "USD", {"USD/INR": "83"}).quantize(Decimal("0.0001")) == Decimal("100.0000")
    parsed = units.parse_fx_rates({"USD/INR": "83"})
    assert parsed == {("USD", "INR"): Decimal("83")}
    assert units.canonical_money_unit("INR") == "INR Cr" and units.canonical_money_unit("USD") == "USD mn"
    with pytest.raises(ValueError):
        units.parse_fx_rates({"USD/INR": "-1"})


def test_decimal_parsing_exactness():
    assert units.parse_decimal("1,23,456.78") == Decimal("123456.78")
    assert units.parse_decimal("(1,234)") == Decimal("-1234")
    assert units.parse_decimal("₹ 1,234 Cr") == Decimal("1234")
    assert units.parse_decimal("1,234.5%") == Decimal("1234.5")
    assert units.parse_decimal("18%") == Decimal("18")
    assert units.parse_decimal("12-14") is None
    assert units.parse_decimal("n/a") is None
    assert units.parse_decimal(None) is None


def test_indian_fy_period_spec_and_labels():
    cases = {
        "Q1FY25": ("quarter", "2024-04-01", "2024-06-30", "Q1FY25"),
        "Q2 FY2025": ("quarter", "2024-07-01", "2024-09-30", "Q2FY25"),
        "Q3FY25": ("quarter", "2024-10-01", "2024-12-31", "Q3FY25"),
        "Q4FY25": ("quarter", "2025-01-01", "2025-03-31", "Q4FY25"),
        "H1FY25": ("half", "2024-04-01", "2024-09-30", "H1FY25"),
        "H2FY25": ("half", "2024-10-01", "2025-03-31", "H2FY25"),
        "9MFY25": ("nine_months", "2024-04-01", "2024-12-31", "9MFY25"),
        "FY25": ("year", "2024-04-01", "2025-03-31", "FY25"),
        "FY2024-25": ("year", "2024-04-01", "2025-03-31", "FY25"),
        "point:2024-12-31": ("point", None, "2024-12-31", "as of 2024-12-31"),
        "as of 2024-12-31": ("point", None, "2024-12-31", "as of 2024-12-31"),
    }
    for spec, (ptype, start, end, label) in cases.items():
        got = periods.parse_period_spec(spec)
        assert (got["type"], got["start"], got["end"], got["label"]) == (ptype, start, end, label)
    date_only = periods.parse_period_spec("2024-12-31")
    assert date_only["type"] is None and date_only["end"] == "2024-12-31"
    with pytest.raises(ValueError):
        periods.parse_period_spec("last quarter")
    assert periods.months_between("2024-03-31", "2025-03-31") == 12
    assert periods.months_between("2024-12-31", "2025-03-31") == 3
    assert periods.period_label("year", None, "2024-03-31") == "FY24"
    assert not periods.is_alignable_type("year_label") and not periods.is_alignable_type("span")
    assert periods.is_alignable_type("point")


# ============================================================================================= alignment / PIT / operations

def test_trend_delta_growth_and_cagr_answered(db):
    rows = [
        make_row(SHA["a"], 5, "Revenue", "800", ptype="year", start="2023-04-01", end="2024-03-31"),
        make_row(SHA["b"], 6, "Revenue", "1000", ptype="year", start="2024-04-01", end="2025-03-31"),
    ]
    two_decks(db, [rows[0]], [rows[1]])
    tr = calc.trend(db.con, isin=ISIN_A, measure="Revenue", periods_arg=["FY24", "FY25"],
                    basis="consolidated", scope_kind="company", nature="actual")
    assert tr["status"] == "answered" and tr["value"] == Decimal("1000") and tr["unit"] == "INR Cr"
    assert [s["period"] for s in tr["series"]] == ["FY24", "FY25"]
    assert tr["series"][0]["value"] == Decimal("800") and tr["series"][1]["value"] == Decimal("1000")
    assert tr["changes"][0]["delta"] == Decimal("200") and tr["changes"][0]["growth_pct"] == Decimal("25.00")
    assert len(tr["inputs"]) == 2 and tr["inputs"][0]["deck_sha256"] == SHA["a"]
    headers = {SHA["a"]: "Deck A", SHA["b"]: "Deck B"}
    for inp in tr["inputs"]:
        assert inp["normalized_unit"] == "INR Cr" and inp["scale_factor"] == "1"
        assert inp["label_sources"]["basis"] == "column" and inp["uses_deck_default"] is False
        assert inp["page"] and inp["deck_header"] == headers[inp["deck_sha256"]]
    dl = calc.delta(db.con, isin=ISIN_A, measure="Revenue", periods_arg=["FY24", "FY25"],
                    basis="consolidated", scope_kind="company")
    assert dl["status"] == "answered" and dl["value"] == Decimal("200") and dl["unit"] == "INR Cr"
    gy = calc.growth_yoy(db.con, isin=ISIN_A, measure="Revenue", periods_arg=["FY24", "FY25"],
                         basis="consolidated", scope_kind="company")
    assert gy["status"] == "answered" and gy["value"] == Decimal("25.00") and gy["unit"] == "%"
    cg = calc.cagr(db.con, isin=ISIN_A, measure="Revenue", periods_arg=["FY24", "FY25"],
                   basis="consolidated", scope_kind="company")
    assert cg["status"] == "answered" and abs(cg["value"] - Decimal("25")) < Decimal("0.00001")


def test_growth_gap_checks_and_period_type_conflicts(db):
    rows = [
        make_row(SHA["a"], 1, "Revenue", "100", start="2024-10-01", end="2024-12-31"),
        make_row(SHA["b"], 1, "Revenue", "120", start="2025-01-01", end="2025-03-31"),
        make_row(SHA["a"], 2, "Revenue", "90", start="2024-07-01", end="2024-09-30"),
        make_row(SHA["b"], 2, "Revenue", "900", ptype="nine_months", start="2024-04-01", end="2024-12-31"),
    ]
    two_decks(db, rows[:2], rows[2:])
    qoq = calc.growth_qoq(db.con, isin=ISIN_A, measure="Revenue", periods_arg=["Q3FY25", "Q4FY25"],
                          basis="consolidated", scope_kind="company")
    assert qoq["status"] == "answered" and qoq["value"] == Decimal("20.0")
    yoy_bad = calc.growth_yoy(db.con, isin=ISIN_A, measure="Revenue", periods_arg=["Q3FY25", "Q4FY25"],
                              basis="consolidated", scope_kind="company")
    assert yoy_bad["status"] == "not_comparable" and yoy_bad["reason"] == "period_gap_mismatch"
    qoq_bad = calc.growth_qoq(db.con, isin=ISIN_A, measure="Revenue", periods_arg=["Q2FY25", "Q4FY25"],
                              basis="consolidated", scope_kind="company")
    assert qoq_bad["status"] == "not_comparable" and qoq_bad["reason"] == "period_gap_mismatch"
    type_bad = calc.delta(db.con, isin=ISIN_A, measure="Revenue", periods_arg=["Q3FY25", "9MFY25"],
                          basis="consolidated", scope_kind="company")
    assert type_bad["status"] == "not_comparable" and type_bad["reason"] == "period_type_mismatch"
    assert type_bad["inputs"]


def test_unalignable_year_label_and_span_never_used(db):
    rows = [
        make_row(SHA["a"], 1, "Revenue", "100", ptype="year", start="2023-04-01", end="2024-03-31"),
        make_row(SHA["b"], 1, "Revenue", "120", ptype="year_label", start=None, end=None),
        make_row(SHA["a"], 2, "Revenue", "90", ptype="span", start="2020-04-01", end="2025-03-31"),
    ]
    two_decks(db, rows[:1], rows[1:2])
    r = calc.delta(db.con, isin=ISIN_A, measure="Revenue", periods_arg=["FY24", "FY25"],
                   basis="consolidated", scope_kind="company")
    assert r["status"] != "answered"
    assert r["reason"] in ("period_absent", "period_not_alignable", "period_missing")
    r2 = calc.trend(db.con, isin=ISIN_A, measure="Revenue", periods_arg=None,
                    basis="consolidated", scope_kind="company")
    # span/year_label are never auto-discovered as alignable periods
    assert r2["status"] != "answered"


def test_approved_measure_gating_near_own_unapproved(db):
    rows = [
        make_row(SHA["a"], 1, "Depreciation", "10", start="2024-10-01", end="2024-12-31"),
        make_row(SHA["b"], 1, "Depreciation", "12", start="2025-01-01", end="2025-03-31"),
        make_row(SHA["a"], 2, "Operating Profit", "50", start="2024-10-01", end="2024-12-31"),
        make_row(SHA["b"], 2, "Operating Profit", "60", start="2025-01-01", end="2025-03-31"),
        make_row(SHA["a"], 3, "Cement revenue", "100", start="2024-10-01", end="2024-12-31"),
        make_row(SHA["b"], 3, "Cement revenue", "120", start="2025-01-01", end="2025-03-31"),
        make_row(SHA["a"], 4, "Scrip Code", "533022", start="2024-10-01", end="2024-12-31"),
    ]
    two_decks(db, rows[:4], rows[4:])
    near = calc.delta(db.con, isin=ISIN_A, measure="Depreciation", periods_arg=["Q3FY25", "Q4FY25"],
                      basis="consolidated", scope_kind="company")
    assert near["status"] == "not_comparable" and near["reason"] == "measure_near_not_comparable"
    assert near["inputs"] and near["diagnostics"][0]["measure_match"] == "near"
    own = calc.delta(db.con, isin=ISIN_A, measure="Operating Profit", periods_arg=["Q3FY25", "Q4FY25"],
                     basis="consolidated", scope_kind="company")
    assert own["status"] == "not_comparable" and own["reason"] == "measure_own_not_comparable"
    unapp = calc.delta(db.con, isin=ISIN_A, measure="Cement revenue", periods_arg=["Q3FY25", "Q4FY25"],
                       basis="consolidated", scope_kind="company")
    assert unapp["status"] == "not_comparable" and unapp["reason"] == "measure_unapproved"
    assert unapp["inputs"] and unapp["inputs"][0]["metric"] == "Cement revenue"
    nam = calc.delta(db.con, isin=ISIN_A, measure="Scrip Code", periods_arg=["Q3FY25", "Q4FY25"],
                     basis="consolidated", scope_kind="company")
    assert nam["status"] == "not_comparable" and nam["reason"] in ("not_a_measure", "measure_not_approved_same")
    stored = store.query(db.con, "SELECT metric_raw, measure_match, measure_allowed FROM labeled_fact")
    assert all(r["measure_allowed"] == 0 for r in stored if r["metric_raw"] in ("Depreciation", "Operating Profit", "Cement revenue"))


def test_unmapped_names_align_only_within_same_isin_and_not_across_peers():
    def view(isin, name, family="money"):
        row = {
            "isin": isin, "company_name": "X", "sha256": SHA["a"], "filed_date": "2025-05-01",
            "page": 1, "metric_raw": name, "measure_id": "", "measure_match": "same", "measure_allowed": 1,
            "unit_family": family, "amount_raw": "100", "amount_dec": "100", "unit_raw": "Rs crore",
            "currency_raw": "INR", "period_type": "year", "period_start": "2024-04-01",
            "period_end": "2025-03-31", "period_source": "column", "basis": "consolidated",
            "basis_source": "column", "scope_kind": "company", "scope_name": "", "scope_source": "metric",
            "nature": "actual", "nature_source": "row", "is_not_a_fact": 0, "is_doubtful": 0,
            "deck_header": "D", "default_currency": "INR",
        }
        return align.normalize_fact(row)

    a = view(ISIN_A, "Highway Business Revenue")
    b = view(ISIN_A, "highway business revenue")
    other = view(ISIN_A, "Airport Business Revenue")
    peer = view(ISIN_B, "Highway Business Revenue")
    same = align.check_pair(a, b, entity_mode="same", period_mode="equal")
    assert same["conflicts"] == []
    diff_name = align.check_pair(a, other, entity_mode="same", period_mode="equal")
    assert "measure_mismatch" in diff_name["conflicts"]
    peer_blocked = align.check_pair(a, peer, entity_mode="peer", period_mode="equal")
    assert "unmapped_measure_across_peers" in peer_blocked["conflicts"]
    peer_allowed = align.check_pair(a, peer, entity_mode="peer", period_mode="equal", allow_unmapped_peer=True)
    assert peer_allowed["conflicts"] == []


def test_nature_rules_and_guidance_vs_actual(db):
    # Guidance vs actual success
    rows = [
        make_row(SHA["a"], 1, "Revenue", "1000", ptype="year", start="2024-04-01", end="2025-03-31",
                 nature="guidance", filed="2025-02-01T10:00:00"),
        make_row(SHA["b"], 1, "Revenue", "1150", ptype="year", start="2024-04-01", end="2025-03-31",
                 nature="actual", filed="2025-05-01T10:00:00"),
        make_row(SHA["a"], 2, "EBITDA", "100", ptype="year", start="2023-04-01", end="2024-03-31",
                 nature="actual"),
        make_row(SHA["b"], 2, "EBITDA", "120", ptype="year", start="2024-04-01", end="2025-03-31",
                 nature="adjusted"),
    ]
    two_decks(db, rows[:2], rows[2:], filed_a="2025-02-01", filed_b="2025-05-01")
    r = calc.guidance_vs_actual(db.con, isin=ISIN_A, measure="Revenue", period="FY25",
                                basis="consolidated", scope_kind="company")
    assert r["status"] == "answered" and r["value"] == Decimal("150") and r["unit"] == "INR Cr"
    assert r["beat_miss_pct"] == Decimal("15.00") and r["outcome"] == "beat" and r["variance"] == Decimal("150")
    assert r["sides"]["guidance"]["nature"] == "guidance" and r["sides"]["actual"]["nature"] == "actual"
    assert {i["side"] for i in r["inputs"]} == {"guidance", "actual"}
    assert "actual" in r["formula"] and "guidance" in r["formula"]
    # Trends never mix actual and adjusted.
    mix = calc.trend(db.con, isin=ISIN_A, measure="EBITDA", periods_arg=["FY24", "FY25"],
                     basis="consolidated", scope_kind="company", nature=None)
    # nature=None default in signature is actual, so this is not even requested; use explicit nature=None not needed:
    # invoke with nature="adjusted" should fail because FY24 is actual.
    mix = calc.trend(db.con, isin=ISIN_A, measure="EBITDA", periods_arg=["FY24", "FY25"],
                     basis="consolidated", scope_kind="company", nature="adjusted")
    assert mix["status"] == "not_comparable" and mix["reason"] in ("nature_mismatch", "missing_explicit_nature")


def test_guidance_projection_late_actual_adjusted_and_zero(db):
    # projection is never substituted as company guidance
    rows = [
        make_row(SHA["a"], 1, "Revenue", "100", ptype="quarter", start="2025-01-01", end="2025-03-31",
                 nature="projection", filed="2025-01-15T10:00:00"),
        make_row(SHA["b"], 1, "Revenue", "120", ptype="quarter", start="2025-01-01", end="2025-03-31",
                 nature="actual", filed="2025-04-20T10:00:00"),
    ]
    two_decks(db, rows[:1], rows[1:], filed_a="2025-01-15", filed_b="2025-04-20")
    r = calc.guidance_vs_actual(db.con, isin=ISIN_A, measure="Revenue", period="Q4FY25",
                                basis="consolidated", scope_kind="company")
    assert r["status"] == "not_in_presentations" and r["reason"] == "no_pre_period_guidance"
    assert any("projection" in (x.get("why") or "").lower() for x in r["nearest_support"])

    # guidance filed after period end is not pre-period guidance
    db2 = Harness(db.tmp_path / "d2", db.approved)
    rows2 = [
        make_row(SHA["a"], 1, "Revenue", "100", ptype="quarter", start="2025-01-01", end="2025-03-31",
                 nature="guidance", filed="2025-04-05T10:00:00"),
        make_row(SHA["b"], 1, "Revenue", "120", ptype="quarter", start="2025-01-01", end="2025-03-31",
                 nature="actual", filed="2025-04-20T10:00:00"),
    ]
    two_decks(db2, rows2[:1], rows2[1:], filed_a="2025-04-05", filed_b="2025-04-20")
    r2 = calc.guidance_vs_actual(db2.con, isin=ISIN_A, measure="Revenue", period="Q4FY25",
                                 basis="consolidated", scope_kind="company")
    assert r2["status"] == "not_in_presentations" and r2["reason"] == "no_pre_period_guidance"
    db2.close()

    # adjusted actual only -> nature mismatch
    db3 = Harness(db.tmp_path / "d3", db.approved)
    rows3 = [
        make_row(SHA["a"], 1, "Revenue", "100", ptype="quarter", start="2025-01-01", end="2025-03-31",
                 nature="guidance", filed="2025-01-15T10:00:00"),
        make_row(SHA["b"], 1, "Revenue", "120", ptype="quarter", start="2025-01-01", end="2025-03-31",
                 nature="adjusted", filed="2025-04-20T10:00:00"),
    ]
    two_decks(db3, rows3[:1], rows3[1:], filed_a="2025-01-15", filed_b="2025-04-20")
    r3 = calc.guidance_vs_actual(db3.con, isin=ISIN_A, measure="Revenue", period="Q4FY25",
                                 basis="consolidated", scope_kind="company")
    assert r3["status"] == "not_comparable" and r3["reason"] == "nature_mismatch"
    db3.close()

    # zero guidance: variance still computed, beat/miss % undefined
    db4 = Harness(db.tmp_path / "d4", db.approved)
    rows4 = [
        make_row(SHA["a"], 1, "Revenue", "0", ptype="quarter", start="2025-01-01", end="2025-03-31",
                 nature="guidance", filed="2025-01-15T10:00:00"),
        make_row(SHA["b"], 1, "Revenue", "120", ptype="quarter", start="2025-01-01", end="2025-03-31",
                 nature="actual", filed="2025-04-20T10:00:00"),
    ]
    two_decks(db4, rows4[:1], rows4[1:], filed_a="2025-01-15", filed_b="2025-04-20")
    r4 = calc.guidance_vs_actual(db4.con, isin=ISIN_A, measure="Revenue", period="Q4FY25",
                                 basis="consolidated", scope_kind="company")
    assert r4["status"] == "answered" and r4["value"] == Decimal("120") and r4["beat_miss_pct"] is None
    assert any("undefined_math" in w for w in r4["warnings"]) and r4["outcome"] == "beat"
    db4.close()


def test_basis_rules_and_deck_default_ignored_everywhere(tmp_path, approved_csv):
    def run_db(name, row_kwargs_a, row_kwargs_b, *, query_kwargs=None):
        h = Harness(tmp_path / name, approved_csv)
        rows = [
            make_row(SHA["a"], 1, "Revenue", "100", start="2024-10-01", end="2024-12-31", **row_kwargs_a),
            make_row(SHA["b"], 1, "Revenue", "120", start="2025-01-01", end="2025-03-31", **row_kwargs_b),
        ]
        two_decks(h, rows[:1], rows[1:])
        q = {"isin": ISIN_A, "measure": "Revenue", "periods_arg": ["Q3FY25", "Q4FY25"],
             "basis": "consolidated", "scope_kind": "company", "nature": "actual"}
        if query_kwargs:
            q.update(query_kwargs)
        res = calc.trend(h.con, **q)
        h.close()
        return res

    ok = run_db("ok", {}, {})
    assert ok["status"] == "answered" and ok["uses_deck_default"] is False
    mismatch = run_db("mismatch", {"basis": "consolidated"}, {"basis": "standalone"},
                      query_kwargs={"basis": None})
    assert mismatch["status"] == "not_comparable" and mismatch["reason"] == "basis_mismatch"
    assert len(mismatch["inputs"]) == 2 and all(i["page"] and i["deck_header"] for i in mismatch["inputs"])
    missing = run_db("missing", {"basis": None, "bsource": None}, {"basis": None, "bsource": None},
                     query_kwargs={"basis": None})
    assert missing["status"] == "not_comparable" and missing["reason"] == "basis_missing"
    # deck_default basis ignored, even when both are deck_default with the same value
    for name, kwargs in (
        ("dd_basis", {"bsource": "deck_default"}),
        ("dd_period", {"psource": "deck_default"}),
        ("dd_scale", {"unit": "", "currency": "", "scale": "crore", "sscale": "deck_default"}),
    ):
        r = run_db(name, kwargs, kwargs)
        assert r["status"] == "not_comparable", (name, r["status"], r["reason"])
        assert r["reason"] in ("missing_explicit_basis", "missing_explicit_period", "missing_explicit_scale")
        assert r["status"] != "answered_with_deck_default" and r["uses_deck_default"] is False
        assert any(d["code"] == "deck_default_ignored" for d in r["diagnostics"]), (name, r["diagnostics"])
        assert any("deck_default_ignored" in w for w in r["warnings"])
        assert r["inputs"], name
    # explicit basis vs deck_default basis with the same printed value: still not comparable
    mixed = run_db("mixed", {}, {"bsource": "deck_default"})
    assert mixed["status"] == "not_comparable" and mixed["reason"] == "missing_explicit_basis"
    assert any(d["code"] == "deck_default_ignored" and d["field"] == "basis" for d in mixed["diagnostics"])


def test_scope_rules_in_alignment(db):
    rows = [
        make_row(SHA["a"], 1, "Revenue", "100", start="2024-10-01", end="2024-12-31",
                 scope="segment", scope_name="Highway Business"),
        make_row(SHA["b"], 1, "Revenue", "120", start="2025-01-01", end="2025-03-31",
                 scope="segment", scope_name="highway business"),
        make_row(SHA["a"], 2, "Revenue", "50", start="2024-10-01", end="2024-12-31", scope="company"),
        make_row(SHA["b"], 2, "Revenue", "60", start="2025-01-01", end="2025-03-31", scope="company"),
        make_row(SHA["a"], 3, "Revenue", "10", start="2024-10-01", end="2024-12-31",
                 scope="geography", scope_name="India"),
        make_row(SHA["b"], 3, "Revenue", "12", start="2025-01-01", end="2025-03-31",
                 scope="geography", scope_name="India"),
    ]
    two_decks(db, rows[:3], rows[3:])
    seg = calc.delta(db.con, isin=ISIN_A, measure="Revenue", periods_arg=["Q3FY25", "Q4FY25"],
                     basis="consolidated", scope_kind="segment", scope_name="Highway Business")
    assert seg["status"] == "answered" and seg["value"] == Decimal("20")
    comp = calc.delta(db.con, isin=ISIN_A, measure="Revenue", periods_arg=["Q3FY25", "Q4FY25"],
                      basis="consolidated", scope_kind="company")
    assert comp["status"] == "answered" and comp["value"] == Decimal("10")
    geo = calc.delta(db.con, isin=ISIN_A, measure="Revenue", periods_arg=["Q3FY25", "Q4FY25"],
                     basis="consolidated", scope_kind="geo", scope_name="India")
    assert geo["status"] == "answered" and geo["value"] == Decimal("2")
    wrong = calc.delta(db.con, isin=ISIN_A, measure="Revenue", periods_arg=["Q3FY25", "Q4FY25"],
                       basis="consolidated", scope_kind="segment", scope_name="Airport Business")
    assert wrong["status"] == "not_comparable" and wrong["reason"] == "scope_mismatch"


def test_unit_conversions_in_calculations_and_currency_mismatch(db):
    rows = [
        make_row(SHA["a"], 1, "Revenue", "1000", unit="Rs Lakh", currency="INR",
                 start="2024-10-01", end="2024-12-31"),          # 10 Cr
        make_row(SHA["b"], 1, "Revenue", "150", unit="Rs mn", currency="INR",
                 start="2025-01-01", end="2025-03-31"),           # 15 Cr
        make_row(SHA["a"], 2, "EBITDA Margin", "18", unit="%", currency="",
                 start="2024-10-01", end="2024-12-31"),
        make_row(SHA["b"], 2, "EBITDA Margin", "2000", unit="bps", currency="",
                 start="2025-01-01", end="2025-03-31"),          # 20%
        make_row(SHA["a"], 3, "Installed Capacity", "2", unit="GW", currency="",
                 start="2024-10-01", end="2024-12-31"),
        make_row(SHA["b"], 3, "Installed Capacity", "1500", unit="MW", currency="",
                 start="2025-01-01", end="2025-03-31"),
    ]
    two_decks(db, rows[:3], rows[3:])
    dl = calc.delta(db.con, isin=ISIN_A, measure="Revenue", periods_arg=["Q3FY25", "Q4FY25"],
                    basis="consolidated", scope_kind="company")
    assert dl["status"] == "answered" and dl["value"] == Decimal("5") and dl["unit"] == "INR Cr"
    assert Decimal(dl["inputs"][0]["normalized_value"]) == Decimal("10") and Decimal(dl["inputs"][0]["scale_factor"]) == Decimal("0.01")
    assert Decimal(dl["inputs"][1]["normalized_value"]) == Decimal("15") and Decimal(dl["inputs"][1]["scale_factor"]) == Decimal("0.1")
    margin_delta = calc.delta(db.con, isin=ISIN_A, measure="EBITDA Margin", periods_arg=["Q3FY25", "Q4FY25"],
                              basis="consolidated", scope_kind="company")
    assert margin_delta["status"] == "answered" and margin_delta["value"] == Decimal("2.0")
    assert margin_delta["unit"] == "pp" and "percent_measure_change_in_pp" in margin_delta["warnings"]
    margin_qoq = calc.growth_qoq(db.con, isin=ISIN_A, measure="EBITDA Margin", periods_arg=["Q3FY25", "Q4FY25"],
                                 basis="consolidated", scope_kind="company")
    assert margin_qoq["status"] == "answered" and margin_qoq["value"] == Decimal("2.0") and margin_qoq["unit"] == "pp"
    cap_delta = calc.delta(db.con, isin=ISIN_A, measure="Installed Capacity", periods_arg=["Q3FY25", "Q4FY25"],
                           basis="consolidated", scope_kind="company")
    assert cap_delta["status"] == "answered" and cap_delta["unit"] == "MW"
    assert cap_delta["inputs"][0]["normalized_value"] == "2000" and cap_delta["inputs"][1]["normalized_value"] == "1500"
    assert cap_delta["value"] == Decimal("-500")

    # Currency mismatch without FX rate and with explicit FX rate
    h = Harness(db.tmp_path / "fx", db.approved)
    rows_fx = [
        make_row(SHA["a"], 1, "Revenue", "100", unit="Rs crore", currency="INR",
                 start="2024-10-01", end="2024-12-31"),
        make_row(SHA["b"], 1, "Revenue", "10", unit="USD mn", currency="USD",
                 start="2025-01-01", end="2025-03-31"),
    ]
    two_decks(h, rows_fx[:1], rows_fx[1:])
    bad = calc.delta(h.con, isin=ISIN_A, measure="Revenue", periods_arg=["Q3FY25", "Q4FY25"],
                     basis="consolidated", scope_kind="company")
    assert bad["status"] == "not_comparable" and bad["reason"] == "currency_mismatch"
    assert len(bad["inputs"]) == 2 and bad["inputs"][1]["currency"] == "USD"
    ok = calc.delta(h.con, isin=ISIN_A, measure="Revenue", periods_arg=["Q3FY25", "Q4FY25"],
                    basis="consolidated", scope_kind="company", fx_rates={"USD/INR": "83"})
    assert ok["status"] == "answered"
    # 100 Cr (Q3) vs 10 USD mn = 10*1e6*83/1e7 = 83 Cr (Q4) -> delta -17 Cr
    assert ok["value"] == Decimal("-17") and ok["unit"] == "INR Cr"
    assert any("fx_converted" in w for w in ok["warnings"])
    converted = [i for i in ok["inputs"] if i["currency"] == "INR"]
    assert any(i.get("fx") and i["fx"]["from_currency"] == "USD" for i in converted)
    h.close()


def test_restatement_pit_as_of_and_filed_date_missing(tmp_path, approved_csv):
    h = Harness(tmp_path / "pit", approved_csv)
    rows = [
        make_row(SHA["a"], 4, "Revenue", "1000", ptype="year", start="2022-04-01", end="2023-03-31"),
        make_row(SHA["b"], 5, "Revenue", "1010", ptype="year", start="2022-04-01", end="2023-03-31"),
        make_row(SHA["b"], 6, "Revenue", "1200", ptype="year", start="2023-04-01", end="2024-03-31"),
        make_row(SHA["c"], 7, "Revenue", "1300", ptype="year", start="2023-04-01", end="2024-03-31"),
    ]
    decks = [
        make_deck(SHA["a"], filed="2023-05-01", header="FY23 original"),
        make_deck(SHA["b"], filed="2024-05-01", header="FY24 with FY23 restated"),
        make_deck(SHA["c"], filed="2025-05-01", header="FY25 with FY24 restated"),
    ]
    h.ingest(rows, decks=decks)
    # As of 2024-06-01: FY23 picks deck B (1010, restatement of deck A's 1000), FY24 picks deck B (1200).
    r = calc.delta(h.con, isin=ISIN_A, measure="Revenue", periods_arg=["FY23", "FY24"],
                   basis="consolidated", scope_kind="company", as_of="2024-06-01")
    assert r["status"] == "answered" and r["value"] == Decimal("190")
    assert len(r["restatements"]) == 1
    rest = r["restatements"][0]
    assert rest["type"] == "restatement" and rest["old_value"] == Decimal("1000") and rest["new_value"] == Decimal("1010")
    assert rest["old_deck_sha256"] == SHA["a"] and rest["new_deck_sha256"] == SHA["b"]
    assert rest["old_page"] == 4 and rest["new_page"] == 5
    assert rest["diff_pct"] == Decimal("1.0")
    assert any("restatement:" in w for w in r["warnings"])
    assert r["inputs"][0]["deck_sha256"] == SHA["b"] and r["inputs"][1]["deck_sha256"] == SHA["b"]
    # As of 2025-06-01: FY24 picks deck C (1300, restatement vs deck B 1200), FY23 still deck B.
    r2 = calc.delta(h.con, isin=ISIN_A, measure="Revenue", periods_arg=["FY23", "FY24"],
                    basis="consolidated", scope_kind="company", as_of="2025-06-01")
    assert r2["status"] == "answered" and r2["value"] == Decimal("290")
    assert any(x["new_value"] == Decimal("1300") and x["old_value"] == Decimal("1200") for x in r2["restatements"])
    # As of 2023-06-01 only one deck is filed -> not_in_presentations (fewer than two decks).
    r3 = calc.delta(h.con, isin=ISIN_A, measure="Revenue", periods_arg=["FY23", "FY24"],
                    basis="consolidated", scope_kind="company", as_of="2023-06-01")
    assert r3["status"] == "not_in_presentations"
    assert all(d["filed_date"] <= "2023-06-01" for d in r3["searched_decks"])
    h.close()

    # <=0.5% difference is not a restatement
    h2 = Harness(tmp_path / "tol", approved_csv)
    h2.ingest([
        make_row(SHA["a"], 1, "Revenue", "1000", ptype="year", start="2023-04-01", end="2024-03-31"),
        make_row(SHA["b"], 2, "Revenue", "1004", ptype="year", start="2023-04-01", end="2024-03-31"),
        make_row(SHA["b"], 3, "Revenue", "1100", ptype="year", start="2024-04-01", end="2025-03-31"),
    ], decks=[make_deck(SHA["a"], filed="2024-05-01"), make_deck(SHA["b"], filed="2025-05-01")])
    r = calc.delta(h2.con, isin=ISIN_A, measure="Revenue", periods_arg=["FY24", "FY25"],
                   basis="consolidated", scope_kind="company")
    assert r["status"] == "answered" and r["value"] == Decimal("96")
    assert r["restatements"] == []
    h2.close()

    # Missing filed date cannot be PIT ordered -> not_comparable filed_date_missing
    h3 = Harness(tmp_path / "nodate", approved_csv)
    h3.ingest([
        make_row(SHA["a"], 1, "Revenue", "100", start="2024-10-01", end="2024-12-31"),
        make_row(SHA["b"], 1, "Revenue", "120", start="2025-01-01", end="2025-03-31", filed=""),
    ], decks=[make_deck(SHA["a"], filed="2025-01-15"), make_deck(SHA["b"], filed=None)])
    r = calc.delta(h3.con, isin=ISIN_A, measure="Revenue", periods_arg=["Q3FY25", "Q4FY25"],
                   basis="consolidated", scope_kind="company")
    assert r["status"] == "not_comparable" and r["reason"] == "filed_date_missing"
    h3.close()


def test_quality_gates_not_a_fact_and_doubtful_end_to_end(tmp_path, approved_csv):
    h = Harness(tmp_path / "q", approved_csv)
    h.ingest([
        make_row(SHA["a"], 1, "Revenue", "100", start="2024-10-01", end="2024-12-31"),
        make_row(SHA["b"], 1, "Revenue", "999", start="2024-10-01", end="2024-12-31", not_a_fact="page furniture"),
        make_row(SHA["a"], 2, "Revenue", "100", start="2025-01-01", end="2025-03-31"),
        make_row(SHA["b"], 2, "Revenue", "120", start="2025-01-01", end="2025-03-31"),
    ], decks=[make_deck(SHA["a"], filed="2025-01-15"), make_deck(SHA["b"], filed="2025-04-20")])
    r = calc.delta(h.con, isin=ISIN_A, measure="Revenue", periods_arg=["Q3FY25", "Q4FY25"],
                   basis="consolidated", scope_kind="company")
    assert r["status"] == "answered" and r["value"] == Decimal("20")
    assert r["inputs"][0]["deck_sha256"] == SHA["a"] and r["inputs"][1]["deck_sha256"] == SHA["b"]
    h.close()

    # Only a doubtful scan figure -> not_comparable with its provenance
    h2 = Harness(tmp_path / "q2", approved_csv)
    h2.ingest([
        make_row(SHA["a"], 1, "Revenue", "100", start="2024-10-01", end="2024-12-31", is_doubtful=1),
        make_row(SHA["b"], 1, "Revenue", "120", start="2025-01-01", end="2025-03-31"),
    ], decks=[make_deck(SHA["a"], filed="2025-01-15"), make_deck(SHA["b"], filed="2025-04-20")])
    r = calc.delta(h2.con, isin=ISIN_A, measure="Revenue", periods_arg=["Q3FY25", "Q4FY25"],
                   basis="consolidated", scope_kind="company")
    assert r["status"] == "not_comparable" and r["reason"] == "doubtful_scan_figure"
    assert r["inputs"] and r["inputs"][0]["is_doubtful"] is True
    h2.close()


def test_zero_denominator_and_cagr_undefined(tmp_path, approved_csv):
    h = Harness(tmp_path / "z", approved_csv)
    h.ingest([
        make_row(SHA["a"], 1, "Revenue", "0", ptype="year", start="2023-04-01", end="2024-03-31"),
        make_row(SHA["b"], 1, "Revenue", "100", ptype="year", start="2024-04-01", end="2025-03-31"),
        make_row(SHA["a"], 2, "PAT", "-50", ptype="year", start="2023-04-01", end="2024-03-31"),
        make_row(SHA["b"], 2, "PAT", "60", ptype="year", start="2024-04-01", end="2025-03-31"),
        make_row(SHA["a"], 3, "EBITDA", "10", ptype="year", start="2022-04-01", end="2023-03-31"),
        make_row(SHA["b"], 3, "EBITDA", "40", ptype="year", start="2024-04-01", end="2025-03-31"),
        make_row(SHA["a"], 4, "Net Profit", "200", start="2024-10-01", end="2024-12-31"),
        make_row(SHA["b"], 4, "Net Profit", "0", start="2025-01-01", end="2025-03-31"),
    ], decks=[make_deck(SHA["a"], filed="2025-01-15"), make_deck(SHA["b"], filed="2025-04-20")])
    zero = calc.growth_yoy(h.con, isin=ISIN_A, measure="Revenue", periods_arg=["FY24", "FY25"],
                           basis="consolidated", scope_kind="company")
    assert zero["status"] == "not_comparable" and zero["reason"] == "zero_denominator"
    assert len(zero["inputs"]) == 2 and "undefined" in zero["formula"] or zero["formula"]
    neg_cagr = calc.cagr(h.con, isin=ISIN_A, measure="PAT", periods_arg=["FY24", "FY25"],
                         basis="consolidated", scope_kind="company")
    assert neg_cagr["status"] == "not_comparable" and neg_cagr["reason"] == "undefined_math"
    assert neg_cagr["formula"] and "absolute delta" in neg_cagr["formula"]
    assert any("cagr_undefined" in w for w in neg_cagr["warnings"])
    pos_cagr = calc.cagr(h.con, isin=ISIN_A, measure="EBITDA", periods_arg=["FY23", "FY25"],
                         basis="consolidated", scope_kind="company")
    assert pos_cagr["status"] == "answered" and abs(pos_cagr["value"] - Decimal("100")) < Decimal("0.0001")
    share_zero = calc.derived_share(h.con,
                                    numerator={"isin": ISIN_A, "measure": "Net Profit", "period": "Q3FY25",
                                               "basis": "consolidated", "scope_kind": "company", "nature": "actual"},
                                    denominator={"isin": ISIN_A, "measure": "Net Profit", "period": "Q4FY25",
                                                 "basis": "consolidated", "scope_kind": "company", "nature": "actual"})
    assert share_zero["status"] == "not_comparable" and share_zero["reason"] == "period_end_mismatch"
    ratio_zero = calc.derived_ratio(h.con,
                                    numerator={"isin": ISIN_A, "measure": "EBITDA", "period": "FY25",
                                               "basis": "consolidated", "scope_kind": "company", "nature": "actual"},
                                    denominator={"isin": ISIN_A, "measure": "Net Profit", "period": "Q4FY25",
                                                 "basis": "consolidated", "scope_kind": "company", "nature": "actual"},
                                    allow_different_periods=True)
    assert ratio_zero["status"] == "not_comparable" and ratio_zero["reason"] == "zero_denominator"
    h.close()


def test_not_in_presentations_shapes_and_nearest_support(tmp_path, approved_csv):
    h = Harness(tmp_path / "nf", approved_csv)
    h.ingest([
        make_row(SHA["a"], 1, "EBITDA", "100", ptype="year", start="2024-04-01", end="2025-03-31"),
    ], decks=[make_deck(SHA["a"], filed="2025-05-01", header="Only deck")],
        pages=[
            {"sha256": SHA["a"], "page": 2, "slide_heading": "Outlook", "read_source": "reader",
             "text": "Revenue outlook for the coming year is discussed in this section."},
            {"sha256": SHA["a"], "page": 3, "slide_heading": "Costs", "read_source": "reader",
             "text": "Cost savings programme continues."},
        ])
    r = calc.trend(h.con, isin=ISIN_A, measure="Revenue", periods_arg=["FY24", "FY25"],
                   basis="consolidated", scope_kind="company")
    assert r["status"] == "not_in_presentations" and r["reason"] == "fewer_than_two_decks"
    assert len(r["searched_decks"]) == 1 and {p["page"] for p in r["searched_pages"]} == {1, 2, 3}
    assert r["inputs"] == []
    assert any(x["kind"] == "page_text" and x["why"] and "Revenue" in (x.get("snippet") or "")
               for x in r["nearest_support"])

    # Missing period with same measure in another period -> nearest fact labelled and not substituted
    h.ingest([make_row(SHA["b"], 1, "EBITDA", "120", ptype="year", start="2024-04-01", end="2025-03-31")],
             decks=[make_deck(SHA["b"], filed="2025-05-02", header="Second deck")])
    r2 = calc.delta(h.con, isin=ISIN_A, measure="EBITDA", periods_arg=["FY24", "FY25"],
                    basis="consolidated", scope_kind="company")
    # FY24 is absent; fails closed without substituting
    assert r2["status"] in ("not_in_presentations", "not_comparable")
    assert r2["reason"] in ("period_absent", "fewer_than_two_periods")
    assert "searched_decks" in r2 and "searched_pages" in r2 and "nearest_support" in r2
    if r2["nearest_support"]:
        assert all(x.get("substituted") is False and x.get("why") for x in r2["nearest_support"])
    h.close()


def test_quarter_diff_measures_text_and_failures(db):
    rows_a = [
        make_row(SHA["a"], 5, "Revenue", "1000", heading="Highway Business"),
        make_row(SHA["a"], 5, "EBITDA", "200", heading="Highway Business"),
        make_row(SHA["a"], 6, "Capex", "50", heading="Cash flow"),
    ]
    rows_b = [
        make_row(SHA["b"], 5, "Revenue", "1200", heading="Highway Business",
                 start="2025-01-01", end="2025-03-31"),
        make_row(SHA["b"], 5, "EBITDA", "250", heading="Highway Business",
                 start="2025-01-01", end="2025-03-31"),
        make_row(SHA["b"], 6, "PAT", "80", heading="Cash flow",
                 start="2025-01-01", end="2025-03-31"),
    ]
    pages = [
        {"sha256": SHA["a"], "page": 5, "slide_heading": "Highway Business", "read_source": "reader",
         "text": "Revenue was 1000\nOutlook cautious for the year"},
        {"sha256": SHA["b"], "page": 5, "slide_heading": "Highway Business", "read_source": "reader",
         "text": "Revenue was 1200\nOutlook strong for the year"},
        {"sha256": SHA["a"], "page": 6, "slide_heading": "Cash flow", "read_source": "reader", "text": "Capex spent"},
        {"sha256": SHA["b"], "page": 6, "slide_heading": "Cash flow", "read_source": "reader", "text": "PAT earned"},
    ]
    db.ingest(rows_a + rows_b, decks=[make_deck(SHA["a"], filed="2025-01-15", header="Deck A"),
                                      make_deck(SHA["b"], filed="2025-04-20", header="Deck B")], pages=pages)
    r = calc.quarter_diff(db.con, isin=ISIN_A, deck_a=SHA["a"], deck_b=SHA["b"], measure="Revenue",
                          basis="consolidated", scope_kind="company", nature="actual")
    assert r["status"] == "answered" and r["value"] == Decimal("200") and r["unit"] == "INR Cr"
    item = r["matched"][0]
    assert item["value_a"] == Decimal("1000") and item["value_b"] == Decimal("1200")
    assert item["period_a"] == "Q3FY25" and item["period_b"] == "Q4FY25"
    assert item["growth_pct"] == Decimal("20.00")
    hw = next(d for d in r["text_diffs"] if d["slide_heading"] == "Highway Business")
    assert any("Outlook cautious" in x for x in hw["only_a"])
    assert any("Outlook strong" in x for x in hw["only_b"])
    assert {i["role"] for i in r["inputs"]} == {"deck_a", "deck_b"}
    assert r["inputs"][0]["deck_header"] == "Deck A" and r["inputs"][0]["page"] == 5
    hits = calc.quarter_diff(db.con, isin=ISIN_A, deck_a=SHA["a"], deck_b=SHA["b"], measure="Revenue",
                             basis="consolidated", scope_kind="company", text_query="Outlook")
    assert hits["status"] == "answered" and len(hits["text_hits"]) >= 2
    assert {h["deck"] for h in hits["text_hits"]} == {"a", "b"}
    # All-measures mode: matched Revenue/EBITDA, added PAT, dropped Capex
    allr = calc.quarter_diff(db.con, isin=ISIN_A, basis="consolidated", scope_kind="company", nature="actual")
    assert allr["status"] == "answered"
    matched_names = {m["metric_raw"] for m in allr["matched"]}
    assert {"Revenue", "EBITDA"} <= matched_names
    assert {x["metric_raw"] for x in allr["added"]} == {"PAT"}
    assert {x["metric_raw"] for x in allr["dropped"]} == {"Capex"}
    assert allr["text_diffs"]
    # auto-pair picks the two latest decks
    auto = calc.quarter_diff(db.con, isin=ISIN_A, measure="Revenue", basis="consolidated", scope_kind="company")
    assert auto["status"] == "answered" and auto["deck_a"]["sha256"] == SHA["a"]
    # Basis conflict between decks -> not_comparable with conflicting inputs
    bad = calc.quarter_diff(db.con, isin=ISIN_A, deck_a=SHA["a"], deck_b=SHA["b"], measure="Revenue",
                            scope_kind="company", basis="standalone")
    assert bad["status"] == "not_comparable" and bad["reason"] == "basis_mismatch"
    assert bad["inputs"] and all(i["page"] and i["deck_header"] for i in bad["inputs"])
    hb = Harness(db.tmp_path / "qdiff_basis", db.approved)
    hb.ingest([make_row(SHA["a"], 1, "Revenue", 1000, basis="consolidated"),
               make_row(SHA["b"], 1, "Revenue", 1200, basis="standalone",
                        start="2025-01-01", end="2025-03-31")],
              decks=[make_deck(SHA["a"], filed="2025-01-15", header="Deck A"),
                     make_deck(SHA["b"], filed="2025-04-20", header="Deck B")])
    both = calc.quarter_diff(hb.con, isin=ISIN_A, deck_a=SHA["a"], deck_b=SHA["b"], measure="Revenue",
                             scope_kind="company", basis=None)
    assert both["status"] == "not_comparable" and both["reason"] == "basis_mismatch"
    assert len(both["inputs"]) == 2 and {i["basis"] for i in both["inputs"]} == {"consolidated", "standalone"}
    assert both["inputs"][0]["deck_header"] == "Deck A" and both["inputs"][1]["deck_header"] == "Deck B"
    hb.close()
    # Missing measure in one deck -> not_in_presentations
    miss = calc.quarter_diff(db.con, isin=ISIN_A, deck_a=SHA["a"], deck_b=SHA["b"], measure="Installed Capacity",
                             basis="consolidated", scope_kind="company")
    assert miss["status"] == "not_in_presentations" and miss["reason"] == "measure_absent"
    assert len(miss["searched_decks"]) == 2 and miss["searched_pages"]
    # Same deck / unknown deck / text-only
    same = calc.quarter_diff(db.con, isin=ISIN_A, deck_a=SHA["a"], deck_b=SHA["a"], measure="Revenue",
                             basis="consolidated", scope_kind="company")
    assert same["status"] == "not_comparable" and same["reason"] == "same_deck"
    nf = calc.quarter_diff(db.con, isin=ISIN_A, deck_a="deadbeef", deck_b=SHA["b"], measure="Revenue")
    assert nf["status"] == "not_in_presentations" and nf["reason"] == "deck_not_found"
    # text-only diff (no facts)
    h = Harness(db.tmp_path / "textonly", db.approved)
    h.ingest([], decks=[make_deck(SHA["a"], header="A"), make_deck(SHA["b"], header="B")], pages=[
        {"sha256": SHA["a"], "page": 1, "slide_heading": "Outlook", "read_source": "reader", "text": "We expect higher margins"},
        {"sha256": SHA["b"], "page": 1, "slide_heading": "Outlook", "read_source": "reader", "text": "We expect lower volumes"},
    ])
    to = calc.quarter_diff(h.con, isin=ISIN_A)
    assert to["status"] == "answered" and to["text_diffs"] and to["matched"] == []
    h.close()


def test_peer_compare_and_rank_rules(db):
    rows = [
        make_row(SHA["a"], 5, "Revenue", "1000", ptype="year", start="2024-04-01", end="2025-03-31"),
        make_row(SHA["b"], 6, "Revenue", "800", ptype="year", start="2024-04-01", end="2025-03-31"),
        make_row(SHA["c"], 7, "Revenue", "1200", ptype="year", start="2024-04-01", end="2025-03-31"),
    ]
    db.ingest(rows, decks=[make_deck(SHA["a"], header="A deck"), make_deck(SHA["b"], isin=ISIN_B, header="B deck"),
                           make_deck(SHA["c"], isin=ISIN_C, header="C deck")])
    r = calc.peer_rank(db.con, isins=[ISIN_A, ISIN_B, ISIN_C], measure="Revenue", period="FY25",
                       basis="consolidated", scope_kind="company", nature="actual")
    assert r["status"] == "answered" and r["value"] == Decimal("1200") and r["unit"] == "INR Cr"
    assert [(x["isin"], x["value"], x["rank"]) for x in r["ranking"]] == [
        (ISIN_C, Decimal("1200"), 1), (ISIN_A, Decimal("1000"), 2), (ISIN_B, Decimal("800"), 3)]
    assert r["excluded"] == [] and len(r["inputs"]) == 3
    assert r["top"]["isin"] == ISIN_C
    cmp = calc.peer_compare(db.con, isins=[ISIN_A, ISIN_B, ISIN_C], measure="Revenue", period="FY25",
                            basis="consolidated", scope_kind="company", nature="actual")
    assert cmp["status"] == "answered" and cmp["value"] == {ISIN_C: Decimal("1200"), ISIN_A: Decimal("1000"), ISIN_B: Decimal("800")}
    assert all(i["deck_header"].endswith("deck") for i in cmp["inputs"])

    # Majority profile: standalone peer excluded with reason + inputs
    h = Harness(db.tmp_path / "pmaj", db.approved)
    h.ingest([
        make_row(SHA["a"], 1, "Revenue", "1000", ptype="year", start="2024-04-01", end="2025-03-31"),
        make_row(SHA["b"], 1, "Revenue", "800", ptype="year", start="2024-04-01", end="2025-03-31"),
        make_row(SHA["c"], 1, "Revenue", "600", ptype="year", start="2024-04-01", end="2025-03-31", basis="standalone"),
    ], decks=[make_deck(SHA["a"]), make_deck(SHA["b"], isin=ISIN_B), make_deck(SHA["c"], isin=ISIN_C)])
    maj = calc.peer_rank(h.con, isins=[ISIN_A, ISIN_B, ISIN_C], measure="Revenue", period="FY25",
                         basis=None, scope_kind="company")
    assert maj["status"] == "answered" and len(maj["ranking"]) == 2
    assert len(maj["excluded"]) == 1 and maj["excluded"][0]["isin"] == ISIN_C
    assert maj["excluded"][0]["reason"] == "basis_mismatch" and maj["excluded"][0]["inputs"]
    assert maj["excluded"][0]["inputs"][0]["basis"] == "standalone"
    h.close()

    # All peers conflict on basis -> not_comparable with conflicting inputs
    h = Harness(db.tmp_path / "pconf", db.approved)
    h.ingest([
        make_row(SHA["a"], 1, "Revenue", "1000", ptype="year", start="2024-04-01", end="2025-03-31", basis="consolidated"),
        make_row(SHA["b"], 1, "Revenue", "800", ptype="year", start="2024-04-01", end="2025-03-31", basis="standalone"),
    ], decks=[make_deck(SHA["a"]), make_deck(SHA["b"], isin=ISIN_B)])
    conf = calc.peer_rank(h.con, isins=[ISIN_A, ISIN_B], measure="Revenue", period="FY25",
                          basis=None, scope_kind="company")
    assert conf["status"] == "not_comparable" and conf["reason"] == "basis_mismatch"
    assert len(conf["inputs"]) == 2 and {i["basis"] for i in conf["inputs"]} == {"consolidated", "standalone"}
    # stricter explanation: missing explicit basis via deck_default
    h.ingest([make_row(SHA["b"], 2, "EBITDA", "50", ptype="year", start="2024-04-01", end="2025-03-31", bsource="deck_default")],
             decks=[make_deck(SHA["a"]), make_deck(SHA["b"], isin=ISIN_B)])
    missing = calc.peer_rank(h.con, isins=[ISIN_A, ISIN_B], measure="EBITDA", period="FY25",
                             basis="consolidated", scope_kind="company")
    assert missing["status"] == "not_comparable" and missing["reason"] == "missing_explicit_basis"
    assert any(d["code"] == "deck_default_ignored" for d in missing["diagnostics"])
    h.close()


def test_peer_currency_fx_unit_alignment_and_fy_offset(tmp_path, approved_csv):
    # currency mismatch and FX conversion
    h = Harness(tmp_path / "peerfx", approved_csv)
    h.ingest([
        make_row(SHA["a"], 1, "Revenue", "100", ptype="year", start="2024-04-01", end="2025-03-31", unit="Rs crore", currency="INR"),
        make_row(SHA["b"], 1, "Revenue", "10", ptype="year", start="2024-04-01", end="2025-03-31", unit="USD mn", currency="USD"),
    ], decks=[make_deck(SHA["a"]), make_deck(SHA["b"], isin=ISIN_B)])
    bad = calc.peer_rank(h.con, isins=[ISIN_A, ISIN_B], measure="Revenue", period="FY25",
                         basis="consolidated", scope_kind="company")
    assert bad["status"] == "not_comparable" and bad["reason"] == "currency_mismatch"
    assert len(bad["inputs"]) == 2
    ok = calc.peer_rank(h.con, isins=[ISIN_A, ISIN_B], measure="Revenue", period="FY25",
                        basis="consolidated", scope_kind="company", fx_rates={"USD/INR": "83"})
    assert ok["status"] == "answered"
    assert ok["ranking"][0]["isin"] == ISIN_A and ok["ranking"][0]["value"] == Decimal("100")
    assert ok["ranking"][1]["value"] == Decimal("83")
    assert any("fx_converted" in w for w in ok["warnings"])
    h.close()

    # physical unit conversion across peers (GW vs MW -> MW)
    h = Harness(tmp_path / "peerunit", approved_csv)
    h.ingest([
        make_row(SHA["a"], 1, "Installed Capacity", "2", ptype="year", start="2024-04-01", end="2025-03-31", unit="GW", currency=""),
        make_row(SHA["b"], 1, "Installed Capacity", "3000", ptype="year", start="2024-04-01", end="2025-03-31", unit="MW", currency=""),
    ], decks=[make_deck(SHA["a"]), make_deck(SHA["b"], isin=ISIN_B)])
    cap = calc.peer_rank(h.con, isins=[ISIN_A, ISIN_B], measure="Installed Capacity", period="FY25",
                         basis="consolidated", scope_kind="company")
    assert cap["status"] == "answered" and cap["unit"] == "MW"
    assert [(x["isin"], x["value"]) for x in cap["ranking"]] == [(ISIN_B, Decimal("3000")), (ISIN_A, Decimal("2000"))]
    h.close()

    # fiscal-year offset, allow_latest_fy, and 3-month offset warning
    h = Harness(tmp_path / "peerfy", approved_csv)
    h.ingest([
        make_row(SHA["a"], 1, "Revenue", "100", ptype="year", start="2024-04-01", end="2025-03-31"),
        make_row(SHA["b"], 1, "Revenue", "80", ptype="year", start="2023-04-01", end="2024-03-31"),
        make_row(SHA["c"], 1, "Revenue", "60", ptype="year", start="2024-04-01", end="2024-12-31"),
    ], decks=[make_deck(SHA["a"], filed="2025-05-01"), make_deck(SHA["b"], isin=ISIN_B, filed="2024-05-01"),
              make_deck(SHA["c"], isin=ISIN_C, filed="2025-02-01")])
    off = calc.peer_rank(h.con, isins=[ISIN_A, ISIN_B], measure="Revenue", period="latest_fy",
                         basis="consolidated", scope_kind="company")
    assert off["status"] == "not_comparable" and off["reason"] == "fiscal_year_offset"
    assert len(off["inputs"]) == 2
    allowed = calc.peer_rank(h.con, isins=[ISIN_A, ISIN_B], measure="Revenue", period="latest_fy",
                             basis="consolidated", scope_kind="company", allow_latest_fy=True)
    assert allowed["status"] == "answered" and any("latest_fy_offset_allowed" in w for w in allowed["warnings"])
    # A ends Mar-2025, C ends Dec-2024 -> offset 3 months (<= 1 quarter) allowed with warning
    three = calc.peer_rank(h.con, isins=[ISIN_A, ISIN_C], measure="Revenue", period="latest_fy",
                           basis="consolidated", scope_kind="company")
    assert three["status"] == "answered" and any("period_end_offset" in w for w in three["warnings"])
    h.close()


def test_peer_missing_and_fewer_peers(tmp_path, approved_csv):
    h = Harness(tmp_path / "pmiss", approved_csv)
    h.ingest([make_row(SHA["a"], 1, "Revenue", "100", ptype="year", start="2024-04-01", end="2025-03-31")],
             decks=[make_deck(SHA["a"]), make_deck(SHA["b"], isin=ISIN_B)])
    r = calc.peer_rank(h.con, isins=[ISIN_A, ISIN_B], measure="Revenue", period="FY25",
                       basis="consolidated", scope_kind="company")
    assert r["status"] == "not_in_presentations"
    assert r["excluded"] and r["excluded"][0]["isin"] == ISIN_B and r["excluded"][0]["reason"] == "measure_absent"
    assert len(r["searched_decks"]) == 2 and len(r["searched_pages"]) == 1
    one = calc.peer_rank(h.con, isins=[ISIN_A], measure="Revenue", period="FY25",
                         basis="consolidated", scope_kind="company")
    assert one["status"] == "not_in_presentations" and one["reason"] == "fewer_than_two_peers"
    h.close()


def test_derived_ratio_and_share(tmp_path, approved_csv):
    h = Harness(tmp_path / "dr", approved_csv)
    rows = [
        make_row(SHA["a"], 1, "EBITDA", "200", ptype="year", start="2024-04-01", end="2025-03-31"),
        make_row(SHA["a"], 2, "Revenue", "1000", ptype="year", start="2024-04-01", end="2025-03-31"),
        make_row(SHA["a"], 3, "Revenue", "300", ptype="year", start="2024-04-01", end="2025-03-31",
                 scope="segment", scope_name="Highway Business"),
        make_row(SHA["a"], 4, "Employees", "200", ptype="year", start="2024-04-01", end="2025-03-31",
                 unit="", currency=""),
        make_row(SHA["b"], 1, "Revenue", "120", ptype="quarter", start="2025-01-01", end="2025-03-31"),
        make_row(SHA["b"], 2, "Revenue", "100", ptype="quarter", start="2024-10-01", end="2024-12-31"),
        make_row(SHA["b"], 3, "PAT", "0", ptype="year", start="2024-04-01", end="2025-03-31"),
        make_row(SHA["c"], 1, "Revenue", "500", ptype="year", start="2024-04-01", end="2025-03-31"),
    ]
    h.ingest(rows, decks=[make_deck(SHA["a"], filed="2025-05-01"), make_deck(SHA["b"], filed="2025-04-01"),
                          make_deck(SHA["c"], isin=ISIN_B, company="Beta Ltd", symbol="BETA", filed="2025-05-01")])

    def op(measure, period="FY25", basis="consolidated", scope_kind="company", scope_name="", nature="actual",
           isin=ISIN_A):
        return {"isin": isin, "measure": measure, "period": period, "basis": basis,
                "scope_kind": scope_kind, "scope_name": scope_name, "nature": nature}

    r = calc.derived_ratio(h.con, numerator=op("EBITDA"), denominator=op("Revenue"))
    assert r["status"] == "answered" and r["value"] == Decimal("0.2") and r["unit"] == "x"
    assert {i["role"] for i in r["inputs"]} == {"numerator", "denominator"}
    assert "EBITDA" in r["formula"] and "Revenue" in r["formula"] and "INR Cr" in r["formula"]
    s = calc.derived_share(h.con, numerator=op("EBITDA"), denominator=op("Revenue"))
    assert s["status"] == "answered" and s["value"] == Decimal("20.0") and s["unit"] == "%"
    sc = calc.derived_ratio(h.con, numerator=op("Revenue", scope_kind="segment", scope_name="Highway Business"),
                            denominator=op("Revenue", scope_kind="company"))
    assert sc["status"] == "not_comparable" and sc["reason"] == "scope_mismatch"
    seg_share = calc.derived_share(h.con, numerator=op("Revenue", scope_kind="segment", scope_name="Highway Business"),
                                   denominator=op("Revenue", scope_kind="company"))
    assert seg_share["status"] == "answered" and seg_share["value"] == Decimal("30.0") and seg_share["unit"] == "%"
    assert "part_whole_scope" in seg_share["warnings"] and seg_share.get("scope_relation") == "part_of_total"
    # Unit algebra money / count
    unit_ratio = calc.derived_ratio(h.con, numerator=op("Revenue"), denominator=op("Employees"))
    assert unit_ratio["status"] == "answered" and unit_ratio["value"] == Decimal("5")
    assert unit_ratio["unit"] == "INR Cr per count"
    # Combined scale parameter
    scaled = calc.derived_ratio(h.con, numerator=op("EBITDA"), denominator=op("Revenue"), scale="100")
    assert scaled["status"] == "answered" and scaled["value"] == Decimal("20.00")
    # Period mismatch and override
    q3, q4 = "Q3FY25", "Q4FY25"
    pm = calc.derived_ratio(h.con, numerator=op("Revenue", period=q3), denominator=op("Revenue", period=q4))
    assert pm["status"] == "not_comparable" and pm["reason"] == "period_end_mismatch"
    ad = calc.derived_ratio(h.con, numerator=op("Revenue", period=q3), denominator=op("Revenue", period=q4),
                            allow_different_periods=True)
    assert ad["status"] == "answered" and ad["warnings"] and "different_periods" in ad["warnings"]
    # Zero denominator
    zero = calc.derived_ratio(h.con, numerator=op("EBITDA"), denominator=op("PAT"))
    assert zero["status"] == "not_comparable" and zero["reason"] == "zero_denominator"
    assert len(zero["inputs"]) == 2
    # Cross-company entity mismatch vs allowed
    cc = calc.derived_ratio(h.con, numerator=op("EBITDA"), denominator=op("Revenue", isin=ISIN_B))
    assert cc["status"] == "not_comparable" and cc["reason"] == "entity_mismatch"
    allowed_cc = calc.derived_ratio(h.con, numerator=op("EBITDA"),
                                    denominator=op("Revenue", isin=ISIN_B), allow_cross_company=True)
    assert allowed_cc["status"] == "answered" and allowed_cc["value"] == Decimal("0.4")
    h.close()


def test_quarter_diff_and_peer_sign_sensitive_blocked(tmp_path, approved_csv):
    h = Harness(tmp_path / "sign", approved_csv)
    metric = "(Increase)/Decrease in Inventory"
    h.ingest([
        make_row(SHA["a"], 1, metric, "10", ptype="year", start="2024-04-01", end="2025-03-31"),
        make_row(SHA["a"], 2, metric, "12", ptype="year", start="2023-04-01", end="2024-03-31"),
        make_row(SHA["b"], 1, metric, "15", ptype="year", start="2024-04-01", end="2025-03-31"),
    ], decks=[make_deck(SHA["a"], filed="2025-05-01"), make_deck(SHA["b"], filed="2025-05-01")])
    d = calc.trend(h.con, isin=ISIN_A, measure=metric, periods_arg=["FY24", "FY25"],
                   basis="consolidated", scope_kind="company")
    assert d["status"] == "not_comparable" and d["reason"] == "sign_convention_unverified"
    assert d["inputs"]
    q = calc.quarter_diff(h.con, isin=ISIN_A, deck_a=SHA["a"], deck_b=SHA["b"], measure=metric,
                          basis="consolidated", scope_kind="company")
    assert q["status"] == "not_comparable" and q["reason"] == "sign_convention_unverified"
    h.close()


def test_cli_init_stats_and_trend(db, capsys):
    assert cli.main(["stats", "--db", str(db.path)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["decks"] == 0
    new_db = db.tmp_path / "cli.db"
    assert cli.main(["init", "--db", str(new_db)]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert new_db.exists()
    rows = [
        make_row(SHA["a"], 1, "Revenue", "100", start="2024-10-01", end="2024-12-31"),
        make_row(SHA["b"], 1, "Revenue", "120", start="2025-01-01", end="2025-03-31"),
    ]
    two_decks(db, rows[:1], rows[1:])
    assert cli.main(["trend", "--db", str(db.path), "--isin", ISIN_A, "--measure", "Revenue",
                     "--periods", "Q3FY25,Q4FY25", "--basis", "consolidated", "--scope-kind", "company",
                     "--nature", "actual"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["status"] == "answered" and got["value"] == "120" and got["unit"] == "INR Cr"


# ============================================================================================= review blockers

def test_approved_lookup_exact_first_and_worst_case_clean_collision(tmp_path):
    path = tmp_path / "collision_approved.csv"
    lines = ["printed_name,measure_id,unit_family,how,decks,figures,match,note"]
    for name, mid, match in [
        ("Total Income", "total_income", "same"),
        ("Total Income*", "total_income", "near"),
        ("Foo", "foo.measure", "same"),
        ("Foo*", "foo.measure", "near"),
        ("Foo**", "foo.measure", "own"),
        ("Foo***", "", "not_a_measure"),
    ]:
        lines.append(f'"{name}",{mid},money,judged,10,100,{match},""')
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    # Exact printed name always wins over a cleaned-name collision.
    assert measures.lookup_approved("Total Income", path)["match"] == "same"
    assert measures.lookup_approved("Total Income*", path)["match"] == "near"
    # A name absent verbatim falls back to the clean() bucket, resolved to the worst priority.
    fallback = measures.lookup_approved("Total Income (in cr)", path)
    assert fallback["match"] == "near" and fallback["measure_id"] == "total_income"
    worst = measures.lookup_approved("Foo in cr", path)
    assert worst["match"] == "not_a_measure" and worst["measure_id"] == ""
    assert measures.map_measure("Foo in cr", path)["match"] == "not_a_measure"


def test_real_approved_list_has_zero_match_promotions():
    path = measures.DEFAULT_APPROVED_CSV
    if not path.exists():
        pytest.skip("real approved list not present")
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 5798
    counts = Counter()
    for row in rows:
        name = row.get("printed_name") or ""
        match = (row.get("match") or "").strip().lower()
        hit = measures.lookup_approved(name, path)
        if not name.strip():
            assert hit is None
            continue
        assert hit is not None, name
        assert hit["match"] == match, (name, match, hit)
        counts[match] += 1
    assert counts == {"own": 2458, "near": 1551, "same": 1154, "not_a_measure": 634}


def test_labelled_unit_and_currency_parsing():
    # "M" is million in money context, still metres in an explicit length context.
    m_money = units.parse_unit("M", family="money", currency_hint="USD")
    assert (m_money["unit"], m_money["family"], m_money["factor"]) == ("USD mn", "money", Decimal("1"))
    m_inr = units.normalize_value(Decimal("10"), "M", "money", currency_hint="INR", strict_currency_hint=True)
    assert m_inr["unit"] == "INR Cr" and m_inr["value"] == Decimal("1")
    assert units.parse_unit("M", family="length", currency_hint=None)["unit"] == "m"
    # "in L" is lakh, not litres, in money context.
    lakh = units.normalize_value(Decimal("10"), "in L", "money", currency_hint="INR", strict_currency_hint=True)
    assert lakh["unit"] == "INR Cr" and lakh["value"] == Decimal("0.1")
    assert units.parse_unit("L", family="volume")["unit"] == "litres"
    # Composite INR (₹) and standalone ₹ both mean INR and do not mismatch an INR row.
    assert units.normalize_currency("INR (₹)") == "INR"
    assert units.normalize_currency("₹") == "INR"
    composite = units.normalize_value(Decimal("10"), "INR (₹)", "money", currency_hint="INR",
                                      strict_currency_hint=True)
    standalone = units.normalize_value(Decimal("10"), "₹", "money", currency_hint="INR",
                                       strict_currency_hint=True)
    assert composite["unit"] == standalone["unit"] == "INR Cr"
    assert composite["value"] == standalone["value"] == Decimal("0.0000010")
    with pytest.raises(units.UnitError) as exc:
        units.normalize_value(Decimal("10"), "USD", "money", currency_hint="INR", strict_currency_hint=True)
    assert exc.value.code == "currency_conflict"
    # "percentage", "mns", "Amt in Lakhs", "ZAR Mn." and ISO codes.
    assert units.parse_unit("percentage", family="percent")["unit"] == "%"
    assert units.parse_unit("percentage", family=None)["family"] == "percent"
    mns = units.parse_unit("mns", family="money", currency_hint="USD")
    assert (mns["unit"], mns["factor"]) == ("USD mn", Decimal("1"))
    amt = units.normalize_value(Decimal("10"), "Amt in Lakhs", "money", currency_hint="INR",
                                strict_currency_hint=True)
    assert amt["unit"] == "INR Cr" and amt["value"] == Decimal("0.1")
    zar = units.parse_unit("ZAR Mn.", family="money")
    assert (zar["unit"], zar["currency"], zar["factor"]) == ("ZAR mn", "ZAR", Decimal("1"))
    assert units.parse_unit("ZAR Mn.", family=None)["unit"] == "ZAR mn"
    assert units.normalize_currency("ZAR Mn.") == "ZAR"
    for code in ("ZAR", "AUD", "JPY", "AED", "SGD", "CHF"):
        assert units.normalize_currency(code) == code
        assert units.parse_unit(f"{code} mn", family="money")["unit"] == f"{code} mn"


def test_same_deck_conflicting_facts_fail_closed_with_all_rows(tmp_path, approved_csv):
    h = Harness(tmp_path / "same_deck_conflict", approved_csv)
    rows_a = [
        make_row(SHA["a"], 26, "Revenue", "314.1", unit="Rs crore", ptype="quarter",
                 start="2026-04-01", end="2026-06-30", basis="standalone", bsource="row",
                 scope="company", scope_name="NSDL Payments Bank", filed="2026-07-20T10:00:00"),
        make_row(SHA["a"], 28, "Revenue", "560.5", unit="Rs crore", ptype="quarter",
                 start="2026-04-01", end="2026-06-30", basis=None, bsource="row",
                 scope="company", scope_name="NSDL", filed="2026-07-20T10:00:00"),
    ]
    row_b = [
        make_row(SHA["b"], 10, "Revenue", "600", unit="Rs crore", ptype="quarter",
                 start="2026-07-01", end="2026-09-30", filed="2026-10-20T10:00:00"),
    ]
    h.ingest(rows_a + row_b, decks=[
        make_deck(SHA["a"], filed="2026-07-20", header="NSDL Q1FY27"),
        make_deck(SHA["b"], filed="2026-10-20", header="NSDL Q2FY27"),
    ])
    tr = calc.delta(h.con, isin=ISIN_A, measure="Revenue", periods_arg=["Q1FY27", "Q2FY27"],
                    basis=None, scope_kind="company", nature="actual")
    assert tr["status"] == "not_comparable" and tr["reason"] == "ambiguous_same_deck_facts"
    assert {i["page"] for i in tr["inputs"]} == {26, 28}
    assert {i["amount_raw"] for i in tr["inputs"]} == {"314.1", "560.5"}
    qd = calc.quarter_diff(h.con, isin=ISIN_A, deck_a=SHA["a"], deck_b=SHA["b"], measure="Revenue",
                           basis=None, scope_kind="company", nature="actual")
    assert qd["status"] == "not_comparable" and qd["reason"] == "ambiguous_same_deck_facts"
    assert {i["page"] for i in qd["inputs"]} == {26, 28}
    assert len(qd["inputs"]) == 2
    allr = calc.quarter_diff(h.con, isin=ISIN_A, deck_a=SHA["a"], deck_b=SHA["b"],
                             basis=None, scope_kind="company", nature="actual")
    excl = [e for e in allr["excluded"] if e["reason"] == "ambiguous_same_deck_facts"]
    assert excl and {i["page"] for i in excl[0]["inputs"]} == {26, 28}
    h.close()


def test_negative_base_growth_fails_undefined_math(tmp_path, approved_csv):
    h = Harness(tmp_path / "neg_base", approved_csv)
    h.ingest([
        make_row(SHA["a"], 1, "PAT", "-10", ptype="year", start="2023-04-01", end="2024-03-31",
                 filed="2024-05-01T10:00:00"),
        make_row(SHA["a"], 2, "PAT", "-10", ptype="quarter", start="2024-10-01", end="2024-12-31",
                 filed="2024-05-01T10:00:00"),
        make_row(SHA["a"], 3, "EBITDA Margin", "0", unit="%", currency="", ptype="quarter",
                 start="2024-10-01", end="2024-12-31", filed="2024-05-01T10:00:00"),
        make_row(SHA["b"], 1, "PAT", "20", ptype="year", start="2024-04-01", end="2025-03-31",
                 filed="2025-05-01T10:00:00"),
        make_row(SHA["b"], 2, "PAT", "20", ptype="quarter", start="2025-01-01", end="2025-03-31",
                 filed="2025-05-01T10:00:00"),
        make_row(SHA["b"], 3, "EBITDA Margin", "18", unit="%", currency="", ptype="quarter",
                 start="2025-01-01", end="2025-03-31", filed="2025-05-01T10:00:00"),
    ], decks=[make_deck(SHA["a"], filed="2025-01-15"), make_deck(SHA["b"], filed="2025-05-01")])
    yoy = calc.growth_yoy(h.con, isin=ISIN_A, measure="PAT", periods_arg=["FY24", "FY25"],
                          basis="consolidated", scope_kind="company")
    assert yoy["status"] == "not_comparable" and yoy["reason"] == "undefined_math"
    assert yoy["absolute_delta"] == Decimal("30")
    assert "undefined_math" in yoy["warnings"] and "negative_base_growth" in yoy["warnings"]
    qoq = calc.growth_qoq(h.con, isin=ISIN_A, measure="PAT", periods_arg=["Q3FY25", "Q4FY25"],
                          basis="consolidated", scope_kind="company")
    assert qoq["status"] == "not_comparable" and qoq["reason"] == "undefined_math"
    assert qoq["absolute_delta"] == Decimal("30")
    pct_zero = calc.growth_qoq(h.con, isin=ISIN_A, measure="EBITDA Margin", periods_arg=["Q3FY25", "Q4FY25"],
                               basis="consolidated", scope_kind="company")
    assert pct_zero["status"] == "not_comparable" and pct_zero["reason"] == "undefined_math"
    assert pct_zero["absolute_delta"] == Decimal("18")
    assert "zero base for percentage growth" in pct_zero["formula"]
    h.close()


def test_quarter_diff_no_measure_period_type_conflicts_and_sign_check(tmp_path, approved_csv):
    h = Harness(tmp_path / "qdiff_all", approved_csv)
    rows_a = [
        make_row(SHA["a"], 1, "Revenue", "1000", ptype="quarter", start="2024-10-01", end="2024-12-31",
                 filed="2025-01-15T10:00:00"),
        make_row(SHA["a"], 2, "Revenue", "4000", ptype="year", start="2024-04-01", end="2025-03-31",
                 filed="2025-01-15T10:00:00"),
        make_row(SHA["a"], 5, "EBITDA", "100", ptype="quarter", start="2024-10-01", end="2024-12-31",
                 filed="2025-01-15T10:00:00"),
        make_row(SHA["a"], 6, "EBITDA", "150", ptype="quarter", start="2025-01-01", end="2025-03-31",
                 filed="2025-01-15T10:00:00"),
    ]
    rows_b = [
        make_row(SHA["b"], 1, "Revenue", "1200", ptype="quarter", start="2025-01-01", end="2025-03-31",
                 filed="2025-04-20T10:00:00"),
        make_row(SHA["b"], 2, "Revenue", "4400", ptype="year", start="2025-04-01", end="2026-03-31",
                 filed="2025-04-20T10:00:00"),
        make_row(SHA["b"], 5, "EBITDA", "120", ptype="quarter", start="2025-01-01", end="2025-03-31",
                 filed="2025-04-20T10:00:00"),
    ]
    h.ingest(rows_a + rows_b, decks=[make_deck(SHA["a"], filed="2025-01-15", header="Deck A"),
                                     make_deck(SHA["b"], filed="2025-04-20", header="Deck B")])
    allr = calc.quarter_diff(h.con, isin=ISIN_A, basis="consolidated", scope_kind="company", nature="actual")
    assert allr["status"] == "answered"
    revenue_matched = [m for m in allr["matched"] if m["metric_raw"] == "Revenue"]
    assert len(revenue_matched) == 2
    assert {m["period_a"] for m in revenue_matched} == {"Q3FY25", "FY25"}
    assert {m["period_b"] for m in revenue_matched} == {"Q4FY25", "FY26"}
    assert not any(m["metric_raw"] == "EBITDA" for m in allr["matched"])
    ebitda_excl = [e for e in allr["excluded"] if e["reason"] == "ambiguous_same_deck_facts"
                   and (e.get("measure_id") == "ebitda" or e.get("metric_raw") == "EBITDA")]
    assert ebitda_excl
    assert {i["page"] for i in ebitda_excl[0]["inputs"]} == {5, 6}
    h.close()

    # No-measure mode applies the sign-sensitive gate too (cash variant from blocker 6).
    hs = Harness(tmp_path / "qdiff_all_sign", approved_csv)
    metric = "Net Inc/(Dec) in Cash and Cash Equivalent"
    hs.ingest([
        make_row(SHA["a"], 1, metric, "10", ptype="quarter", start="2024-10-01", end="2024-12-31",
                 filed="2025-01-15T10:00:00"),
        make_row(SHA["b"], 1, metric, "15", ptype="quarter", start="2025-01-01", end="2025-03-31",
                 filed="2025-04-20T10:00:00"),
    ], decks=[make_deck(SHA["a"], filed="2025-01-15"), make_deck(SHA["b"], filed="2025-04-20")])
    sign = calc.quarter_diff(hs.con, isin=ISIN_A, deck_a=SHA["a"], deck_b=SHA["b"],
                             basis="consolidated", scope_kind="company", nature="actual")
    assert sign["status"] == "not_comparable" and sign["reason"] == "sign_convention_unverified"
    assert sign["inputs"]
    hs.close()


def test_multi_basis_same_scope_keeps_consolidated_and_standalone_profiles(tmp_path, approved_csv):
    h = Harness(tmp_path / "multi_basis", approved_csv)
    rows_a = [
        make_row(SHA["a"], 4, "EBITDA", "4", ptype="quarter", start="2024-10-01", end="2024-12-31",
                 basis="consolidated", bsource="column", scope="company", scope_name="Test Co",
                 filed="2025-01-15T10:00:00"),
        make_row(SHA["a"], 6, "EBITDA", "2", ptype="quarter", start="2024-10-01", end="2024-12-31",
                 basis="standalone", bsource="column", scope="company", scope_name="Test Co",
                 filed="2025-01-15T10:00:00"),
    ]
    rows_b = [
        make_row(SHA["b"], 2, "EBITDA", "5", ptype="quarter", start="2025-01-01", end="2025-03-31",
                 basis="consolidated", bsource="column", scope="company", scope_name="Test Co",
                 filed="2025-04-20T10:00:00"),
    ]
    h.ingest(rows_a + rows_b, decks=[make_deck(SHA["a"], filed="2025-01-15", header="Deck A"),
                                     make_deck(SHA["b"], filed="2025-04-20", header="Deck B")])
    # basis=None leaves consolidated and standalone as two clean profiles; consolidated aligns 4 -> 5.
    tr = calc.trend(h.con, isin=ISIN_A, measure="EBITDA", periods_arg=["Q3FY25", "Q4FY25"],
                    basis=None, scope_kind="company", nature="actual")
    assert tr["status"] == "answered", tr
    assert tr["value"] == Decimal("5")
    assert [s["value"] for s in tr["series"]] == [Decimal("4"), Decimal("5")]
    qd = calc.quarter_diff(h.con, isin=ISIN_A, deck_a=SHA["a"], deck_b=SHA["b"], measure="EBITDA",
                           basis=None, scope_kind="company", nature="actual")
    assert qd["status"] == "answered", qd
    assert qd["matched"][0]["value_a"] == Decimal("4") and qd["matched"][0]["value_b"] == Decimal("5")
    assert qd["matched"][0]["delta"] == Decimal("1")
    allr = calc.quarter_diff(h.con, isin=ISIN_A, deck_a=SHA["a"], deck_b=SHA["b"],
                             basis=None, scope_kind="company", nature="actual")
    assert allr["status"] == "answered", allr
    assert not any(e.get("reason") == "ambiguous_same_deck_facts" for e in allr["excluded"])
    assert any(m["metric_raw"] == "EBITDA" and m["value_a"] == Decimal("4") and m["value_b"] == Decimal("5")
               for m in allr["matched"])
    h.close()


def test_quarter_diff_no_measure_excludes_sign_only_measure_and_answers_rest(tmp_path, approved_csv):
    h = Harness(tmp_path / "mixed_sign", approved_csv)
    metric = "Net Inc/(Dec) in Cash and Cash Equivalent"
    h.ingest([
        make_row(SHA["a"], 1, "Revenue", "100", ptype="quarter", start="2024-10-01", end="2024-12-31",
                 filed="2025-01-15T10:00:00"),
        make_row(SHA["a"], 2, metric, "10", ptype="quarter", start="2024-10-01", end="2024-12-31",
                 filed="2025-01-15T10:00:00"),
        make_row(SHA["b"], 1, "Revenue", "120", ptype="quarter", start="2025-01-01", end="2025-03-31",
                 filed="2025-04-20T10:00:00"),
        make_row(SHA["b"], 2, metric, "15", ptype="quarter", start="2025-01-01", end="2025-03-31",
                 filed="2025-04-20T10:00:00"),
    ], decks=[make_deck(SHA["a"], filed="2025-01-15", header="Deck A"),
              make_deck(SHA["b"], filed="2025-04-20", header="Deck B")])
    r = calc.quarter_diff(h.con, isin=ISIN_A, deck_a=SHA["a"], deck_b=SHA["b"],
                          basis="consolidated", scope_kind="company", nature="actual")
    assert r["status"] == "answered", r
    assert [m["metric_raw"] for m in r["matched"]] == ["Revenue"]
    assert r["matched"][0]["value_a"] == Decimal("100") and r["matched"][0]["value_b"] == Decimal("120")
    sign_excl = [e for e in r["excluded"] if e["reason"] == "sign_convention_unverified"]
    assert len(sign_excl) == 1 and sign_excl[0]["metric_raw"] == metric
    assert {i["deck_sha256"] for i in sign_excl[0]["inputs"]} == {SHA["a"], SHA["b"]}
    h.close()


def test_sign_sensitive_regex_covers_stocks_and_net_cash_variants(tmp_path, approved_csv):
    true_names = [
        "(Increase)/Decrease in Stock",
        "(Increase) / Decrease In Stocks",
        "Inc./(Dec.) in Inventory",
        "Net Inc/(Dec) in Cash and Cash Equivalent",
        "Net Increase/(Decrease) in Cash and Cash Equivalents (I+II+III)",
        "Net increase/ (decrease) in Cash & Cash equivalents",
        "Net (decrease)/ increase in cash and cash equivalents (A+ B+ C)",
        "Decrease / (Increase) in stock of crude oil and condensate",
    ]
    for name in true_names:
        assert measures.is_sign_sensitive(name), name
    for name in ("Revenue", "EBITDA Margin", "Installed Capacity"):
        assert not measures.is_sign_sensitive(name), name
    h = Harness(tmp_path / "sign_stocks", approved_csv)
    metric = "(Increase)/Decrease in Stocks"
    h.ingest([
        make_row(SHA["a"], 1, metric, "10", ptype="year", start="2024-04-01", end="2025-03-31",
                 filed="2025-05-01T10:00:00"),
        make_row(SHA["b"], 1, metric, "15", ptype="year", start="2024-04-01", end="2025-03-31",
                 filed="2025-05-01T10:00:00"),
    ], decks=[make_deck(SHA["a"], filed="2025-05-01"), make_deck(SHA["b"], filed="2025-05-01")])
    q = calc.quarter_diff(h.con, isin=ISIN_A, deck_a=SHA["a"], deck_b=SHA["b"], measure=metric,
                          basis="consolidated", scope_kind="company", nature="actual")
    assert q["status"] == "not_comparable" and q["reason"] == "sign_convention_unverified"
    stored = store.query(h.con, "SELECT sign_sensitive, measure_allowed FROM labeled_fact WHERE metric_raw=?", (metric,))
    assert stored and all(r["sign_sensitive"] == 1 and r["measure_allowed"] == 1 for r in stored)
    h.close()


def test_empty_vs_named_company_scope_same_basis_conflicts(tmp_path, approved_csv):
    """Empty and named company scope rows in the same deck/basis with differing values must fail closed."""
    h = Harness(tmp_path / "empty_vs_named", approved_csv)
    h.ingest([
        make_row(SHA["a"], 5, "EBITDA", "398.26", ptype="half", start="2022-04-01", end="2022-09-30",
                 basis="consolidated", scope_kind="company", scope_name="", filed="2022-11-15T10:00:00"),
        make_row(SHA["a"], 7, "EBITDA", "400", ptype="half", start="2022-04-01", end="2022-09-30",
                 basis="consolidated", scope_kind="company", scope_name="Algoquant Fintech", filed="2022-11-15T10:00:00"),
        make_row(SHA["b"], 5, "EBITDA", "450", ptype="half", start="2023-04-01", end="2023-09-30",
                 basis="consolidated", scope_kind="company", scope_name="Algoquant Fintech", filed="2023-11-15T10:00:00"),
    ], decks=[make_deck(SHA["a"], filed="2022-11-15"), make_deck(SHA["b"], filed="2023-11-15")])
    tr = calc.trend(h.con, isin=ISIN_A, measure="EBITDA", periods_arg=["H1FY23", "H1FY24"],
                    basis="consolidated", scope_kind="company", nature="actual")
    assert tr["status"] == "not_comparable" and tr["reason"] == "ambiguous_same_deck_facts", tr
    assert {i["page"] for i in tr["inputs"]} >= {5, 7}
    h.close()
