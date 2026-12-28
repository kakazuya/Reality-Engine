"""
Parse the NSE financial-results XBRL files into a dated quarterly table.

Input (already downloaded by fetch_nse_api_raw --datasets nse_results_xbrl, nse_results_equities, nse_results_sme):
  raw_market/nse_results_xbrl/*.xml            one XBRL instance per results filing (INDAS / BANKING / NBFC / NONINDAS)
  raw_market/nse_results_{equities,sme}/*.json  NSE's results index: symbol, ISIN, period, consolidated, audited and the
                                                exchange dissemination time, keyed by the XBRL URL

Output: reality_engine/data/results_xbrl.db (separate file, so the main DB does not grow)
  filings   one row per XBRL file: identity, period, standalone/consolidated, audited, dissemination time (exchdisstime,
            the point-in-time stamp), taxonomy
  facts     every non-dimensional fact (no segment/axis members): concept, context, period start/end or instant, value
  quarterly view: one row per filing for the reporting period itself (DateOfStart/EndOfReportingPeriod), with the
            common Ind-AS line items pivoted out. Banks/NBFCs use other concepts: query `facts` for them.

Values are stored as filed (INR, not crores). Resumable: files already in `filings` are skipped.

    python -m reality_engine.scripts.parse_nse_results_xbrl            # all files
    python -m reality_engine.scripts.parse_nse_results_xbrl --limit 200
"""
import argparse
import glob
import json
import os
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from reality_engine.config import raw_dir

from lxml import etree

RAW = raw_dir("raw_market")
OUT = Path(__file__).resolve().parents[1] / "data" / "results_xbrl.db"
NS = {"xbrli": "http://www.xbrl.org/2003/instance"}
STD_CTX = __import__("re").compile(r"^(One|Two|Three|Four|Five|Six)(D|I)$")
TEXT_KEEP = {"Symbol", "ScripCode", "NameOfTheCompany", "ClassOfSecurity", "ReportingQuarter",
             "NatureOfReportStandaloneConsolidated", "WhetherResultsAreAuditedOrUnaudited", "DateOfStartOfReportingPeriod",
             "DateOfEndOfReportingPeriod", "DateOfStartOfFinancialYear", "DateOfEndOfFinancialYear",
             "DateOfBoardMeetingWhenFinancialResultsWereApproved", "DateOfEndOfBoardMeeting",
             "DeclarationOfUnmodifiedOpinionOrStatementOnImpactOfAuditQualification", "TypeOfCompany", "ISIN"}
PIVOT = ["RevenueFromOperations", "OtherIncome", "Income", "CostOfMaterialsConsumed", "EmployeeBenefitExpense",
         "FinanceCosts", "DepreciationDepletionAndAmortisationExpense", "OtherExpenses", "Expenses",
         "ProfitBeforeExceptionalItemsAndTax", "ExceptionalItemsBeforeTax", "ProfitBeforeTax", "TaxExpense",
         "ProfitLossForPeriodFromContinuingOperations", "ProfitLossForPeriod", "ProfitOrLossAttributableToOwnersOfParent",
         "ComprehensiveIncomeForThePeriod", "BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations",
         "DilutedEarningsLossPerShareFromContinuingAndDiscontinuedOperations", "PaidUpValueOfEquityShareCapital",
         "FaceValueOfEquityShareCapital"]
SCHEMA = """
CREATE TABLE IF NOT EXISTS filings (
  file TEXT PRIMARY KEY, taxonomy TEXT, xbrl_url TEXT, isin TEXT, symbol TEXT, scrip_code TEXT, company TEXT,
  index_period TEXT, reporting_quarter TEXT, consolidated TEXT, audited TEXT, period_start TEXT, period_end TEXT,
  fy_start TEXT, fy_end TEXT, board_meeting TEXT, broadcast_ts TEXT, dissem_ts TEXT, filing_ts TEXT,
  audit_opinion TEXT, n_facts INTEGER, status TEXT, parsed_at TEXT);
CREATE TABLE IF NOT EXISTS facts (
  file TEXT, concept TEXT, context TEXT, period_start TEXT, period_end TEXT, instant TEXT, value REAL, unit TEXT, decimals TEXT,
  suspect INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_facts_file ON facts(file);
CREATE INDEX IF NOT EXISTS ix_facts_concept ON facts(concept);
CREATE INDEX IF NOT EXISTS ix_filings_isin ON filings(isin, period_end);
"""


def fact_suspect(concept: str, v: float) -> int:
    """1 when a filed value is a plain unit/field slip by its own concept's range (F09).

    FaceValueOfEquityShareCapital >1000 (a share count pasted in), <=0, or <0.5;
    PaidUpValueOfEquityShareCapital <=0; |EPS| > 10000 (a total pasted as per-share);
    PercentageOfGrossNpa/PercentageOfNpa stored as a 0-1 fraction. The value is kept
    as filed; downstream quarantine reads this flag.
    """
    if concept == "FaceValueOfEquityShareCapital":
        return int(v <= 0 or v > 1000 or 0 < v < 0.5)
    if concept == "PaidUpValueOfEquityShareCapital":
        return int(v <= 0)
    if "EarningsLossPerShare" in concept:
        return int(abs(v) > 10000)
    if concept in ("PercentageOfGrossNpa", "PercentageOfNpa"):
        return int(0 < v < 1)
    return 0


