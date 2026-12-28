"""Annual report sidecar. Current-year proof needs printed cells AND filed accounts."""
from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import closing
from decimal import Decimal
import gzip
import json
from pathlib import Path
import re
import sqlite3

from reality_engine.db.readonly import connect_ro

# Narrow aliases deliberately exclude segment, adjusted, ratio and owner-only lines.
LINES = {
    "revenue": ("RevenueFromOperations", "revenue from operations|revenue from operation|operating revenue|revenue"),
    "other_income": ("OtherIncome", "other income"),
    "income": ("Income", "total income|total revenue"),
    "materials": ("CostOfMaterialsConsumed", "cost of materials consumed|cost of raw materials consumed"),
    "purchases": ("PurchasesOfStockInTrade", "purchase of stock in trade|purchases of stock in trade"),
    "employees": ("EmployeeBenefitExpense", "employee benefits? expenses?|employee costs?|employee benefits"),
    "finance": ("FinanceCosts", "finance costs?|financial costs?"),
    "depreciation": ("DepreciationDepletionAndAmortisationExpense",
                     "depreciation(?: and amorti[sz]ation)?(?: expenses?)?"),
    "other_expenses": ("OtherExpenses", "other expenses"),
    "expenses": ("Expenses", "total expenses|total expenditure"),
    "ebitda": ("", "ebitda|earnings before interest tax depreciation and amorti[sz]ation"),
    "pbt": ("ProfitBeforeTax", r"pbt|(?:net )?profit(?: loss)? before tax(?:ation)?"),
    "tax": ("TaxExpense", r"(?:total )?tax expenses?|income tax expense"),
    "pat": ("ProfitLossForPeriod", r"pat|(?:net )?profit(?: loss)? (?:after tax(?:ation)?|for the year)"),
    "debt": ("", "debt|total debt|borrowings|total borrowings"),
    "cash": ("CashAndCashEquivalents", "cash and cash equivalents"),
    "receivables": ("TradeReceivablesCurrent", "trade receivables"),
    "inventory": ("Inventories", "inventories|inventory"),
    "assets": ("Assets", "total assets"),
    "equity": ("Equity", "total equity"),
    "liabilities": ("Liabilities", "total liabilities"),
    "capex": ("PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
              "capital expenditure|capex|purchase of property plant and equipment"),
    "operating_cash": ("CashFlowsFromUsedInOperatingActivities",
                       "net cash (?:flow )?(?:from|generated from|used in) operating activities"),
    "audit_fee": ("", r"(?:statutory )?audit fees?|(?:payment|remuneration|fees) to (?:statutory )?auditors?"),
    "director_pay": ("", r"(?:managing |whole time )?directors? s? ?(?:remuneration|sitting fees?|salary|pay)|"
                         r"(?:salary|remuneration|sitting fees?) (?:to|of) (?:the )?(?:managing )?directors?"),
}
LABEL = re.compile("|".join(f"(?P<{k}>{v})" for k, (_, v) in LINES.items()))
EQUATIONS = (("revenue", "other_income", "income"), ("pat", "tax", "pbt"), ("equity", "liabilities", "assets"))
SCALES = {"hundred": 100, "thousand": 1000, "lakh": 100000, "million": 1000000,
          "crore": 10000000, "billion": 1000000000}
YEARS = (2024, 2025, 2026)


def label(text):
    clean = re.sub("[^a-z0-9]+", " ", (text or "").lower().replace("&", " and ")).strip()
    match = LABEL.fullmatch(clean)
    return match.lastgroup if match else None


