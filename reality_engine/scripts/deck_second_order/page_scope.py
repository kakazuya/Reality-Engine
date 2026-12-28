"""Printed evidence for comparing deck figures. Never use a deck-wide default."""
from __future__ import annotations

import re

from reality_engine.scripts.deck_second_order import measures

_ACTION = re.compile(
    r"(?i)\b(before|after|pre|post|excluding|including|excl|incl|without|with)\b"
    r"[\s.:/-]*(?:the\s+)?(?:impact\s+of\s+)?"
    r"(one[\s-]*(?:time|off)|exceptional\s+items?|presentation\s+change)\b")
_LENGTH = re.compile(
    r"(?i)\b(?:(?P<quarter>q[1-4]|[1-4]q|quarter(?:ly)?|three months?|3m)|"
    r"(?P<nine_months>9m|nine months?|9 months?)|(?P<half>h[12]|[12]h|6m|six months?)|"
    r"(?P<ytd>ytd|year[ -]to[ -]date)|(?P<year>annual|full year|12m))(?=fy|cy|\b)")
_SEGMENT = re.compile(
    r"(?i)^(?:business\s+)?(?:segment|division|business unit|vertical|subsidiary)\s*[:–—-]\s*(.{1,65})$")
_CELL = re.compile(r"[(+−-]?[\d,]+(?:\.\d+)?\)?%?|[-–—]")
_PERIOD = re.compile(r"(?i)(?:(?:[qh][1-4]|[1-49][mqh])-?(?:fy|cy)?|fy|cy)['’]?\d{2,4}(?:-\d\d)?")
_BASIS = re.compile(r"(?i)\b(consolidated|stand[- ]?alone)\b")


def _compact(value) -> str:
    return re.sub(r"\s+|\u200b", "", str(value or "")).lower()


def _body(row):
    return str(row.get("_page_text") or "").partition("\n\n")[0]


def _segments(text: str) -> set[str]:
    """The reader often repeats a printed business name in the legend description."""
    body, _, notes = text.partition("\n\n")
    legends = [line.lower() for line in notes.splitlines() if "legend" in line.lower()]
    names = set()
    for line in body.lower().splitlines():
        line = line.strip()
        if line in {"business segment", "standalone", "consolidated"}:
            continue
        if re.fullmatch(r"[a-z][a-z &/-]{1,48} (?:segment|division|business unit)", line):
            names.add(line)
        elif m := _SEGMENT.fullmatch(line):
            names.add(m[1])
        elif (re.fullmatch(r"[a-z][a-z &/-]{3,60}", line)
              and any(line in legend for legend in legends)
              and line not in {"ebitda", "revenue", "margin", "profit", "sales"}):
            names.add(line)
    return names


def _actions(text):
    return {(m[1].lower(), re.sub(r"[\s-]", "", m[2].lower())) for m in _ACTION.finditer(text)}


def _treatment(row):
    stored = row.get("_stored") or {}
    fields = [row.get("_slide_heading"), row.get("_heading"), row.get("metric")]
    fields.extend(stored.get(k) for k in ("region", "series", "qualifiers", "other", "evidence"))
    marks = set()
    for field in fields:
        marks.update(_actions(str(field or "")))
    # A PBT line before exceptional items is not a qualification of PAT.
    # Keep page-level action notices and marks attached to this metric.
    metric = _compact(row.get("metric"))
    for line in _body(row).splitlines():
        if (_compact(line).startswith(metric) or _ACTION.match(line.strip(" ("))
                or re.search(r"(?i)financial (?:results|performance|highlights)", line)):
            marks.update(_actions(line))
    return marks


def _length(row):
    """A date like Dec-25 alone says nothing about the reporting window."""
    stored = row.get("_stored") or {}
    if re.fullmatch(r"(?i)(?:fy|cy)\d{2,4}(?:[eap]|actual|guidance)?", _compact(row.get("period_raw"))):
        return "year"
    if _PERIOD.fullmatch(_compact(row.get("period_raw"))) and row.get("period_type"):
        return row["period_type"]
    for source in (row.get("period_raw"), stored.get("region"), row.get("_slide_heading"),
                   _body(row)[:180]):
        lengths = {m.lastgroup for m in _LENGTH.finditer(str(source or ""))}
        if lengths:
            return next(iter(lengths)) if len(lengths) == 1 else None
    return row.get("period_type")


def _region(row) -> str:
    region = _compact((row.get("_stored") or {}).get("region"))
    period = _compact(row.get("period_raw"))
    return "".join(region.rsplit(period, 1)) if period else region


