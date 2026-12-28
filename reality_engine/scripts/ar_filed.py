"""Additional annual-figure proof. An audited result can confirm the economic
claim independently of the report layout. It cannot authenticate a PDF cell.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import closing
from decimal import Decimal
import json
from pathlib import Path
import re
import sqlite3

from reality_engine.db.readonly import connect_ro
from reality_engine.scripts import ar_settle as ar

STOCKS = {"assets", "liabilities", "equity", "receivables", "inventory", "cash"}
# Total first, then all signed addends. Never supply absent components as zeros.
INSTANT = (
    "Assets Equity Liabilities",
    "Assets CurrentAssets NoncurrentAssets",
    "Liabilities CurrentLiabilities NoncurrentLiabilities",
    "CashAndCashEquivalents CashAndCashEquivalentsCashFlowStatement",
    "CurrentFinancialAssets CurrentInvestments TradeReceivablesCurrent CashAndCashEquivalents "
    "BankBalanceOtherThanCashAndCashEquivalents LoansCurrent OtherCurrentFinancialAssets",
    "CurrentAssets Inventories CurrentFinancialAssets CurrentTaxAssets OtherCurrentAssets "
    "BiologicalAssetsOtherThanBearerPlants",
)
DURATION = (
    "Income RevenueFromOperations OtherIncome",
    "ProfitBeforeTax ProfitLossForPeriod TaxExpense",
    "TaxExpense CurrentTax DeferredTax",
    "Income ProfitBeforeExceptionalItemsAndTax Expenses",
    "Expenses CostOfMaterialsConsumed PurchasesOfStockInTrade "
    "ChangesInInventoriesOfFinishedGoodsWorkInProgressAndStockInTrade EmployeeBenefitExpense "
    "FinanceCosts DepreciationDepletionAndAmortisationExpense OtherExpenses",
    "FinanceCosts AdjustmentsForFinanceCosts",
    "DepreciationDepletionAndAmortisationExpense AdjustmentsForDepreciationAndAmortisationExpense",
    "IncreaseDecreaseInCashAndCashEquivalentsBeforeEffectOfExchangeRateChanges "
    "CashFlowsFromUsedInOperatingActivities CashFlowsFromUsedInInvestingActivities "
    "CashFlowsFromUsedInFinancingActivities",
)
EQUATIONS = [eq.split() for eq in INSTANT + DURATION]
INSTANT_TAGS = set(" ".join(INSTANT).split())
FLOW_TAGS = set(" ".join(DURATION).split())
BASES = {"Consolidated": "consolidated", "Standalone": "standalone", "Non-Consolidated": "standalone"}


def period_year(period: str, line: str, report: int) -> int | None:
    """Only the three target fiscal years, no quarter or inferred current-year fallback."""
    text = (period or "").strip().lower().replace("–", "-")
    single = re.fullmatch(r"fy\s*(?:20)?(\d\d)", text)
    span = re.fullmatch(r"(?:fy\s*)?(?:20)?(\d\d)\s*-\s*(?:20)?(\d\d)", text)
    if single:
        year = 2000 + int(single[1])
    elif span and int(span[1])+1 == int(span[2]):
        year = 2000 + int(span[2])
    elif line in STOCKS:
        date = re.fullmatch(
            r"(?:as (?:at|on) )?(?:march 31(?:st)?,? |31(?:st)? march,? |31[./-]03[./-])(20\d\d)", text)
        if not date:
            return None
        year = int(date[1])
    else:
        return None
    return year if year in ar.YEARS and year <= report else None


def support(line: str, values: dict[str, Decimal]) -> dict[str, str] | None:
    """Return one exact equation from one filing. The target must participate."""
    tag = ar.LINES[line][0]
    for equation in EQUATIONS:
        if tag not in equation or not all(k in values for k in equation):
            continue
        total, *parts = equation
        if values[total] == sum(values[k] for k in parts):
            return {k: str(values[k]) for k in equation}
    return None


def results(xb, isin, year, as_of):
    """Read only dated annual flows and closing balances. Keep revisions apart."""
    start, end = f"{year-1}-04-01", f"{year}-03-31"
    result = defaultdict(list)
    for file, scope, stamp in xb.execute("""
            SELECT file,consolidated,filing_ts FROM filings WHERE isin=? AND period_end=?
            AND fy_start=? AND fy_end=? AND audited='Audited' AND status='ok'
            AND filing_ts>=? AND filing_ts<=? ORDER BY filing_ts DESC,file""",
            (isin, end, start, end, end, as_of)).fetchall():
        if scope not in BASES or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?", stamp):
            continue
        values = {}
        conflicts = set()
        for tag, ctx, val in xb.execute("""
                SELECT concept,context,value FROM facts WHERE file=? AND unit='INR' AND value IS NOT NULL
                AND ((context='FourD' AND period_start=? AND period_end=? AND instant IS NULL)
                  OR (context='OneI' AND instant=? AND period_start IS NULL AND period_end IS NULL))""",
                (file, start, end, end)):
            if tag not in (INSTANT_TAGS if ctx == "OneI" else FLOW_TAGS):
                continue
            num = Decimal(str(val))
            if not num.is_finite() or (tag in values and values[tag] != num):
                conflicts.add(tag)
            values[tag] = num
        for tag in conflicts:
            del values[tag]
        result[BASES[scope]].append((file, stamp, values, conflicts))
    return result


def prove(line, raw, value, unit, filings):
    """No nearest year, relative tolerance, absolute-value comparison or inferred scale."""
    tag = ar.LINES[line][0]
    if not tag or tag not in INSTANT_TAGS | FLOW_TAGS:
        return "no direct filed equation", None
    # Without a table header, accept only canonical scale labels with standard
    # INR markers. No font substitutions, surrounding prose or currency inference.
    if not re.fullmatch(r"(?:(?:rs\.?|inr|₹)\s*)?(?:in )?"
                        r"(?:hundred|thousand|lac|lakh|million|crore|billion)s?", unit or "", re.I):
        return "unit needs page evidence", None
    multiplier = ar.scale(unit)
    printed = ar.number(raw)
    if not multiplier or not printed or printed != Decimal(str(value)):
        return "ambiguous amount or scale", None
    if len(printed.as_tuple().digits) < 3:
        return "low precision", None
    if not filings or tag not in filings[0][2]:
        return "no eligible dated filing cell", None
    file, stamp, latest, _ = filings[0]
    amount = latest[tag]
    if any(tag in conflict or (tag in vals and vals[tag] != amount) for _, _, vals, conflict in filings):
        return "conflicting filed values", None
    # Equality of signed amounts at the printed precision, with ties refused.
    half = Decimal(5).scaleb(printed.as_tuple().exponent - 1)
    if abs(amount/ar.SCALES[multiplier] - printed) >= half:
        return "amount differs from filing", None
    equation = support(line, latest)
    if not equation:
        return "no exact equation including line", None
    return "filed amount and equation", dict(
        filing=file, filing_ts=stamp, concept=tag, inr=str(amount), unit=multiplier,
        printed=str(printed), total=next(iter(equation)), equation=equation,
        context="OneI" if line in STOCKS else "FourD")


def supplement(source, facts, xb, out):
    """Keep the first pass immutable. Each output row has its original reason and proof route."""
    out.executescript("""
        CREATE TABLE reports(entity TEXT,year INTEGER,doc INTEGER,isin TEXT,filed TEXT,sha TEXT,
                             PRIMARY KEY(entity,year));
        CREATE TABLE settlement(fact_id INTEGER PRIMARY KEY,doc INTEGER,page INTEGER,line TEXT,
            period TEXT,basis TEXT,status TEXT,reason TEXT,proof TEXT,prior_reason TEXT,
            claim_year INTEGER,route TEXT);
        CREATE TABLE sessions(day TEXT PRIMARY KEY);
    """)
    out.executemany("INSERT INTO sessions VALUES (?)", source.execute("SELECT day FROM sessions"))
    reports = source.execute("SELECT entity,year,doc,isin,filed,sha FROM reports ORDER BY entity,year").fetchall()
    out.executemany("INSERT INTO reports VALUES (?,?,?,?,?,?)", reports)
    for _, year, doc, isin, filed, sha in reports:
        if doc is None:
            continue
        meta = facts.execute("SELECT isin,sha256,n_pages FROM ar_docs WHERE doc_id=?", (doc,)).fetchone()
        if not meta or sha != meta[1] or not sha:
            raise ValueError(f"source report changed: {doc}")
        by_year = {}
        pending = []
        for rid, p, line, period, basis, status, reason, proof in source.execute("""
                SELECT fact_id,page,line,period,basis,status,reason,proof FROM settlement WHERE doc=?""", (doc,)):
            prior = reason
            claim = period_year(period, line, year)
            route = None
            if status != "unproven":
                route = "page_and_filing"
            elif not isinstance(p, int) or not 1 <= p <= (meta[2] or 0):
                reason = "missing or invalid page"
            elif meta[0] != isin or prior == "identity mismatch":
                reason = "identity mismatch"
            elif claim is None:
                reason = "outside FY24-26 or unclear period"
            elif basis not in ("consolidated", "standalone"):
                reason = "missing basis"
            elif not ar.LINES[line][0] or line == "capex":
                reason = "no direct filed equation"
            elif prior == "annual filing disagrees":
                reason = "printed evidence conflicts with filing"
            else:
                row = facts.execute("""SELECT item,value_raw,value,unit,isin FROM ar_facts
                    WHERE rowid=? AND doc_id=? AND page=? AND period=? AND lower(basis)=?""",
                                    (rid, doc, p, period, basis)).fetchone()
                if not row or ar.label(row[0]) != line:
                    raise ValueError(f"source claim changed: {rid}")
                if row[4] != isin:
                    reason = "identity mismatch"
                else:
                    if claim not in by_year:
                        by_year[claim] = results(xb, isin, claim, filed)
                    reason, evidence = prove(line, *row[1:4], by_year[claim].get(basis, []))
                    if evidence:
                        evidence.update(item=row[0], year=claim, basis=basis, isin=isin,
                                        value_raw=row[1], stored_unit=row[3])
                        status, route = "proven", "filing_only"
                        proof = json.dumps(evidence, ensure_ascii=False)
            pending.append((rid, doc, p, line, period, basis, status, reason, proof, prior, claim, route))
        out.executemany("INSERT INTO settlement VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", pending)
    ar.coverage(out)
    out.execute("""CREATE VIEW reasons AS SELECT prior_reason,reason,status,count(*) AS n
                   FROM settlement GROUP BY prior_reason,reason,status""")


def build(data, baseline, target):
    with target.open("xb"):
        pass
    with (closing(connect_ro(baseline)) as source, closing(connect_ro(data / "ar_facts.db")) as facts,
          closing(connect_ro(data / "results_xbrl.db")) as xb, closing(sqlite3.connect(target)) as out):
        for db in (source, facts, xb):
            db.execute("BEGIN")
        out.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA temp_store=MEMORY;")
        supplement(source, facts, xb, out)
        out.commit()
        out.executescript("ANALYZE; PRAGMA journal_mode=DELETE;")
        print(out.execute("SELECT reason,count(*) FROM settlement GROUP BY reason ORDER BY 2 DESC").fetchall())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("data", "baseline", "target"):
        parser.add_argument(name, type=Path)
    build(**vars(parser.parse_args()))
