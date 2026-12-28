"""Synthetic amounts only. The table has two bases and reverses the usual year order."""
import pytest

from reality_engine.scripts import ar_settle as a


def page(head="(INR in crore)", years="FY25 FY26 FY25 FY26", total="12 23 34 45"):
    return [[(i*85, i*85+35, word) for i, word in enumerate(row.split("|"))]
            for row in [head, "Particulars|Consolidated||Standalone", "|" + years.replace(" ", "|"),
                        "Revenue from operations|10|20|30|40", "Other income|2|3|4|5",
                        "Total income|" + total.replace(" ", "|"), "Finance costs|1|6|7|8"]]


def check(lines=None, value="20", unit="Rs crore", **kwargs):
    cells = a.tables(page() if lines is None else lines)
    fact = dict(line="revenue", period="FY26", basis="consolidated", unit=unit,
                raw=value, value=float(value), page=3)
    fact.update(kwargs)
    return a.judge(fact, 2026, cells, {("revenue", 2026, "consolidated"): {"filing": "200000000"}})


def test_proof_and_corrected_value():
    assert check()[0] == "proven"
    status, reason, proof = check(value="21")
    assert status == "contradicted" and proof["printed"] == "20"
    assert proof["unit"] == "crore" and proof["filing"] == "filing"
    assert check(unit="lakh")[0] == "contradicted"


@pytest.mark.parametrize("bad", [
    page("Amount in K"), page("USD million"), page("in crore and thousand"),
    page(years="FY26 FY26 FY26 FY26"), page(total="12 24 34 45"),
    page()+page(), page()[:3]+[["Particulars"]]+page()[3:],
])
def test_reject_unsafe_table(bad):
    if bad[3] == ["Particulars"]:
        bad[3] = [(0,35,"Particulars")]
    assert check(bad)[0] == "unproven"


@pytest.mark.parametrize("bad", [
    dict(page=None), dict(period="FY25"), dict(period="Q4FY26"), dict(basis="-"),
    dict(unit="K"), dict(unit="USD crore"), dict(line="pat"), dict(value=10),
])
def test_refuse_incomplete_or_inconsistent_claim(bad):
    assert check(**bad)[0] == "unproven"


def test_repeated_header_and_conflicting_filings_are_not_proof():
    lines = page()
    assert check([lines[0], [(0, 35, "Standalone")], *lines[1:]])[0] == "unproven"
    lines.insert(4, [(0, 35, "Amounts in thousands")])
    assert check(lines)[0] == "unproven"
    fact = dict(line="revenue", period="FY26", basis="consolidated", unit="crore",
                raw="20", value=20, page=3)
    for evidence in ({}, {"a": "200000000", "b": "100000000"}, {"a": "conflict"}):
        assert a.judge(fact, 2026, a.tables(page()),
                       {("revenue", 2026, "consolidated"): evidence})[0] == "unproven"


def test_value_in_neighbouring_column_is_not_corrected():
    assert check(value="10")[0] == "unproven"
    assert check(value="30")[0] == "unproven"


def test_wrong_currency_or_quarter_not_rescued_by_a_matching_number():
    assert check(page("EUR in crore"))[0] == "unproven"
    lines = page()
    lines.insert(2, [(0, 20, "Quarter ended")])
    assert check(lines)[0] == "unproven"


def test_only_annual_same_basis_and_known_vintage():
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE filings(file, isin, consolidated, period_end, fy_start, fy_end, status, audited, filing_ts);
            CREATE TABLE facts(file, concept, value, unit, context, period_start, period_end, instant);
            INSERT INTO filings VALUES
              ('annual','A','Non-Consolidated','2026-03-31','2025-04-01','2026-03-31','ok','Audited','2026-05-05'),
              ('late','A','Standalone','2026-03-31','2025-04-01','2026-03-31','ok','Audited','2026-08-05');
            INSERT INTO facts VALUES
              ('annual','Income',55,'INR','FourD','2025-04-01','2026-03-31',NULL),
              ('annual','Income',11,'INR','FourD','2026-01-01','2026-03-31',NULL),
              ('annual','Income',99,'USD','FourD','2025-04-01','2026-03-31',NULL),
              ('late','Income',10,'INR','FourD','2025-04-01','2026-03-31',NULL);
        """)
        assert a.filings(db, "A", 2026, "2026-07-01") == {("income", 2026, "standalone"): {"annual": "55"}}
        assert not a.filings(db, "B", 2026, "2026-07-01")


def test_examples_are_never_guessed():
    assert a.label("Profit before tax excluding treasury gains") is None
    assert a.label("Orders received for Defence business in FY 2025-26") is None
    assert a.label("Statutory Audit fees") == "audit_fee"
    assert a.label("Directors' sitting fees") == "director_pay"
    assert a.scale("Amount in K") is None
    assert a.scale("H Crores") == "crore"
    assert a.scale("Rs in Hundred") != a.scale("Rs thousand")
    assert a.number("(1,23,456.00)") == -123456
    assert a.number("12,34") is None
    assert len(a.LINES) == 25


@pytest.mark.parametrize("when", ["December 31", "Quarter ended March 31", "Six months ended"])
def test_annual_filing_cannot_override_nonannual_period(when):
    lines = page(years="2025 2026 2025 2026")
    lines.insert(0, [(0, 75, when)])
    assert check(lines)[0] == "unproven"


def test_basis_headings_cannot_both_sit_over_one_side():
    lines = page()
    lines[1][-1] = (87, 120, "Standalone")
    assert check(lines)[0] == "unproven"