def _runs(lines):
    """Maximal numeric runs. A text label, even a repeated metric, ends a run."""
    start = None
    for i, line in enumerate([*lines, ""]):
        if _CELL.fullmatch(line):
            if start is None:
                start = i
        elif start is not None:
            yield start, i
            start = None


def _mirrored_row(rows, lines, metric, labels, values):
    """Period A | Particulars | Period B, with the same subcolumns on each side."""
    if lines.count("particulars") != 1 or lines.count(metric) != 1:
        return False
    h, m = lines.index("particulars"), lines.index(metric)
    if not h or h+1 >= m or set(labels) != {lines[h-1], lines[h+1]}:
        return False
    order = [labels.index(lines[h-1]), labels.index(lines[h+1])]
    for width in range(2, 7):
        left = lines[h+2:h+2+width]
        right = lines[h+2+width:h+2+2*width]
        if left != right or len(set(left)) != width or h+2+2*width > m-width:
            continue
        for col, heading in enumerate(left):
            key = heading.rstrip("*")
            if not key.isalpha():
                continue
            if not all(key in {_compact(r.get("basis")), _compact(r.get("entity")).rstrip("*"),
                               _compact(r.get("series")).rstrip("*")} for r in rows):
                continue
            if (m+width < len(lines) and lines[m-width+col] == values[order[0]]
                    and lines[m+1+col] == values[order[1]]):
                return True
    return False


def _series(rows, body=None) -> tuple[bool, bool]:
    """Common printed block, and stronger proof of both period positions for basis."""
    if len(rows) != 2 or any(not r.get("fact_id") for r in rows):
        return False, False
    a, b = rows
    metric = _compact(a.get("metric"))
    if body is None:
        body = _body(a)
        if body != _body(b):
            return False, False
    if not metric or metric != _compact(b.get("metric")) or not body:
        return False, False
    values = [_compact(r.get("amount_raw")).replace(",", "") for r in rows]
    labels = [_compact(r.get("period_raw")) for r in rows]
    if not all(values) or len(set(values)) != 2:
        return False, False
    region = _region(a)
    shared_region = bool(region and region == _region(b))
    lines = [_compact(line).replace(",", "") for line in body.splitlines() if line.strip()]
    if len(set(labels)) == 2 and _mirrored_row(rows, lines, metric, labels, values):
        return True, False
    blocks = set()
    aligned = False
    for start, end in _runs(lines):
        cells = lines[start:end]
        if not all(cells.count(v) == 1 for v in values):
            continue
        row_label = lines[start-1] if start else ""
        if not shared_region and row_label != metric:
            continue
        blocks.add((row_label, tuple(cells)))
        if len(set(labels)) != 2 or not all(_PERIOD.fullmatch(x) for x in labels):
            continue
        positions = [cells.index(v) for v in values]
        # Only use a chart with the same named panel and one category per bar.
        axis = lines[end:end+len(cells)]
        if (shared_region and metric in region and metric in _compact(body)
                and len(axis) == len(cells) and all(_PERIOD.fullmatch(x) for x in axis)
                and [axis[i] for i in positions] == labels):
            aligned = True
        if row_label != metric:
            continue
        # Stop at the nearest period header, including a nonmatching one.
        for h in range(start-2, max(-1, start-200), -1):
            if not _PERIOD.fullmatch(lines[h]):
                continue
            while h and (_PERIOD.fullmatch(lines[h-1]) or lines[h-1] in {"yoy", "qoq", "growth", "%"}):
                h -= 1
            header = lines[h:h+len(cells)]
            if (h+len(cells) <= start-1 and all(header.count(x) == 1 for x in labels)
                    and [header[i] for i in positions] == labels):
                aligned = True
            break
    return len(blocks) == 1, len(blocks) == 1 and aligned


def _printed_bases(row):
    return {re.sub("[- ]", "", b.lower()) for b in _BASIS.findall(_body(row))}


def _apply_series_basis(rows):
    """Use the dated overlay only for this calculation. Keep basis_raw untouched."""
    sources = [r for r in rows if r.get("basis_source") == "matched to filing"]
    if len(sources) != 1:
        return
    source = sources[0]
    other = next(r for r in rows if r is not source)
    basis = source["basis"]
    if (not other.get("basis") and not _printed_bases(source) - {basis}
            and (other.get("_stored") or {}).get("hint_basis") in (None, "", basis)):
        other.update(basis=basis, basis_source="same printed series as filing match",
                     basis_filing_date=source.get("basis_filing_date"))


