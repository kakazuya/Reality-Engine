"""Conservative, page-local checks on flattened labels. Raw reader fields stay untouched."""
from __future__ import annotations

import json
import re
from datetime import date
from collections import defaultdict

from reality_engine.scripts import deck_labels as labels

_COMPARISON = re.compile(r"(?i)\b(?:[yqh][- ]?o[- ]?[yqh]|q[- ]?n[- ]?q|cagr|vs\.?|versus|grew|reduced by|increased by|decreased by)\b")
_HEADER = re.compile(r"(?i)(?:[qh][1-4]|9m)?(?:fy|cy)[’'-]?\d{2,4}(?:-\d{2})?")
_NUMBER = re.compile(r"[-+−(]?\d[\d,]*(?:\.\d+)?%?\)?")
_PANEL = re.compile(r"(?i)\b(?:panel|legend|slice|stacked|mix|breakdown|split|composition)\b")


def _number(value):
    return value.replace(",", "").replace("−", "-").strip("+%()")


def _columns(words):
    """Use only rows of distinct date headers. A lone title cannot locate a cell."""
    candidates = []
    amounts = defaultdict(list)
    consumed = -1
    for i, (left, top, right, bottom, text, *_) in enumerate(words):
        if i == consumed:
            continue
        x, y, height = (left + right) / 2, (top + bottom) / 2, bottom - top
        if _NUMBER.fullmatch(text):
            amounts[_number(text)].append((x, y, height))
        if i + 1 < len(words) and re.fullmatch(r"(?i)(?:[qh][1-4]|9m|fy|cy)", text):
            a, b, c, _, nxt, *_ = words[i+1]
            if abs(b - top) < height / 2 and 0 <= a - right < height and _HEADER.fullmatch(text + nxt):
                consumed = i + 1
                text += nxt
                x = (left + c) / 2
        if _HEADER.fullmatch(text) or _COMPARISON.fullmatch(text.rstrip("%")):
            candidates.append((x, y, height, text))
    headers = []
    for x, y, h, text in candidates:
        gaps = [abs(u-x) for u, v, _, other in candidates if abs(v-y) < h/2 and other != text and abs(u-x) > h]
        if gaps:
            headers.append((x, y, min(min(gaps)*0.38, 2*h), text))
    return amounts, headers


def _column(row, amounts, headers, words):
    hits = amounts.get(_number(str(row.get("amount") or "")), [])
    if len(hits) != 1:
        return None
    x, y, h = hits[0]
    aligned = {text for u, v, radius, text in headers if abs(u-x) < radius and abs(v-y) > h/2}
    if row.get("figure_kind") == "growth":
        pairs = set()
        for u, v, radius, token in headers:
            if token.lower() != "vs" or abs(x-u) >= radius or v >= y:
                continue
            dates = sorted((a, t) for a, b, _, t in headers if abs(b-v) < h/2 and _HEADER.fullmatch(t))
            left, right = [t for a,t in dates if a < u], [t for a,t in dates if a > u]
            if left and right:
                pairs.add(f"{left[-1]} vs {right[0]}")
        if len(pairs) == 1 and not any(_HEADER.fullmatch(t) for t in aligned):
            return pairs.pop()
    if len(aligned) != 1:
        return None
    text = aligned.pop()
    # Filling an absent period needs a table row anchor. Charts can confirm an existing label only.
    if not row.get("period_end") and not _COMPARISON.search(text):
        line = " ".join(w[4] for w in words if w[2] < x and abs((w[1]+w[3])/2-y) < h/2)
        metric = labels._norm(row.get("metric"))
        if not metric or metric not in labels._norm(line):
            return None
    return text


def _clear_period(row, reason):
    for key in ("period_start", "period_end", "period_base", "period_type", "period_source", "ends_after_filing",
                "period_rule", "period_status"):
        row[key] = None
    row["period_reason"] = reason


_YOY = re.compile(r"(?i)\b(?:y\s*-?\s*o\s*-?\s*y|year[\s-]*(?:on|over)[\s-]*year)\b")
_QOQ = re.compile(r"(?i)\b(?:q\s*-?\s*[on]\s*-?\s*q|quarter[\s-]*(?:on|over)[\s-]*quarter)\b")


