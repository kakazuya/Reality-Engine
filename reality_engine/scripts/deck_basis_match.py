"""Settle the unstated standalone/consolidated basis of presentation figures by matching
figures to India exchange XBRL filings in `results_xbrl.db` (T-258, second order).

Deterministic: no model calls, no writes to `results_xbrl.db` or any presentation store.
The XBRL store is read only through `reality_engine.db.readonly.connect_ro`.

A slide (page) is settled only when, for at least two distinct financial lines of the
same period, the slide's figure matches exactly one basis (standalone or consolidated)
and the two filed bases differ by clearly more than the match tolerance
(`>= 3%` and `> 3 * rounding_margin`), with no line matching the other basis.
Otherwise the basis stays unknown.

Rules, audit fields and the measured trial results are in `docs/DECK_BASIS_MATCH.md`.

    python -X utf8 -m reality_engine.scripts.deck_basis_match validate \
        --store T/store/decks.db --xbrl results_xbrl.db --out report.json
    python -X utf8 -m reality_engine.scripts.deck_basis_match apply \
        --store T/store/decks.db --xbrl results_xbrl.db --out side/basis_match.db
"""

from __future__ import annotations

import argparse
import collections
import json
import math
import re
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

from reality_engine.db.readonly import connect_ro

BASIS_SOURCE = "matched to filing"
PIT_WINDOW_HOURS = 72.0
REL_TOL = 0.01          # 1% of the figure
MIN_SEP = 0.03          # standalone and consolidated must differ by >= 3%
SEP_ROUNDING = 3.0      # and by > 3 * rounding margin
MIN_LINES = 2           # distinct lines in the same period

# measure_id -> XBRL duration concepts that carry the same line (any concept with entries
# on both bases is tried; a concept present on one basis only cannot separate the bases).
MONEY_CONCEPTS: dict[str, tuple[str, ...]] = {
    "revenue_from_operations": ("RevenueFromOperations", "Revenue"),
    "revenue.value": ("RevenueFromOperations", "Income"),
    "total_income": ("Income",),
    "pat": ("ProfitLossForPeriod", "ProfitLossForThePeriod",
            "ProfitOrLossAttributableToOwnersOfParent",
            "ProfitLossAfterTaxesMinorityInterestAndShareOfProfitLossOfAssociates"),
    "profit_before_tax": ("ProfitBeforeTax", "ProfitLossFromOrdinaryActivitiesBeforeTax"),
    "finance_cost": ("FinanceCosts", "InterestExpended"),
    "depreciation_and_amortisation_expense": (
        "DepreciationDepletionAndAmortisationExpense", "DepreciationAndAmortisationExpense"),
    "employee_benefits_expense": ("EmployeeBenefitExpense", "EmployeesCost"),
    "total_expenses": ("Expenses",),
    "other_income": ("OtherIncome",),
    "other_expenses": ("OtherExpenses",),
    "total_tax_expense": ("TaxExpense",),
    "current_tax": ("CurrentTax",),
    "deferred_tax": ("DeferredTax",),
    "raw_material_cost": ("CostOfMaterialsConsumed",),
    "purchases_of_finished_goods": ("PurchasesOfStockInTrade",),
    "changes_in_inventories": (
        "ChangesInInventoriesOfFinishedGoodsWorkInProgressAndStockInTrade",),
    "exceptional_items": ("ExceptionalItemsBeforeTax", "ExceptionalItems"),
    "profit_before_exceptional_items_and_tax": ("ProfitBeforeExceptionalItemsAndTax",),
    "share_of_profit_of_jv_and_associates": (
        "ShareOfProfitLossOfAssociatesAndJointVenturesAccountedForUsingEquityMethod",
        "ShareOfProfitLossOfAssociates"),
    "total_comprehensive_income": ("ComprehensiveIncomeForThePeriod",),
    "interest_income": ("InterestEarned",),
    "operating_expenses": ("OperatingExpenses",),
    "net_interest_income": ("NetInterestIncome",),
}

# point-in-time (balance sheet) measures: each alternative is a concept name, or a tuple
# of concepts summed within one filing (current + non-current borrowings, etc.).
POINT_CONCEPTS: dict[str, tuple] = {
    "total_assets": ("Assets",),
    "total_equity": ("Equity", "EquityAttributableToOwnersOfParent"),
    "net_worth": ("EquityAttributableToOwnersOfParent", "Equity"),
    "total_liabilities": ("Liabilities",),
    "total_equity_and_liabilities": ("EquityAndLiabilities",),
    "total_current_assets": ("CurrentAssets",),
    "current_assets": ("CurrentAssets",),
    "total_non_current_assets": ("NoncurrentAssets",),
    "non_current_assets": ("NoncurrentAssets",),
    "total_current_liabilities": ("CurrentLiabilities",),
    "current_liabilities": ("CurrentLiabilities",),
    "total_non_current_liabilities": ("NoncurrentLiabilities",),
    "non_current_liabilities": ("NoncurrentLiabilities",),
    "borrowings": ("Borrowings", ("BorrowingsCurrent", "BorrowingsNoncurrent")),
    "long_term_borrowings": ("BorrowingsNoncurrent",),
    "short_term_borrowings": ("BorrowingsCurrent",),
    "trade_receivables": (("TradeReceivablesCurrent", "TradeReceivablesNoncurrent"), "TradeReceivables"),
    "trade_payables": (("TradePayablesCurrent", "TradePayablesNoncurrent"), "TradePayables"),
    "inventories": ("Inventories",),
    "property_plant_and_equipment": ("PropertyPlantAndEquipment",),
    "cash_and_cash_equivalents": ("CashAndCashEquivalents",),
    "cash_and_bank_balances": (("CashAndCashEquivalents", "BankBalanceOtherThanCashAndCashEquivalents"),),
    "other_bank_balances": ("BankBalanceOtherThanCashAndCashEquivalents",),
    "investments": ("Investments", ("CurrentInvestments", "NoncurrentInvestments")),
    "current_investments": ("CurrentInvestments",),
    "non_current_investments": ("NoncurrentInvestments",),
    "equity_share_capital": ("EquityShareCapital",),
    "other_equity": ("OtherEquity",),
    "reserves_and_surplus": ("OtherEquity",),
    "non_controlling_interest": ("NonControllingInterest",),
    "goodwill": ("Goodwill",),
    "capital_work_in_progress": ("CapitalWorkInProgress",),
    "other_intangible_assets": ("OtherIntangibleAssets",),
    "other_current_assets": ("OtherCurrentAssets",),
    "other_non_current_assets": ("OtherNoncurrentAssets",),
    "other_current_liabilities": ("OtherCurrentLiabilities",),
    "other_non_current_liabilities": ("OtherNoncurrentLiabilities",),
    "other_financial_assets": ("OtherFinancialAssets",
                               ("OtherCurrentFinancialAssets", "OtherNoncurrentFinancialAssets")),
    "other_financial_liabilities": ("OtherFinancialLiabilities",
                                    ("OtherCurrentFinancialLiabilities", "OtherNoncurrentFinancialLiabilities")),
    "provisions": ("Provisions", ("ProvisionsCurrent", "ProvisionsNoncurrent")),
    "long_term_provisions": ("ProvisionsNoncurrent",),
    "short_term_provisions": ("ProvisionsCurrent",),
    "current_tax_assets_net": ("CurrentTaxAssetsNet", "CurrentTaxAssets"),
    "current_tax_liabilities_net": ("CurrentTaxLiabilitiesNet", "CurrentTaxLiabilities"),
    "deferred_tax_assets_net": ("DeferredTaxAssetsNet",),
    "deferred_tax_liabilities_net": ("DeferredTaxLiabilitiesNet",),
    "loans": ("Loans", ("LoansCurrent", "LoansNoncurrent")),
    "short_term_loans_and_advances": ("LoansCurrent",),
    "long_term_loans_and_advances": ("LoansNoncurrent",),
}

