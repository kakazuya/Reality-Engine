"""Blinded filing exposures. Run as a module from the outer project root."""

import csv
import hashlib
import json
import os
import random
import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from reality_engine.db.readonly import connect_ro

OUT = Path("D:/RealityEngine/data/t267") / os.environ.get("EXPOSURE_RUN", "exposure_r5")
DATA = Path(os.environ.get("AR_FACTS_DB", "reality_engine/data/ar_facts.db")).parent
IST = timezone(timedelta(hours=5, minutes=30))


def timestamp(value):
    if not value:
        return None
    try:
        t = datetime.fromisoformat(value)
    except ValueError:
        return None
    if len(value) == 10:
        t = t.replace(hour=23, minute=59, second=59, microsecond=999999)
    if t.tzinfo is None:
        t = t.replace(tzinfo=IST)
    return t.astimezone(IST).isoformat(timespec="microseconds")


def read(name, sql, params=()):
    with closing(connect_ro(DATA / (name + ".db"), timeout_s=180)) as con:
        cursor = con.execute(sql, params)
        names = [c[0] for c in cursor.description]
        for row in cursor:
            yield dict(zip(names, row))


def annual(query):
    return read(
        "ar_facts",
        """
        SELECT f.rowid AS id,f.doc_id,f.isin,f.page,f.item,f.value_raw,f.value,f.unit,
               f.period,f.basis,f.quote,f.value_check,d.fiscal_year,d.filed_at,d.filed_at_source,
               d.sha256,d.ts
        FROM ar_facts_fts x JOIN ar_facts f ON f.rowid=x.rowid
        JOIN ar_docs d ON d.doc_id=f.doc_id AND d.isin=f.isin
        WHERE ar_facts_fts MATCH ? AND d.filed_at >= '2019' AND d.filed_at < '2026'
        AND d.filed_at_source IN ('bse_ar_api','bse_feed') AND f.page BETWEEN 1 AND d.n_pages
        AND d.fiscal_year < substr(d.filed_at,1,11) AND f.unit='%'""",
        (query,),
    )


def save(path, rows):
    tmp = path.with_suffix(".part")
    with tmp.open("w", encoding="utf8") as out:
        for row in rows:
            print(json.dumps(row, ensure_ascii=False), file=out)
    tmp.replace(path)


def load(path):
    with path.open(encoding="utf8") as src:
        for line in src:
            yield json.loads(line)


def current_period(r):
    year = r["fiscal_year"][:4]
    period = (r["period"] or "").strip().upper()
    return period.replace(" ", "") in ("FY" + year[2:], "FY" + year) or (
        re.findall(r"20\d\d", period) == [year]
        and "31" in period
        and ("MAR" in period or "03" in period)
    )


def debt_candidates(rows, *, wider=False):
    seen = set()
    for r in rows:
        label = r["item"].lower()
        if not (
            current_period(r)
            and r["basis"] in ("standalone", "consolidated")
            and r["value_check"] == "page"
            and r["value"] is not None
            and 0 <= r["value"] <= 100
            and re.search(
                r"(?:variable|floating) rate borrowings?(?: %| percentage|$)|(?:%|percentage) of borrowing |borrowings? at (?:variable|floating)"
                if wider
                else r"total (?:borrowings|debt|loans)|(?:%|percentage|share) of (?:the )?(?:total )?(?:borrowings|debt|loans)",
                label,
            )
            and not re.search(
                "fixed|weighted|average|term|hedg|swap|foreign|currency|sensitivity|increase|decrease|cost|undrawn",
                label,
            )
        ):
            continue
        key = r["isin"], r["fiscal_year"], r["basis"], r["filed_at"]
        if key not in seen:
            seen.add(key)
            yield r