def population(snapshot, side):
    import duckdb

    with duckdb.connect(str(snapshot), read_only=True, config={"threads": 2, "memory_limit": "450MB"}) as db:
        dates = [str(r[0]) for r in db.execute(
            "SELECT DISTINCT date FROM px_daily WHERE date<'2026-12-26' ORDER BY date DESC LIMIT 5").fetchall()]
        if len(dates) != 5:
            raise ValueError("missing trading sessions")
        entities = {e for e, in db.execute("""
            SELECT entity_id FROM px_daily WHERE date BETWEEN ? AND ?
            GROUP BY entity_id HAVING count(*)=5 AND count(DISTINCT date)=5
            AND count(*) FILTER (WHERE isfinite(value_inr) AND value_inr>=0 AND (volume>0 OR value_inr=0))=5
            AND avg(value_inr)>=100000000""", [dates[-1], dates[0]]).fetchall() if e}
        ids = {i: e for i, e in db.execute("SELECT isin,issuer FROM security_master").fetchall() if e in entities}
    # Restrict historical codes to the same issuer prefix.
    links = side.execute("SELECT old_isin,new_isin FROM isin_rekey").fetchall()
    for old, new in links:
        if old and new and old not in ids and new in ids and old[:7] == new[:7]:
            ids[old] = ids[new]
    docs = defaultdict(list)
    for isin, year, doc, filed in side.execute("""
        SELECT isin,fiscal_year,doc_id,valid_from FROM company_year WHERE counts=1
        AND fiscal_year BETWEEN 2024 AND 2026 AND substr(valid_from,1,10)<='2026-12-26'
        AND (valid_to IS NULL OR substr(valid_to,1,10)>'2026-12-26')"""):
        if isin in ids:
            docs[ids[isin], year].append((filed, doc, isin))
    return dates, {(e, y): max(docs[e, y], default=(None, None, None)) for e in sorted(entities) for y in YEARS}


def prepare(data, side, out):
    with closing(connect_ro(side)) as catalogue:
        dates, cohort = population(data / "snapshots/truth_2026-12-26.duckdb", catalogue)
    out.executescript("""
        CREATE TABLE sessions(day TEXT PRIMARY KEY);
        CREATE TABLE reports(entity TEXT,year INTEGER,doc INTEGER,isin TEXT,filed TEXT,sha TEXT,
                             PRIMARY KEY(entity,year));
        CREATE TABLE settlement(fact_id INTEGER PRIMARY KEY,doc INTEGER,page INTEGER,line TEXT,
                                period TEXT,basis TEXT,status TEXT,reason TEXT,proof TEXT);
    """)
    out.executemany("INSERT INTO sessions VALUES (?)", [(day,) for day in dates])
    with closing(connect_ro(data / "ar_facts.db")) as ar:
        ar.execute("BEGIN")
        for (entity, year), (filed, doc, isin) in cohort.items():
            sha = None
            if doc:
                sha, pages, source_isin = ar.execute(
                    "SELECT sha256,n_pages,isin FROM ar_docs WHERE doc_id=?", (doc,)).fetchone()
            out.execute("INSERT INTO reports VALUES (?,?,?,?,?,?)", (entity, year, doc, isin, filed, sha))
            if not doc:
                continue
            rows = []
            groups = defaultdict(set)
            for rid, p, name, period, basis, fact_isin in ar.execute(
                    "SELECT rowid,page,item,period,basis,isin FROM ar_facts WHERE doc_id=? AND value IS NOT NULL",
                    (doc,)):
                key = label(name)
                if key:
                    basis = (basis or "").lower()
                    reason = None
                    if not isinstance(p, int) or not 1 <= p <= (pages or 0):
                        reason = "missing or invalid page"
                    elif source_isin != isin or fact_isin != isin:
                        reason = "identity mismatch"
                    elif period not in (f"FY{year % 100}", f"FY{year}"):
                        reason = "not explicit report FY"
                    elif basis not in ("standalone", "consolidated"):
                        reason = "missing basis"
                    elif not LINES[key][0]:
                        reason = "no unique filing concept"
                    else:
                        groups[p, basis].add(key)
                    rows.append((rid, doc, p, key, period, basis, reason))
            for rid, doc, p, key, period, basis, reason in rows:
                if not reason and not any(set(eq) <= groups[p, basis] for eq in EQUATIONS):
                    reason = "no complete check sum in stored rows"
                out.execute("INSERT INTO settlement VALUES (?,?,?,?,?,?,'unproven',?,NULL)",
                            (rid, doc, p, key, period, basis, reason or "awaiting page"))
    coverage(out)


def coverage(out):
    out.execute("CREATE TABLE lines(line TEXT PRIMARY KEY, concept TEXT)")
    out.executemany("INSERT INTO lines VALUES (?,?)", [(k, v[0]) for k, v in LINES.items()])
    out.execute("CREATE INDEX by_doc ON settlement(doc,page)")
    out.execute("""
        CREATE VIEW coverage AS
        SELECT r.year,l.line,count(DISTINCT r.entity) AS companies,
               count(DISTINCT r.doc) AS reports,count(s.fact_id) AS rows,
               sum(s.status IS 'proven') AS proven,sum(s.status IS 'contradicted') AS contradicted,
               sum(s.status IS 'unproven') AS unproven,
               count(DISTINCT CASE WHEN s.status='proven' THEN r.entity END) AS proven_companies,
               round(100.0*sum(s.status IS 'proven')/count(s.fact_id),3) AS pct_rows,
               round(100.0*count(DISTINCT CASE WHEN s.status='proven' THEN r.entity END)
                     /count(DISTINCT r.entity),3) AS pct_companies
        FROM reports r CROSS JOIN lines l LEFT JOIN settlement s ON s.doc=r.doc AND s.line=l.line
        GROUP BY r.year,l.line""")