EPS_CONCEPTS: tuple[str, ...] = (
    "BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations",
    "BasicEarningsLossPerShareFromContinuingOperations",
    "DilutedEarningsLossPerShareFromContinuingAndDiscontinuedOperations",
    "DilutedEarningsLossPerShareFromContinuingOperations",
    "BasicEarningsPerShareBeforeExtraordinaryItems",
    "BasicEarningsPerShareAfterExtraordinaryItems",
    "DilutedEarningsPerShareBeforeExtraordinaryItems",
    "DilutedEarningsPerShareAfterExtraordinaryItems",
)

# Alias measure_ids that can describe the same accounting figure map to one canonical
# accounting line family. Distinct lines are counted by family (not by measure_id), and
# a settlement also needs >= 2 distinct matched XBRL values.
LINE_FAMILIES: dict[str, str] = {
    "revenue_from_operations": "revenue_income",
    "revenue.value": "revenue_income",
    "total_income": "revenue_income",
    "pat": "pat",
    "profit_before_tax": "profit_before_tax",
    "total_equity": "equity",
    "net_worth": "equity",
    "total_assets": "balance_sheet_total",
    "total_equity_and_liabilities": "balance_sheet_total",
    "other_equity": "other_equity",
    "reserves_and_surplus": "other_equity",
    "current_assets": "current_assets",
    "total_current_assets": "current_assets",
    "non_current_assets": "non_current_assets",
    "total_non_current_assets": "non_current_assets",
    "current_liabilities": "current_liabilities",
    "total_current_liabilities": "current_liabilities",
    "non_current_liabilities": "non_current_liabilities",
    "total_non_current_liabilities": "non_current_liabilities",
}


def line_family(measure_id: str | None) -> str:
    return LINE_FAMILIES.get(measure_id or "", measure_id or "")


def _spec_label(spec) -> str:
    return spec if isinstance(spec, str) else "+".join(spec)


def _spec_parts(spec) -> tuple[str, ...]:
    return (spec,) if isinstance(spec, str) else tuple(spec)


POINT_SPECS: tuple[tuple[str, object], ...] = tuple(
    (label, spec)
    for label, spec in dict.fromkeys(
        (_spec_label(s), s) for specs in POINT_CONCEPTS.values() for s in specs
    )
)

ALL_CONCEPTS = tuple(sorted({
    c for cs in MONEY_CONCEPTS.values() for c in cs
} | set(EPS_CONCEPTS) | {c for _, spec in POINT_SPECS for c in _spec_parts(spec)}))