def drive_bytes(path):
    """Stream only the indexed original into memory. The caller checks the manifest hash."""
    import subprocess

    from reality_engine import raw_store

    top, _, rest = path.strip("/").partition("/")
    remote = f"{raw_store.ARCHIVE}/{path}"
    options = []
    if top == raw_store.ARCH17_TOP:
        remote = raw_store.ARCH17_REMOTE + rest
        options = [f"--drive-root-folder-id={raw_store.ARCH17_ROOT_ID}"]
    try:
        return subprocess.run(
            ["rclone", "cat", remote, *options],
            capture_output=True,
            check=True,
            timeout=120,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
    except subprocess.SubprocessError as exc:
        raise OSError("Drive stream failed") from exc


def dated(rows):
    history = defaultdict(list)
    for h in read(
        "equity_intelligence",
        "SELECT * FROM symbol_isin_history WHERE first_date < '2026'",
    ):
        history[h["isin"]].append(h)
    scans = {
        r["doc_id"]
        for r in read(
            "equity_intelligence", "SELECT doc_id FROM ar_doc_scan WHERE verdict='ok'"
        )
    }
    for r in rows:
        versions = [
            h
            for h in history[r["isin"]]
            if h["first_date"] <= r["filed_at"][:10] <= h["last_date"]
        ]
        if (
            versions
            and (r.get("source") or r["doc_id"] in scans)
            and timestamp(r["filed_at"])
            and r["fiscal_year"] < r["filed_at"][:10]
        ):
            yield dict(r, mapping=versions)


TERMS = "steel OR aluminium OR aluminum OR copper OR zinc OR cement OR coal OR nickel OR cotton OR rubber OR sugar OR gas OR petroleum"
PRODUCT_QUERY = f"({TERMS} OR imports OR imported OR exports) AND (revenue OR sales OR turnover OR cost OR materials OR consumption OR exports OR imports)"


def supplementary():
    for name, sql in [
        (
            "deck_figures",
            """SELECT f.rowid id,p.doc_id,p.isin,p.known_at filed_at,f.page_no page,
            f.metric item,f.value,f.period,f.sha256,p.run_ts ts,f.raw_number quote
            FROM facts_metric_fts x JOIN facts f ON x.rowid=f.rowid
            JOIN pages p ON p.sha256=f.sha256 AND p.page_no=f.page_no AND p.prompt_version=f.prompt_version
            WHERE facts_metric_fts MATCH ? AND f.is_final=1 AND f.unit='%'
            AND p.known_at >= '2019' AND p.known_at < '2026'""",
        ),
        (
            "concall_facts",
            """SELECT f.rowid id,f.doc_id,f.isin,f.filed_at,f.metric item,f.value,
            f.period,f.quote,d.run_at ts,f.basis FROM cc_items_fts x JOIN cc_items f ON x.rowid=f.rowid
            JOIN cc_docs d ON d.doc_id=f.doc_id WHERE cc_items_fts MATCH ? AND f.unit='%'
            AND f.filed_at >= '2019' AND f.filed_at < '2026'""",
        ),
    ]:
        save(OUT / (name + ".jsonl"), read(name, sql, (PRODUCT_QUERY,)))


def results():
    import io
    from xml.etree.ElementTree import ParseError

    from reality_engine.pilot3.xbrl_segments import parse_file

    with closing(connect_ro("D:/RealityEngine/drive_index/raw_to_drive.db")) as con:
        files = {
            Path(rel).name: (drive, md5)
            for rel, drive, md5 in con.execute(
                """SELECT rel,drive_path,md5 FROM local_file WHERE root='raw'
               AND rel GLOB 'raw_market/nse_results_xbrl/*' AND drive_path IS NOT NULL"""
            )
        }
    rows = read(
        "results_xbrl",
        """SELECT file,isin,consolidated,fy_start,period_end fiscal_year,
        dissem_ts filed_at,parsed_at ts FROM filings WHERE period_end=fy_end AND status='ok'
        AND dissem_ts >= '2019' AND dissem_ts < '2026' AND symbol IN
        ('VEDL','HINDALCO','TATASTEEL','JSWSTEEL','HINDZINC','SAIL','HINDCOPPER','NATIONALUM',
         'JINDALSTEL','JSL','APLAPOLLO','ULTRACEMCO','GRASIM','COALINDIA','RELIANCE','ONGC')""",
    )

    def extract(r):
        drive, md5 = files[r["file"]]
        try:
            data = drive_bytes(drive)
            if hashlib.md5(data).hexdigest() != md5:
                raise ValueError("manifest mismatch")
            parsed = parse_file(io.BytesIO(data))
            period = (r["fy_start"], r["fiscal_year"])
            return dict(
                r,
                segments=[
                    s
                    for s in parsed["segments"]
                    if (s["start"], s["end"]) == period
                    and s["concept"] == "SegmentRevenue"
                ],
                total=parsed["totals"].get("SegmentRevenue", {}).get(period),
                sha256=hashlib.sha256(data).hexdigest(),
            )
        except (OSError, ValueError, ParseError) as exc:
            return dict(r, error=type(exc).__name__)

    with ThreadPoolExecutor(4) as pool:
        save(
            OUT / "results.jsonl",
            pool.map(extract, [r for r in rows if r["file"] in files]),
        )


COUNTRIES = {
    "us": "USA",
    "usa": "USA",
    "united states": "USA",
    "uk": "UK",
    "japan": "Japan",
    "germany": "Germany",
    "china": "China",
    "bangladesh": "Bangladesh",
    "france": "France",
    "uae": "UAE",
    "australia": "Australia",
    "canada": "Canada",
    "brazil": "Brazil",
}


def matches(label, terms):
    return {term for term in terms if re.search(r"\b" + term + r"\b", label)}


def classify(item):
    """A reported share needs an explicit denominator. Claims remain unverified."""
    text = item.lower().replace("aluminum", "aluminium").replace("-", " ")
    if re.search(
        r"growth|increase|decrease|prior|previous|last year|volume|industry|market share|"
        r"estimate|target|expected|decline|margin|india.s|indian|world|global|guidance|"
        r"capacity|more than|less than|inconsistent|quarter|\b[qh][1-4]|yoy|y/y|projected",
        text,
    ):
        return
    products = matches(text, TERMS.lower().split(" or "))
    if len(products) > 1:
        return
    product = next(iter(products), None)
    if "export" in text:
        countries = matches(text, COUNTRIES)
        if (
            len(countries) == 1
            and re.fullmatch(
                r"(?:[a-z ]+ share of (?:total )?exports|share of exports to [a-z ]+)",
                text,
            )
            and not re.search(r" and |europe|dollar|currency|excluding|region", text)
        ):
            return "exporter", COUNTRIES[countries.pop()], "exports"
        if not countries and re.fullmatch(
            r"exports? (?:share of|contribution to|as % of) (?:total )?(?:revenue|sales|turnover)s?",
            text,
        ):
            return "exporter", "all exports", "revenue"
        return
    if "imported" in text or "imports" in text:
        if re.search(
            r"imported raw materials?|imported cost of materials|cost of materials consumed.*imported|total raw material consumption",
            text,
        ):
            return "importer", product or "all inputs", "raw materials"
        return
    if not product:
        return
    if re.search(
        r"share of fuel cost|of (?:overall |total )?raw material cost|share of total cost",
        text,
    ):
        return (
            "user",
            product,
            "fuel cost"
            if "fuel cost" in text
            else "raw material cost"
            if "raw material" in text
            else "total cost",
        )
    if re.search(
        r"total turnover|of turnover|revenue mix|of total revenue|of total sales", text
    ) and not re.search(
        r"trading|distribution|resale|dealer|scrap|services|non steel|corporation|limited|customer|client|supplier|ltd",
        text,
    ):
        return "producer", product, "revenue"


def claims():
    seen = set()
    for source in ("products", "cost", "deck_figures", "concall_facts"):
        for r in load(OUT / (source + ".jsonl")):
            kind = classify(r["item"] or "")
            if not kind:
                continue
            if source in ("products", "cost"):
                if (
                    not current_period(r)
                    or r["value_check"] != "page"
                    or r["id"] in seen
                ):
                    continue
                seen.add(r["id"])
            else:
                m = re.fullmatch(
                    r"FY\s*'?(?:20)?(1[9]|2[0-5])", r["period"] or "", re.IGNORECASE
                )
                if not m:
                    continue
                r["fiscal_year"] = "20" + m[1] + "-03-31"
                r["source"] = source
                r["basis"] = r.get("basis") or "unspecified"
            number = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*%?\s*", str(r["value"]))
            if (
                number
                and float(number[1]) <= 100
                and r["filed_at"][:10] > r["fiscal_year"]
            ):
                yield dict(r, value=float(number[1]), kind=kind)


HEADING = re.compile(
    r"(?:^|\n)\s*(?:\d{1,3}\s+)?(?:notes? (?:forming (?:an integral )?part of|to|on|of)(?: the)? )?"
    r"(standalone|consolidated) (?:ind as )?(?:financial statements?|balance sheet|statement of "
    r"(?:changes in equity|profit|cash flows)|notes (?:to|on|forming part of) (?:the )?financial statements?)\b"
)


def governing(r, raw):
    """The nearest section heading controls, never a pronoun or navigation tab."""
    path = OUT / f"tops-{r['doc_id']}.jsonl"
    pages = dict(load(path)) if path.exists() else {}
    pages[r["page"]] = raw[:800]
    for n in range(r["page"], max(0, r["page"] - 91), -1):
        if n not in pages:
            break
        top = pages[n].lower().replace("stand alone", "standalone")
        head = "\n".join(
            " ".join(line.split()) for line in top.splitlines() if line.strip()
        )[:500]
        head = re.sub(r"notes \((standalone|consolidated)\) on", r"\1 notes on", head)
        lines = head.splitlines()
        hits = [
            m
            for i in range(len(lines))
            if (m := HEADING.match(" ".join(lines[i : i + 4])))
        ]
        if hits:
            if len({h[1] for h in hits}) != 1 or re.search(
                r"standalone (?:and |/ )?consolidated|consolidated (?:and |/ )?standalone",
                head,
            ):
                return None
            return {"basis": hits[0][1], "page": n, "heading": hits[0][0].strip()}
        if re.search(
            r"(?:^|\n)(?:independent auditor|balance sheet as at|directors. report)",
            head,
        ):
            break
    return None


RISK_HEADING = re.compile(
    r"(?im)^[ \t]*(?:\(?[a-z0-9]+[.)]\s*)?(?:market risk\s*[-–:]\s*)?"
    r"interest rate risk[ \t:]*$"
)
EXCLUSION = re.compile(
    r"\bexcl(?:uding|udes?|uded|usion(?:s)?)?\b|trade credits?|other than unsecured"
)


COVERAGE_LIMIT = re.compile(
    r"\b(?:mostly|mainly|primarily|predominantly) (?:pertain(?:s|ing)?|relat(?:es|ing)) to\b"
    r"|\b(?:based (?:on|upon)|on the basis of|as per) (?:the )?(?:(?:last|latest) )?"
    r"(?:available (?:details|information|data)|(?:details|information|data) available)\b"
)
NEXT_RISK = re.compile(
    r"(?im)^[ \t]*(?:\(?[a-z0-9]+[.)][ \t]*)?(?:credit|liquidity|currency|foreign exchange|commodity price) risk[ \t:]*$"
)


# Additional section boundaries for adjacent-page notes. Keep NEXT_RISK for
# the original, more conservative, cited-page coverage check.
OTHER_RISK = re.compile(
    r"(?im)^[ \t]*(?:\(?[\w.]+[.)][ \t]*)?(?:market risk\s*[-–:]\s*)?"
    r"(?:credit|liquidity|(?:foreign )?currency|foreign exchange|(?:commodity )?price|commodity|capital)"
    r" risk(?: exposure| management| and sensitivity| \(see note \d+\))?[ \t:.]*$"
)
SPECIAL_BASIS = re.compile(
    r"\b(?:includ(?:es?|ing)|inclusive of) security deposits?\b"
    r"|\b(?:except(?: for|ing)?|other than|(?:do|does) not include|without) "
    r"(?:the )?(?:lease liabilities|leases?|(?:unsecured |secured |bank |term )?(?:loans?|borrowings?|debt)|trade credits?)\b"
    r"|\b(?:considered|treated|classified) as (?:fixed|floating|variable)[ -]rate (?:borrowings?|loans?|debt)\b"
)
SWAP = re.compile(
    r"\bswaps?\b|\b(?:swapped|converted) (?:from (?:fixed|floating)(?: rates?)? )?"
    r"(?:to|into|for) (?:a )?(?:fixed|floating)\b"
    r"|\b(?:fixed-to-floating|floating-to-fixed)\b"
)
RATE_SWAP = re.compile(r"\binterest[ -]rate[ -]swaps?\b")
NET = re.compile(
    r"\bnet (?:(?:floating|variable|interest)(?: rate)? )?exposure\b"
    r"(?: to (?:cash ?fl ?ow (?:due to )?)?interest rate risk)?[ :]*"
)
NUMBER = r"\d+(?:,\d+)*(?:\.\d+)?"
NET_ROW = re.compile(rf"({NUMBER})(?![\d,.]| *%)(?: (\(?[+-]?{NUMBER}) *%)?")
PRETAX_SHOCK = re.compile(
    r"\b(\d+(?:\.\d+)?) bps? increase would decrease (?:the )?profit before tax"
    rf"(?: and other equity)? by \(?({NUMBER})"
)


def debt_section(lead, tail, previous_page, following_page):
    """Extend only the qualifier screen. Never borrow a year, amount or basis from a neighbour."""
    if previous_page:
        # A currency or liquidity section can precede an unnumbered rate
        # subsection. Keep the final subsection even if its heading is split.
        boundaries = list(OTHER_RISK.finditer(previous_page))
        if boundaries:
            previous_page = previous_page[boundaries[-1].end() :]
        starts = list(RISK_HEADING.finditer(previous_page))
        if starts:
            previous_page = previous_page[starts[-1].start() :]
        if not boundaries or re.search(
            r"(?i)\b(?:interest|floating|variable)[ -]rate", previous_page
        ):
            lead = " ".join(previous_page.lower().split()) + " " + lead
    if following_page:
        end = OTHER_RISK.search(following_page)
        if end:
            following_page = following_page[: end.start()]
        tail += " " + " ".join(following_page.lower().split())
    return lead, tail


def unresolved_swap(lead, tail, amount, value, pages):
    """Reject adjustments and ambiguous hedges. Never derive a net share."""
    section = lead + tail
    if re.search(
        r"\bswaps? (?:\(notional principal amount\) )?\(?-?\d"
        r"|\bafter taking into account the effect of interest rate swaps?\b",
        section,
    ):
        return True
    # Currency tables also print bare "Net exposure" rows. Keep the entire
    # lead-in for swaps, but compare amounts inside the interest table only.
    if "foreign currency risk" in lead:
        lead = lead.rsplit("interest rate risk exposure", 1)[-1]
    table = (lead + tail).replace("ﬂ", "fl")
    checked = False
    for net in NET.finditer(table):
        rest = table[net.end() :]
        if rest.startswith(("to foreign", "to currency", "to exchange")):
            continue
        # The first column is the current year. Do not search ahead to a
        # comparative value when the current net is blank or parenthesised.
        row = NET_ROW.match(rest)
        if (
            not amount
            or not row
            or float(row[1].replace(",", "")) != float(amount.replace(",", ""))
        ):
            return True
        if row[2] and (
            row[2].startswith("(") or float(row[2].replace(",", "")) != value
        ):
            return True
        checked = True
    # Cross-currency interest swaps can be disclosed in the adjacent
    # derivatives note. Generic currency forwards alone are not evidence.
    if not SWAP.search(section) and not RATE_SWAP.search(pages):
        return False
    if (
        value == 0
        and "no variable rate borrowings and interest rate swap contracts" in section
    ):
        return False
    return not checked


def sensitivity_conflict(total, value, tail):
    """Veto an inconsistent pre-tax shock, never use sensitivity to fill the share."""
    shock = PRETAX_SHOCK.search(tail)
    if not total or not shock:
        return False
    base = float(total.replace(",", "")) * float(shock[1]) / 10_000
    impact = float(shock[2].replace(",", ""))
    # Allow half a printed unit of rounding and the existing 0.51 pp tolerance.
    decimals = len(shock[2].partition(".")[2])
    return abs(impact - base * value / 100) > 0.5 * 10**-decimals + base * 0.0051


def structural(r, raw, *, previous_page="", following_page=""):
    """Match on the cited page and veto qualified shares across the disclosure."""
    raw = raw.lower()
    text = " ".join(raw.split())
    starts = [
        len(" ".join(raw[: h.start()].split())) for h in RISK_HEADING.finditer(raw)
    ]

    ends = [len(" ".join(raw[: h.start()].split())) for h in NEXT_RISK.finditer(raw)]
    boundaries = [
        len(" ".join(raw[: h.start()].split())) for h in OTHER_RISK.finditer(raw)
    ]
    year = r["fiscal_year"][:4]
    previous = str(int(year) - 1)
    date = rf"(?:31(?:st)?[ .-]+mar(?:ch)?[, .-]+(?:{year}|{year[2:]})\b|march 31,? {year})"
    number = NUMBER
    patterns = [
        (
            "aggregate",
            r"% of borrowings (?:out of above )?(?:bearing|at) variable (?:rate )?(?:(?:of|on) interest )?(?P<pct>\d+(?:\.\d+)?)(?![\d.,])",
        ),
        (
            "reverse mix",
            rf"variable rate borrowings (?P<amount>{number}) (?P<pct>{number})% {number} {number}% fixed rate borrowings {number} {number}% {number} {number}% total borrowings (?P<total>{number}) 100(?:\.00)?%",
        ),
        (
            "ratio",
            rf"variable rate borrowings (?P<amount>{number}) {number} percentage of variable rate borrowings to total borrowings (?P<pct>{number})% {number}% total borrowings (?P<total>{number})",
        ),
        (
            "balance",
            rf"variable rate borrowings outstanding.{{0,150}}?{date}.{{0,90}}?{previous} weighted average cost {number}% {number}% outstanding balance\*? {number} {number} % of total borrowings (?P<pct>{number})%",
        ),
        (
            "mix",
            rf"variable rate borrowings (?P<amount>{number}) (?P<pct>{number})%? {number} {number}%? total(?: borrowings)? (?P<total>{number}) 100(?:\.00)?%?\b",
        ),
        (
            "narrative",
            rf"{date},? (?:approximately )?(?P<pct>{number})% of the (?:company|group)['’]s borrowings (?:is|are) at variable rate of interest",
        ),
        (
            "loans",
            rf"(?:variable rate loans?|floating rate loans?|variable rate borrowings|borrowings|bank overdrafts, bank loans, cash credit|bank loans, cash credits, working capital loans|bank loans, cash credit) (?:% of total loans )?(?:(?P<rate>{number})% )?(?P<amount>{number}) (?P<pct>{number})%",
        ),
    ]
    for layout, pattern in patterns:
        for m in re.finditer(pattern, text):
            before = text[max(0, m.start() - 450) : m.start()]
            excerpt = text[max(0, m.start() - 320) : m.end() + 120]
            if float(m["pct"].replace(",", "")) != r["value"]:
                continue
            heading = max((pos for pos in starts if pos <= m.start()), default=None)
            start = heading or 0
            aggregate_total = None
            section = text[start : m.end() + 120]
            if EXCLUSION.search(section):
                return "qualified denominator", section
            # Coverage footnotes can follow several comparative columns or a second table.
            end = next((pos for pos in ends if pos >= m.end()), len(text))
            coverage = text[start:end]
            if COVERAGE_LIMIT.search(coverage):
                return "limited coverage", coverage
            if layout == "narrative":
                if ("group" in m[0]) != (r["basis"] == "consolidated"):
                    return "scope conflict", excerpt
            elif layout == "loans":
                if (
                    not re.search(
                        r"(?:variable|floating) rate (?:of )?borrowings", before + m[0]
                    )
                    or "% of total loans" not in before
                ):
                    continue
                dates = list(re.finditer(date, before))
                if not dates:
                    continue
                # A prior-year row below the current-year data is not a comparative column header.
                tail = before[dates[-1].end() :]
                if re.search(r"\d+(?:\.\d+)?%|\d{1,3},\d{3}", tail) or len(tail) > 300:
                    continue
                if not re.search(r"(?:% of total loans|" + date + r")\s*$", before):
                    continue
                if "weighted" in before[-180:] and not m["rate"]:
                    continue
            elif layout != "balance":
                if not re.search(year + r".{0,70}" + previous, before):
                    continue
                if layout in ("mix", "reverse mix", "ratio"):
                    if layout == "mix" and (
                        "% of total" not in before
                        or "fixed rate borrowings" not in before
                    ):
                        continue
                    a, b = m["amount"], m["total"]
                else:
                    if "total borrowings" not in before:
                        continue
                    a = re.search(
                        r"borrowings (?:bearing|carrying|with) variable rate of interest ("
                        + number
                        + ")",
                        before,
                    )
                    b = re.search(r"total borrowings (" + number + ")", before)
                    a, b = a and a[1], b and b[1]
                    aggregate_total = b
                if a and b:
                    numerator, denominator = (float(v.replace(",", "")) for v in (a, b))
                    if (
                        denominator <= 0
                        or abs(100 * numerator / denominator - r["value"]) > 0.51
                    ):
                        return "amounts disagree", excerpt
            r["layout"] = layout
            # Preserve both original screens above, including the 120-character
            # exclusion check. Also check notes on either side of the table.
            stop = next((pos for pos in boundaries if pos >= m.end()), len(text))
            lead, tail = debt_section(
                text[start : m.start()],
                text[m.start() : stop],
                previous_page if heading is None else "",
                following_page if stop == len(text) else "",
            )
            scope = lead + tail
            if EXCLUSION.search(scope) or SPECIAL_BASIS.search(scope):
                return "qualified denominator", scope
            pages = " ".join(
                f"{previous_page or ''} {raw} {following_page or ''}".lower().split()
            )
            if unresolved_swap(
                lead, tail, m.groupdict().get("amount"), r["value"], pages
            ):
                return "swap or net exposure", scope if SWAP.search(scope) else pages
            if COVERAGE_LIMIT.search(scope):
                return "limited coverage", scope
            if sensitivity_conflict(aggregate_total, r["value"], tail):
                return "sensitivity conflict", scope
            return "page match", excerpt
    pos = max(0, text.find("variable rate"))
    return "aggregate not established", text[max(0, pos - 100) : pos + 310]


def check_page(r):
    page = OUT / f"page-{r['doc_id']}-{r['page']}.txt"
    if not page.exists():
        return "page unavailable", ""
    raw = page.read_text(encoding="utf8")
    r.pop("layout", None)
    heading = governing(r, raw)
    r["governing"] = heading
    path = OUT / f"context-{r['doc_id']}-{r['page']}.jsonl"
    context = next(load(path), {}) if path.exists() else {}
    valid = (
        r.get("sha256")
        and context.get("sha256") == r["sha256"]
        and "previous" in context
        and "following" in context
        and (r["page"] == 1 or bool((context["previous"] or "").strip()))
        and (context["following"] is None or bool(context["following"].strip()))
    )
    verdict, excerpt = structural(
        r,
        raw,
        previous_page=context["previous"] if valid else "",
        following_page=context["following"] if valid else "",
    )
    if not heading:
        return "no governing heading", excerpt
    if heading["basis"] != r["basis"]:
        return "basis conflict", excerpt
    if verdict == "page match" and not valid:
        return "context unavailable", excerpt
    return verdict, excerpt


def audit(draw, filename):
    snapshot = {r["id"]: r for r in load(OUT / "debt_snapshot.jsonl")}
    checks = {}
    with (OUT / filename).open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "id",
                "isin",
                "role",
                "fiscal_year",
                "basis",
                "known_at",
                "doc_id",
                "page",
                "item",
                "candidate_pct",
                "verdict",
                "excerpt",
                "sha256",
                "method",
                "status",
                "heading",
            ]
        )
        for drawn in draw:
            r = snapshot.get(drawn["id"], drawn)
            if "kind" in r:
                role, node, _ = r["kind"]
                page = OUT / f"page-{r['doc_id']}-{r['page']}.txt"
                text = " ".join(page.read_text(encoding="utf8").lower().split())
                label = {"importer": "import", "exporter": "export"}.get(role, node)
                pos = text.find(label.lower())
                excerpt = text[max(0, pos - 150) : pos + 250]
                hit = any(
                    float(v) == r["value"]
                    for v in re.findall(r"(?<![\d.,])(\d+(?:\.\d+)?)\s*%", excerpt)
                )
                verdict = (
                    "label and percentage nearby"
                    if pos >= 0 and hit
                    else "no local percentage proof"
                )
            else:
                role = "borrower"
                verdict, excerpt = check_page(r)
                if not r["confirmed"]:
                    verdict = "publication not corroborated"
            checks[r["id"]] = verdict
            writer.writerow(
                [
                    r["id"],
                    r["isin"],
                    role,
                    r["fiscal_year"],
                    r["basis"],
                    timestamp(r["filed_at"]),
                    r["doc_id"],
                    r["page"],
                    r["item"],
                    r["value"],
                    verdict,
                    excerpt,
                    r["sha256"],
                    r.get("layout", "PDF screen"),
                    "verified" if verdict == "page match" else "unverified",
                    r.get("governing"),
                ]
            )
    return checks