def _comparison_mode(row, text):
    """The one printed comparison convention, QoQ or YoY, on the row and the page; None otherwise."""
    core = " ".join(str(row.get(k) or "") for k in ("amount", "qualifiers", "metric", "series", "evidence"))
    modes = {m for rx, m in ((_QOQ, "q"), (_YOY, "y")) if rx.search(core)}
    if not modes:
        region = str(row.get("region") or "")
        modes = {m for rx, m in ((_QOQ, "q"), (_YOY, "y")) if rx.search(region)}
    if len(modes) != 1:
        return None
    mode = modes.pop()
    rx = _QOQ if mode == "q" else _YOY
    return mode if rx.search(str(text or "")) else None


def _base(row, text):
    """A printed QoQ/QnQ (quarter before) or YoY (year before) heading read, when the label names one period."""
    mode = _comparison_mode(row, text)
    kind = row.get("period_type")
    lengths = {"quarter": 3, "year": 12, "half": 6, "nine_months": 9}
    if not mode or not row.get("period_end") or kind not in lengths:
        return None
    if mode == "q" and kind != "quarter":
        return None
    try:
        end = date.fromisoformat(row["period_end"])
    except ValueError:
        return None
    year, month = divmod(end.year * 12 + end.month - 1 - (12 if mode == "y" else 3), 12)
    start, stop = labels._span(year, month + 1, lengths[kind])
    row["period_base"] = json.dumps({"type": kind, "start": start, "end": stop, "reading": "heading", "sure": False})
    return mode


_CHANGE_WORDS = re.compile(r"(?i)\b(?:growth|change[sd]?|decline[sd]?|decrease[sd]?|increase[sd]?|delta|"
                           r"[yq]\s*-?\s*[on]\s*-?\s*[yq]|(?:year|quarter)[\s-]*(?:on|over)[\s-]*(?:year|quarter))\b|%")
_FALL = re.compile(r"(?i)\b(?:de-?growth|declin\w*|decreas\w*|reduc\w*|fell|down|drop\w*)\b")


def _row_key(row):
    """The printed table row a figure belongs to: measure without its change words, and entity."""
    return (labels._norm(_CHANGE_WORDS.sub(" ", str(row.get("metric") or ""))),
            labels._norm(str(row.get("entity") or "")))


def _values(rows):
    """Plain (not percent, not change) amounts of the page by printed row."""
    out = defaultdict(list)
    for row in rows:
        text = str(row.get("amount") or "").strip().replace("\u2212", "-").replace(",", "")
        if (re.fullmatch(r"[-+]?\d+(?:\.\d+)?|\(\d+(?:\.\d+)?\)", text) and row.get("period_end")
                and row.get("period_type") and row.get("figure_kind") != "growth"
                and not row.get("not_a_fact") and not row.get("doubt")):
            value = -float(text[1:-1]) if text.startswith("(") else float(text)
            out[_row_key(row)].append((row["period_type"], row["period_end"], value))
    return out