def _contains_value(body, row):
    amount = _compact(row.get("amount_raw")).replace(",", "")
    if not amount:
        return False
    return bool(re.search(r"(?<![\d.])" + re.escape(amount) + r"(?!\d|\.\d)",
                          "\n".join(_compact(line).replace(",", "") for line in body.splitlines())))


def _issuer_panel(row):
    """Both the registered company and the panel's own basis must be printed."""
    body = _body(row)
    entity = _compact((row.get("_stored") or {}).get("entity"))
    basis = row.get("basis")
    metric = _compact(row.get("metric"))
    return (bool(entity and basis and metric)
            and entity == _compact(row.get("company_name")) and entity in _compact(body)
            and basis in _region(row) and basis in _printed_bases(row)
            and metric in _compact(body) and _contains_value(body, row))


def _statement(row):
    body = _body(row)
    basis = row.get("basis")
    region = _region(row)
    if not basis or not _contains_value(body, row):
        return False
    # On a page showing both bases the actual panel must name the chosen one.
    bases = _printed_bases(row)
    if basis not in bases or (len(bases) > 1 and basis not in region):
        return False
    metric = re.sub(r"\s*\(\d+[-+]\d+\)$", "", str(row.get("metric") or ""))
    return (bool(metric) and _compact(metric) in _compact(body).replace("ebidta", "ebitda")
            and bool(re.search(r"(?i)profit (?:and|&) loss|p&l|income statement|performance highlights|"
                               r"financial (?:results|highlights|performance|summary|statement)", body)))


def _labelled_line(row, revised_filing):
    """A named company total, product or issuer line with the value on the page."""
    stored = row.get("_stored") or {}
    entity = str(stored.get("entity") or "")
    body = _body(row)
    metric = _compact(row.get("metric"))
    if not entity or not metric or not _contains_value(body, row):
        return False
    if entity.lower().endswith(" total") and _compact(entity) in _compact(body):
        return True
    if not measures.is_issuer_itself(entity, row.get("company_name"), row.get("symbol")):
        return False
    if metric not in _compact(body):
        return False
    if re.search(r"(?i)profit (?:and|&) loss statement|income statement", body):
        return True
    # An issuer named in the same guidance sentence as its figure is local evidence.
    if metric.startswith(_compact(entity)) and any(
            metric in _compact(line) and _contains_value(line, row) for line in body.splitlines()):
        return True
    # A logo or issuer footer alone cannot identify the chart's business.
    if revised_filing and metric in _region(row):
        return True
    return ("productcategory" in _compact(body) and metric in _compact(stored.get("evidence"))
            and metric in {_compact(line) for line in body.splitlines()})


def _printed_comparison(rows):
    """A guidance table can print both the target and the actual cited on another page."""
    if len(rows) != 2 or rows[0].get("deck_sha256") != rows[1].get("deck_sha256"):
        return False
    target, actual = rows
    metric = _compact(target.get("metric"))
    if not metric or metric != _compact(actual.get("metric")):
        return False
    body = _body(target)
    if not re.search(r"(?i)actual.*guidance|guidance.*actual", body, re.S):
        return False
    lines = body.splitlines()
    for i, line in enumerate(lines):
        if _compact(line) != metric:
            continue
        cells = lines[i+1:i+2]
        if cells and cells[0].lower().startswith("(in "):
            i += 1
        cells = lines[i+1:i+4]
        if (len(cells) == 3 and _compact(cells[1]) == _compact(target.get("amount_raw"))
                and _CELL.fullmatch(_compact(cells[2]))
                and _compact(cells[2]) == re.sub(r"[^0-9.]", "", _compact(actual.get("amount_raw")))
                and metric in _compact(_body(actual)) and _contains_value(_body(actual), actual)):
            return True
    return False