def materials():
    query = """SELECT f.rowid id,f.doc_id,f.isin,f.item,f.period,f.basis,f.page,f.value,f.unit,
        f.quote,d.fiscal_year,d.filed_at,d.sha256,d.ts FROM ar_facts_fts x
        JOIN ar_facts f ON f.rowid=x.rowid JOIN ar_docs d ON d.doc_id=f.doc_id AND d.isin=f.isin
        WHERE ar_facts_fts MATCH ? AND d.filed_at BETWEEN '2019' AND '2026'
        AND d.filed_at_source IN ('bse_ar_api','bse_feed') AND f.value_check='page' AND f.unit LIKE 'Rs%' """
    terms = "(steel OR aluminium OR aluminum OR copper OR zinc) AND (consumed OR consumption OR raw OR purchases)"
    save(OUT / "materials.jsonl", read("ar_facts", query, (terms,)))


def metal_costs():
    with closing(connect_ro(DATA / "ar_facts.db")) as con:
        for r in load(OUT / "materials.jsonl"):
            label = r["item"].lower().replace("aluminum", "aluminium")
            products = matches(label, ["steel", "aluminium", "copper", "zinc"])
            if (
                len(products) != 1
                or not current_period(r)
                or r["basis"] not in ("standalone", "consolidated")
                or not re.search(r"consumed|consumption", label)
                or re.search(
                    r"non.steel|limited|ltd|segment|stock|etc|iron|exposure|change|total|scrap sold|spares|fluoride|prior year|increased|decreased",
                    label,
                )
                or not r["value"]
                or r["value"] < 0
            ):
                continue
            totals = con.execute(
                """SELECT rowid,item,value,page FROM ar_facts WHERE doc_id=? AND
                period=? AND basis=? AND unit=? AND value_check='page' AND value>=?
                AND item LIKE '%material%consumed%'""",
                tuple(r[k] for k in ("doc_id", "period", "basis", "unit", "value")),
            )
            candidates = [
                t
                for t in totals
                if re.fullmatch(
                    r"(?:total )?(?:cost of )?(?:raw )?materials? consumed",
                    t[1],
                    re.IGNORECASE,
                )
            ]
            if len({t[2] for t in candidates}) == 1:
                total = min(candidates, key=lambda t: abs(t[3] - r["page"]))
                yield dict(
                    r,
                    numerator=r["value"],
                    denominator=total,
                    value=100 * r["value"] / total[2],
                    kind=("user", products.pop(), "raw material cost"),
                )