def _arithmetic_base(row, values):
    """The one earlier period for which current / earlier of the same row equals the printed percent change."""
    said = " ".join(str(row.get(k) or "") for k in ("unit", "qualifiers", "metric", "series", "region"))
    text = str(row.get("amount") or "").strip().replace("\u2212", "-").replace(",", "")
    match = re.fullmatch(r"([-+(]?)(\d+(?:\.(\d+))?)\s*(%?)\)?", text)
    if not match or not row.get("period_end") or not (match[4] or "%" in said):
        return False
    change = (-1 if match[1] in ("-", "(") else 1) * float(match[2])
    tolerance = 0.5 * 10 ** -len(match[3] or "") + 1e-9
    unsigned_fall = not match[1] and bool(_FALL.search(said))
    end = date.fromisoformat(row["period_end"])
    earlier = {}
    for months in (3, 12):
        year, month = divmod(end.year * 12 + end.month - 1 - months, 12)
        earlier[labels._span(year, month + 1, 1)[1]] = months
    cells = values.get(_row_key(row), [])
    found = {}
    for kind, stop, now in cells:
        if stop != row["period_end"] or row.get("period_type") not in (None, kind):
            continue
        for other, before_end, before in cells:
            months = earlier.get(before_end)
            if other != kind or not months or before <= 0 or (months == 3 and kind != "quarter"):
                continue
            got = (now / before - 1) * 100
            if unsigned_fall and got < 0:
                got = -got
            if abs(got - change) <= tolerance:
                found[before_end] = (kind, months)
    lengths = {"quarter": 3, "year": 12, "half": 6, "nine_months": 9, "month": 1}
    if len(found) != 1:
        return False
    (kind, months), = found.values()
    if kind not in lengths:
        return False
    year, month = divmod(end.year * 12 + end.month - 1 - months, 12)
    start, stop = labels._span(year, month + 1, lengths[kind])
    row["period_base"] = json.dumps({"type": kind, "start": start, "end": stop, "reading": "arithmetic"})
    return True


def _label_base(row, column, year_kind):
    """A label of the row's own (period, series, metric, column header) that names two periods."""
    if not row.get("period_end"):
        return
    for text in (row.get("period"), row.get("series"), row.get("metric"), column):
        pair = labels.parse_period(str(text or ""), year_kind)
        if pair and pair.get("base") and pair["end"] == row["period_end"]:
            row["period_base"] = json.dumps(pair["base"])
            return


def _future_guard(row, filed):
    end = row.get("period_end")
    if end and filed and end > filed[:10] and not labels.stated_future(row):
        _clear_period(row, "period ends after the presentation was filed")


def _not_after_filing(row, filed):
    """A period that ends after the presentation was filed is never sure."""
    end = row.get("period_end")
    if end and filed and end > filed[:10] and (row.get("period_type") or row.get("period_reason") in (
            None, "", "point or unknown", labels.NOT_PROVEN_REASON, labels.FOREIGN_PERIOD_REASON)):
        row.update(period_type=None, period_start=None, period_reason=labels.FUTURE_REASON)


def _row_period(text, row, column=False, year_kind=None):
    """Parse a column/period with the deck's own verified fiscal calendar only (never trying other calendars)."""
    if column:
        got = labels.period_of({**row, "period": text}, "", year_kind=year_kind)
    else:
        got = labels.parse_period(text, year_kind)
    return got


def _period(row, column, filed, text, year_kind=None, values=None):
    raw = str(row.get("period") or "")
    if column and " vs " in column:
        pair = _row_period(column, row, year_kind=year_kind)
        if pair and pair.get("base") and row.get("period_end") in (None, pair["end"]):
            row.update(period_type=pair["type"], period_start=pair["start"], period_end=pair["end"],
                       period_source="PDF column", period_base=json.dumps(pair["base"]), period_reason=None,
                       period_rule="pdf_column",
                       ends_after_filing=int(pair["end"] > filed[:10]) if filed else None)
            _future_guard(row, filed)
            return
        _clear_period(row, "PDF comparison and reading disagree")
        return
    if " vs " in raw.lower() and "(" in raw:
        dates = re.findall(r"\((\d{1,2}[./-]\d{1,2}[./-]\d{2,4})\)", raw)
        pair = labels.parse_period(re.sub(r"\([^()]*\)", "", raw), year_kind)
        if len(dates) == 2 and pair and pair.get("base"):
            ends = {(labels.parse_period(d, year_kind) or {}).get("end") for d in dates}
            if ends != {pair["end"], pair["base"]["end"]}:
                _clear_period(row, "comparison dates disagree")
                return
            row.update(period_type=pair["type"], period_start=pair["start"], period_end=pair["end"],
                       period_source="row", period_base=json.dumps(pair["base"]), period_reason=None,
                       period_rule="row_period")
            _future_guard(row, filed)

    description = " ".join(str(row.get(k) or "") for k in ("metric", "period", "series", "amount"))
    comparison = _COMPARISON.search(description) or _COMPARISON.search(column or "") or row.get("figure_kind") == "growth"
    if comparison and not row.get("period_base"):
        _label_base(row, column, year_kind)
    if comparison and not row.get("period_base"):
        if row.get("check_result") != "unchecked" and not _arithmetic_base(row, values or {}):
            _base(row, text)
        if not row.get("period_base"):
            _clear_period(row, "comparison lacks both endpoints")
        return
    if row.get("check_result") != "unchecked":
        return
    if not column:
        _clear_period(row, "small model without a unique PDF column")
        return
    p = _row_period(column, row, column=True, year_kind=year_kind)
    if not p.get("end") or (row.get("period_end") and (p["end"] != row["period_end"] or
            row.get("period_type") not in (None, "point", p["type"]))):
        _clear_period(row, "PDF column and reading disagree")
    elif not row.get("period_end"):
        row.update(period_start=p["start"], period_end=p["end"], period_type=p["type"], period_source="PDF column",
                   period_rule="pdf_column", period_reason=None,
                   ends_after_filing=int(p["end"] > filed[:10]) if filed else None)
        _future_guard(row, filed)


