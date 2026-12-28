"""Map the measure names printed in presentations to the measure ids of reality_engine/v2/observations.py.

    python -m reality_engine.scripts.deck_measure_map NAMES.json OUT.csv

NAMES.json: [[printed name, decks, figures], ...]. A name is mapped only when it means one measure wherever it is
printed; segment, product and ambiguous names keep an empty id and stay as printed. Growth, margin, share and
per-unit names never map to their base measure. `how`: id (the name is the id or its title), alias (the schema's
alias table), judged (the table below), proposed (a new id in PROPOSED, not yet in the schema), not_a_measure
(page numbers, registration numbers, phone numbers, dates), unmapped.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
from pathlib import Path

from reality_engine.v2.observations import MEASURE_ALIASES, MEASURES

FAMILY = {m[0]: m[2] for m in MEASURES}

# id -> (name, unit family, why the dictionary needs it)
PROPOSED = {
    "net_worth": ("Net worth", "money", "asked often; total equity includes minority interest, tangible net worth excludes intangibles"),
    "market_cap": ("Market capitalisation", "money", "market.value is industry size, not the company's value"),
    "ebitda_growth": ("EBITDA growth, basis not stated", "percent", "growth printed without yoy/qoq/CAGR; the existing ids fix the basis"),
    "revenue_growth": ("Revenue growth, basis not stated", "percent", "same"),
    "pat_growth": ("PAT growth, basis not stated", "percent", "same"),
    "management.experience_years": ("Years of experience of a person or team", "time", "frequent in management slides"),
}

# printed name (after clean()) -> id. Each entry was judged to mean that measure wherever it appears.
JUDGED = {
    "revenue": "revenue.value", "revenues": "revenue.value", "total revenue": "revenue.value", "turnover": "revenue.value",
    "net sales": "revenue.value", "net revenue": "revenue.value",
    "revenue from operation": "revenue_from_operations", "income from operations": "revenue_from_operations",
    "net revenue from operations": "revenue_from_operations", "total revenue from operations": "revenue_from_operations",
    "total income from operations": "revenue_from_operations", "operating revenue": "revenue_from_operations",
    "total expenditure": "total_expenses",
    "ebidta": "ebitda", "operating ebitda": "ebitda",
    "profit after tax": "pat", "profit after taxes": "pat", "net profit": "pat", "profit for the period": "pat",
    "profit after tax pat": "pat", "profit for the year": "pat",
    "pbt": "profit_before_tax", "profit before taxes": "profit_before_tax", "net profit before tax": "profit_before_tax",
    "profit before tax pbt": "profit_before_tax", "profit/ loss before tax": "profit_before_tax",
    "pbit": "ebit",
    "tax expense": "total_tax_expense", "tax expenses": "total_tax_expense", "taxes": "total_tax_expense",
    "finance costs": "finance_cost", "interest cost": "finance_cost",
    "depreciation": "depreciation_and_amortisation_expense", "depreciation & amortization": "depreciation_and_amortisation_expense",
    "depreciation and amortization": "depreciation_and_amortisation_expense",
    "depreciation and amortisation": "depreciation_and_amortisation_expense",
    "depreciation and amortization expense": "depreciation_and_amortisation_expense",
    "depreciation and amortisation expenses": "depreciation_and_amortisation_expense",
    "depreciation and amortization expenses": "depreciation_and_amortisation_expense",
    "employee cost": "employee_benefits_expense", "employee costs": "employee_benefits_expense",
    "employee expenses": "employee_benefits_expense", "employee benefit expense": "employee_benefits_expense",
    "employee benefit expenses": "employee_benefits_expense", "employee benefits expenses": "employee_benefits_expense",
    "cost of materials consumed": "raw_material_cost", "cost of material consumed": "raw_material_cost",
    "raw material costs": "raw_material_cost", "raw material expenses": "raw_material_cost",
    "cogs": "cost_of_goods_sold", "purchase of stock in trade": "purchase_of_finished_goods",
    "purchases of stock in trade": "purchase_of_finished_goods",
    "exceptional item": "exceptional_items", "changes in inventories": "changes_in_inventories",
    "other operating income": "other_operating_revenue",
    "property plant and equipment": "property_plant_and_equipment", "property plant & equipment": "property_plant_and_equipment",
    "cwip": "capital_work_in_progress", "capital work in progress": "capital_work_in_progress",
    "right of use assets": "right_to_use", "intangible assets": "other_intangible_assets", "goodwill": "goodwill",
    "investment property": "investment_in_property",
    "cash & cash equivalents": "cash_and_cash_equivalents", "cash and cash equivalents": "cash_and_cash_equivalents",
    "trade receivables": "trade_receivables", "trade payables": "trade_payables",
    "lease liability": "lease_liabilities", "lease liabilities": "lease_liabilities",
    "non controlling interests": "non_controlling_interest", "minority interest": "non_controlling_interest",
    "reserves & surplus": "reserves_and_surplus", "reserves and surplus": "reserves_and_surplus",
    "share capital": "equity_share_capital", "total equity & liabilities": "total_equity_and_liabilities",
    "net cash from operating activities": "cash_flow.operating", "net cash from investing activities": "cash_flow.investing",
    "cash flow from investing activities": "cash_flow.investing", "net cash from financing activities": "cash_flow.financing",
    "cash flow from financing activities": "cash_flow.financing", "net cash flow": "cash_flow.net_change",
    "direct taxes paid net of refund": "direct_taxes_paid", "less direct taxes paid": "direct_taxes_paid",
    "debt to equity": "debt_equity", "debt equity ratio": "debt_equity", "debt to equity ratio": "debt_equity",
    "interest coverage": "interest_coverage_ratio", "return on equity": "roe", "return on capital employed": "roce",
    "eps": "eps", "earnings per share": "eps", "earning per share": "eps", "diluted eps": "eps", "basic eps": "eps",
    "eps diluted": "eps", "eps basic": "eps", "eps in rs": "eps", "eps rs": "eps",
    "face value": "face_value_per_share", "share price": "share_price", "shareholding pattern": "shareholding_pct",
    "share holding pattern": "shareholding_pct",
    "net profit margin": "pat_margin", "pat margins": "pat_margin", "profit after tax margin": "pat_margin", "npm": "pat_margin",
    "ebidta margin": "ebitda_margin", "ebitda margins": "ebitda_margin", "gross margin": "gross_profit_margin",
    "net interest margin": "nim", "gross npa": "gnpa.value",
    "ebitda cagr": "ebitda_growth_cagr", "pat cagr": "pat_growth_cagr", "revenue cagr": "revenue_growth_cagr",
    "ebitda growth": "ebitda_growth", "revenue growth": "revenue_growth", "pat growth": "pat_growth",
    "profit after tax growth": "pat_growth", "net profit growth": "pat_growth",
    "installed capacity": "capacity.total", "capacity": "capacity.total", "total capacity": "capacity.total",
    "production capacity": "capacity.total", "manufacturing capacity": "capacity.total",
    "capacity utilization": "capacity.utilisation", "capacity utilisation": "capacity.utilisation",
    "sales volume": "volume.sales", "order book": "order.book", "market size": "market.size", "market share": "market.share",
    "revenue share": "mix.share", "revenue contribution": "mix.share", "revenue mix": "mix.share",
    "countries": "count.countries", "countries served": "count.countries", "states covered": "count.states",
    "cities": "count.cities", "employees": "count.employees", "team size": "count.employees", "customers": "count.customers",
    "clients": "count.customers", "distributors": "count.distributors", "dealers": "count.distributors",
    "skus": "count.products", "stores": "count.stores", "branches": "count.outlets",
    "manufacturing units": "count.plants", "manufacturing facilities": "count.plants",
    "net worth": "net_worth", "networth": "net_worth", "market capitalization": "market_cap",
    "market capitalisation": "market_cap", "market cap": "market_cap", "years of experience": "management.experience_years",
}

# found wrong in the 100-name hand check or of the same kind: the meaning depends on the slide
AMBIGUOUS = {
    "revenue mix", "revenue contribution", "collections", "advances", "operating margin", "operating profit margin",
    "operating profit", "nnpa", "gnpa", "gross npa", "net npa",
}
JUDGED.update({
    "ebitda %": "ebitda_margin", "pat %": "pat_margin", "npm %": "pat_margin",
    "cash & cash equivalents at the end of the period": "cash_and_cash_equivalents",
    "cash and cash equivalents at the end of the year": "cash_and_cash_equivalents",
    "add cash & cash equivalents at the beginning of the period": "opening_cash_and_cash_equivalents",
})
for _n in AMBIGUOUS:
    JUDGED.pop(_n, None)

NOT_A_MEASURE = re.compile(
    r"\b(page|slide|section) (number|no)\b|^footnote$|y axis|\b(cin|din|isin|iso|phone|telephone|fax|mobile|pin ?code|postal)\b"
    r"|(scrip|script|bse|company) code|digital signature|letter date|date of letter|membership (no|number)|reference number"
    r"|regulations? (number|year|cited)|sebi regulation|^regulation$|plot no|corporate identity number"
    r"|presentation (date|period)|reporting period|^quarter ended$|^date$"
    r"|(timeline|milestone|award|incorporation|establishment) (milestone )?year|year of incorporation"
)


def clean(name):
    """Lower case, no list markers, no unit or currency words; '%' dropped only from margin names."""
    s = " ".join(re.sub(r"[^a-z0-9%&/]+", " ", (name or "").lower()).split())
    s = re.sub(r"^(?:[a-f]|i{1,3}|iv|v) (?=(?:other|trade|cash|equity|capital|property|borrowings|provisions|investments|inventories|lease))", "", s)
    s = re.sub(r"(?: (?:rs|inr|usd|crs?|crores?|mn|million|lakhs?|in))+$", "", s)
    if "margin" in s:
        s = re.sub(r" ?%", "", s).strip()
    return re.sub(r"^(roce|roe) %$", r"\1", s)


def _titles():
    out = {}
    for mid, title, *_ in MEASURES:
        out[clean(title)] = mid
        out[clean(mid.replace(".", " ").replace("_", " "))] = mid
    return out


TITLES = _titles()
ALIASES = {clean(k.replace(".", " ").replace("_", " ")): v for k, v in MEASURE_ALIASES.items()}


def map_name(name):
    """(measure id or '', unit family or '', how)."""
    s = clean(name)
    if not s or NOT_A_MEASURE.search(s):
        return "", "", "not_a_measure"
    if s in AMBIGUOUS:
        return "", "", "unmapped"
    if s in JUDGED:  # before the titles: "capacity add" style titles are narrower than what decks print
        mid = JUDGED[s]
        if mid in PROPOSED:
            return mid, PROPOSED[mid][1], "proposed"
        return mid, FAMILY[mid], "judged"
    for table, how in ((TITLES, "id"), (ALIASES, "alias")):
        if s in table and table[s] in FAMILY:
            return table[s], FAMILY[table[s]], how
    return "", "", "unmapped"


def main(argv=None):
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("names")
    a.add_argument("out")
    args = a.parse_args(argv)
    rows = [(n, *map_name(n), d, f) for n, d, f in json.loads(Path(args.names).read_text(encoding="utf-8"))]
    with open(args.out, "w", encoding="utf-8", newline="") as h:
        w = csv.writer(h, lineterminator="\n")
        w.writerow(["printed_name", "measure_id", "unit_family", "how", "decks", "figures"])
        w.writerows(r for r in sorted(rows, key=lambda r: (-r[4], -r[5], r[0])) if r[1] or r[4] >= 2)
    total = sum(r[5] for r in rows)
    by = {}
    for r in rows:
        by[r[3]] = by.get(r[3], 0) + r[5]
    print(f"{len(rows)} names, {total} figures |", " ".join(f"{k} {v / total:.1%}" for k, v in sorted(by.items(), key=lambda x: -x[1])))


if __name__ == "__main__":
    main()