def segments():
    for r in load(OUT / "results.jsonl"):
        if not r.get("total") or r["total"] <= 0:
            continue
        parts = r["segments"]
        if (
            any(s["value"] < 0 for s in parts)
            or len({s["member"] for s in parts}) != len(parts)
            or sum(s["value"] for s in parts) != r["total"]
        ):
            continue
        amounts = defaultdict(float)
        for s in parts:
            terms = matches(
                s["name"].lower().replace("aluminum", "aluminium"),
                TERMS.lower().split(" or "),
            )
            if len(terms) == 1:
                amounts[terms.pop()] += s["value"]
        for product, amount in amounts.items():
            yield dict(
                r,
                source="results_xbrl",
                id=r["file"] + "#" + product,
                basis=r["consolidated"].lower(),
                value=100 * amount / r["total"],
                kind=("producer", product, "gross segment revenue"),
            )


def bounded(rows):
    """One non-overlapping allocation per release, basis and denominator. Never renormalise."""
    groups = defaultdict(list)
    for r in rows:
        key = (r["isin"], r["fiscal_year"], r["basis"], r["filed_at"], r["kind"][2])
        groups[key].append(r)
    for group in groups.values():
        entries = {}
        for r in group:
            k = r["kind"][:2]
            if k in entries and entries[k]["value"] != r["value"]:
                break
            entries[k] = r
        else:
            if (
                all(0 <= r["value"] <= 100 for r in entries.values())
                and sum(r["value"] for r in entries.values()) <= 100
            ):
                yield from entries.values()