def scale(text):
    # A lone glyph is never a multiplier. Reject foreign currency, rates and mixed scales.
    match = re.fullmatch(
        r"[\s(]*(?:amounts? )?(?:in )?(?:(?:rs\.?|inr|rupees?|₹|" + chr(96) +
        r"|[A-Z])\s*)?(?:in )?(hundred|thousand|lac|lakh|million|crore|billion)s?[\s)]*",
        text or "", re.I)
    if match:
        return match[1].lower().replace("lac", "lakh")


def number(text):
    text = str(text).strip()
    if re.fullmatch(r"\([\d,.]+\)", text):
        text = "-" + text[1:-1]
    if re.fullmatch(r"-?(?:\d+|\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d{2})+,\d{3})(?:\.\d+)?", text):
        return Decimal(text.replace(",", ""))


def word_rows(width, words):
    """Keep spreads apart, then order on the baseline, preserving horizontal positions."""
    import unicodedata

    halves = 2 if width > 950 else 1
    for half in range(halves):
        lines = []
        for x, top, right, bottom, text in sorted(words, key=lambda w: w[1]+w[3]):
            if int(x >= width/halves) != half:
                continue
            y = (top+bottom)/2
            if not lines or y-lines[-1][0] > 3:
                lines.append((y, []))
            lines[-1][1].append((x, right, unicodedata.normalize("NFKC", text).strip()))
        yield [sorted(row) for _, row in lines]


def joined(row):
    return " ".join(w for _, _, w in row if w)


def year_of(word):
    m = re.fullmatch(r"(?:FY)?(20\d\d)[–/-](\d\d)", word, re.I)
    if m and int(m[1])+1 == 2000+int(m[2]):
        return 2000+int(m[2])
    m = re.fullmatch(r"(?:31[./-]03[./-])?(20\d\d)|FY(\d\d)", word, re.I)
    if m:
        return int(m[1]) if m[1] else 2000+int(m[2])