def _paired_panels(rows, same_block):
    """Two named cards of a common strip, or rates shown against a repeated axis."""
    if len(rows) != 2:
        return False
    first, second = rows
    body = _body(first)
    if not body or body != _body(second) or not all(_contains_value(body, r) for r in rows):
        return False
    if same_block and all("card" in _region(r) for r in rows):
        return all(_region(r).removesuffix("card") in {_compact(line) for line in body.splitlines()}
                   for r in rows)
    # Opposite sides of a financial table can share one printed metric label.
    if (all("table" in _region(r) for r in rows)
            and (same_block or _region(first).split("table")[0] == _region(second).split("table")[0])
            and _compact(first.get("metric")) == _compact(second.get("metric"))
            and all(r.get("basis") and r["basis"] in _printed_bases(r) for r in rows)):
        values = {_compact(r.get("amount_raw")) for r in rows}
        lines = [_compact(line) for line in body.splitlines() if line.strip()]
        # A percentage marker can stand between the two column groups.
        if (all(r.get("period_raw") and _compact(r["period_raw"]) in lines for r in rows)
                and len(values) == 2 and any(values <= set(lines[a:b])
                                            for a, b in _runs(["-" if x == "%" else x for x in lines]))):
            return True
    period = _compact(first.get("period_raw"))
    if not period or period != _compact(second.get("period_raw")):
        return False
    lines = [_compact(line) for line in body.splitlines()]
    return (lines.count(period) >= 2 and "spread(%)" in lines
            and all(_compact(r.get("metric")) + "(%)" in lines for r in rows))


def check(rows, compare_length: bool, *, op="", same_block=False, revised_filing=False) -> list[str]:
    """Require a common series or independently identified business on each page."""
    errors = []
    pages = {(r.get("deck_sha256"), r.get("page")) for r in rows}
    segments = [_segments(r.get("_page_text") or "") for r in rows]
    if any(s != segments[0] or len(s) > 1 for s in segments):
        errors.append("page_segment_mismatch:" + repr([sorted(s) for s in segments]))
    marks = [_treatment(r) for r in rows]
    if any(m != marks[0] or len(m) > 1 for m in marks):
        errors.append("one_time_treatment_mismatch:" + repr([sorted(m) for m in marks]))
    if op == "pct_change" and len(pages) > 1 and len({r.get("deck_sha256") for r in rows}) == 1:
        # Two prints of the same metric for the same period are not a time series.
        periods = {_compact(r.get("period_raw")) for r in rows}
        if (len(periods) == 1 and "" not in periods
                and len({_compact(r.get("metric")) for r in rows}) == 1):
            errors.append("same_period_on_different_pages")
    guidance = op in ("guidance_vs_actual", "guidance_pct_diff")
    paired = len(pages) == 1 and _paired_panels(rows, same_block)
    # A delta can explicitly contrast two margin columns of the same table.
    contrast = paired and op == "delta" and all("margin" in str(r.get("metric")).lower() for r in rows)
    if compare_length and not contrast:
        lengths = [_length(r) for r in rows]
        if len(set(lengths)) > 1 and not (guidance and None in lengths):
            errors.append("page_period_length_mismatch:" + repr(lengths))

    if len(pages) == 1:
        shared, aligned = _series(rows)
        if aligned and not errors:
            _apply_series_basis(rows)
        if shared or paired:
            return errors

    elif (len(rows) == 2 and rows[0].get("isin") and rows[0]["isin"] == rows[1].get("isin")
          and all(_contains_value(_body(r), r) for r in rows)
          and any(_series(rows, _body(r))[1] for r in rows)):
        # A later comparative can put both amounts on a single dated row.
        # Never transfer a filing basis between pages.
        for r in rows:
            r["_common_comparative"] = True
        return errors

    if guidance and _printed_comparison(rows):
        return errors

    for i, (r, names) in enumerate(zip(rows, segments), 1):
        if r.get("scope") == "company" or (r.get("scope_name") and r.get("scope")):
            continue
        if names or (r.get("fact_id") and r.get("basis_source") == "matched to filing"):
            continue
        if _statement(r) or _issuer_panel(r) or _labelled_line(r, revised_filing):
            continue
        errors.append(f"page_scope_unproven:operand {i}")
    return errors


def proves_issuer_pair(rows):
    """Resolve an absent reader hint only with corroborating printed issuer evidence."""
    if len(rows) != 2 or any(r.get("scope") or not r.get("fact_id") for r in rows):
        return False
    if {r.get("_effective_scope") for r in rows} != {None, "company"}:
        return False
    entities = [(r.get("_stored") or {}).get("entity") for r in rows]
    if not entities[0] or entities[0] != entities[1]:
        return False
    for r, entity in zip(rows, entities):
        hint = r.get("unconfirmed_part") or {}
        if hint and hint.get("scope") != "company":
            return False
        if not measures.is_issuer_itself(entity, r.get("company_name"), r.get("symbol")):
            return False
    return all(r.get("_common_comparative") or _issuer_panel(r) for r in rows)