def edge(r, verdict=None):
    role, node, denominator = r["kind"]
    verified = verdict == "page match" or r.get("source") == "results_xbrl"
    method = (
        "segment sum / filed gross segment total"
        if "segments" in r
        else "consumed / filed materials consumed"
        if "denominator" in r
        else "printed floating share"
        if role == "borrower"
        else "reported percentage candidate"
    )
    return {
        "isin": r["isin"],
        "fiscal_year": r["fiscal_year"],
        "basis": r["basis"],
        "role": role,
        "node": node,
        "denominator": denominator,
        "known_at": timestamp(r["filed_at"]),
        "source": r.get("source", "ar_facts"),
        "source_id": r["id"],
        "page": r.get("page"),
        "share": r["value"] / 100 if verified else None,
        "status": "verified" if verified else "unverified",
        "method": method,
        "audit": verdict,
        "pass_through": None,
        "evidence": r,
    }


def versions(edges):
    """Retain changes in release order. A repeated disclosure is not another allocation."""
    latest = {}
    for row in sorted(edges, key=lambda e: e["known_at"]):
        key = tuple(
            row[k]
            for k in ("isin", "fiscal_year", "basis", "denominator", "role", "node")
        )
        old = latest.get(key)
        if old and row["share"] is not None and old["share"] == row["share"]:
            old.setdefault("repeat_sources", []).append(
                (row["source_id"], row["known_at"])
            )
            continue
        latest[key] = row
        yield row