def _group_basis(words, headers, hits):
    if len(hits) != 1:
        return None
    x, y, _ = hits[0]
    groups = [((a+c)/2, b, d-b, labels.basis_of(w)) for a,b,c,d,w,*_ in words if labels.basis_of(w)]
    if len(groups) != 2 or abs(groups[0][1]-groups[1][1]) > groups[0][2]/2:
        return None
    columns = sorted((u, t) for u,v,_,t in headers if groups[0][1] < v < y and _HEADER.fullmatch(t))
    if len(columns) < 4 or len(columns) % 2:
        return None
    half = len(columns)//2
    if [t for _,t in columns[:half]] != [t for _,t in columns[half:]]:
        return None
    for group, cells in zip(sorted(groups), (columns[:half], columns[half:])):
        if cells[0][0] <= group[0] <= cells[-1][0] and any(abs(x-u) < group[2] for u,_ in cells):
            return group[-1]
    return None


def _duration(row, monthly, balance, year_kind=None, heading=""):
    end = row.get("period_end")
    if not end or row.get("period_base"):
        return
    raw = row.get("period") or ""
    metric = str(row.get("metric") or "")
    names = f"{metric} {row.get('region') or ''}"
    net_balance = bool(labels._NET_BALANCE.search(names))
    if net_balance and labels._OPENING_BALANCE.search(names):
        _clear_period(row, "opening balance: start date not stated")
        return
    if labels._is_snapshot_metric(metric, row, "") and row.get("period_type") in (
            "year", "half", "nine_months", "quarter", "month", "span"):
        row.update(period_type="point", period_start=None, period_rule="snapshot_point")
        return
    if net_balance and row.get("period_type") in ("year", "half", "nine_months", "quarter", "month", "span"):
        row.update(period_type="point", period_start=None, period_rule="net_balance_point")
        return
    if balance and row.get("period_type") in ("half", "nine_months") and not labels._CASH_FLOW.search(names):
        row.update(period_type="point", period_start=None, period_rule="balance_sheet_point")
    elif row.get("period_type") == "point" and re.search(r"(?i)profit\s*(?:&|and)\s*loss|income statement", row.get("region") or ""):
        row.update(period_type=None, period_reason="income statement gives end but no duration",
                   period_rule=row.get("period_rule") or "row_period")
    elif row.get("metric") in monthly and (labels.parse_period(raw) or {}).get("reason") == labels._BARE_MONTH:
        row.update(period_type="month", period_start=end[:8] + "01", period_reason=None, period_rule="month_column")


_PERIOD_FILLER = re.compile(
    r"(?i)(?<![a-z])(?:(?:q[1-4]|[1-4]q|h[12]|9m|12m|fy|cy)+|quarter|qtr|year|half|yearly|nine|three|six|twelve|months?|ended|"
    r"ending|on|as|at|to|audited|unaudited|actuals?|reviewed|jan\w*|feb\w*|mar\w*|apr\w*|may|june?|july?|aug\w*|sep\w*|"
    r"oct\w*|nov\w*|dec\w*|y-?o-?y|q-?o-?q|vs|st|nd|rd|th)(?![a-z])")


