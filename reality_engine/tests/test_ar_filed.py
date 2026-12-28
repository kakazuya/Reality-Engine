"""Adversarial checks for the additional filed-results proof route."""
from decimal import Decimal as D

import pytest

from reality_engine.scripts import ar_filed as f


@pytest.mark.parametrize("text,year", [
    ("FY25", 2025), ("FY 2024–25", 2025), ("FY24-25", 2025), ("2024-25", 2025),
    ("FY 2025", 2025), ("FY23-25", None), ("Q4FY25", None), ("FY26", None),
    ("March 31, 2025", None), ("FY 2023", None), ("9M 2024-25", None),
])
def test_named_fiscal_period(text, year):
    assert f.period_year(text, "income", 2025) == year


def test_instant_is_not_a_flow():
    assert f.period_year("as at March 31, 2025", "assets", 2026) == 2025
    assert f.period_year("31.03.2024", "equity", 2025) == 2024
    assert f.period_year("March 31, 2025", "operating_cash", 2026) is None


def test_sum_must_include_target_not_just_another_line():
    v = {"RevenueFromOperations": D(41), "OtherIncome": D(7), "Income": D(48),
         "CashFlowsFromUsedInOperatingActivities": D(16)}
    assert f.support("revenue", v)
    assert not f.support("operating_cash", v)
    v["Income"] += 1
    assert not f.support("revenue", v)


def test_cash_flow_sign_and_missing_inputs():
    v = {"CashFlowsFromUsedInOperatingActivities": D(16),
         "CashFlowsFromUsedInFinancingActivities": D(-13),
         "CashFlowsFromUsedInInvestingActivities": D(-6),
         "IncreaseDecreaseInCashAndCashEquivalentsBeforeEffectOfExchangeRateChanges": D(-3)}
    assert f.support("operating_cash", v)
    v["CashFlowsFromUsedInOperatingActivities"] *= -1
    assert not f.support("operating_cash", v)
    del v["CashFlowsFromUsedInFinancingActivities"]
    assert not f.support("operating_cash", v)



def test_proof_requires_signed_unambiguous_amount_and_consistent_revisions():
    values = {"RevenueFromOperations": D(41000000), "OtherIncome": D(7000000), "Income": D(48000000)}
    old = ("old", "2026-05-02", values, set())

    def evidence(raw="410", unit="lakh", revisions=None):
        return f.prove("revenue", raw, float(raw), unit, revisions or [old])[1]

    assert evidence()["equation"]["Income"] == "48000000"
    assert not evidence("-410")
    assert not evidence("410", "K")
    assert not evidence("410", "USD lakh")
    assert not evidence("410", "crore")
    assert not evidence(revisions=[("new", "2026-05-03", {}, set()), old])
    assert not evidence(revisions=[old, ("prior", "2026-05-01", {"RevenueFromOperations": D(41000001)}, set())])
    assert not evidence(revisions=[old, ("prior", "2026-05-01", {}, {"RevenueFromOperations"})])


def test_no_quarter_late_other_basis_or_foreign_currency_leakage():
    from contextlib import closing
    import sqlite3

    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE filings(file, isin, consolidated, period_end, fy_start, fy_end, status, audited, filing_ts);
            CREATE TABLE facts(file, concept, value, unit, context, period_start, period_end, instant);
            INSERT INTO filings VALUES
              ('annual','A','Non-Consolidated','2026-03-31','2025-04-01','2026-03-31','ok','Audited','2026-05-05T12:00:00'),
              ('late','A','Standalone','2026-03-31','2025-04-01','2026-03-31','ok','Audited','2026-08-05T12:00:00');
            INSERT INTO facts VALUES
              ('annual','Income',55,'INR','FourD','2025-04-01','2026-03-31',NULL),
              ('annual','Income',11,'INR','FourD','2026-01-01','2026-03-31',NULL),
              ('annual','Income',99,'USD','FourD','2025-04-01','2026-03-31',NULL),
              ('annual','Assets',1000,'INR','OneI',NULL,NULL,'2026-03-31'),
              ('annual','Income',1000,'INR','OneI',NULL,NULL,'2026-03-31'),
              ('late','Income',10,'INR','FourD','2025-04-01','2026-03-31',NULL);
        """)
        found = f.results(db, "A", 2026, "2026-06-01")
        assert list(found) == ["standalone"]
        assert len(found["standalone"]) == 1
        assert found["standalone"][0][2] == {"Income": D(55), "Assets": D(1000)}
        assert not f.results(db, "B", 2026, "2026-06-01")
        db.execute("INSERT INTO facts VALUES ('annual','Income',77,'INR','FourD','2025-04-01','2026-03-31',NULL)")
        assert f.results(db, "A", 2026, "2026-06-01")["standalone"][0][3] == {"Income"}


def test_cross_statement_expense_without_sign_flip():
    values = {"FinanceCosts": D("122"), "AdjustmentsForFinanceCosts": D("-122")}
    assert not f.support("finance", values)
    values["AdjustmentsForFinanceCosts"] = D("122")
    assert f.support("finance", values)


@pytest.mark.parametrize("unit", ["Rupees in million", "K in million", "J million", "H million",
                                  "USD million", "R million", "m million"])
def test_filing_alone_cannot_certify_units_outside_audit_vocabulary(unit):
    amounts = {"Income": D(880000000), "RevenueFromOperations": D(700000000), "OtherIncome": D(180000000)}
    files = [("file", "2026-05-01", amounts, set())]
    assert f.prove("income", "880", 880, unit, files)[1] is None
    for known in ("million", "INR million", "Rs. in million", "₹ millions"):
        assert f.prove("income", "880", 880, known, files)[1]