def build():
    checks = audit(load(OUT / "audit_draw.jsonl"), "sample.csv")
    rows = list(load(OUT / "debt_snapshot.jsonl"))
    edges = []
    for r in rows:
        verdict, _ = check_page(r)
        if not r["confirmed"]:
            verdict = "publication not corroborated"
        disclosure = edge(
            dict(r, kind=("borrower", "floating debt", "borrowings")), verdict
        )
        heading = r.get("governing")
        if not heading or heading["basis"] != r["basis"]:
            disclosure["basis"] = None
        if r.get("layout") == "loans":
            disclosure["denominator"] = "total loans"
        edges.append(disclosure)
    edges.extend(edge(r) for r in load(OUT / "product_snapshot.jsonl"))
    edges = list(versions(edges))
    save(OUT / "edges.jsonl", edges)
    debt = sorted(
        (
            r["evidence"]
            for r in edges
            if r["role"] == "borrower" and r["status"] == "verified"
        ),
        key=lambda r: r["id"],
    )
    audit(random.Random(26707).sample(debt, min(100, len(debt))), "verified_sample.csv")
    verified = {r["isin"] for r in edges if r["status"] == "verified"}
    universe = list(load(OUT / "universe.jsonl"))
    report(universe, verified, checks, edges)


def freeze():
    from itertools import chain

    save(
        OUT / "product_snapshot.jsonl",
        bounded(dated(chain(claims(), metal_costs(), segments()))),
    )
    freeze_debt()
    save(
        OUT / "universe.jsonl",
        read(
            "equity_intelligence",
            """SELECT isin,sector,updated_at FROM master_companies
        WHERE is_active=1 AND (nullif(trim(nse_symbol),'') IS NOT NULL OR nullif(trim(bse_code),'') IS NOT NULL)""",
        ),
    )