def header(rows, i):
    years = [(x, r, year_of(w)) for x, r, w in rows[i] if year_of(w)]
    if not 2 <= len(years) <= 10 or re.search(r"%|quarter|months|growth", joined(rows[i]), re.I):
        return
    # Basis headings must be on one line, and cannot come from narrative text.
    start = max(0, i-7)
    block = rows[start:i+1]
    units = [(j, scale(joined(row))) for j, row in enumerate(block) if scale(joined(row))]
    if len(units) != 1:
        return
    dates = " ".join(map(joined, block))
    if re.search(r"\b(?:quarter|months|january|february|april|may|june|july|august|september|"
                 r"october|november|december)\b", dates, re.I):
        return
    if any(re.fullmatch("20[0-9]{2}", w) for _, _, w in rows[i]):
        if not re.search(r"\b(?:march|mar|fy|f\.y\.)", dates, re.I):
            return
    bases = []
    centres = []
    for row in block:
        if re.fullmatch(r"(?:particulars |sr\. particulars |item )?(?:(?:standalone|consolidated)"
                        r"(?: basis)?(?: |$)){1,2}|(?:standalone|consolidated) (?:statement of profit and loss"
                        r"|financials|balance sheet)(?: (?:for|as) .*)?", joined(row), re.I):
            if bases:
                return
            for x, right, word in row:
                if word.lower() in ("standalone", "consolidated"):
                    bases.append(word.lower())
                    centres.append((x+right)/2)
    if not bases or len(bases) != len(set(bases)) or len(years) % len(bases):
        return
    prefix = " ".join(joined(row) for row in block[units[0][0]:])
    if any(re.search(r"\b(?:hundreds?|thousands?|lakhs?|lacs?|millions?|crores?|billions?)\b", joined(row), re.I)
           for row in block[units[0][0]+1:]):
        return
    if re.search(r"\b(?:usd|eur|quarter|months|division|segment|subsidiary|discontinued)\b|[%$€]", prefix, re.I):
        return
    split = len(years)//len(bases)
    if len(bases) == 2:
        # Both headings must be over their own year groups, even when the order is reversed.
        boundary = (years[split-1][1]+years[split][0])/2
        if not (years[0][0]-24 <= centres[0] < boundary < centres[1] <= years[-1][1]+24):
            return
    cols = [(year, bases[j//split]) for j, (_, _, year) in enumerate(years)]
    if len(set(cols)) != len(cols) or (len(bases) == 2 and
            [c[0] for c in cols[:split]] != [c[0] for c in cols[split:]]):
        return
    return cols, years, units[0][1], [joined(row) for row in block]


def printed_line(row, years):
    count = len(years)
    if len(row) <= count:
        return
    values = [number(w) for _, _, w in row[-count:]]
    if None in values:
        return
    # Every amount must fall in its own column. Never compact a gap or take a note as a value.
    for j, (x, right, _) in enumerate(row[-count:]):
        distances = [max(0, left-right, x-end) for left, end, _ in years]
        if distances[j] > 24 or distances[j] >= min(d for k, d in enumerate(distances) if k != j):
            return
    name = joined(row[:-count])
    name = re.sub(r"^(?:\d{1,2}\.?|\(?[a-h]\)|[ivx]+\.)\s+", "", name, flags=re.I)
    name = re.sub(r"^less\s*[:\- ]+\s*", "", name, flags=re.I)
    name = re.sub(r"\s+(?:\d{1,2}(?:\.\d+)?|\([a-gA-G0-9()+\- ]+\))$", "", name)
    key = label(name)
    if key:
        return key, values


def tables(rows):
    """Only uniquely located, internally balanced columns can supply a proof."""
    found = defaultdict(list)
    for i, line in enumerate(rows):
        if not any(year_of(w) for _, _, w in line):
            continue
        layout = header(rows, i)
        if not layout:
            continue
        cols, years, unit, evidence = layout
        entries = defaultdict(list)
        for row in rows[i+1:i+43]:
            text = joined(row)
            if (scale(text) or re.search(r"\b(?:hundreds?|thousands?|lakhs?|lacs?|millions?|crores?|billions?)\b", text, re.I)
                    or re.search(r"\b(?:particulars|standalone|consolidated|discontinued|segment|"
                                        r"subsidiary|quarter|months|USD|EUR)\b|[$€]", text, re.I)
                    or sum(bool(year_of(w)) for _, _, w in row) >= 2):
                break
            result = printed_line(row, years)
            if result:
                key, vals = result
                entries[key].append((vals, text))
        for j, (year, basis) in enumerate(cols):
            single = {k: v[0] for k, v in entries.items() if len(v) == 1}
            checks = {}
            for eq in EQUATIONS:
                if all(k in single for k in eq):
                    a, b, total = (single[k][0][j] for k in eq)
                    if a+b != total or not a or not b:
                        checks = {}
                        break
                    checks.update({k: single[k][1] for k in eq})
            if not checks:
                continue
            for key, (vals, text) in single.items():
                found[key, year, basis].append(dict(
                    printed=str(vals[j]), unit=unit, header=evidence, row=text,
                    column=j+1, sums=checks, other_cells=[str(v) for k, v in enumerate(vals) if k != j]))
    return found


def judge(fact, year, cells, filed):
    key = (fact["line"], year, fact["basis"])
    if type(fact["page"]) is not int or fact["page"] < 1 or fact["period"] not in (f"FY{year%100}", f"FY{year}"):
        return "unproven", "missing page or wrong period", None
    if len(cells.get(key, ())) != 1:
        return "unproven", "no unique balanced printed column", None
    proof = cells[key][0].copy()
    val = Decimal(proof["printed"])
    raw, unit = number(fact["raw"]), scale(fact["unit"])
    if not val or raw is None or not unit or raw != Decimal(str(fact["value"])):
        return "unproven", "ambiguous stored value or unit", None
    files = filed.get(key, {})
    if not files or "conflict" in files.values() or len(set(files.values())) != 1:
        return "unproven", "missing or conflicting annual filing", None
    file, rupees = next(iter(files.items()))
    # No percentage tolerance. Only accept a filing strictly inside the printed rounding interval.
    half = Decimal(5).scaleb(val.as_tuple().exponent-1)
    if abs(Decimal(rupees)/SCALES[proof["unit"]]-val) >= half:
        return "unproven", "annual filing disagrees", None
    others = proof.pop("other_cells")
    proof.update(filing=file, inr=rupees, concept=LINES[key[0]][0], year=year, basis=key[2])
    if raw == val and unit == proof["unit"]:
        return "proven", "page, sum and filing agree", proof
    if raw != val and (raw in map(Decimal, others) or unit != proof["unit"]):
        return "unproven", "possible column or scale swap", None
    return "contradicted", "unit" if raw == val else "value", proof


def filings(db, isin, year, filed):
    end, start = f"{year}-03-31", f"{year-1}-04-01"
    concepts = {c: k for k, (c, _) in LINES.items() if c}
    result = defaultdict(dict)
    for file, basis in db.execute("""
            SELECT file,consolidated FROM filings WHERE isin=? AND period_end=? AND fy_start=? AND fy_end=?
            AND status='ok' AND audited='Audited' AND filing_ts>=? AND filing_ts<=? ORDER BY filing_ts,file""",
            (isin, end, start, end, end, filed)):
        basis = {"Standalone": "standalone", "Non-Consolidated": "standalone",
                 "Consolidated": "consolidated"}.get(basis)
        if not basis:
            continue
        for concept, val in db.execute("""
                SELECT concept,value FROM facts WHERE file=? AND unit='INR' AND value IS NOT NULL AND
                ((context='FourD' AND period_start=? AND period_end=? AND instant IS NULL)
                OR (context='OneI' AND instant=? AND period_start IS NULL AND period_end IS NULL))""",
                (file, start, end, end)):
            if concept in concepts:
                group = result[concepts[concept], year, basis]
                value = str(val)
                if file in group and group[file] != value:
                    group[file] = "conflict"
                else:
                    group[file] = value
    return result


def settle(data, out, cache):
    with closing(connect_ro(data / "ar_facts.db")) as ar, closing(connect_ro(data / "results_xbrl.db")) as xb:
        ar.execute("BEGIN")
        xb.execute("BEGIN")
        for doc, year, isin, filed, sha in out.execute("""
                SELECT doc,year,isin,filed,sha FROM reports WHERE doc IN
                (SELECT doc FROM settlement WHERE reason='awaiting page')""").fetchall():
            cached = cache / f"{doc}.json.gz"
            pages = {}
            if cached.exists():
                digest, pages = json.loads(gzip.decompress(cached.read_bytes()))
                if not sha or digest != sha:
                    raise ValueError(f"wrong PDF digest for report {doc}")
            filed_values = filings(xb, isin, year, filed)
            page_cells = {}
            updates = []
            for rid, p, key, period, basis in out.execute("""
                    SELECT fact_id,page,line,period,basis FROM settlement
                    WHERE doc=? AND reason='awaiting page'""", (doc,)):
                if str(p) not in pages:
                    updates.append(("unproven", "page unavailable", None, rid))
                    continue
                if p not in page_cells:
                    cells = defaultdict(list)
                    for lines in word_rows(*pages[str(p)]):
                        for name, candidates in tables(lines).items():
                            cells[name].extend(candidates)
                    page_cells[p] = cells
                row = ar.execute("""SELECT value_raw,value,unit,item FROM ar_facts WHERE rowid=? AND doc_id=?
                                   AND isin=? AND page=? AND period=? AND lower(basis)=?""",
                                 (rid, doc, isin, p, period, basis)).fetchone()
                if not row or label(row[3]) != key:
                    raise ValueError(f"source changed at {rid}")
                fact = dict(raw=row[0], value=row[1], unit=row[2], line=key, period=period, basis=basis, page=p)
                status, reason, proof = judge(fact, year, page_cells[p], filed_values)
                if proof:
                    proof.update(stored=fact, item=row[3])
                updates.append((status, reason, json.dumps(proof, ensure_ascii=False) if proof else None, rid))
            out.executemany("UPDATE settlement SET status=?,reason=?,proof=? WHERE fact_id=?", updates)



def build(data, side, target, cache=None):
    with target.open("xb"):
        pass
    with closing(sqlite3.connect(target)) as out:
        out.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA temp_store=MEMORY;")
        prepare(data, side, out)
        if cache:
            settle(data, out, cache)
        out.commit()
        out.executescript("ANALYZE; PRAGMA journal_mode=DELETE;")
        print(out.execute("SELECT reason,count(*),count(DISTINCT doc) FROM settlement GROUP BY reason").fetchall())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("data", "side", "target"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--cache", type=Path)
    build(**vars(parser.parse_args()))