def _segments(words):
    """Runs of words with no wide gap, and each run joined with the one printed right under it."""
    lines = defaultdict(list)
    for w in words:
        lines[tuple(w[5:7]) if len(w) > 6 else (round((w[1] + w[3]) / 2),)].append(w)
    runs = []
    for line in lines.values():
        run = []
        for w in sorted(line, key=lambda w: w[0]):
            if run and w[0] - run[-1][2] > (w[3] - w[1]):
                runs.append(run)
                run = []
            run.append(w)
        runs.append(run)
    segs = [(min(w[0] for w in r), min(w[1] for w in r), max(w[2] for w in r), max(w[3] for w in r),
             " ".join(w[4] for w in r)) for r in runs]
    stacked = [(min(a[0], b[0]), a[1], max(a[2], b[2]), b[3], f"{a[4]} {b[4]}") for a in segs for b in segs
               if 0 <= b[1] - a[3] + 2 < (a[3] - a[1]) and min(a[2], b[2]) > max(a[0], b[0])]
    return segs + stacked


def _title_only(row, segments, amounts, heading, year_kind, words=()):
    """True unless the claimed period has a local proof at the figure: own label/row, column or panel title."""
    got = labels._label_length(row, year_kind)
    if not got:
        return False
    key = (got["type"], got["end"])
    number = _number(str(row.get("amount") or ""))
    hits = amounts.get(number, [])
    if not hits:
        return True
    head = labels._norm(heading)
    parsed = []
    for a, b, c, d, text in segments:
        norm = labels._norm(text)
        if head and norm and (norm == head or (len(head.split()) >= 2 and head in norm)):
            continue  # a page/slide title is not a local proof
        found = labels.periods(text, year_kind)
        if not any((p["type"], p["end"]) == key for p in found):
            continue
        pure = not re.findall(r"[A-Za-z]{2,}", _PERIOD_FILLER.sub(" ", text))
        parsed.append((a, b, c, d, text, pure))
    if not parsed:
        return True
    comparator = []
    for a, b, c, d, text in segments:
        norm = labels._norm(text)
        if head and norm and (norm == head or (len(head.split()) >= 2 and head in norm)):
            continue
        if (_QOQ.search(text) or _YOY.search(text)) and len(text.split()) <= 5 and not re.search(r"[.?!]\s*$", text.strip()):
            comparator.append((a, b, c, d))
    boxes = [(left, top, right, bottom) for left, top, right, bottom, text, *_ in words
             if _NUMBER.fullmatch(text) and _number(text) == number]
    if len(boxes) != len(hits):
        boxes = [(x - 0.35 * h * max(2, len(number)), y - h / 2, x + 0.35 * h * max(2, len(number)), y + h / 2)
                 for x, y, h in hits]
    metric_words = {w for w in re.findall(r"[a-z]{3,}", labels._norm(str(row.get("metric") or "")))
                    if w not in {"the", "and", "for", "with", "from", "total", "other", "net"}}
    for left, top, right, bottom in boxes:
        x, y = (left + right) / 2, (top + bottom) / 2
        h = max(bottom - top, 1.0)
        for a, b, c, d, text, pure in parsed:
            seg_h = max(d - b, 1.0)
            width = c - a
            same_line = (b < bottom and d > top) or abs((b + d) / 2 - y) <= 0.6 * max(h, seg_h)
            if same_line:
                limit = max(6 * h, 35.0)
                if a <= x <= c or 0 <= left - c <= limit or 0 <= a - right <= limit:
                    return False  # printed on the figure's own line or right beside it
                continue
            # A variation column (QoQ/YoY) whose own header row also prints this exact period.
            for ca, cb, cc, cd in comparator:
                local = cd <= top + max(2.0, 0.15 * h) or cb >= bottom - max(2.0, 0.15 * h)
                if local and ca - 2 * h <= x <= cc + 2 * h and abs(
                        (cb + cd) / 2 - (b + d) / 2) <= 0.75 * max(max(cd - cb, 1.0), seg_h):
                    return False
            if d <= top + max(2.0, 0.15 * h):
                vgap, above = top - d, True
            elif b >= bottom - max(2.0, 0.15 * h):
                vgap, above = b - bottom, False
            else:
                continue
            if pure:
                # A period-only header/footer aligned over the figure's column proves its own column.
                if a - 2 * h <= x <= c + 2 * h:
                    return False
                continue
            if not above or len(text.split()) > 14 or re.search(r"[.?!]\s*$", text.strip()):
                continue
            seg_words = set(re.findall(r"[a-z]{3,}", labels._norm(text)))
            panel_word = bool(_PANEL.search(text) or re.search(
                r"(?i)\b(?:chart|graph|table|donut|doughnut|pie|trend|performance|highlights?)\b", text))
            if not ((metric_words and metric_words & seg_words) or panel_word):
                continue  # a sentence or page-level subtitle is not a panel title
            margin = max(2 * max(h, seg_h), 0.15 * width)
            if a - margin <= x <= c + margin and vgap <= max(0.65 * width, 4 * max(h, seg_h), 40.0):
                return False  # title of the same chart panel or table
    return True