def freeze_debt():
    rows = list(dated(debt_candidates(load(OUT / "debt.jsonl"))))
    prior = {r["isin"] for r in rows}
    rows.extend(
        r
        for r in dated(debt_candidates(load(OUT / "debt.jsonl"), wider=True))
        if r["isin"] not in prior
    )
    with closing(connect_ro(DATA / "equity_intelligence.db")) as con:
        for r in rows:
            row = con.execute(
                """SELECT publication_date, pit_source, pit_tier, sha256_hash, isin
                FROM corporate_documents WHERE id=?""",
                (r["doc_id"],),
            ).fetchone()
            r["publication"] = row
            r["confirmed"] = bool(
                row
                and row[2] == 1
                and row[3] == r["sha256"]
                and row[4] == r["isin"]
                and timestamp(row[0])
                and timestamp(row[0])[:10] == r["filed_at"][:10]
            )
            if r["confirmed"]:
                r["filed_at"] = max(timestamp(row[0]), timestamp(r["filed_at"]))
    save(OUT / "debt_snapshot.jsonl", rows)


def report(universe, verified, checks, edges):
    for r in universe:
        sector = (r["sector"] or "").strip().lower()
        r["coverage"] = (
            "verified"
            if r["isin"] in verified
            else (
                "sector only"
                if sector
                not in ("", "unknown", "other", "na", "n/a", "general diversified", "-")
                else "nothing"
            )
        )
        r.update(
            source="master_companies",
            known_at=timestamp(r["updated_at"]),
            method="active snapshot",
            status="unverified",
        )
    save(OUT / "coverage.jsonl", universe)
    print(len(universe), Counter(r["coverage"] for r in universe))
    print(Counter(checks.values()), Counter((r["role"], r["status"]) for r in edges))


def event_edges(event, exposures, sectors=()):
    """Resolve the latest disclosed vintage of each basis before the event, never a future filing."""
    when = timestamp(event.get("known_at"))
    if not when or when >= "2026":
        return
    kind = event.get("kind") or event.get("instrument")
    product = (
        (event.get("product") or event.get("commodity") or "")
        .casefold()
        .replace("aluminum", "aluminium")
    )
    sector = (event.get("sector") or "").casefold()
    direction = {"up": 1, "down": -1, 1: 1, -1: -1}.get(event.get("direction"))
    latest = {}
    for r in exposures:
        if not r["known_at"] or r["known_at"] >= when:
            continue
        if not any(
            h["first_date"] <= when[:10] <= h["last_date"]
            for h in r["evidence"]["mapping"]
        ):
            continue
        if kind in ("repo", "repo_rate", "rbi_repo"):
            if r["role"] != "borrower":
                continue
        elif not product or product != r["node"].casefold() or r["role"] == "borrower":
            continue
        key = (
            r["isin"],
            r["basis"],
            r["role"],
            ("debt" if r["role"] == "borrower" else r["denominator"]),
        )
        if key not in latest or (r["fiscal_year"], r["known_at"]) > (
            latest[key]["fiscal_year"],
            latest[key]["known_at"],
        ):
            latest[key] = r
    for r in latest.values():
        multiplier = None
        if kind in ("repo", "repo_rate", "rbi_repo"):
            multiplier = -1
        elif kind == "commodity_price":
            multiplier = {"producer": 1, "user": -1, "importer": -1}.get(r["role"])
        elif kind == "import_duty" and r["role"] == "importer":
            multiplier = -1
        elif kind == "export_demand" and r["role"] == "exporter":
            multiplier = 1
        yield dict(
            r,
            event=event,
            exposure_status=r["status"],
            status="verified"
            if event.get("status") == r["status"] == "verified"
            else "unverified",
            sign=direction * multiplier if direction and multiplier else None,
            sign_rule=multiplier,
            edge_known_at=when,
        )
    linked = {r["isin"] for r in latest.values()}
    for r in sectors:
        if (
            sector
            and sector == (r["sector"] or "").casefold()
            and r["isin"] not in linked
            and r["known_at"]
            and r["known_at"] < when
            and r["coverage"] == "sector only"
        ):
            yield dict(
                r,
                event=event,
                node=sector,
                role="sector",
                sign=None,
                sign_rule=None,
                share=None,
                pass_through=None,
                edge_known_at=when,
            )


