"""Bind complete financial questions to ordered, cited operands. Never rank away a conflict."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal
import re

from reality_engine.scripts import deck_ask_store as st
from reality_engine.scripts.deck_second_order.periods import indian_fy_span


# Only whole labels. In particular revenue, operating revenue, total income and
# total revenue remain four separate requests. Keep margin separate from money.
_NAMES = {
    "profit after tax": "pat", "profit before tax": "pbt",
    "operating revenue": "revenue from operations", "finance costs": "finance cost",
    "depreciation and amortisation": "depreciation and amortization",
    "employee benefits expenses": "employee benefits expense",
    "ebitda margins": "ebitda margin", "pat margins": "pat margin",
    "gross margins": "gross margin", "tax expenses": "tax expense",
}
_LINES = set(_NAMES.values()) | {
    "revenue", "net sales", "total income", "total revenue", "other income",
    "ebitda", "ebit", "gross profit", "gross profit margin", "depreciation",
    "other expenses", "total expenses", "employee expenses", "employee costs",
    "cost of materials consumed", "cost of raw materials consumed", "tax",
    "total tax expense", "ebit margin", "total comprehensive income",
}
_COUNTS = {"samples", "patients", "tests", "transactions", "vehicles", "passengers"}
_LINES |= _COUNTS
_PERIOD = r"(?:q[1-4]|h[12]|9m)?fy[0-9]{2}"
_METRIC = "|".join(sorted(_LINES | _NAMES.keys(), key=len, reverse=True))
_SUBJECT = rf"(?:(consolidated|standalone) )?({_METRIC})"


@dataclass(frozen=True)
class Plan:
    company: str
    basis: str | None
    op: str
    slots: tuple[tuple[str, str], tuple[str, str]]


def _line(label: str) -> str:
    label = " ".join((label or "").casefold().split())
    if label.endswith((" margin (%)", " margins (%)", " margin(%)")):
        label = label[:-3].rstrip()
    return _NAMES.get(label, label)


def _label(text: str) -> str:
    return re.sub(r"\b(?:(q[1-4]|h[12]|9m)[ -]*)?fy *'?(?:20)?([0-9]{2})\b",
                  r"\1fy\2", text).strip()


def _prior(period: str, direction: str) -> str | None:
    part, year = period.split("fy")
    if direction == "qoq":
        if not part.startswith("q"):
            return None
        if part != "q1":
            return f"q{int(part[1]) - 1}fy{year}"
        part = "q4"
    if int(year):
        return f"{part}fy{int(year) - 1:02d}"
    return None


def parse(question: str) -> Plan | None:
    """Consume every word, including the direction. Unknown constraints never disappear."""
    if not isinstance(question, str) or len(question) > 360:
        return None
    s = " ".join(question.casefold().replace("’", "'").split()).removesuffix("?").removesuffix(".")
    s = _label(s)
    s = re.sub(r"\byear[- ](?:on|over)[- ]year\b", "yoy", s)
    s = re.sub(r"\bquarter[- ](?:on|over)[- ]quarter\b", "qoq", s)
    company = ""
    front = re.fullmatch(r"for ([^,]+), (.+)", s)
    if front:
        company, s = front.groups()
    s = re.sub(r"^(?:what (?:was|is|were) (?:the )?|show (?:me )?(?:the )?|calculate (?:the )?)", "", s)
    prefix = re.match(r"(?:by what percentage did|how (?:much )?did|annuali[zs]ed run rate of|"
                      r"ratio of|(?:percentage |percent |% )?change in|(?:yoy |qoq )?growth in) ", s)
    intent = prefix[0].strip() if prefix else ""
    if prefix:
        s = s[prefix.end():]
    ratio = re.fullmatch(rf"(.+) (?:to|divided by) ({_METRIC}) (?:in|for) ({_PERIOD})", s)
    per = re.fullmatch(rf"(.+) per (sample|patient|test|transaction|vehicle|passenger) (?:in|for) ({_PERIOD})", s)
    pair = re.fullmatch(rf"(.+?) (from|between|for|in) ({_PERIOD}) (to|and) ({_PERIOD})", s)
    single = re.fullmatch(rf"(.+) (?:in|for) ({_PERIOD})", s)
    if ratio and intent in ("", "ratio of"):
        subject, second, a = ratio.groups()
        op, b = "ratio", a
    elif per and not intent:
        subject, noun, a = per.groups()
        op, second, b = "per_unit", noun + "s", a
    elif pair or single:
        if pair:
            subject, start, a, link, b = pair.groups()
            if ((start == "from") != (link == "to")
                    or st.period_spec(a)["kind"] != st.period_spec(b)["kind"]):
                return None
            if st.period_spec(a)["end"] >= st.period_spec(b)["end"]:
                return None
        else:
            subject, b = single.groups()
        tail = re.search(r" (change|grow|growth|percentage change|percent change|% change|increase)(?: (yoy|qoq))?$", subject)
        action, direction = tail.groups() if tail else ("", None)
        if tail:
            subject = subject[:tail.start()]
        if single:
            if intent in ("yoy growth in", "qoq growth in") and not tail:
                direction = intent[:3]
            if not direction or not (a := _prior(b, direction)):
                return None
        elif direction:
            return None
        if intent.startswith("annual") and pair and not action:
            if a != _prior(b, "qoq"):
                return None
            op = "annualised_pair"
        elif (intent == "change in" and not action) or (
                intent in ("", "how did", "how much did") and action == "change"):
            op = "delta"
        elif (intent == "by what percentage did" and action in ("grow", "change", "increase")
              or intent in ("growth in", "yoy growth in", "qoq growth in", "percentage change in",
                            "percent change in", "% change in") and not action
              or not intent and action in ("growth", "percentage change", "percent change", "% change")):
            op = "pct_change"
        else:
            return None
        second = ""
    else:
        return None
    # With a leading "For NAME," no extra word may be swallowed as a second name.
    match = re.fullmatch(_SUBJECT if company else rf"(.+?) {_SUBJECT}", subject)
    if not match:
        return None
    basis, first = match.groups()[-2:]
    company = re.sub(r"'s?$", "", company or match[1])
    first, second = _line(first), _line(second or first)
    if op == "ratio" and first == second:
        return None
    return Plan(company, basis, op, ((first, a), (second, b)))


def _issuer(text, company):
    """An exact issuer or literal multi-word prefix, never a name with extra words."""
    def clean(value):
        return re.sub(r" (?:limited|ltd)$", "", st.norm(value).removeprefix("the "))

    short, full = clean(text), clean(company)
    return bool(short) and (short.replace(" ", "") == full.replace(" ", "")
                            or " " in short and full.startswith(short + " "))


def _same_scale(row, unit):
    # Compare one printed unit, so even a zero amount cannot hide a scale error.
    base = dict(row, amount="1")
    value = st._norm_unit_value(base)
    return value is not None and value == st._norm_unit_value(dict(base, unit=unit, currency=None))


def _named_panel(row):
    """Prove that 'entity' repeats a basis caption, with no other scope words."""
    title = re.fullmatch(r"financial snapshot(?: for the (quarter ended [0-9]{1,2} [a-z]+ [0-9]{4}))?",
                         st.norm(row["slide_heading"]))
    if not title:
        return False
    if title[1]:
        try:
            end = st.period_spec(title[1], 3)["end"]
        except ValueError:
            return False
        if not row["period_end"] or not row["period_end"] <= end <= row["filed_day"]:
            return False
    if (row["scope_name"]
            or row["basis_value"] not in ("consolidated", "standalone")
            or st.norm(row["entity"]) != row["basis_value"]):
        return False
    region = re.fullmatch(r"(standalone|consolidated) \| ((?:₹|inr|rs\.?) (?:crore|cr|mn)) [-–—] (.+) chart",
                          row["region"] or "", re.I)
    return bool(region and region[1].lower() == row["basis_value"]
                and _line(region[3]) == _line(row["metric"]) and _same_scale(row, region[2]))


def _company_row(row, company):
    if row["series"] and _label(row["series"].lower()) != _label(row["period"].lower()):
        return False
    if row["scope_value"] not in (None, "", "company"):
        return False
    names = [x for x in (row["entity"], row["scope_name"]) if x]
    if _named_panel(row):
        return True
    if names:
        return all(_issuer(x, company) for x in names)
    if row["scope_value"] == "company" and row["scope_status"] == "settled":
        return True
    # An unnamed statement must have a complete, issuer-neutral title. A
    # subsidiary/segment word before or after the title invalidates this proof.
    heading = st.norm(row["slide_heading"])
    title = re.fullmatch(
        r"(?:(?:q[1-4]|h[12]|9m)(?: and (?:h[12]|9m))? fy ?\d{2} )?"
        r"(standalone|consolidated) (?:financial performance|income statement|profit and loss statement)",
        heading)
    return bool(title and title[1] == row["basis_value"] and "table" in st.norm(row["region"]).split()
                and row["scope_reason"] in (None, "", "company scope not explicit"))


def _format_only(row):
    """No adjustment, definition, scope or exception may be stripped as formatting."""
    for part in (row["qualifiers"] or "").lower().split(";"):
        part = part.strip()
        if part in ("", "bold line"):
            continue
        if part == "bracketed negative" and (row["amount"] or "").startswith("("):
            continue
        if part == "bar" and _named_panel(row):
            continue
        scale = re.fullmatch(r"scale from (?:page|table|slide) (?:heading|header|title)"
                             r"(?: ['(]particulars \(((?:rs\.?|inr|₹) (?:mn|cr|crore))\)[')])?", part)
        if scale and (not scale[1] or _same_scale(row, scale[1])):
            continue
        if row["basis_value"] and part == "column marked " + row["basis_value"] + "*":
            continue
        panel = re.fullmatch(r"scale from panel heading (standalone|consolidated) \| (₹ (?:crore|cr|mn))", part)
        if panel and panel[1] == row["basis_value"] and _same_scale(row, panel[2]):
            continue
        return False
    return True


def _value(r, metric, label, filed):
    """Prove the printed period independently of the stored end date."""
    part, year = label.split("fy")
    start, end = indian_fy_span(part or "fy", 2000 + int(year))
    if (r["period_source"] != "row" or r["period_status"] != "settled"
            or r["period_type"] not in (None, st.period_spec(label)["kind"])
            or r["period_reason"] not in (None, "", "point or unknown")
            or r["period_start"] not in (None, start) or r["period_end"] != end or end > filed[:10]
            or r["period_base"] or r["ends_after_filing"]
            or r["scale_source"] == "deck_default" or r["basis_source"] == "deck_default"
            or r["basis_status"] == "unsettled"
            or (r["basis_value"] or r["basis"]) and r["basis_status"] != "settled"
            or r["basis"] and st.norm(r["basis"]) != r["basis_value"]
            or r["check_result"] != "passed" or st.norm(r["reader_status"]) != "printed"
            or r["figure_seen"] != "text" or r["uncertainty"] or r["nature"] != "actual"):
        return None
    if r["doubt"] or not _format_only(r):
        return None
    if metric in _COUNTS:
        if not r["currency"] and st.norm(r["unit"]) in ("mn", "million") and re.fullmatch(
                r"\d+(?:\.\d+)?", r["amount"] or ""):
            return ("million", Decimal(r["amount"]))
        return None
    value = st._norm_unit_value(r)
    if not value:
        return None
    unit, amount, _, kind = value
    if metric.endswith("margin"):
        return (unit, amount) if unit == "%" and kind in ("margin", "percent") else None
    if unit == "INR Cr" and kind == "amount":
        return (unit, amount)
    return None


def _refuse(reason, **meta):
    return dict(found=False, refused=True, message="not found: " + reason, **meta)


def retrieve(question, as_of=None, db=None, identity_db=None):
    """Return both operands or neither. The separate calculator still owns arithmetic."""
    plan = parse(question)
    if not plan:
        return _refuse("specify one issuer, an exact financial line and a supported comparison with FY periods")
    cut = st.cutoff("2026-10-19" if as_of is None else as_of)
    if cut is None:
        return _refuse("need a valid cutoff")
    con, path = st.connect(db)
    with closing(con):
        catalog = st.catalog(con, path, identity_db)
        hits, total = st.match_company(catalog, plan.company, cut, with_total=True)
        if total != 1 or not hits[0]["held"] or (
                hits[0]["match"] == "name words" and not _issuer(plan.company, hits[0]["matched"])):
            return _refuse("need a unique held issuer name, symbol or ISIN")
        decks = st.presentations(con, hits[0]["entry"], cut)
        meta = dict(as_of=cut.isoformat(), presentations_searched=len(decks), **st.identity_note(catalog))
        if not decks:
            return _refuse("no presentation known by the cutoff", **meta)
        if len(decks) > 100 or any(d["newer_revision_unread"] for d in decks):
            return _refuse("cannot check all presentations or their revisions", **meta)
        candidates = {slot: {} for slot in plan.slots}
        bases = set()
        for d in decks:
            page_lines = {}
            data = con.execute("SELECT fiscal_calendar,duplicate,fact_lo,fact_hi FROM deck WHERE id=?", (d["id"],)).fetchone()
            if data["duplicate"] == "yes":
                continue
            if data["fiscal_calendar"] != "Mar":
                return _refuse("only a proved March fiscal calendar is supported", **meta)
            lo, hi = data["fact_lo"], data["fact_hi"]
            if lo is None or hi is None:
                return _refuse("missing presentation fact bounds", **meta)
            rows = con.execute("""
                SELECT f.*, p.slide_heading FROM fact f
                JOIN page p ON p.deck_id=f.deck_id AND p.page=f.page
                WHERE f.id BETWEEN ? AND ? AND f.deck_id=?
                AND f.not_a_fact IS NULL AND f.nature='actual'
                ORDER BY f.id LIMIT 10001
                """, (lo, hi, d["id"]))
            for index, row in enumerate(rows):
                if index == 10000:
                    return _refuse("too many rows to check for conflicts", **meta)
                r = dict(row, filed_day=d["date"])
                metric = _line(r["metric"])
                if metric not in (plan.slots[0][0], plan.slots[1][0]):
                    continue
                label = _label((r["period"] or "").lower().strip())
                slot = metric, label
                if slot not in candidates:
                    continue
                # Observe competing panels BEFORE issuer, quality and qualifier gates.
                # A discarded value cannot prove the user wanted the other basis.
                if not plan.basis:
                    bases.update(b for b in (st.norm(r["basis"]), r["basis_value"])
                                 if b in ("standalone", "consolidated"))
                    if len(bases) > 1:
                        return _refuse("specify standalone or consolidated", **meta)
                basis = st.fact_basis_key(r)
                if plan.basis and basis != plan.basis:
                    continue
                checked, evidence = r, {}
                if not _company_row(r, d["company_name"]) or not _format_only(r):
                    from reality_engine.scripts.deck_second_order import statement_cells

                    if r["page"] not in page_lines:
                        page_lines[r["page"]] = statement_cells.slide_lines(con, r, (lo, hi))
                    result = statement_cells.prove(page_lines[r["page"]], r, d, catalog, cut)
                    if not result:
                        continue
                    proof, remaining = result
                    evidence["cell_proof"] = proof
                    checked = dict(r, qualifiers=remaining)
                value = _value(checked, metric, label, d["known_at"])
                if value is None:
                    continue
                key = d["isin"], basis, value
                # Presentations arrive newest first. Collapse exact repeats only.
                candidates[slot].setdefault(key, dict(
                    fact_id=r["id"], sha256=d["sha256"], page=r["page"], known_at=d["known_at"],
                    isin=d["isin"], company=d["company_name"], basis=basis, entity=r["entity"], **evidence,
                    **{k: r[k] for k in ("metric", "amount", "unit", "currency", "period", "nature", "region", "qualifiers", "slide_heading")}))
    facts, keys = [], []
    for slot in plan.slots:
        bucket = candidates[slot]
        if len(bucket) != 1:
            reason = "conflicting facts" if bucket else "no proved printed actual"
            return _refuse(f"{reason} for {slot[0]} in {slot[1].upper()}", **meta)
        key, fact = next(iter(bucket.items()))
        keys.append(key)
        facts.append(fact)
    (issuer, basis, (unit, a)), (issuer2, basis2, (unit2, b)) = keys
    if issuer != issuer2 or basis != basis2:
        return _refuse("issuer or reporting basis differs", **meta)
    if plan.op == "per_unit":
        if unit != "INR Cr" or unit2 != "million" or b <= 0:
            return _refuse("need money and a positive item count", **meta)
    elif unit != unit2 or (plan.op == "annualised_pair" and unit != "INR Cr"):
        return _refuse("incompatible units", **meta)
    if (plan.op == "pct_change" and a <= 0) or (plan.op == "ratio" and b == 0):
        return _refuse("invalid growth base or zero denominator", **meta)
    return dict(found=True, refused=False, op=plan.op, inputs=[{"fact_id": x["fact_id"]} for x in facts],
                facts=facts, max_confidence="cautious", **meta)