def nse_ts(s, *, require_time=False):
    """'30-Mar-2024 11:26:16' -> '2024-03-30T11:26:16' (IST, as published); None if blank."""
    if require_time and ":" not in (s or ""):
        return None
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%d-%b-%Y"):
        try:
            return datetime.strptime((s or "").strip(), fmt).isoformat()
        except ValueError:
            pass
    return None


def load_index():
    idx = {}
    for d in ("nse_results_equities", "nse_results_sme"):
        for f in glob.glob(str(RAW / d / "*.json")):
            try:
                rows = json.load(open(f, encoding="utf-8"))
            except Exception:
                continue
            rows = rows if isinstance(rows, list) else rows.get("data", [])
            for r in rows:
                u = r.get("xbrl") or ""
                if u.endswith(".xml"):
                    idx[os.path.basename(u)] = r
    # 'Integrated Filing - Financials' index (results from the Mar-2025 quarter; fetch_nse_api_raw --datasets
    # nse_integrated): mapped onto the old index's field names. broadcast_Date = when NSE published the filing = the
    # point-in-time stamp (creation_Date is ~15 s later); there is no ISIN in this index (the XBRL carries it).
    for d in ("nse_integrated_equities", "nse_integrated_sme"):
        for f in glob.glob(str(RAW / d / "*.json")):
            try:
                rows = json.load(open(f, encoding="utf-8"))
            except Exception:
                continue
            for r in rows:
                u = r.get("xbrl") or ""
                if u.endswith(".xml"):
                    idx[os.path.basename(u)] = integrated_meta(r)
    return idx


def integrated_meta(r):
    """One 'Integrated Filing' list entry under the old index's field names."""
    return {"xbrl": r.get("xbrl"), "symbol": r.get("symbol"), "companyName": r.get("cmName") or r.get("smName"),
            "period": f"Integrated-{r.get('type_Sub') or 'Original'}", "consolidated": r.get("consolidated"),
            "audited": r.get("audited"), "broadCastDate": r.get("broadcast_Date"),
            "exchdisstime": r.get("broadcast_Date"), "filingDate": r.get("creation_Date")}


def parse(path, *, strict=False):
    tree = etree.parse(path if hasattr(path, "read") else str(path), etree.XMLParser(recover=not strict, huge_tree=not strict, resolve_entities=False))
    root = tree.getroot()
    if strict and (root.tag != "{%s}xbrl" % NS["xbrli"] or tree.docinfo.doctype):
        raise ValueError("expected an XBRL instance without a DTD")
    ctx = {}
    for c in root.findall("xbrli:context", NS):
        if c.find(".//xbrli:scenario", NS) is not None or c.find(".//xbrli:segment", NS) is not None:
            continue   # dimensional (segment / axis member) contexts are left out
        p = c.find("xbrli:period", NS)
        ctx[c.get("id")] = (p.findtext("xbrli:startDate", namespaces=NS), p.findtext("xbrli:endDate", namespaces=NS),
                            p.findtext("xbrli:instant", namespaces=NS))
    facts, text = [], {}
    for el in root:
        if not isinstance(el.tag, str):
            continue
        cref = el.get("contextRef")
        if cref not in ctx:
            # ~40k NSE files reference the standard contexts (OneD = this quarter, FourD = year to date, OneI = period
            # end, ...) without defining them; keep those, dated later from the filing's own reporting-period facts
            if not cref or not STD_CTX.match(cref):
                continue
            ctx[cref] = (None, None, None)
        concept = etree.QName(el).localname
        val = (el.text or "").strip()
        if concept in TEXT_KEEP:
            text.setdefault(concept, {})[cref] = val
        try:
            v = float(val)
        except ValueError:
            continue
        s, e, i = ctx[cref]
        facts.append((concept, cref, s, e, i, v, el.get("unitRef"), el.get("decimals"), fact_suspect(concept, v)))
    return facts, text