def repo_audit(path):
    rows = list(load(OUT / "edges.jsonl"))
    with path.open(encoding="utf-8-sig", newline="") as src:
        for event in csv.DictReader(src):
            if (
                event["instrument"] != "repo"
                or not timestamp(event["known_at"])
                or event["known_at"][:4] >= "2026"
            ):
                continue
            node = {
                k: event[k]
                for k in ("instrument", "known_at", "direction", "status", "source")
            }
            linked = list(event_edges(node, rows))
            yield dict(
                node,
                method="latest prior filing by basis",
                isins=sorted(
                    {r["isin"] for r in linked if r["exposure_status"] == "verified"}
                ),
                verified_pairs=sum(r["status"] == "verified" for r in linked),
            )


def main():
    import argparse
    import shutil

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--collect",
        action="store_true",
        help="Collect a fresh blinded sample into an empty directory",
    )
    parser.add_argument(
        "--repo", type=Path, help="Stage 1 repo CSV for blinded support counts"
    )
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    disk = shutil.disk_usage(OUT)
    if disk.free - 100_000_000 < disk.total * 0.2:
        raise RuntimeError("Keep 20% free")
    if args.collect:
        if any(OUT.iterdir()):
            raise FileExistsError(
                "Use an empty exposure directory for a fresh snapshot"
            )
        save(
            OUT / "debt.jsonl",
            annual("(floating OR variable) AND (debt OR borrowing* OR loans)"),
        )

        save(OUT / "products.jsonl", annual(PRODUCT_QUERY))
        save(
            OUT / "cost.jsonl",
            annual(
                f"({TERMS}) AND (input OR expenses OR expenditure OR purchases OR consumed OR COGS OR expense OR raw)"
            ),
        )
        materials()
        results()
        supplementary()
        freeze()
        collect_pages()
    build()
    if args.repo:
        save(OUT / "repo_support.jsonl", repo_audit(args.repo))


def fresh_draw():
    rng = random.Random(26705)
    rows = list(load(OUT / "debt_snapshot.jsonl"))
    products = [r for r in load(OUT / "product_snapshot.jsonl") if not r.get("source")]
    draw = rng.sample(sorted(rows, key=lambda r: r["id"]), 60)
    for role in ("producer", "user", "importer", "exporter"):
        draw.extend(
            rng.sample(
                sorted(
                    [r for r in products if r["kind"][0] == role], key=lambda r: r["id"]
                ),
                10,
            )
        )
    save(OUT / "audit_draw.jsonl", draw)
    return rows + draw[60:]


def collect_pages():
    from concurrent.futures import as_completed

    import pymupdf

    docs = defaultdict(list)
    for r in fresh_draw():
        key = f"{r['doc_id']}-{r['page']}"
        if (
            not (OUT / f"page-{key}.txt").exists()
            or not (OUT / f"context-{key}.jsonl").exists()
        ):
            docs[r["doc_id"]].append(r)

    def stream(rows):
        with closing(
            connect_ro("D:/RealityEngine/drive_index/doc_locations.db")
        ) as con:
            hit = con.execute(
                "SELECT drive_path FROM doc_location WHERE source_table='corporate_documents' AND doc_id=?",
                (rows[0]["doc_id"],),
            ).fetchone()
        if not hit or not hit[0]:
            raise ValueError("missing path")
        data = drive_bytes(hit[0])
        if any(hashlib.sha256(data).hexdigest() != r["sha256"] for r in rows):
            raise ValueError("wrong PDF")
        return data

    print(len(docs), flush=True)
    with ThreadPoolExecutor(8) as pool:
        pending = {pool.submit(stream, rows): rows for rows in docs.values()}
        for job in as_completed(tuple(pending)):
            rows = pending.pop(job)
            doc_id = rows[0]["doc_id"]
            try:
                with pymupdf.open(stream=job.result(), filetype="pdf") as pdf:
                    wanted = {r["page"] for r in rows}
                    tops = []
                    for n in range(max(1, min(wanted) - 90), max(wanted) + 1):
                        text = pdf[n - 1].get_text()
                        if n in wanted:
                            (OUT / f"page-{doc_id}-{n}.txt").write_text(
                                text, encoding="utf8"
                            )
                            save(
                                OUT / f"context-{doc_id}-{n}.jsonl",
                                [
                                    {
                                        "sha256": rows[0]["sha256"],
                                        "previous": pdf[n - 2].get_text()
                                        if n > 1
                                        else None,
                                        "following": pdf[n].get_text()
                                        if n < len(pdf)
                                        else None,
                                    }
                                ],
                            )
                        tops.append([n, text[:800]])
                    save(OUT / f"tops-{doc_id}.jsonl", tops)
            except (OSError, ValueError, IndexError) as exc:
                print(doc_id, type(exc).__name__, flush=True)


if __name__ == "__main__":
    main()