def reconcile(rows: list[dict], words: list[tuple], filed: str, year_kind: str | None = None,
              *, calendar_kind=None, heading="", supporting_pages=None, parts=None,
              company: str = "", symbol: str = "", page_text: str | None = None) -> None:
    """Cross-check one PDF page in place, after the deck has supplied its candidate labels."""
    amounts, headers = _columns(words)
    text = " ".join(w[4] for w in words)
    basis = labels.basis_of(text)
    series = defaultdict(set)
    entities = defaultdict(set)
    months = defaultdict(set)
    normalized = " " + labels._norm(text) + " "
    balance = bool(labels._BALANCE_SHEET.search(text)) and not re.search(r"(?i)income statement|profit and loss", text)
    for row in rows:
        entity = row.get("entity")
        if entity and f" {labels._norm(entity)} " in normalized:
            entities[row.get("metric")].add(entity)
        end = row.get("period_end")
        if end and row.get("period_type") == "quarter":
            months[row.get("metric")].add(int(end[:4])*12 + int(end[5:7]))
        name = row.get("series")
        if name and not labels.parse_period(name) and name.casefold() in text.casefold():
            series[row.get("metric")].add(name)
    values = _values(rows)
    monthly = {m for m, seq in months.items() if any(t+1 in seq and t+2 in seq for t in seq)}
    for row in rows:
        if row.get("not_a_fact") or row.get("doubt"):
            continue
        if labels._non_business(row, str(row.get("region") or ""), ""):
            continue
        small = row.get("check_result") == "unchecked"
        column = _column(row, amounts, headers, words) if small else None
        _period(row, column, filed, text, year_kind, values)
        _duration(row, monthly, balance, year_kind, heading)
        if small and column and basis == "both" and not row.get("basis_value"):
            group = _group_basis(words, headers, amounts[_number(row["amount"])])
            if group:
                row.update(basis_value=group, basis_source="PDF column", basis_rule="pdf_column_basis")
        if row.get("basis_value") and basis and basis != row["basis_value"]:
            if basis != "both" or row.get("basis_source") not in ("row", "column", "PDF column"):
                row.update(basis_value=None, basis_source="unsettled: PDF and reading disagree", basis_rule=None)
        region = row.get("region") or ""
        named = row.get("entity") or row.get("series")
        inherited = row.get("scope_source") in ("slide heading", "table heading")
        reason = None
        item = row.get("series")
        entity = row.get("entity")
        siblings = entities[row.get("metric")]
        excluded = bool(labels._SHAREHOLDER.search(f"{region} {row.get('metric') or ''} {entity or ''} {item or ''}")
                        or labels._CUSTOMER.search(f"{region} {row.get('metric') or ''} {entity or ''} {item or ''}")
                        or labels._OUTSIDE.search(f"{region} {row.get('metric') or ''} {entity or ''} {item or ''}")
                        or labels._OUTSIDE_CATEGORY.search(f"{entity or ''} {item or ''}")
                        or labels._OUTSIDE_EXACT.fullmatch(str(entity or ""))
                        or labels._OUTSIDE_EXACT.fullmatch(str(item or "")))
        if (row.get("scope_value") in (None, "company") and item and item in series[row.get("metric")] and len(series[row.get("metric")]) > 1
                and re.search(r"(?i)stacked|legend", str(row.get("evidence") or ""))
                and not excluded):
            row.update(scope_value="unknown", scope_source="printed series", scope_name=item,
                       scope_reason="series kind not stated", scope_rule="printed_series")
            continue
        if inherited and entity and row.get("scope_name") and labels._norm(entity) != labels._norm(row["scope_name"]):
            reason = "table category is not the named entity"
        elif re.search(r"(?i)\bmix\b", region) and re.search(r"(?i)\bpanel\b", region):
            reason = "panel and mix have different axes"
        elif row.get("series") and len(series[row.get("metric")]) > 1 and row.get("scope_value") == "company" and inherited:
            reason = "separate legend series under a shared heading"
        elif named and _PANEL.search(region) and (inherited or not labels._kind(region) or not row.get("scope_value")):
            reason = "panel or legend names a part without a reliable kind"
        elif inherited and row.get("scope_value") == "plant" and row.get("entity") and not labels._PLANT.search(row["entity"]):
            reason = "facility heading does not identify the row's site"
        src_reason = row.get("scope_reason") or ""
        outside = bool(labels._OUTSIDE.search(f"{region} {row.get('metric') or ''} {entity or ''} {row.get('series') or ''}"))
        promotable = ((not src_reason) or src_reason in (labels.PROBABLY_COMPANY, "nothing names the scope")
                      or (src_reason.startswith("entity '") and "is not known to be a part" in src_reason and not outside))
        if (entity and entity in siblings and len(siblings) > 1 and (reason or not row.get("scope_value")) and promotable
                and not excluded and not labels._GENERIC_NAME.fullmatch(labels._norm(entity))):
            row.update(scope_value="unknown", scope_source="printed rows", scope_name=entity,
                       scope_reason="printed part, kind unsettled", scope_rule="printed_rows")
        elif reason:
            row.update(scope_value=None, scope_source=None, scope_name=None, scope_reason=reason, scope_rule=None,
                       scope_status=None)
    limited = labels.period_limited(text)
    tables: dict[str, tuple[str, list[dict]]] = {}
    for row in rows:
        head = labels._table_heading(row.get("region") or "")
        key = head.lower()
        if key not in tables:
            tables[key] = (head, [])
        tables[key][1].append(row)
    proofs = {
        key: labels.whole_company_statement_proof(group, heading, parts=parts, company=company,
                                                  symbol=symbol, table_heading=head, page_text=page_text)
        for key, (head, group) in tables.items()
    }
    segments = _segments(words)
    cash_flow_regions = {str(r.get("region") or "") for r in rows if labels._CASH_FLOW_LINE.search(str(r.get("metric") or ""))}
    cash_flow_page = bool(labels._CASH_FLOW_LINE.search(text))
    for row in rows:
        key = labels._table_heading(row.get("region") or "").lower()
        region = str(row.get("region") or "")
        in_cash_flow = region in cash_flow_regions or (cash_flow_page and not labels._BALANCE_SHEET.search(region))
        if in_cash_flow:
            row["cash_flow_table"] = True
        title_only = _title_only(row, segments, amounts, heading, labels.label_calendar(row, year_kind, calendar_kind),
                                 words=words)
        labels.apply_rule_gate(row, calendar_kind=calendar_kind, heading=heading,
                               supporting_pages=supporting_pages, limited=limited,
                               company_proof=proofs[key], company=company, symbol=symbol, parts=parts,
                               year_kind=year_kind, title_only=title_only)
        row.pop("cash_flow_table", None)
        _not_after_filing(row, filed)