DURATION_TYPES = {"quarter", "half", "nine_months", "year"}
# Currencies that are not rupees cannot be compared with the INR XBRL facts.
_NON_INR = re.compile(r"usd|us\$|\$|gbp|£|eur|€|chf|dollars?\b|\brp\b", re.I)
_INR_TEXT = re.compile(r"^(?:inr|rs\.?|₹|rupee[s]?|in\s+rs\.?)(?:\s*\(.*\))?$", re.I)
_MAGNITUDE = (
    (re.compile(r"crore|\bcrs?\.?\b|\bcr\b"), 1e7),
    (re.compile(r"lakh|\blacs?\.?\b|\blakhs?\b"), 1e5),
    (re.compile(r"\bmn\b|million"), 1e6),
    (re.compile(r"\bbn\b|billion"), 1e9),
    (re.compile(r"trillion|\btrn\b|\btn\b"), 1e12),
)
_NUMBER = re.compile(r"^[+-]?(?:\d[\d,]*(?:\.\d+)?|\.\d+)$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_ts(value) -> datetime | None:
    """A filing timestamp (ISO date or date and time, 'T' or space) as naive datetime."""
    if value in (None, ""):
        return None
    text = str(value).strip().replace(" ", "T")
    m = re.match(r"^(\d{4}-\d{2}-\d{2})(?:T(\d{2}):(\d{2})(?::(\d{2}))?)?", text)
    if not m:
        return None
    date_part, hh, mm, ss = m.groups()
    try:
        if hh is None:
            return datetime.fromisoformat(date_part + "T00:00:00")
        return datetime.fromisoformat(f"{date_part}T{hh}:{mm}:{ss or '00'}")
    except ValueError:
        return None


def public_time(row: dict) -> datetime | None:
    """Earliest trustworthy public timestamp of a filing: the first full exchange
    timestamp among broadcast_ts / filing_ts / dissem_ts; board_meeting only when no
    full timestamp exists (a date-only board meeting is treated as end of day 23:59:59)."""
    full = [t for k in ("broadcast_ts", "filing_ts", "dissem_ts")
            if (t := parse_ts(row.get(k))) is not None]
    if full:
        return min(full)
    raw = row.get("board_meeting")
    t = parse_ts(raw)
    if t is not None and len(str(raw).strip()) <= 10:
        t = t.replace(hour=23, minute=59, second=59)
    return t


def scale_factor(text) -> float | None:
    """Rupee factor of a printed money scale: crore/lakh/million/billion/trillion, or 1
    for plain rupees. None when the scale is missing, non-INR or not a money scale."""
    s = str(text or "").strip().lower()
    if not s:
        return None
    if _NON_INR.search(s):
        return None
    for rx, factor in _MAGNITUDE:
        if rx.search(s):
            return factor
    if _INR_TEXT.match(s) or s in ("rupees", "inr", "rs", "rs.", "₹"):
        return 1.0
    return None


def parse_amount(text) -> tuple[float, int] | None:
    """(number, decimal places) of a printed figure; None for formulas, ranges or words."""
    s = str(text or "").strip()
    if not s:
        return None
    s = re.sub(r"^(?:rs\.?|inr|₹|\$|us\$)\s*", "", s, flags=re.I)
    negative = False
    if s.startswith("(") and s.endswith(")"):
        negative = True
        s = s[1:-1].strip()
    elif s.startswith("(") or s.endswith(")"):
        return None
    s = re.sub(r"\s*(?:crores?|crs?\.?|lakhs?|lacs?\.?|million|mn|billion|bn|trillion)\s*$", "", s, flags=re.I).strip()
    s = s.replace(" ", "")
    if not _NUMBER.match(s):
        return None
    decimals = len(s.split(".", 1)[1]) if "." in s else 0
    try:
        value = float(s.replace(",", ""))
    except ValueError:
        return None
    if negative:
        value = -value
    return value, decimals


def xbrl_rounding_margin(decimals) -> float:
    """Half a unit of the XBRL fact's last reported decimal place, in rupees."""
    if decimals is None:
        return 0.0
    try:
        d = int(decimals)
    except (TypeError, ValueError):
        return 0.0  # 'INF' or non-numeric
    if d > 8:
        return 0.0
    return 0.5 * (10.0 ** (-d))


def normalise_deck_fact(row: dict) -> dict | None:
    """One presentation fact as an INR figure ready to compare, or None when its line,
    period, scale, amount or currency is not usable for the match."""
    measure = row.get("measure_id")
    if not measure or row.get("figure_kind") is not None:
        return None
    family = row.get("unit_family")
    ptype = row.get("period_type")
    currency = row.get("currency")
    if currency and not (re.search(r"inr|₹|rs\.?|rupee", str(currency), re.I)
                         and not _NON_INR.search(str(currency))):
        return None
    ps, pe = row.get("period_start"), row.get("period_end")

    if measure in MONEY_CONCEPTS:
        if family not in (None, "money") or ptype not in DURATION_TYPES:
            return None
        if not (isinstance(ps, str) and isinstance(pe, str) and _DATE.fullmatch(ps)
                and _DATE.fullmatch(pe) and pe > ps):
            return None
        amount = parse_amount(row.get("amount"))
        sc = row.get("scale") if row.get("scale") is not None else row.get("hint_scale")
        factor = scale_factor(sc)
        if amount is None or factor is None:
            return None
        number, decimals = amount
        value = number * factor
        kind, targets, unit = "duration", [(c, "INR") for c in MONEY_CONCEPTS[measure]], "INR"
        rounding = 0.5 * (10.0 ** -decimals) * factor
    elif measure in POINT_CONCEPTS:
        if family not in (None, "money") or ptype != "point":
            return None
        if not (isinstance(pe, str) and _DATE.fullmatch(pe)):
            return None
        if ps is not None and not (isinstance(ps, str) and _DATE.fullmatch(ps)):
            ps = None
        amount = parse_amount(row.get("amount"))
        sc = row.get("scale") if row.get("scale") is not None else row.get("hint_scale")
        factor = scale_factor(sc)
        if amount is None or factor is None:
            return None
        number, decimals = amount
        value = number * factor
        kind = "point"
        targets = [(_spec_label(s), "INR") for s in POINT_CONCEPTS[measure]]
        unit = "INR"
        rounding = 0.5 * (10.0 ** -decimals) * factor
    elif measure == "eps":
        if family not in (None, "money_per_unit") or ptype not in DURATION_TYPES:
            return None
        if not (isinstance(ps, str) and isinstance(pe, str) and _DATE.fullmatch(ps)
                and _DATE.fullmatch(pe) and pe > ps):
            return None
        amount = parse_amount(row.get("amount"))
        if amount is None:
            return None
        sc = str(row.get("scale") or row.get("unit") or "").strip().lower()
        if sc and (any(rx.search(sc) for rx, _ in _MAGNITUDE) or _NON_INR.search(sc)):
            return None
        number, decimals = amount
        value = number
        kind, targets, unit = "duration", [(c, "INRPerShare") for c in EPS_CONCEPTS], "INRPerShare"
        rounding = 0.5 * (10.0 ** -decimals)
    else:
        return None
    if not math.isfinite(value):
        return None
    return {
        "fact_id": row.get("id"),
        "page": row.get("page"),
        "measure_id": measure,
        "kind": kind,
        "targets": targets,
        "unit": unit,
        "value": value,
        "rounding": rounding,
        "period_start": ps if kind == "duration" else None,
        "period_end": pe,
        "period_type": ptype,
        "amount": row.get("amount"),
        "scale": sc,
    }


class XbrlReader:
    """Read-only access to `results_xbrl.db` through `connect_ro`, cached per ISIN/file."""

    FILING_SQL = """
        SELECT f.file, f.taxonomy, f.consolidated, f.period_start, f.period_end,
               f.fy_start, f.fy_end, f.index_period, f.board_meeting,
               f.broadcast_ts, f.dissem_ts, f.filing_ts, f.status
        FROM filings_isin fi JOIN filings f ON f.file = fi.file
        WHERE fi.isin = ? AND fi.same_issuer = 1 AND f.status = 'ok'
    """

    def __init__(self, path: str | Path, timeout_s: float = 30.0):
        self.path = Path(path)
        self.db = connect_ro(self.path, timeout_s=timeout_s)
        self._filings: dict[str, list[dict]] = {}
        self._facts: dict[str, dict[str, list[dict]]] = {}

    def close(self) -> None:
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def filings(self, isin: str) -> list[dict]:
        if isin not in self._filings:
            rows = self.db.execute(self.FILING_SQL, (isin,)).fetchall()
            cols = ("file", "taxonomy", "consolidated", "period_start", "period_end", "fy_start",
                    "fy_end", "index_period", "board_meeting", "broadcast_ts", "dissem_ts",
                    "filing_ts", "status")
            out = []
            for r in rows:
                d = dict(zip(cols, r))
                c = d["consolidated"]
                if c == "Consolidated":
                    d["basis"] = "consolidated"
                elif c in ("Non-Consolidated", "Standalone"):
                    d["basis"] = "standalone"
                else:
                    continue
                d["public_time"] = public_time(d)
                if d["public_time"] is None:
                    continue
                out.append(d)
            self._filings[isin] = out
        return self._filings[isin]

    def facts(self, file: str) -> dict[str, list[dict]]:
        """{context: [fact, ...]} for OneD/FourD/OneI/FourI facts of one filing."""
        if file not in self._facts:
            rows = self.db.execute(
                "SELECT context, concept, value, unit, decimals, instant FROM facts "
                "WHERE file = ? AND context IN ('OneD', 'FourD', 'OneI', 'FourI') "
                "AND unit IN ('INR', 'INRPerShare')",
                (file,)).fetchall()
            by: dict[str, list[dict]] = collections.defaultdict(list)
            for ctx, concept, value, unit, decimals, instant in rows:
                if concept not in ALL_CONCEPTS or value is None:
                    continue
                try:
                    v = float(value)
                except (TypeError, ValueError):
                    continue
                if not math.isfinite(v):
                    continue
                by[ctx].append({"concept": concept, "value": v, "unit": unit,
                                "decimals": decimals, "instant": instant})
            self._facts[file] = dict(by)
        return self._facts[file]


def _period_maps(filings: list[dict], xbrl: XbrlReader, kind: str,
                 period_start: str | None, period_end: str, known_at: datetime,
                 pit_hours: float):
    """Per-basis values for one deck period, from filings public by known_at + pit_hours.

    Returns ({basis: {label: [entry, ...]}}, diagnostics). Each entry is
    {value, unit, decimals, file, filing_date, delta_hours}.
    """
    cutoff = known_at + timedelta(hours=pit_hours)
    end_filings = [f for f in filings if f["basis"] in ("standalone", "consolidated")
                   and f["period_end"] == period_end]
    raw_basis = {f["basis"] for f in end_filings}
    maps: dict[str, dict[str, list[dict]]] = {"standalone": {}, "consolidated": {}}
    seen_basis_all: set[str] = set()
    eligible_files: set[str] = set()
    for f in end_filings:
        # which context(s) carry this exact period?
        contexts: list[str] = []
        if kind == "duration":
            if f["period_start"] == period_start and f["period_end"] == period_end:
                contexts = ["OneD"]
            elif f["fy_start"] == period_start and f["period_end"] == period_end:
                contexts = ["FourD"]
        else:
            contexts = ["OneI", "FourI"]
        if not contexts:
            continue
        facts_by_file = xbrl.facts(f["file"])
        if kind == "duration":
            ctx = contexts[0]
            facts = facts_by_file.get(ctx) or []
            if not facts:
                continue
        else:
            facts = [x for c in contexts for x in (facts_by_file.get(c) or [])
                     if x.get("instant") == period_end]
            if not facts:
                continue
        seen_basis_all.add(f["basis"])
        if f["public_time"] > cutoff:
            continue
        eligible_files.add(f["file"])
        delta_h = (f["public_time"] - known_at).total_seconds() / 3600.0
        base = {"file": f["file"], "filing_date": f["public_time"], "delta_hours": delta_h}

        def add(label: str, values: list[dict]):
            for v in values:
                maps[f["basis"]].setdefault(label, []).append({
                    "value": v["value"], "unit": v["unit"], "decimals": v["decimals"],
                    **base,
                })

        if kind == "duration":
            for fact in facts:
                maps[f["basis"]].setdefault(fact["concept"], []).append({
                    "value": fact["value"], "unit": fact["unit"], "decimals": fact["decimals"],
                    **base,
                })
        else:
            by_concept: dict[str, list[dict]] = collections.defaultdict(list)
            for fact in facts:
                by_concept[fact["concept"]].append(fact)
            for label, spec in POINT_SPECS:
                parts = _spec_parts(spec)
                if len(parts) == 1:
                    entries = by_concept.get(parts[0]) or []
                    if entries:
                        add(label, entries[:1])
                else:
                    present = [by_concept[p][0] for p in parts if by_concept.get(p)]
                    if present and all(e["unit"] == "INR" for e in present):
                        dec = [e["decimals"] for e in present if e["decimals"] is not None]
                        try:
                            decimals = min(int(d) for d in dec) if dec else None
                        except (TypeError, ValueError):
                            decimals = None
                        add(label, [{
                            "value": sum(e["value"] for e in present), "unit": "INR",
                            "decimals": decimals,
                        }])
    diag = {
        "raw_bases": sorted(raw_basis),
        "period_bases": sorted(seen_basis_all),
        "eligible_bases": sorted(b for b, m in maps.items() if m),
        "eligible_files": eligible_files,
        "single_basis_only": len(seen_basis_all) == 1,
        "pit_blocked": bool(seen_basis_all) and bool(end_filings) and not eligible_files,
    }
    return maps, diag


def _sep_ok(a: float, b: float, deck_rounding: float, da, db) -> bool:
    diff = abs(a - b)
    scale = max(abs(a), abs(b))
    if scale > 0 and diff < MIN_SEP * scale:
        return False
    margin = deck_rounding + xbrl_rounding_margin(da) + xbrl_rounding_margin(db)
    if diff <= SEP_ROUNDING * margin:
        return False
    return diff > 0


def _match_concept(deck_val: float, deck_rounding: float, sa_vals: list[dict], co_vals: list[dict]):
    """Return (basis, detail) where basis is 'standalone'/'consolidated' on unique
    separating evidence, 'ambiguous' when the value matches both separating bases, else None.

    A zero deck figure or a zero matched XBRL value is never evidence. Every opposite
    revision must satisfy the separation check (not just one of them).
    """
    if deck_val == 0 or not sa_vals or not co_vals:
        return None, None
    # all revisions on the two bases must differ clearly; one near-equal opposite revision
    # invalidates the line rather than letting any single revision carry the match
    if not all(_sep_ok(s["value"], c["value"], deck_rounding, s["decimals"], c["decimals"])
               for s in sa_vals for c in co_vals):
        return None, None

    def hits(vals):
        got = []
        for e in vals:
            if e["value"] == 0:  # zero filed value is never matching evidence
                continue
            tol = max(REL_TOL * max(abs(deck_val), abs(e["value"])),
                      deck_rounding + xbrl_rounding_margin(e["decimals"]))
            if abs(deck_val - e["value"]) <= tol:
                got.append(e)
        return got

    sa_hits, co_hits = hits(sa_vals), hits(co_vals)
    if sa_hits and co_hits:
        return "ambiguous", None
    used = list(sa_vals) + list(co_vals)
    if sa_hits:
        h = sorted(sa_hits, key=lambda e: (e["filing_date"], e["file"]))[0]
        opp = list(co_vals)
        o = min(opp, key=lambda e: abs(e["value"] - h["value"]))
        return "standalone", {"matched": h, "opposite": o, "opposite_entries": opp, "used_entries": used}
    if co_hits:
        h = sorted(co_hits, key=lambda e: (e["filing_date"], e["file"]))[0]
        opp = list(sa_vals)
        o = min(opp, key=lambda e: abs(e["value"] - h["value"]))
        return "consolidated", {"matched": h, "opposite": o, "opposite_entries": opp, "used_entries": used}
    return None, None


def _detail_from_match(detail: dict, ln: dict, measure: str, label: str, ps, pe) -> dict:
    """Audit detail for one matched line; filing_date is the latest public timestamp of
    every matched AND opposite filing used in the match/separation decision."""
    h, o = detail["matched"], detail["opposite"]
    used = detail["used_entries"]
    opp_list = detail["opposite_entries"]
    max_dt = max(e["filing_date"] for e in used)
    max_dh = max(e["delta_hours"] for e in used)
    return {
        "fact_id": ln["fact_id"], "measure_id": measure, "family": line_family(measure),
        "concept": label, "deck_value": ln["value"], "deck_amount": ln["amount"],
        "deck_scale": ln["scale"], "period_type": ln["period_type"],
        "period_start": ps, "period_end": pe,
        "filing_file": h["file"], "filing_date": max_dt.isoformat(),
        "delta_hours": round(max_dh, 2),
        "matched_filing_date": h["filing_date"].isoformat(),
        "matched_delta_hours": round(h["delta_hours"], 2),
        "xbrl_value": h["value"], "opposite_value": o["value"], "opposite_file": o["file"],
        "opposite_files": sorted({e["file"] for e in opp_list}),
        "used_files": sorted({e["file"] for e in used}),
    }


def _merge_detail_votes(votes: list[dict]) -> dict:
    first = dict(votes[0])
    first["filing_date"] = max(d["filing_date"] for d in votes)
    first["delta_hours"] = max(d["delta_hours"] for d in votes)
    first["used_files"] = sorted({f for d in votes for f in d["used_files"]})
    first["opposite_files"] = sorted({f for d in votes for f in d.get("opposite_files", [])})
    return first


def _printed_basis_of_fact(f: dict) -> str | None:
    """Printed basis of a store fact, ignoring deck_default hints."""
    if f.get("basis_source") in (None, "", "deck_default"):
        return None
    bv = f.get("basis_value")
    if bv in ("standalone", "consolidated"):
        return bv
    text = str(f.get("basis") or "").lower()
    alone = bool(re.search(r"stand[\s-]?alone", text))
    group = "consolidat" in text
    if alone and group:
        return "both"
    return "standalone" if alone else "consolidated" if group else None


def _page_prints_opposite(page_facts: list[dict], basis: str) -> bool:
    opposite = "consolidated" if basis == "standalone" else "standalone"
    for f in page_facts:
        pb = _printed_basis_of_fact(f)
        if pb == opposite or pb == "both":
            return True
    return False


def _row_in_inr(f: dict) -> bool:
    """INR / non-USD row: skip USD and any other foreign-currency row."""
    for k in ("currency", "unit", "scale", "hint_scale"):
        text = str(f.get(k) or "")
        if text and _NON_INR.search(text):
            return False
    cur = str(f.get("currency") or "").strip()
    if cur and not re.search(r"inr|₹|rs\.?|rupee", cur, re.I):
        return False
    return True


def _line_has_opposite_vote(ln: dict, maps: dict, opposite: str) -> bool:
    for label, unit in ln["targets"]:
        sa_vals = [v for v in (maps.get("standalone", {}).get(label) or []) if v["unit"] == unit]
        co_vals = [v for v in (maps.get("consolidated", {}).get(label) or []) if v["unit"] == unit]
        if not sa_vals or not co_vals:
            continue
        basis, _ = _match_concept(ln["value"], ln["rounding"], sa_vals, co_vals)
        if basis == opposite or basis == "ambiguous":
            return True
    return False


def settle_deck(isin: str, known_at, facts: list[dict], xbrl: XbrlReader,
                pit_hours: float = PIT_WINDOW_HOURS, min_lines: int = MIN_LINES) -> dict:
    """Settle basis per slide (page) of one presentation, blind to any printed basis.

    facts: presentation fact dicts with id, page, measure_id, unit_family, figure_kind,
           amount, unit, scale, hint_scale, currency, period_type, period_start, period_end.
    Returns {'pages': {page: decision}, 'reason': deck-level reason, ...}.
    """
    known = parse_ts(known_at)
    deck_filings = xbrl.filings(isin) if isin else []
    lines = []
    for raw in facts:
        norm = normalise_deck_fact(raw)
        if norm is not None:
            lines.append(norm)
    by_page: dict = collections.defaultdict(list)
    for ln in lines:
        by_page[ln["page"]].append(ln)

    period_cache: dict[tuple, tuple] = {}
    pages_out: dict = {}
    all_periods = sorted({(ln["kind"], ln["period_start"], ln["period_end"]) for ln in lines})
    for kind, ps, pe in all_periods:
        if known is None:
            period_cache[(kind, ps, pe)] = ({}, {"raw_bases": [], "period_bases": [],
                                                  "eligible_bases": [], "eligible_files": set(),
                                                  "single_basis_only": False, "pit_blocked": False})
        else:
            period_cache[(kind, ps, pe)] = _period_maps(deck_filings, xbrl, kind, ps, pe, known, pit_hours)

    raw_by_id = {f["id"]: f for f in facts if f.get("id") is not None}
    raw_by_page: dict = collections.defaultdict(list)
    for f in facts:
        raw_by_page[f.get("page")].append(f)

    for page in sorted(by_page):
        page_lines = by_page[page]
        line_votes: list[dict] = []
        conflicts: list[str] = []
        ambiguous_lines: list[dict] = []
        diag_periods: dict = {}

        # group facts by (kind, period, measure) so the same line read twice counts once
        grouped: dict[tuple, list[dict]] = collections.defaultdict(list)
        for ln in page_lines:
            grouped[(ln["kind"], ln["period_start"], ln["period_end"], ln["measure_id"])].append(ln)
        for (kind, ps, pe, measure), gl in sorted(grouped.items(),
                                                  key=lambda kv: (kv[0][0], kv[0][1] or "", kv[0][2], kv[0][3])):
            maps, diag = period_cache[(kind, ps, pe)]
            diag_periods[f"{ps}..{pe}"] = {
                "period_bases": diag["period_bases"], "eligible_bases": diag["eligible_bases"],
                "single_basis_only": diag["single_basis_only"], "pit_blocked": diag["pit_blocked"],
            }
            basis_votes: list[tuple[str, dict]] = []
            line_ambiguous = False
            group_bases: set[str] = set()
            for ln in gl:
                for label, unit in ln["targets"]:
                    sa_vals = [v for v in (maps["standalone"].get(label) or []) if v["unit"] == unit]
                    co_vals = [v for v in (maps["consolidated"].get(label) or []) if v["unit"] == unit]
                    if not sa_vals or not co_vals:
                        continue
                    basis, detail = _match_concept(ln["value"], ln["rounding"], sa_vals, co_vals)
                    if basis == "ambiguous":
                        line_ambiguous = True
                        continue
                    if basis:
                        group_bases.add(basis)
                        basis_votes.append((basis, _detail_from_match(
                            detail, ln, measure, label, ps, pe)))
            if line_ambiguous:
                ambiguous_lines.append({"measure_id": measure, "period_start": ps, "period_end": pe})
                continue
            if len(group_bases) > 1:
                conflicts.append(f"{measure} {ps}..{pe}: matches both bases")
                continue
            if not group_bases:
                continue
            basis = next(iter(group_bases))
            my_votes = [d for b, d in basis_votes if b == basis]
            line_votes.append({"kind": kind, "period_start": ps, "period_end": pe,
                               "measure_id": measure, "family": line_family(measure),
                               "basis": basis, "detail": _merge_detail_votes(my_votes),
                               "fact_ids": sorted({d["fact_id"] for d in my_votes})})

        # page decision: ONLY the slide's latest period may qualify to settle; all
        # older-period votes are vetoes only (an opposite-basis older-period match blocks).
        reason = "no_match"
        basis_value = None
        chosen = None
        chosen_pkey = None
        chosen_details: list[dict] = []
        page_periods = {(k[0], k[1], k[2]) for k in grouped}
        latest_end = max((p[2] for p in page_periods), default=None)
        if conflicts:
            reason = "conflict"
        elif ambiguous_lines:
            reason = "ambiguous"
        elif line_votes:
            by_basis_period_families: dict[tuple, set] = collections.defaultdict(set)
            by_basis_period_values: dict[tuple, set] = collections.defaultdict(set)
            basis_totals = collections.Counter()
            for v in line_votes:
                pkey = (v["kind"], v["period_start"], v["period_end"])
                by_basis_period_families[(v["basis"], pkey)].add(line_family(v["measure_id"]))
                by_basis_period_values[(v["basis"], pkey)].add(round(v["detail"]["xbrl_value"], 2))
                basis_totals[v["basis"]] += 1
            if len(basis_totals) > 1:
                reason = "conflict"
            else:
                b = next(iter(basis_totals))
                qualifying = []
                for (bb, pkey), fams in by_basis_period_families.items():
                    if bb != b or pkey[2] != latest_end:
                        continue
                    if len(fams) >= min_lines and len(by_basis_period_values[(bb, pkey)]) >= min_lines:
                        qualifying.append((pkey, fams))
                if qualifying:
                    qualifying.sort(key=lambda x: (-len(x[1]),
                                                   -len(by_basis_period_values[(b, x[0])]),
                                                   x[0][0], x[0][1] or "", x[0][2]))
                    chosen_pkey, _ = qualifying[0]
                    basis_value = b
                    reason = "settled"
                    chosen = (chosen_pkey[1], chosen_pkey[2])
                    chosen_details = [v["detail"] for v in line_votes
                                      if v["basis"] == b and (v["kind"], v["period_start"], v["period_end"]) == chosen_pkey]
                else:
                    reason = "few_lines_same_period"
        if not page_lines:
            reason = "no_measure_lines"
        elif not line_votes and not conflicts and not ambiguous_lines:
            if not deck_filings:
                reason = "no_xbrl_filing"
            else:
                any_period = any(d["period_bases"] for d in diag_periods.values())
                any_eligible = any(d["eligible_bases"] for d in diag_periods.values())
                single_only = any(d["single_basis_only"] for d in diag_periods.values())
                pit_blocked = any(d["pit_blocked"] for d in diag_periods.values())
                if not any_period:
                    reason = "no_period_filing"
                elif single_only:
                    reason = "single_basis_only"
                elif not any_eligible or pit_blocked:
                    reason = "pit_window"
                else:
                    reason = "no_match"
        decision = {
            "page": page, "basis": basis_value, "reason": reason,
            "source": BASIS_SOURCE if basis_value else None,
            "period_start": chosen[0] if chosen else None,
            "period_end": chosen[1] if chosen else None,
            "matched_lines": chosen_details,
            "n_lines": 0, "n_values": 0,
            "filing_file": None, "filing_date": None, "delta_hours": None,
        }
        if chosen_details and chosen_pkey:
            all_vote_details = [v["detail"] for v in line_votes]
            max_filing_date = max(d["filing_date"] for d in all_vote_details)
            max_delta = max(d["delta_hours"] for d in all_vote_details)
            used_files_all = sorted({fn for d in all_vote_details for fn in d["used_files"]})
            families = {line_family(d["measure_id"]) for d in chosen_details}
            values = {round(d["xbrl_value"], 2) for d in chosen_details}
            rep = min(chosen_details, key=lambda d: (d["matched_filing_date"], d["filing_file"]))
            decision.update(filing_file=rep["filing_file"], filing_date=max_filing_date,
                            delta_hours=max_delta,
                            filing_files=sorted({d["filing_file"] for d in chosen_details}),
                            used_files=used_files_all,
                            n_lines=len(families), n_values=len(values))
        # B4 scoping: stamp only facts the evidence covers, for the exact matched period
        # or comparative columns in the same table box without opposite-basis evidence.
        stamp_matched: list[int] = []
        stamp_comp: list[int] = []
        skipped_opposite = False
        if basis_value and chosen_pkey:
            raw_page = raw_by_page.get(page, [])
            if _page_prints_opposite(raw_page, basis_value):
                skipped_opposite = True
            else:
                matched_ids: set = set()
                for v in line_votes:
                    if v["basis"] == basis_value and (v["kind"], v["period_start"], v["period_end"]) == chosen_pkey:
                        matched_ids.update(v.get("fact_ids") or [v["detail"]["fact_id"]])
                matched_regions: set[str] = set()
                for fid in matched_ids:
                    rf = raw_by_id.get(fid)
                    if rf and rf.get("region") not in (None, ""):
                        matched_regions.add(str(rf.get("region")))
                chosen_types = {d.get("period_type") for d in chosen_details if d.get("period_type")}
                kind, ps, pe = chosen_pkey
                opposite = "consolidated" if basis_value == "standalone" else "standalone"
                for f in raw_page:
                    if f.get("basis_source") not in (None, "") or f.get("basis_value") not in (None, ""):
                        continue
                    if f.get("scope_value") not in ("company", "", None):
                        continue
                    if not _row_in_inr(f):
                        continue
                    pe_f = f.get("period_end")
                    if not pe_f:
                        continue
                    if f.get("nature") not in ("actual", "adjusted"):
                        continue
                    is_mp = False
                    if pe_f == pe and f.get("period_type") in chosen_types:
                        if kind == "point":
                            is_mp = (f.get("period_type") == "point")
                        else:
                            is_mp = (f.get("period_start") == ps)
                    if is_mp:
                        stamp_matched.append(f["id"])
                        continue
                    if f.get("region") not in (None, "") and f.get("region") in matched_regions:
                        norm = normalise_deck_fact(f)
                        opp_vote = False
                        if norm is not None:
                            pkey = (norm["kind"], norm["period_start"], norm["period_end"])
                            maps = period_cache.get(pkey, ({}, {}))[0]
                            opp_vote = _line_has_opposite_vote(norm, maps, opposite)
                        if not opp_vote:
                            stamp_comp.append(f["id"])
        decision["stamp_matched_period"] = sorted(set(stamp_matched))
        decision["stamp_same_table"] = sorted(set(stamp_comp))
        decision["printed_opposite_skipped"] = skipped_opposite
        pages_out[str(page)] = decision

    settled_pages = [p for p in pages_out.values() if p["basis"]]
    if settled_pages:
        bases = sorted({p["basis"] for p in settled_pages})
        deck_reason = "settled_mixed_slides" if len(bases) > 1 else f"settled_{bases[0]}"
    else:
        deck_reason = "unknown"
    return {
        "isin": isin, "known_at": str(known_at), "pages": pages_out,
        "settled_pages": len(settled_pages), "settled_bases": sorted({p["basis"] for p in settled_pages}),
        "reason": deck_reason,
    }


STORE_FACT_SQL = """
    SELECT f.id, f.deck_id, f.page, f.region, f.metric, f.amount, f.unit, f.scale, f.hint_scale,
           f.currency, f.period_type, f.period_start, f.period_end, f.figure_kind,
           f.basis_value, f.basis_source, f.scope_value, f.nature, f.basis,
           m.measure_id, m.unit_family
    FROM fact f LEFT JOIN measure_name m ON m.metric = f.metric
    WHERE f.not_a_fact IS NULL AND f.doubt IS NULL
"""


def load_deck_facts(store_db, only_deck_id: int | None = None) -> tuple[dict, dict]:
    """Read presentations and their facts from a decks store (read-only via connect_ro)."""
    own = isinstance(store_db, (str, Path))
    db = connect_ro(store_db) if own else store_db
    try:
        if only_deck_id is None:
            decks = db.execute("SELECT id, sha256, isin, symbol, company_name, known_at FROM deck").fetchall()
        else:
            decks = db.execute("SELECT id, sha256, isin, symbol, company_name, known_at FROM deck WHERE id=?",
                               (only_deck_id,)).fetchall()
        cols = ("id", "sha256", "isin", "symbol", "company_name", "known_at")
        deck_rows = {r[0]: dict(zip(cols, r)) for r in decks}
        sql = STORE_FACT_SQL + (" AND f.deck_id = ?" if only_deck_id is not None else "")
        args = (only_deck_id,) if only_deck_id is not None else ()
        fcols = ("id", "deck_id", "page", "region", "metric", "amount", "unit", "scale", "hint_scale",
                 "currency", "period_type", "period_start", "period_end", "figure_kind",
                 "basis_value", "basis_source", "scope_value", "nature", "basis",
                 "measure_id", "unit_family")
        facts_by_deck: dict[int, list[dict]] = collections.defaultdict(list)
        for r in db.execute(sql, args).fetchall():
            d = dict(zip(fcols, r))
            facts_by_deck[d["deck_id"]].append(d)
        return deck_rows, facts_by_deck
    finally:
        if own:
            db.close()


def settle_store(store_db, xbrl_db, pit_hours: float = PIT_WINDOW_HOURS,
                 min_lines: int = MIN_LINES, only_deck_id: int | None = None) -> dict:
    """Run the blind matcher over every presentation in a decks store."""
    deck_rows, facts_by_deck = load_deck_facts(store_db, only_deck_id)
    out: dict = {}
    with XbrlReader(xbrl_db) as xbrl:
        for deck_id, deck in sorted(deck_rows.items()):
            res = settle_deck(deck["isin"] or "", deck["known_at"], facts_by_deck.get(deck_id, []),
                              xbrl, pit_hours, min_lines)
            res.update(deck_id=deck_id, sha256=deck["sha256"], symbol=deck["symbol"],
                       company_name=deck["company_name"])
            out[deck["sha256"]] = res
    return out


SCHEMA = """
CREATE TABLE IF NOT EXISTS basis_match(
    deck_id INTEGER NOT NULL, sha256 TEXT, page INTEGER NOT NULL, basis_value TEXT NOT NULL,
    basis_source TEXT NOT NULL, filing_file TEXT, filing_date TEXT, delta_hours REAL,
    period_start TEXT, period_end TEXT, n_lines INTEGER, matched_lines TEXT,
    reason TEXT, known_at TEXT, isin TEXT, symbol TEXT,
    PRIMARY KEY(deck_id, page)
);
CREATE TABLE IF NOT EXISTS basis_match_fact(
    fact_id INTEGER PRIMARY KEY, deck_id INTEGER, sha256 TEXT, page INTEGER,
    basis_value TEXT NOT NULL, basis_source TEXT NOT NULL, filing_file TEXT,
    filing_date TEXT, delta_hours REAL, matched_lines TEXT
);
"""


def apply_side_db(out_db: str | Path, results: dict, facts_by_deck: dict | None = None) -> dict:
    """Write the blind decisions into a side DB (never into a presentation store)."""
    out = Path(out_db)
    out.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(out)
    counts = collections.Counter(matched_period_facts=0, same_table_facts=0)
    try:
        db.executescript(SCHEMA)
        db.execute("DELETE FROM basis_match")
        db.execute("DELETE FROM basis_match_fact")
        for sha, res in sorted(results.items()):
            for page_str, dec in res["pages"].items():
                if not dec["basis"]:
                    continue
                page = int(page_str)
                db.execute(
                    "INSERT OR REPLACE INTO basis_match VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (res["deck_id"], sha, page, dec["basis"], BASIS_SOURCE, dec["filing_file"],
                     dec["filing_date"], dec["delta_hours"], dec["period_start"], dec["period_end"],
                     dec["n_lines"], json.dumps(dec["matched_lines"], ensure_ascii=False),
                     dec["reason"], res["known_at"], res["isin"], res["symbol"]))
                counts["pages"] += 1
                if facts_by_deck:
                    by_id = {f["id"]: f for f in facts_by_deck.get(res["deck_id"], [])}
                    for category, key in (("matched_period_facts", "stamp_matched_period"),
                                          ("same_table_facts", "stamp_same_table")):
                        for fid in dec.get(key) or []:
                            f = by_id.get(fid)
                            if f is None or f.get("page") != page:
                                continue
                            db.execute(
                                "INSERT OR REPLACE INTO basis_match_fact VALUES(?,?,?,?,?,?,?,?,?,?)",
                                (fid, res["deck_id"], sha, page, dec["basis"], BASIS_SOURCE,
                                 dec["filing_file"], dec["filing_date"], dec["delta_hours"],
                                 json.dumps(dec["matched_lines"], ensure_ascii=False)))
                            counts["facts"] += 1
                            counts[category] += 1
        db.commit()
    finally:
        db.close()
    return dict(counts)