def filing_row(name, r, source, *, strict=False):
    """The `filings` row of one XBRL file and its facts; `source` is a path or a binary file object."""
    try:
        facts, text = parse(source, strict=strict)
        first = lambda k: next(iter(text.get(k, {}).values()), None)   # noqa: E731
        if strict:
            symbol = text.get("Symbol", {}).get("OneD") or first("Symbol")
            if symbol and r.get("symbol") and symbol.upper() != r["symbol"].strip().upper():
                raise ValueError("list and filing symbols disagree")
            end = text.get("DateOfEndOfReportingPeriod", {}).get("OneD") or first("DateOfEndOfReportingPeriod")
            datetime.strptime(end, "%Y-%m-%d")
            if any(f[1] == "OneD" and f[3] and f[3] != end for f in facts):
                raise ValueError("reporting period and current context disagree")
        status = "ok" if facts else "no_facts"
    except Exception as e:   # noqa: BLE001  (truncated/HTML error pages saved as .xml)
        facts, text, status = [], {}, f"error: {str(e)[:80]}"
        first = lambda k: None   # noqa: E731
    row = (name, name.split("_")[0], r.get("xbrl"), r.get("isin") or first("ISIN"), r.get("symbol") or first("Symbol"),
           first("ScripCode"), r.get("companyName") or first("NameOfTheCompany"), r.get("period"),
           first("ReportingQuarter"), r.get("consolidated") or first("NatureOfReportStandaloneConsolidated"),
           r.get("audited") or first("WhetherResultsAreAuditedOrUnaudited"),
           text.get("DateOfStartOfReportingPeriod", {}).get("OneD") or first("DateOfStartOfReportingPeriod"),
           text.get("DateOfEndOfReportingPeriod", {}).get("OneD") or first("DateOfEndOfReportingPeriod"),
           first("DateOfStartOfFinancialYear"), first("DateOfEndOfFinancialYear"),
           first("DateOfBoardMeetingWhenFinancialResultsWereApproved") or first("DateOfEndOfBoardMeeting"),
           nse_ts(r.get("broadCastDate"), require_time=True), nse_ts(r.get("exchdisstime"), require_time=True), nse_ts(r.get("filingDate")),
           first("DeclarationOfUnmodifiedOpinionOrStatementOnImpactOfAuditQualification"), len(facts), status,
           datetime.now().isoformat(timespec="seconds"))
    return row, facts


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--reparse", action="store_true", help="drop files that gave no facts or failed, and parse them again")
    a = ap.parse_args()
    db = sqlite3.connect(OUT, timeout=120)
    db.executescript(SCHEMA)  # ssd-ok: incremental loader into an existing indexed store, adds only files not held
    if "suspect" not in {r[1] for r in db.execute("PRAGMA table_info(facts)")}:
        db.execute("ALTER TABLE facts ADD COLUMN suspect INTEGER DEFAULT 0")  # F09 migration for old DBs
        db.commit()
    if a.reparse:
        with db:
            bad = [r[0] for r in db.execute("SELECT file FROM filings WHERE status <> 'ok'")]
            db.executemany("DELETE FROM facts WHERE file=?", [(b,) for b in bad])
            db.executemany("DELETE FROM filings WHERE file=?", [(b,) for b in bad])
        print("re-parsing", len(bad))
    done = {r[0] for r in db.execute("SELECT file FROM filings")}
    files = sorted(f for f in os.listdir(RAW / "nse_results_xbrl") if f.endswith(".xml") and f not in done)
    if a.limit:
        files = files[:a.limit]
    idx = load_index()
    print(f"files to parse {len(files)} (already {len(done)}), index entries {len(idx)}", flush=True)
    t0, n = time.time(), 0
    batch_f, batch_x = [], []
    for name in files:
        row, facts = filing_row(name, idx.get(name, {}), RAW / "nse_results_xbrl" / name)
        batch_f.append(row)
        batch_x.extend((name, *f) for f in facts)
        n += 1
        if n % 1000 == 0 or n == len(files):
            with db:
                db.executemany("INSERT OR REPLACE INTO filings VALUES (" + ",".join("?" * 23) + ")", batch_f)
                db.executemany(
                    "INSERT INTO facts (file, concept, context, period_start, period_end, instant, value, unit, decimals, suspect)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?)", batch_x)
            batch_f, batch_x = [], []
            print(f"{n}/{len(files)} ({n / (time.time() - t0):.0f} files/s)", flush=True)
    # the reporting period is context 'OneD' (NSE's standard id for the current quarter / half / year); dates on the
    # contexts are not trusted: some filers stamp the year-to-date context (FourD) with the quarter's dates
    cols = ",\n  ".join(f"MAX(CASE WHEN x.concept='{c}' THEN x.value END) AS {c}" for c in PIVOT)
    db.executescript(f"""DROP VIEW IF EXISTS quarterly;
CREATE VIEW quarterly AS
SELECT f.file, f.taxonomy, f.isin, f.symbol, f.scrip_code, f.company, f.consolidated, f.audited, f.period_start, f.period_end,
       f.index_period, f.reporting_quarter, f.board_meeting, f.dissem_ts, f.broadcast_ts,
  {cols}
FROM filings f JOIN facts x ON x.file = f.file AND x.context = 'OneD'
WHERE f.status = 'ok'
GROUP BY f.file;""")
    print(db.execute("SELECT status, COUNT(*) FROM filings GROUP BY 1").fetchall())
    print("with dissemination time", db.execute("SELECT COUNT(*) FROM filings WHERE dissem_ts IS NOT NULL").fetchone())


if __name__ == "__main__":
    main()