def _wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return 0.0, 0.0
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return max(0.0, centre - half), min(1.0, centre + half)


def _is_matchable_measure(measure) -> bool:
    return measure in MONEY_CONCEPTS or measure in POINT_CONCEPTS or measure == "eps"


def validate(store_db, xbrl_db, pit_hours: float = PIT_WINDOW_HOURS,
             min_lines: int = MIN_LINES) -> dict:
    """Hidden-basis gold test + coverage report on a trial store.

    Printed basis labels are never passed to the matcher; they are read separately here
    only to compare against the blind decisions.
    """
    deck_rows, facts_by_deck = load_deck_facts(store_db)
    results = {}
    single_basis_only_xbrl: dict[int, bool] = {}
    with XbrlReader(xbrl_db) as xbrl:
        for deck_id, deck in sorted(deck_rows.items()):
            res = settle_deck(deck["isin"] or "", deck["known_at"],
                              facts_by_deck.get(deck_id, []), xbrl, pit_hours, min_lines)
            res.update(deck_id=deck_id, sha256=deck["sha256"], symbol=deck["symbol"],
                       company_name=deck["company_name"])
            results[deck["sha256"]] = res
            by_period: dict[tuple, set] = collections.defaultdict(set)
            for f in xbrl.filings(deck["isin"] or ""):
                if f["period_start"] and f["period_end"]:
                    by_period[(f["period_start"], f["period_end"])].add(f["basis"])
            single_basis_only_xbrl[deck_id] = bool(by_period) and not any(
                len(b) >= 2 for b in by_period.values())

    own = isinstance(store_db, (str, Path))
    db = connect_ro(store_db) if own else store_db
    printed = collections.defaultdict(lambda: collections.defaultdict(set))
    printed_rows = db.execute("""
        SELECT f.deck_id, f.page, f.basis_value, f.basis_source, f.metric, f.id, m.measure_id
        FROM fact f LEFT JOIN measure_name m ON m.metric = f.metric
        WHERE f.not_a_fact IS NULL AND f.doubt IS NULL
          AND f.basis_source IS NOT NULL AND f.basis_source != 'deck_default'
          AND f.basis_value IN ('standalone', 'consolidated')
    """).fetchall()
    for deck_id, page, bv, bs, metric, fid, measure_id in printed_rows:
        # only printed labels on financial figure lines count as gold truth; words such as
        # "standalone BESS" on narrative rows are not a statement of accounting basis
        if not _is_matchable_measure(measure_id):
            continue
        printed[(deck_id, page)][bv].add(fid)
    if own:
        db.close()

    sha_by_deck = {r["deck_id"]: s for s, r in results.items()}
    gold = {"decided": 0, "right": 0, "wrong": 0, "errors": [], "pages": 0,
            "skipped_mixed": 0, "mixed_settled": []}
    for (deck_id, page), bases in sorted(printed.items()):
        sha = sha_by_deck.get(deck_id)
        dec = results.get(sha, {}).get("pages", {}).get(str(page)) if sha else None
        if len(bases) != 1:
            gold["skipped_mixed"] += 1
            if dec and dec["basis"]:
                gold["mixed_settled"].append({"deck_id": deck_id, "page": page,
                                              "settled": dec["basis"], "printed": sorted(bases)})
            continue
        gold["pages"] += 1
        truth = next(iter(bases))
        if dec and dec["basis"]:
            gold["decided"] += 1
            if dec["basis"] == truth:
                gold["right"] += 1
            else:
                gold["wrong"] += 1
                gold["errors"].append({
                    "deck_id": deck_id, "symbol": results[sha]["symbol"], "page": page,
                    "truth": truth, "settled": dec["basis"], "reason": dec["reason"],
                    "matched_lines": dec["matched_lines"], "known_at": results[sha]["known_at"],
                })

    decks_settled = 0
    decks_unstated_settled = 0
    decks_unknown_reasons = collections.Counter()
    pages_settled = 0
    pages_unstated_settled = 0
    matched_period_facts = 0
    same_table_facts = 0
    matchable_facts_settled = 0
    skipped_printed_opposite_pages = 0
    page_reasons_all = collections.Counter()
    deck_details = []
    for sha, res in sorted(results.items()):
        deck_id = res["deck_id"]
        by_id = {f["id"]: f for f in facts_by_deck.get(deck_id, [])}
        settled_pages = {int(p): d for p, d in res["pages"].items() if d["basis"]}
        pages_settled += len(settled_pages)
        page_reasons_all.update(d["reason"] for d in res["pages"].values())
        deck_matched_period = sum(len(d.get("stamp_matched_period") or []) for d in settled_pages.values())
        deck_same_table = sum(len(d.get("stamp_same_table") or []) for d in settled_pages.values())
        matched_period_facts += deck_matched_period
        same_table_facts += deck_same_table
        if settled_pages:
            decks_settled += 1
            mine_unstated = deck_matched_period + deck_same_table
            if mine_unstated:
                decks_unstated_settled += 1
            for p, dec in settled_pages.items():
                n = len(dec.get("stamp_matched_period") or []) + len(dec.get("stamp_same_table") or [])
                if n:
                    pages_unstated_settled += 1
                if dec.get("printed_opposite_skipped"):
                    skipped_printed_opposite_pages += 1
            for dec in settled_pages.values():
                for fid in (dec.get("stamp_matched_period") or []) + (dec.get("stamp_same_table") or []):
                    f = by_id.get(fid)
                    if f and f.get("figure_kind") is None and _is_matchable_measure(f.get("measure_id")):
                        matchable_facts_settled += 1
        else:
            reasons = {d["reason"] for d in res["pages"].values()}
            # priority: candidate matching was possible -> say why it did not settle;
            # otherwise say what data was missing
            if not reasons or reasons == {"no_measure_lines"}:
                why = "no_pl_lines_in_deck"
            elif reasons & {"conflict", "ambiguous"}:
                why = "ambiguous_both_bases"
            elif "few_lines_same_period" in reasons:
                why = "few_lines_same_period"
            elif "single_basis_only" in reasons:
                why = "single_basis_only"
            elif "pit_window" in reasons:
                why = "pit_window"
            elif "no_match" in reasons:
                why = "no_match"
            elif "no_period_filing" in reasons:
                why = "no_period_filing"
            elif "no_xbrl_filing" in reasons:
                why = "no_xbrl_filing"
            else:
                why = "no_match"
            decks_unknown_reasons[why] += 1
        deck_details.append({
            "deck_id": deck_id, "sha256": sha, "symbol": res["symbol"], "known_at": res["known_at"],
            "settled_pages": len(settled_pages), "bases": res["settled_bases"],
            "page_reasons": dict(collections.Counter(d["reason"] for d in res["pages"].values())),
            "page_decision_count": len(res["pages"]),
            "matched_period_only_facts": deck_matched_period,
            "same_table_comparative_facts": deck_same_table,
            "unsettled_facts_on_settled_pages": deck_matched_period + deck_same_table,
        })

    precision = gold["right"] / gold["decided"] if gold["decided"] else None
    lo, hi = _wilson(gold["right"], gold["decided"])
    deltas = sorted(d["delta_hours"] for res in results.values()
                    for d in res["pages"].values() if d["basis"] and d["delta_hours"] is not None)
    delta_report = {}
    if deltas:
        delta_report = {
            "n": len(deltas), "min": deltas[0], "max": deltas[-1],
            "p50": deltas[len(deltas) // 2],
            "le_0h": sum(1 for x in deltas if x <= 0),
            "gt_0h": sum(1 for x in deltas if x > 0),
            "gt_24h": sum(1 for x in deltas if x > 24),
            "max_positive": max((x for x in deltas if x > 0), default=None),
        }
    return {
        "pit_window_hours": pit_hours, "min_lines": min_lines,
        "decks": len(results),
        "gold": {**gold, "precision": precision,
                 "precision_ci95": [round(lo, 4), round(hi, 4)] if gold["decided"] else None},
        "coverage": {
            "decks_with_settled_pages": decks_settled,
            "decks_with_unstated_facts_settled": decks_unstated_settled,
            "decks_unknown": len(results) - decks_settled,
            "unknown_reasons": dict(decks_unknown_reasons),
            "decks_single_basis_xbrl_only": sum(1 for v in single_basis_only_xbrl.values() if v),
            "pages_settled": pages_settled,
            "pages_with_unstated_facts_settled": pages_unstated_settled,
            "previously_unstated_facts_settled": matched_period_facts + same_table_facts,
            "matched_period_only_facts": matched_period_facts,
            "same_table_comparative_facts": same_table_facts,
            "previously_unstated_matchable_facts_settled": matchable_facts_settled,
            "settled_pages_skipped_for_printed_opposite_basis": skipped_printed_opposite_pages,
            "page_reason_counts": dict(page_reasons_all),
        },
        "delta_hours": delta_report,
        "decks_detail": deck_details,
        "single_basis_only_xbrl_decks": sorted(d for d, v in single_basis_only_xbrl.items() if v),
        "results_summary": {
            sha: {"symbol": r["symbol"], "settled_pages": r["settled_pages"],
                  "bases": r["settled_bases"],
                  "pages": {p: {"basis": d["basis"], "reason": d["reason"],
                                "filing_file": d["filing_file"], "filing_date": d["filing_date"],
                                "delta_hours": d["delta_hours"], "n_lines": d["n_lines"],
                                "n_values": d.get("n_values"), "matched_lines": d["matched_lines"]}
                            for p, d in r["pages"].items() if d["basis"]}}
            for sha, r in results.items()
        },
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Settle presentation basis by XBRL filing match (T-258)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("validate", help="hidden-basis gold test and coverage report")
    v.add_argument("--store", type=Path, required=True)
    v.add_argument("--xbrl", type=Path, required=True)
    v.add_argument("--out", type=Path)
    v.add_argument("--pit-hours", type=float, default=PIT_WINDOW_HOURS)
    v.add_argument("--min-lines", type=int, default=MIN_LINES)
    a = sub.add_parser("apply", help="write settled basis to a side DB")
    a.add_argument("--store", type=Path, required=True)
    a.add_argument("--xbrl", type=Path, required=True)
    a.add_argument("--out", type=Path, required=True)
    a.add_argument("--pit-hours", type=float, default=PIT_WINDOW_HOURS)
    a.add_argument("--min-lines", type=int, default=MIN_LINES)
    o = ap.parse_args(argv)
    if o.cmd == "validate":
        rep = validate(o.store, o.xbrl, o.pit_hours, o.min_lines)
        if o.out:
            o.out.parent.mkdir(parents=True, exist_ok=True)
            o.out.write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
        g = rep["gold"]
        print(json.dumps({
            "decks": rep["decks"],
            "gold": {k: g[k] for k in ("pages", "decided", "right", "wrong", "precision",
                                       "precision_ci95", "skipped_mixed")},
            "gold_errors": g["errors"],
            "mixed_settled": g["mixed_settled"],
            "coverage": rep["coverage"],
            "delta_hours": rep["delta_hours"],
        }, ensure_ascii=False, indent=2))
        return 0
    deck_rows, facts_by_deck = load_deck_facts(o.store)
    results = {}
    with XbrlReader(o.xbrl) as xbrl:
        for deck_id, deck in sorted(deck_rows.items()):
            res = settle_deck(deck["isin"] or "", deck["known_at"], facts_by_deck.get(deck_id, []),
                              xbrl, o.pit_hours, o.min_lines)
            res.update(deck_id=deck_id, sha256=deck["sha256"], symbol=deck["symbol"],
                       company_name=deck["company_name"])
            results[deck["sha256"]] = res
    counts = apply_side_db(o.out, results, facts_by_deck)
    print(json.dumps({"out": str(o.out), **counts}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
