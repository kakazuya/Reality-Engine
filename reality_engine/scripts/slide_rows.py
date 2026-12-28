"""Slide readings -> the reader's 15 fields. Pure script, standard library only (it also runs on the Colab machine).

``expand``      Gemma's compact reply (``GEMMA_PROMPT``) -> rows. A cell takes its row label, column heading and the block's
                unit, currency, period, basis and entity. Copied from the experiment's expand.py (25 Dec 2026).
``paddle_page`` PaddleOCR-VL's layout blocks -> rows, from the experiment scorer's ``paddle_rows``.
``combine``     both readings of one page -> the rows that are served, each with ``read_by`` and ``agreed``.
"""
from __future__ import annotations

import datetime
from decimal import Decimal
import html.parser
import re
import unicodedata

# the prompt the compact form was written and tested with (experiment compact_prompt.py)
GEMMA_SYSTEM = "You copy investor presentation slides into a short text format. You only write what is printed. Reply with the format only, no comments."
GEMMA_PROMPT = '''Copy everything printed on this slide: every table cell, chart value, tile, callout, heading, sentence, bullet and footnote, from top to bottom.

FORMAT
1. For each table, chart or group of figures one block. First its line:
# title of the block ; unit=... ; currency=... ; period=... ; basis=... ; entity=...
   unit = the printed scale or unit of its figures (Cr, Mn, Lakhs, %, MT). currency = Rs, USD and so on. period = only when one printed period holds for the whole block. basis = Standalone or Consolidated, only if printed. entity = the segment, product, subsidiary or company the block is about, only if printed. Leave out what is not printed.
   A scale printed once for the page or panel holds for every block under it that prints none of its own.
2. Then the figures as a table. First line = column headings, then one line per row label:
| | Q1 FY27 | Q1 FY26 | YoY change |
| Revenue from operations | 576.0 | 480.5 | 19.9% |
| EBITDA margin [%] | 14.2 | 13.1 | 110 bps |
   A chart is written the same way: periods as column headings, one line per series of the legend or per measure. A figure tile is a block with one column.
   Every line has the same number of cells as the heading line. A cell that is empty on the slide is a dot: . A printed dash stays a dash.
   If the heading has two levels, join them in the heading cell: Q1 FY27 Standalone.
   If one row or column has another unit than the block, put it in square brackets after its label: PAT margin [%], EPS [Rs per share], Stores [number].
   One figure per cell, exactly as printed, with sign, brackets, commas, decimals and + or ~.
   A chart bar without a printed value: est 120. Never write an estimate without est.
3. Every sentence, bullet, footnote and name that is not in a table: one line each, starting with "- ", full printed text.

RULES
- Match every figure to its own row label, column, colour and period. Check long figures digit by digit.
- Do not calculate, correct, translate or guess. Something unreadable: write unreadable in its cell.
- Write each thing once. Finish the whole slide, then stop.'''

MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
UNITS = (("bps", r"\bbps\b|basis points"), ("%", r"%|per ?cent"), ("crore", r"\bcr\b|crs?\.|crores?"), ("lakh", r"la(kh|c)s?\b"),
         ("mn", r"\bmn\b|millions?\b"), ("bn", r"\bbn\b|billions?\b"), ("x", r"^x$|\btimes\b"), ("days", r"\bdays?\b"))


FIG = re.compile(r"(?<![A-Za-z0-9.])\d[\d,]*(?:\.\d+)?")


def period(s):
    """Canonical period, or None when it cannot be told."""
    s = str(s or "").lower().replace("’", "'")
    part = re.search(r"\b(q[1-4]|h[12]|9m|15m)", s)
    year = re.search(r"(?:fy|cy)\s*'?\s*(?:20)?(\d\d)(?:\s*-\s*(\d\d))?(?!\d)", s)
    if year:
        kind = "cy" if "cy" in year[0] else "fy"
        return f"{part[1] + ' ' if part else ''}{kind}{year[2] or year[1]}"
    year = re.search(r"\b20(\d\d)\s*-\s*(\d\d)\b", s)
    if year:
        return f"{part[1] + ' ' if part else ''}fy{year[2]}"
    date = re.search(r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*[\s\-'.,]*(?:\d{1,2}(?:st|nd|rd|th)?,?\s+)?(?:20)?(\d\d)\b", s)
    if date:
        return f"date {date[2]}-{MONTHS[date[1]]:02}"
    return None


def unit_of(s):
    s = str(s or "").lower().strip()
    return next((name for name, rx in UNITS if re.search(rx, s)), None)


def words(s):
    return {w for w in re.findall(r"[a-z]{3,}", str(s or "").lower())
            if w not in {"the", "for", "and", "from", "consolidated", "standalone", "total", "company", "fy"}}


# One rule for units: a bare figure takes the nearest printed unit (row, column, block). A figure that carries any word,
# sign or currency of its own is read from its own cell only and never borrows from the block.
CUR = re.compile(r"₹|\$|€|£|(?<![a-z])(?:rs|inr|usd|eur|gbp)(?![a-z])", re.I)
SCALE = r"cr|crs|crores?|lakhs?|lacs?|mn|mm|million|bn|billion|tn|thousands?|bps|mt|mw|nos?|x|%"
# weights, volumes, power: a unit only inside a printed tag such as (LT) or (Rs./T), never loose in a sentence
PHYS = r"lt|kt|mmt|mnt|mtpa|mmtpa|tonnes?|tons?|t|kg|kl|kwh|mwh|gwh|mu|gw|kw|sq\.?\s*(?:ft|mtr?|m|km)|sft|msf|days|units|beds"
PAIR = re.compile(r"([~(+\-–]*\s*\d[\d,.]*\s*\)?)\s*\(\s*([+\-–]?\s*\d[\d.,]*\s*%)\s*\)")      # 10,737 (34%): an amount and its rate
SERIAL = re.compile(r"(?:s[lr]?\.?\s*(?:no\.?)?|no\.?|#|serial.*)", re.I)
RATE = re.compile(r"%|\b(margins?|growth|yoy|qoq|cagr|rate|ratio|yield|share|occupancy|utili[sz]ation|roe|roce|roa|nim)\b", re.I)
SHORT = re.compile(r"\b(?:q[1-4]|h[12]|[369]m|12m)\s*(?:fy)?\s*['’]?\s*\d\d\b", re.I)      # Q3'25, 9M 27
NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")
FIGURE = re.compile(r"[~(+\-–]*\s*\d[\d,.]*\s*\)?\s*[*†#^]*")
EST = re.compile(r"^([~(+-]*)\s*(est(?:imated)?[.:]?)\s*(?=[^a-z]|rs|inr|usd|eur|gbp)", re.I)
BASIS = re.compile(r"(?<!non-)(?<!non )(?<![a-z])(standalone|consolidated)\b", re.I)
CHANGE = re.compile(r"\b(yoy|y-o-y|qoq|q-o-q|qnq|q-n-q|hoh|h-o-h|cagr|growth|grw|change|chg|variance|vs)\b", re.I)
# 'per share', 'per tonne', '₹/share': such a printed tag is the unit of its figure, and the block's crore or lakh never is
PER = re.compile(r"(?<!\bas )\bper\b\s*(?!cent)[a-z0-9]|(?:₹|\$|€|£|(?<![a-z])(?:rs|inr|usd)\.?)\s*/\s*share", re.I)
PER_NAME = re.compile(r"(?<!\bas )\bper\s+(?!cent)[a-z]|\b(?:eps|dps|bvps)\b", re.I)      # the same, printed in the label without a tag
MONEY_SCALE = re.compile(r"(?<![a-z])(?:cr|crs|crores?|lakhs?|lacs?|mn|mm|million|bn|billion|tn)(?![a-z])", re.I)
CONNECT = re.compile(r"\s*(?:to|and|vs\.?|-|–|—)\s*(?:(?:₹|\$|rs\.?|inr|usd)\s*)?\+?(?=\d)", re.I)      # '400 to 500'
A_PERIOD = re.compile(r"(?:q[1-4]|h[12]|9m)\s*(?:fy)?\s*['’]?\d\d|(?:fy|cy)\s*['’]?\s*\d\d|(?<!\d)(?:19|20)\d\d(?!\d)"
                      r"|[a-z]{3}[a-z]*[-' ]\d\d(?!\d|,\s*\d{4})", re.I)
EMPTY = {"", ".", "null", "none"}


def per_tag(s):
    """A tag that says what a figure is in ('Rs per share'); a note with a figure before 'per' ('face value Rs 1 per share') is not."""
    m = PER.search(s)
    return bool(m) and not re.search(r"\d|face value", s[:m.start()], re.I)


def cut(s):
    """'EBITDA margin [%] (1)' -> ('EBITDA margin (1)', '%'); 'FY26 (Rs Cr)' -> ('FY26', 'Rs Cr'); no tag -> None."""
    m = re.search(r"\[([^\[\]]*)\]", s) or next((x for x in re.finditer(r"\(([^()]*)\)", s)
                                                   if per_tag(x[1]) and len(x[1].split()) <= 7), None)
    if not m:
        m = next((x for x in re.finditer(r"\(([^()]*)\)", s) if x[1].strip() and not re.search(r"\d", x[1]) and not re.sub(
            rf"(?<![a-z])(?:in|per|{SCALE}|{PHYS})(?![a-z])|[\s.,/]", "", CUR.sub(" ", x[1]), flags=re.I)), None)
    if m:
        return re.sub(r"\s+", " ", s[:m.start()] + " " + s[m.end():]).strip(), m[1].strip()
    # 'YoY%', 'Margin %': the name itself prints the unit and keeps it
    return s.strip(), "%" if re.search(r"[a-z]\s*%$", s.strip(), re.I) else None


def bare(s):
    return re.sub(r"\(?\b(?:un)?audited\b\)?|\W+", " ", s.lower()).strip()


def one_unit(unit, names, all_names):
    """A block that prints two units ('Mn / %', 'Rs crores, %') -> the one this figure has, else '' (never a guess):
    a name of a rate takes %, any other name takes the scale, but only if the block does hold a rate of its own."""
    parts = [x.strip() for x in re.split(r"[/,;&]|\band\b", unit) if x.strip()]
    if "%" not in parts or len(parts) != 2:
        return unit
    if any(RATE.search(x) for x in names):
        return "%"
    return next(x for x in parts if x != "%") if any(RATE.search(x) for x in all_names) else ""


NO_UNIT = {"number", "numbers", "no", "nos", "count"}
SAYS_WHAT = re.compile(r"\b(ratio|turnover|days|times|coverage)\b|\(x\)", re.I)


def no_unit(unit, *names):
    """'number' for a figure whose name says it is a ratio or days is no unit, and it is not served as one."""
    return "" if unit.lower().strip(" .") in NO_UNIT and SAYS_WHAT.search(" ".join(names)) else unit


def split(line):
    return [x.strip().replace("\\|", "|") for x in re.split(r"(?<!\\)\|", line)[1:-1]]


def when(s):
    return bool(period(s)) or bool(SHORT.search(s)) or bool(re.search(r"\b(19|20)\d\d\b|\b(ttm|ltm|ytd)\b", s, re.I))


def valued(c):
    """a cell that holds a figure and cannot be a heading such as FY26, 2024 or Q1"""
    return bool(NUM.search(c)) and not when(c) and bool(FIGURE.fullmatch(c) or CUR.search(c) or re.search(
        rf"\d\s*\)?\s*(?:{SCALE})(?![a-z])", c, re.I))


def measure(cell, tags, block):
    """-> unit, currency"""
    tag = next((x for x in tags if x and per_tag(x)), next((x for x in tags if x is not None), None))
    n = NUM.search(cell)
    while n and (to := CONNECT.match(cell, n.end())):       # a range: the unit stands after its second figure
        n = NUM.search(cell, to.end())
    after = re.split(r"[(\d]", cell[n.end():], maxsplit=1)[0] if n else ""
    word = re.match(rf"[\s)*†#^]*((?:lakh|lac)s?\s+(?:cr|crores?)(?![a-z])|basis points|per\s.*|(?:{SCALE})(?![a-z])|[^\s,;*†#^)]+)", after, re.I)
    own = word[1].strip() if word and re.search(r"[a-z%₹$€£]", word[1], re.I) else ""
    if own.lower() == "x" and re.match(r"\s*x\s*\d", cell[n.end():], re.I):
        return "", ""                                       # 100 x 50 is a size, not a multiple
    found = {c.lower() for c in CUR.findall(cell)}
    if len(found) > 1:                                      # INR/USD: a rate between two currencies
        return own, ""
    cur = CUR.search(cell)
    if not own and not cur:                                 # bare figure
        unit = tag if tag is not None else block.get("unit", "")
        c = CUR.search(unit)
        near = next((CUR.search(x) for x in tags if x and CUR.search(x)), None)
        same = tag is None or bool(tag) and same_unit(tag, block.get("unit", ""))
        return unit, c[0] if c else near[0] if near else block.get("currency", "") if same else ""
    if own and CUR.fullmatch(own):
        own = ""
    if cur is None:
        cur = next((CUR.search(x) for x in tags if x and CUR.search(x)), None)
    unit = own or (tag if tag and not CUR.fullmatch(tag) else "")
    return unit, cur[0] if cur else block.get("currency", "") if own and same_unit(own, block.get("unit", "")) else ""


def same_unit(a, b):
    return a.lower() == b.lower() or unit_of(a) is not None and unit_of(a) == unit_of(b)


def expand(text, page):
    """-> rows, lines that could not be read safely (each one is reported, never dropped in silence)."""
    out, bad, block, heads, held, gap = [], [], {}, None, "", False
    serial, names, block_rows, block_badges, pending_badges = False, [], [], [], []
    lines = text.splitlines()
    def labels(start):                        # every row label of one block, known before its first row is written
        got = []
        for x in lines[start:]:
            if x.strip().startswith("#"):
                break
            if x.strip().startswith("|") and (c := split(x.strip())):
                got.append(c[0])
        return got
    names = labels(0)
    def row(**k):
        r = {"1": str(page), **{n.lstrip("c"): v for n, v in k.items() if v not in (None, "")}}
        out.append(r)
        if r.get("3") != "text":
            block_rows.append(r)
        return r
    def hold_badges():
        if block_badges:
            pending_badges.append((list(block_badges), list(block_rows), dict(block)))
            block_badges.clear()
    def close():                              # a heading line that got no data line was perhaps a data line itself
        if held and split(held)[0] and NUM.search(held):
            bad.append(held)
    for at, raw in enumerate(lines):
        line = raw.strip()
        if not line or line.startswith("```"):
            gap = True
            continue
        if line.startswith("#"):
            close()
            hold_badges()
            f = [x.strip() for x in line.lstrip("# ").split(";")]
            title, unit = cut(f[0])
            block, heads, held, block_rows = {"title": title}, None, "", []
            for x in f[1:]:
                k, _, v = x.partition("=")
                block[k.strip().lower()] = v.strip()
            names = labels(at + 1)
            if unit and "unit" not in block and re.search(r"[\[(]", f[0]):      # 'BEDS & OCCUPANCY %' names one of two
                block["unit"] = unit
        elif line.startswith("|"):
            if not re.search(r"(?<!\\)\|$", line) or len(line) < 2:      # cut off: its last figure may be half
                bad.append(line)
                continue
            cells = split(line)
            if heads and serial and len(cells) == len(heads) + 1:     # 'Sl. No | Particulars | ...': the name is the second cell
                cells = cells[1:]
            if heads and not heads[0][0] and len(cells) == len(heads) - 1 and cells and all(valued(c) for c in cells):
                cells = [""] + cells          # figures only, under headings whose first cell is empty
            if held and all(re.fullmatch(r":?-{2,}:?", c) for c in cells):
                continue
            if heads and not held and not any(valued(c) for c in cells[1:]) and (
                    gap and len(cells) != len(heads) or not cells[0] and any(when(c) for c in cells[1:])):
                heads = None                  # a second table without its own block line
            gap = False
            if heads is None:
                if len(cells) > 1 and all(valued(c) and len(re.findall(r"[A-Za-z]{2,}", c)) >= 3 for c in cells[1:]):    # a sentence in a table
                    for c in cells[1:]:
                        row(c2=block.get("title", ""), c3="text", c4=c, c12="printed")
                    continue
                if any(valued(c) for c in cells[1:]):      # a data line where the headings should be
                    bad.append(line)
                    continue
                serial = len(cells) > 2 and bool(SERIAL.fullmatch(cells[0]))
                heads, held = [cut(c) for c in (cells[1:] if serial else cells)], line
                continue
            if len(cells) != len(heads):      # never shift a figure under a wrong heading
                bad.append(line)
                continue
            held = ""
            label, runit = cut(cells[0])
            if all(c.lower() in EMPTY for c in cells[1:]):      # '+19% YoY' or a section name on a line of its own
                if label:
                    if BADGE_RX.fullmatch(cells[0].strip()):
                        block_badges.append(cells[0].strip())
                    else:
                        row(c2=block.get("title", ""), c3="text", c4=cells[0], c12="printed")
                continue
            for (head, hunit), cell in zip(heads[1:], cells[1:]):
                if cell.lower() in EMPTY:
                    continue
                pair = PAIR.fullmatch(cell)
                if pair:                      # the amount never takes the % that belongs to the bracket
                    row(c2=block.get("title", ""), c3=f"{label or block.get('title', '')} (in brackets)", c4=pair[2], c5="%",
                        c7=head if when(head) else label if when(label) else "", c9=block.get("entity", ""), c12="printed")
                    cell = pair[1].strip()
                cell, cunit = cut(cell)
                rtag, htag = (None if pair and u == "%" else u for u in (runit, hunit))
                change, lchange = CHANGE.search(head), CHANGE.search(label)
                late = re.search(r"\s*\(est\.?\)$", cell, re.I)
                cell = cell[:late.start()] if late else cell
                est = EST.match(cell)
                if est and (not NUM.search(cell) or est[2] != "est" and re.fullmatch(r"(19|20)\d\d", cell[est.end():])):
                    est = None                # 'Est. 1998' = founded in 1998
                cell = est[1] + cell[est.end():] if est else cell
                unit, cur = measure(cell, *(((cunit, htag), {}) if change else ((cunit, rtag), {}) if lchange else ((cunit, rtag, htag), block)))
                mixed = "%" in unit
                unit = one_unit(unit, [cells[0], head], names + [h for h, _ in heads] + [block.get("title", "")])
                cur = "" if unit == "%" or mixed and not unit else cur
                if PER_NAME.search(re.sub(r"\([^()]*(?:\d|face value)[^()]*\)", "", label, flags=re.I)) and unit == block.get("unit") and MONEY_SCALE.search(unit) and not PER.search(unit):
                    unit, cur = "", cur if CUR.search(cell) else ""   # 'Book value per share' under 'unit=Rs Cr': not printed
                unit = no_unit(unit, cells[0], head)
                one_period = block.get("period", "")
                if len(A_PERIOD.findall(one_period)) > 1:
                    one_period = ""           # a list of periods is never one period
                both = BASIS.findall(head) + BASIS.findall(label)
                basis = both[0] if len(both) == 1 else ""
                clean = lambda s: re.sub(r"\s+", " ", re.sub(r"\(\s*\)", "", BASIS.sub("", s))).strip(" ,-–") if basis and when(s) else s
                series = ""
                two = re.search(r"\d\s*[-–]\s*(?:[a-z]*\s*)?\d|\bvs\b|\bto\b|\bover\b", head, re.I)
                if when(label) and (change or not when(head)):
                    metric, period = head, clean(label)
                elif change:                  # a change compares two periods: only one printed period may stand as its own
                    metric, period = f"{label} {head}".strip(), clean(head) if when(head) and not two else ""
                elif when(head):
                    metric, period, series = label, clean(head), block.get("series", "")
                else:
                    unnamed = head in ("", "%") and len(heads) > 2
                    metric, series = label, head
                    period = "" if lchange or unnamed else one_period
                row(c2=block.get("title", ""), c3=metric or block.get("title", ""), c4=cell, c5=unit, c6=cur, c7=period,
                    c8=basis or ("" if both else block.get("basis", "")), c9=block.get("entity", ""), c10=series,
                    c13="another column prints the same heading: quarter or year not told" if head and [bare(h) for h, _ in heads].count(bare(head)) > 1 else "",
                    c11=head if change else label if lchange else "",
                    c12="unreadable" if cell.lower().startswith("unreadable") else "estimate" if est or late else "printed")
        elif re.search(r";\s*(unit|currency|period|basis|entity)\s*=", line, re.I):   # a block line without its #
            close()
            hold_badges()
            bad.append(line)
            block, heads, held, block_rows = {}, None, "", []
        else:
            close()
            heads, held = None, ""            # text ends a table: the next | line is a new heading line
            body = re.sub(r"^[-•]\s+", "", line).strip()
            if block_rows and BADGE_RX.fullmatch(body):
                block_badges.append(body)
            else:
                row(c2=block.get("title", ""), c3="text", c4=body, c12="printed")
    close()
    hold_badges()
    for b_texts, b_rows, blk in pending_badges:
        if b_rows:
            out.extend(_expand_badges(b_texts, b_rows, blk, page))
        else:
            for b_raw in b_texts:
                out.append({"1": str(page), **({"2": blk["title"]} if blk.get("title") else {}),
                            "3": "text", "4": b_raw, "12": "printed"})
    return out, bad


class Grid(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows, self.cell, self.span, self.held = [], None, (1, 1), {}

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.rows.append([])
        elif tag in ("td", "th") and self.rows:
            a = dict(attrs)
            self.cell, self.span = "", (int(a.get("colspan") or 1), int(a.get("rowspan") or 1))

    def handle_data(self, data):
        if self.cell is not None:
            self.cell += data

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None:
            row, y = self.rows[-1], len(self.rows) - 1
            while (y, len(row)) in self.held:
                row.append(self.held[(y, len(row))])
            for _ in range(self.span[0]):
                for down in range(1, self.span[1]):
                    self.held[(y + down, len(row))] = self.cell
                row.append(self.cell)
            self.cell = None


def _serial_col(grid):
    """Index of a column whose non-empty body cells are only 1, 2, 3... in order (repeats from rowspan allowed) beside a
    text column, else None."""
    width = max((len(r) for r in grid), default=0)
    if width < 3:
        return None
    for x in range(width - 2):
        cells = [r[x].strip() if x < len(r) else "" for r in grid]
        start = next((i for i, c in enumerate(cells) if re.fullmatch(r"\d+", c)), None)
        if start is None:
            continue
        body = [c for c in cells[start:] if c]
        if not all(re.fullmatch(r"\d+", c) for c in body):
            continue
        nums = [int(c) for c in body]
        if nums[0] != 1 or any(b not in (a, a + 1) for a, b in zip(nums, nums[1:])) or nums[-1] < 2:
            continue
        beside = [r[x + 1].strip() for r in grid[start:] if x + 1 < len(r) and r[x + 1].strip()]
        if len(beside) >= 2 and sum(bool(re.search(r"[a-z]{2,}", c, re.I)) and not NUM.fullmatch(c) for c in beside) * 2 >= len(beside):
            return x
    return None


def grid_rows(grid):
    """PaddleOCR gives tables, not labelled rows: each figure takes its row heading and the headings above it."""
    sc = _serial_col(grid)
    if sc is not None:
        grid = [r[:sc] + r[sc + 1:] for r in grid]
    out, heads = [], []
    for row in grid:
        body = [c for c in row[1:] if FIG.search(c) and not period(c) and not re.fullmatch(r"\s*20\d\d\s*", c)]
        if not body:
            heads.append(row)
            continue
        for x, cell in enumerate(row[1:], 1):
            if FIG.search(cell):
                above = " ".join(h[x] for h in heads if x < len(h))
                out.append({"3": row[0], "4": cell.strip(), "7": above, "10": above})
    return out


# ---------------------------------------------------------------- PaddleOCR-VL's blocks
TITLES = {"doc_title", "paragraph_title", "figure_title", "abstract_title", "reference_title", "content_title"}
NOT_READ = {"header_image", "footer_image", "image", "seal", "number", "chart", "table", "formula_image"}
SCALE_IN = re.compile(r"(?:(?P<a>₹|\$|(?<![a-z])(?:rs|inr|usd)\.?)\s*(?:in\s+)?|(?<![a-z])in\s+(?:(?P<b>₹|rs\.?|inr|usd)\s*)?"
                      r"|[\[(]\s*(?:(?P<c>₹|rs\.?|inr|usd)\s*(?:in\s+)?)?)(?P<scale>cr|crs|crores?|lakhs?|lacs?|mn|million|bn|billion)"
                      r"(?![a-z])\.?", re.I)


def printed_scale(texts):
    """The one money scale the table's own headings print ('(Rs in Crore)'), else nothing."""
    found = {}
    for m in (m for x in texts for m in SCALE_IN.finditer(x)):
        found.setdefault(m["scale"].lower().rstrip("s"), (m["scale"], m["a"] or m["b"] or m["c"] or ""))
    if len(found) != 1:
        return {}
    scale, cur = next(iter(found.values()))
    return {"unit": scale, "currency": cur}


def paddle_grid(text):
    if "<table" in text:
        g = Grid()
        g.feed(text)
        return grid_rows(g.rows)
    if text.count("|") > 2:
        return grid_rows([[c.strip() for c in line.strip().strip("|").split("|")]
                          for line in text.splitlines() if "|" in line and set(line) - set("|-: ")])
    return []


def grid_fields(r, title, block, names, heads, paired=False):
    """One grid figure ({3: row label, 4: cell, 7: headings above}) as the 15 fields, units by the same rules as ``expand``."""
    label, runit = cut(r["3"])
    head, hunit = cut(r["7"])
    cell, cunit = cut(r["4"])
    if paired:
        runit, hunit = (None if u == "%" else u for u in (runit, hunit))
    change, lchange = CHANGE.search(head), CHANGE.search(label)
    unit, cur = measure(cell, *(((cunit, hunit), {}) if change else ((cunit, runit), {}) if lchange else ((cunit, runit, hunit), block)))
    mixed = "%" in unit
    unit = one_unit(unit, [r["3"], head], names + heads + [title])
    cur = "" if unit == "%" or mixed and not unit else cur
    if PER_NAME.search(re.sub(r"\([^()]*(?:\d|face value)[^()]*\)", "", label, flags=re.I)) and unit == block.get("unit") \
            and MONEY_SCALE.search(unit) and not per_tag(unit):
        unit, cur = "", cur if CUR.search(cell) else ""
    unit = no_unit(unit, r["3"], head)
    both = BASIS.findall(head) + BASIS.findall(label)
    basis = both[0] if len(both) == 1 else ""
    clean = lambda s: re.sub(r"\s+", " ", re.sub(r"\(\s*\)", "", BASIS.sub("", s))).strip(" ,-–") if basis and when(s) else s
    metric, period, series = label, "", head
    if when(label) and (change or not when(head)):
        metric, period, series = head, clean(label), ""
    elif when(head) and not change:
        period, series = clean(head), ""
    est = EST.match(cell)
    if est and (not NUM.search(cell) or est[2] != "est" and re.fullmatch(r"(19|20)\d\d", cell[est.end():])):
        est = None
    late = re.search(r"\s*\(est\.?\)$", cell, re.I)
    return {"2": title, "3": metric or title, "4": cell, "5": unit, "6": cur, "7": period, "8": basis, "10": series,
            "11": head if change else label if lchange else "",
            "12": "unreadable" if cell.lower().startswith("unreadable") else "estimate" if est or late else "printed"}


def paddle_page(blocks, page):
    """-> rows (each with ``_src``: table, chart or text). Table and chart blocks become a row per figure; other blocks a text
    row each. A table that no grid can be read from stays as one text row."""
    rows, title, heading = [], "", []
    for b in blocks:
        label, text = str(b.get("label") or ""), str(b.get("content") or "").strip()
        if label in ("table", "chart"):
            got = paddle_grid(text)
            names = [r["3"] for r in got]
            heads = sorted({cut(r["7"])[0] for r in got})
            block = printed_scale(heading[-3:])
            for r in got:
                pair = PAIR.fullmatch(r["4"])
                if pair:                      # '10,737 (34%)': two figures, and the amount never takes the bracket's %
                    name = cut(r["3"])[0]
                    rows.append({"_src": label, **grid_fields(r | {"4": pair[2]}, title, block, names, heads),
                                 "3": f"{name or title} (in brackets)", "5": "%", "6": ""})
                    r = r | {"4": pair[1].strip()}
                rows.append({"_src": label, **grid_fields(r, title, block, names, heads, paired=bool(pair))})
            if not got and label == "table" and text:
                rows.append({"_src": "text", "2": title or label, "3": "text", "4": text, "12": "printed"})
            heading = []
            continue
        if not text or label in NOT_READ:
            continue
        if label in TITLES:
            title = text
        heading.append(text)
        rows.append({"_src": "text", "2": title if label not in TITLES else label, "3": "text", "4": text, "12": "printed"})
    return [{"1": str(page), **{k: v for k, v in r.items() if v not in (None, "")}} for r in rows]


def needs_gemma(blocks, page):
    """Gemma reads the page when Paddle's layout found a chart, or a table figure of Paddle lacks its period or unit. A change
    column (YoY, QoQ, Variance) compares two periods and has none of its own."""
    if any(b.get("label") == "chart" for b in blocks):
        return "chart"
    rows = [r for r in paddle_page(blocks, page) if r["_src"] == "table"]
    if any(b.get("label") == "table" for b in blocks) and not rows:
        return "table not gridded"
    if any(not (CHANGE.search(r.get("10", "")) or when(r.get("7", "")) or when(r.get("3", ""))) for r in rows):
        return "period missing"
    if any(not r.get("5") for r in rows):
        return "unit missing"
    return ""


# ---------------------------------------------------------------- change badges & slide titles
_BADGE_CMP = r"(?:y-?o-?y|q-?o-?q|q-?n-?q|h-?o-?h|m-?o-?m)"
_BADGE_VAL = r"(?:\(\s*[+\-−–]?\s*\d[\d,]*(?:\.\d+)?\s*(?:%|bps(?![a-z]))\s*\)|(?:[+\-−–]\s*)?\d[\d,]*(?:\.\d+)?\s*(?:%|bps(?![a-z]))|\(\s*[+\-−–]?\s*\d[\d,]*(?:\.\d+)?\s*\)\s*(?:%|bps(?![a-z])))"
BADGE_RX = re.compile(rf"^(?P<arrow>[▲▼↑↓]\s*)?(?P<val>{_BADGE_VAL})\s+(?P<cmp>{_BADGE_CMP}(?:\s+(?:growth|grw|change|chg|variance))?)\s*\.?$", re.I)
_BADGE_NOT_BASE = re.compile(r"\b(margin|growth|change|yoy|qoq|qnq|hoh|cagr|ratio|share|mix|contribution|occupancy)\b", re.I)
_SINGLE_MEASURES = ("revenue", "sales", "ebitda", "ebit", "net profit", "pat", "pbt", "order book", "orders", "volume", "debt", "cash", "capex", "income", "expenses", "aum", "deposits", "advances", "loans")
_TITLE_UNIT_NOTE = re.compile(r"^(?:all\s+(?:figures?|values?|amounts?|numbers?)\s+(?:are\s+)?(?:in\s+)?|amounts?\s+(?:are\s+)?in\s+|values?\s*(?:\([^)]*\))?\s+in\s+|figures?\s+in\s+|financials?\s+)?[\[(]?\s*(?:₹|\$|€|£|rs\.?|inr|usd|eur|gbp)?\s*(?:in\s+)?(?:cr|crs|crores?|lakhs?|lacs?|mn|mm|millions?|bn|billions?|thousands?|%|#\s*of\s*days)\s*[\])]?\.?$", re.I)
_TITLE_PERIOD_TOKEN = re.compile(r"(?i)(?:as\s+(?:at|on|of)|(?:quarter|half\s+year|nine\s+months?|year|period)\s+ended|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*[\s\-',.]+\d{1,2}(?:st|nd|rd|th)?,?[\s\-',.]+\d{2,4}|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*[\s\-',.]+\d{2,4}|\d{1,2}[\s\-/]+(?:[a-z]+|\d{1,2})[\s\-/]+\d{2,4}|(?:q[1-4]|h[12]|[369]m|12m)\s*(?:fy|cy)?\s*'?\s*\d{2,4}(?:\s*-\s*\d{2,4})?|\b(?:q[1-4]|h[12]|[369]m|12m)\b|(?:fy|cy)\s*'?\s*\d{2,4}(?:\s*-\s*\d{2,4})?|\bv/?s\.?\b|\band\b|\bto\b|\bfor\b|\bof\b|\bended\b|[\s&/\-–—,:;().|]+)")
_TITLE_PAGE_NO = re.compile(r"^(?:(?:page|slide|section|sec\.?)\s*(?:no\.?)?\s*)?\d+(?:\.\d+)*(?:\s*(?:/|of)\s*\d+)?\.?$", re.I)
_TITLE_COMPANY = re.compile(r"(?i)\b(?:limited|ltd\.?|pvt\.?\s*ltd\.?|private\s+limited|llp|inc\.?|corp\.?|corporation|plc)\s*$")
_TITLE_ORG_WORD = re.compile(r"(?i)\b(?:labs?|laborator(?:y|ies)|industries|pharma|therapeutics|enterprises|ventures|holdings|solutions|technologies|systems|biosciences|chemicals|motors|realtors|developers|associates|brothers|sons)\s*$")
_TITLE_SECTION_WORD = re.compile(r"(?i)\b(?:highlights?|overview|results?|performance|financials?|summary|updates?|revenue|sales|segments?|business|markets?|outlook|guidance|balance|cash|income|statement|profit|margins?|capex|debt|ratios?|trend|mix|bridge|analysis|key|quarterly|annual|about|profile|strategy|growth|expansion|footprint|presence|portfolio|products?|services?|operati(?:ons?|onal)|metrics?|kpis?|track|record|history|timeline|milestones?|governance|board|management|shareholding|valuation|esg|sustainability|csr|risks?|appendix|annexure|notes?|glossary|india|europe|world|americas?|asia|domestic|exports?|international|regions?)\b")
_TITLE_SLOGAN = re.compile(r"(?i)^(?:building|delivering|creating|driving|shaping|powering|empowering|transforming|enabling|unlocking|redefining|accelerating)\b")
_TITLE_ABOUT = re.compile(r"(?i)^(?:about|overview|profile|company\s+overview|highlights?\s+of)\b")
_TITLE_BOILER = re.compile(r"(?i)^(?:thank\s+you|thanks|q\s*&\s*a|questions\??|disclaimer|safe\s+harbou?r|confidential|contact\s+us|agenda|contents|index|table\s+of\s+contents)\.?$")
_TITLE_SENTENCE = re.compile(r"(?i)\b(?:grew|increased|decreased|rose|fell|declined|expanded|reported|achieved|celebrated|continues?)\b|\.\s+[a-z]|\.\.")
_PADDLE_SKIP_TOP = frozenset(("header_image", "image", "footer_image", "number", "seal"))
_KEY_CLEAN = lambda s: re.sub(r"[^a-z0-9]+", " ", _norm_text(s)).strip()
_SAME_DIR = lambda mag, sign, dp, chg: (sign == 0 or (chg > 0) == (sign > 0)) and 0 <= abs(chg) - mag < 10 ** (-dp)


def _period_key(s):
    t = str(s or "").lower().replace("’", "'")
    pm = re.search(r"\b(q[1-4]|h[12]|9m|6m|3m|12m|15m)\b", t) or re.search(r"\b(q[1-4]|h[12]|9m|6m)(?=\s*(?:fy|cy|'))", t)
    part = pm[1] if pm else ""
    if ym := re.search(r"(?:fy|cy)\s*'?\s*(?:20)?(\d\d)(?:\s*-\s*(\d\d))?(?!\d)", t):
        return (part, "cy" if "cy" in ym[0] else "fy", 2000 + int(ym[2] or ym[1]))
    if ym := re.search(r"\b20(\d\d)\s*-\s*(\d\d)\b", t):
        return (part, "fy", 2000 + int(ym[2]))
    return (pm[1], "fy", 2000 + int(pm[2])) if (pm := re.search(r"\b(q[1-4]|h[12]|9m|6m)\s*'\s*(\d\d)\b", t)) else None


def _cmp_kind(s):
    c = str(s or "").lower().replace("-", "")
    return next(("qoq" if k == "qnq" else k for k in ("yoy", "qoq", "qnq", "hoh", "mom") if k in c), "")


def _parse_badge_value(raw_arrow, raw_val):
    arrow, val = (raw_arrow or "").strip(), raw_val.strip()
    unit = "bps" if re.search(r"bps(?![a-z])", val, re.I) else "%"
    num_s = (NUM.search(val)[0] if NUM.search(val) else "0").replace(",", "")
    sign = -1 if re.search(r"[(\-−–]", val) or arrow in ("▼", "↓") else (1 if re.search(r"\+", val) or arrow in ("▲", "↑") else 0)
    return (f"{arrow} {val}" if arrow else val), unit, float(num_s), sign, len(num_s.split(".")[1]) if "." in num_s else 0


def _parse_single_num(cell):
    s = str(cell or "").strip()
    nums = NUM.findall(s) if s and s.lower() not in EMPTY else []
    if len(nums) != 1:
        return None
    v = -float(nums[0].replace(",", "")) if NEGATIVE.search(s) else float(nums[0].replace(",", ""))
    return v * 1000.0 if re.search(r"\d\s*k(?![a-z])", s, re.I) else v


def _comparison_pairs(rows, cmp_word, unit="%"):
    """(now_raw, prev_raw, now_val, prev_val, change) for matching period type & comparison word."""
    c, by_key = _cmp_kind(cmp_word), {}
    for r in rows:
        p_raw, pk, val = r.get("7", "").strip(), _period_key(r.get("7", "")), _parse_single_num(r.get("4", ""))
        if pk is not None and val is not None:
            by_key.setdefault(pk, []).append((p_raw, val))
    pts = {k: v[0] for k, v in by_key.items() if len(v) == 1}
    pairs = []
    for (part, kind, year), (p_now, v_now) in pts.items():
        if c == "yoy":
            prev_key = (part, kind, year - 1)
        elif c == "qoq" and part in ("q1", "q2", "q3", "q4"):
            prev_key = (f"q{int(part[1]) - 1}", kind, year) if part > "q1" else ("q4", kind, year - 1)
        elif c == "hoh" and part in ("h1", "h2"):
            prev_key = ("h1", kind, year) if part == "h2" else ("h2", kind, year - 1)
        else:
            continue
        if prev_key in pts:
            p_prev, v_prev = pts[prev_key]
            if unit == "bps" or v_prev != 0:
                pairs.append((p_now, p_prev, v_now, v_prev, (v_now - v_prev) * 100.0 if unit == "bps" else (v_now - v_prev) / abs(v_prev) * 100.0))
    return pairs


def _badge_matches(mag, sign, dp, chg):
    tol = 0.55 * (10 ** (-dp))
    return ((abs(chg) < tol or (chg > 0) == (sign > 0)) and abs(chg - sign * mag) <= tol) if sign else abs(abs(chg) - mag) <= tol


def _resolve_total_name(block):
    """Measure of a stacked chart's Total, only when the chart's whole heading is that one measure
    ("Revenue", "Total revenue (Mn)", "EBITDA Margin by segment"). Anything else, also neighbour charts, leaves "Total"."""
    low = re.sub(r"\([^)]*\)", lambda m: " " if _TITLE_UNIT_NOTE.match(m[0]) else m[0], _norm_text(block.get("title", "")))
    m = re.fullmatch(rf"\s*(?:total\s+|group\s+|consolidated\s+)?((?:{'|'.join(map(re.escape, _SINGLE_MEASURES))})(?:\s+margin)?)"
                     r"(?:\s+(?:by|across|split|break-?\s?up|breakdown)\b.*)?\s*", low)
    return " ".join(w.upper() if w in ("ebitda", "ebit", "pat", "pbt", "aum") else w.title() for w in m[1].split()) if m else ""


def _badge_measure(name, unit, block=None):
    if name.strip().lower() in ("total", "total products") and block is not None:
        name = _resolve_total_name(block) or name
    suf = "change" if unit == "bps" else "growth"
    return name if re.search(rf"\b{suf}\b", name, re.I) else f"{name} {suf}"


def _expand_badges(badge_texts, block_rows, block, page):
    """Turn badge bullets / empty-value badge rows into growth/change rows only when measure and period are proven."""
    by_name = {}
    for r in block_rows:
        if r.get("3") != "text" and not r.get("_badge") and (nm := r.get("3", "").strip()):
            by_name.setdefault(nm, []).append(r)
    if not by_name:
        return [{"1": str(page), **({"2": block["title"]} if block.get("title") else {}), "3": "text", "4": b, "12": "printed"} for b in badge_texts]
    is_rate = lambda nm, rs: any(r.get("5") in ("%", "bps") for r in rs) or bool(_BADGE_NOT_BASE.search(nm))
    btitle, entity, parsed = block.get("title", ""), block.get("entity", ""), []
    for b_raw in badge_texts:
        if m := BADGE_RX.fullmatch(b_raw.strip()):
            printed, unit, mag, sign, dp = _parse_badge_value(m["arrow"], m["val"])
            cmp_word = m["cmp"].strip()
            elig = {nm: rs for nm, rs in by_name.items() if (is_rate(nm, rs) if unit == "bps" else not is_rate(nm, rs))}
            if unit == "%" and _BADGE_NOT_BASE.search(btitle) and all(r.get("5") in ("%", "bps") for rs in by_name.values() for r in rs):
                elig = {}
            pairs_by = {nm: _comparison_pairs(rs, cmp_word, unit) for nm, rs in elig.items()}
            hits = [(nm, p) for nm, ps in pairs_by.items() for p in ps if _badge_matches(mag, sign, dp, p[4])]
            parsed.append((b_raw.strip(), printed, unit, mag, sign, dp, cmp_word, elig, pairs_by, hits))
    claimed = {(nm, _period_key(p[0]), _cmp_kind(cw)) for _, _, _, _, sgn, _, cw, _, _, hs in parsed if sgn and len(hs) == 1 for nm, p in hs}
    out, res = [], (block,)
    for b_raw, printed, unit, mag, sign, dp, cmp_word, elig, pairs_by, hits in parsed:
        ck = _cmp_kind(cmp_word)
        unclaimed = [h for h in hits if (h[0], _period_key(h[1][0]), ck) not in claimed] if not sign and len(hits) > 1 else hits
        use_hits = unclaimed if len(unclaimed) == 1 else hits
        base = {"1": str(page), **({"2": btitle} if btitle else {}), **({"9": entity} if entity else {}), "12": "printed"}
        all_pairs = [(nm, p) for nm, ps in pairs_by.items() for p in ps]
        meta = {"mag": mag, "sign": sign, "dp": dp, "unit": unit, "cmp": ck, "block": btitle, "pairs": all_pairs, "res": res, "printed": printed, "cmp_word": cmp_word}
        if len(use_hits) == 1:
            nm, (p_now, p_prev, v_now, v_prev, chg) = use_hits[0]
            sib = " (signed sibling claims other period)" if len(hits) > 1 else ""
            out.append({**base, "3": _badge_measure(nm, unit, *res), "4": printed, "5": unit, "7": p_now, "11": cmp_word,
                        "13": f"{'direction and period' if not sign else 'period'} proved by block figures{sib}: {p_now} {v_now:g} vs {p_prev} {v_prev:g} ({chg:+.1f}{'bps' if unit == 'bps' else '%'})",
                        "_badge": {**meta, "measure": nm, "proven": True}})
        elif (len(use_hits) > 1 and len({nm for nm, _ in use_hits}) == 1) or (not use_hits and len(by_name) == len(elig) == 1):
            nm = use_hits[0][0] if use_hits else next(iter(elig))
            out.append({**base, "3": _badge_measure(nm, unit, *res), "4": printed, "5": unit, "11": cmp_word,
                        "13": "period not proven from chart block", "_badge": {**meta, "measure": nm, "proven": False}})
        else:
            out.append({**base, "3": "change", "4": b_raw, "13": "measure not proven", "_badge": {**meta, "measure": "", "proven": False}})
    return out


def _paddle_badge_hits(blocks, block_title, cmp_kind, measure_name, mag, sign):
    """Periods from Paddle chart cells under a column matching the same comparison word and measure."""
    key_t, m_words, last_title, out = _KEY_CLEAN(block_title), words(measure_name) if measure_name else set(), "", []
    if not key_t or not cmp_kind:
        return out
    for b in blocks:
        lab, content = str(b.get("label") or ""), str(b.get("content") or "").strip()
        if lab in TITLES:
            last_title = content
        elif lab == "chart" and content.count("|") > 2 and (kp := _KEY_CLEAN(last_title)) and (kp == key_t or key_t in kp or kp in key_t):
            lines = [[c.strip() for c in ln.strip().strip("|").split("|")] for ln in content.splitlines() if "|" in ln and (set(ln) - set("|-: "))]
            if len(lines) < 2:
                continue
            cols = [i for i, h in enumerate(lines[0][1:], 1)
                    if _cmp_kind(h) == cmp_kind and (not m_words or not (words(h) - {"yoy", "qoq", "hoh", "change", "growth", "percentage", "percent"}) or bool(words(h) & m_words))]
            for row in lines[1:]:
                if pk := (_period_key(row[0]) if row else None):
                    for i in cols:
                        if i < len(row) and (cm := re.search(r"([+\-−–(]?\s*\d[\d,]*(?:\.\d+)?\s*\)?\s*%)", row[i])):
                            _, _, c_mag, c_sign, _ = _parse_badge_value("", cm[1])
                            if c_mag == mag and (not sign or not c_sign or c_sign == sign) and all(_period_key(x) != pk for x in out):
                                out.append(row[0])
    return out


def _refine_badge_with_paddle(r, paddle_blocks):
    meta = r.pop("_badge", None)
    if not meta or meta["unit"] != "%":
        return r
    mag, sign, dp, ck, pairs = meta["mag"], meta["sign"], meta["dp"], meta["cmp"], meta["pairs"]
    p_hits = _paddle_badge_hits(paddle_blocks, meta["block"], ck, meta["measure"], mag, sign)
    if meta["proven"]:
        if len(p_hits) == 1 and _period_key(p_hits[0]) == _period_key(r.get("7", "")):
            r["13"] = f"paddle row and {r['13']}"
        return r
    eligible = {_period_key(p[0]): (nm, p) for nm, p in pairs}
    valid = [(pt, *eligible[_period_key(pt)]) for pt in p_hits if _period_key(pt) in eligible]
    if len(valid) == 1:
        pt, nm, (p_now, p_prev, v_now, v_prev, chg) = valid[0]
        if _badge_matches(mag, sign, dp, chg) or _SAME_DIR(mag, sign, dp, chg):
            how = f"paddle row matches block figures: {p_now} {v_now:g} vs {p_prev} {v_prev:g} ({chg:+.1f}%)" if _badge_matches(mag, sign, dp, chg) else f"position from paddle chart row ({p_now}); figures give {chg:+.1f}% (not arithmetic proof)"
            r.update({"3": _badge_measure(nm, meta["unit"], *meta["res"]), "4": meta["printed"], "5": meta["unit"], "7": p_now, "11": meta["cmp_word"], "13": how})
        else:
            r.pop("7", None)
            r["13"] = f"period not proven: paddle row '{pt}' conflicts with block figures ({p_now} vs {p_prev} = {chg:+.1f}%)"
        return r
    near = [(nm, p) for nm, p in pairs if _SAME_DIR(mag, sign, dp, p[4])]
    if near:
        nm, (p_now, _, _, _, chg) = near[0]
        r["13"] = f"{r['13']}; position not in saved replies; {nm} {p_now} figures give {chg:+.1f}% (vs printed {meta['printed']})"
    elif p_hits:
        r["13"] = f"{r['13']}; paddle period '{p_hits[0]}' not in eligible block comparisons"
    return r


def _page_companies(paddle_blocks, gemma_text, company_names=()):
    stems = {_KEY_CLEAN(y) for x in company_names for y in (x, _TITLE_COMPANY.sub("", x)) if _KEY_CLEAN(y)}
    for raw in [str(b.get("content") or "") for b in (paddle_blocks or ())] + [ln.strip() for ln in str(gemma_text or "").splitlines()[:3]]:
        for part in raw.splitlines():
            t = _clean_title(re.sub(r"^[-•#]\s+", "", part).strip())
            if t and len(t.split()) <= 6 and _TITLE_COMPANY.search(t) and not _TITLE_ABOUT.search(t) and (st := _KEY_CLEAN(_TITLE_COMPANY.sub("", t))):
                stems.add(st)
    return stems


def _is_title_junk(s, page_companies=(), is_doc_title=False):
    t = re.sub(r"\s+", " ", str(s or "")).strip()
    if not t or len(t) < 2 or not re.search(r"[A-Za-z]", t) or t.endswith(":") or any(rx.fullmatch(t) for rx in (_TITLE_PAGE_NO, _TITLE_UNIT_NOTE, BADGE_RX, _TITLE_BOILER)):
        return True
    if not _TITLE_PERIOD_TOKEN.sub("", t).strip() or (t.startswith("(") and t.endswith(")") and _TITLE_UNIT_NOTE.fullmatch(t[1:-1].strip())):
        return True
    if (_TITLE_COMPANY.search(t) and not _TITLE_ABOUT.search(t)) or (_TITLE_ORG_WORD.search(t) and not _TITLE_SECTION_WORD.search(t)):
        return True
    if _TITLE_SENTENCE.search(t) or (t.endswith(".") and len(t.split()) >= 3) or (not is_doc_title and _TITLE_SLOGAN.search(t) and not _TITLE_SECTION_WORD.search(t)):
        return True
    kt = _KEY_CLEAN(t)
    return bool(kt and kt in page_companies)


def _clean_title(s):
    return re.sub(r"\s+", " ", re.sub(r"\$\s*\^\{[^}]*\}\s*\$", "", str(s or ""))).strip()


def _gemma_title(text):
    for raw in str(text or "").splitlines()[:5]:
        line = raw.strip()
        if not line or line.startswith("```"):
            continue
        if line.startswith(("#", "|")):
            return ""
        body = _clean_title(re.sub(r"^[-•]\s+", "", line).strip())
        if body and len(body) <= 120:
            return body
    return ""


def _paddle_title_info(blocks):
    for b in blocks or ():
        lab = str(b.get("label") or "")
        if lab in _PADDLE_SKIP_TOP:
            continue
        if lab in ("table", "chart", "text", "figure_title"):
            break
        if lab in ("doc_title", "paragraph_title"):
            body = _clean_title(b.get("content") or "")
            if body and len(body) <= 120:
                return lab, body
            break
    return "", ""


def _slide_title(paddle_blocks, gemma_text, company_names=()):
    """Title only with page-heading evidence (doc_title/paragraph_title) AND agreement of the other reader."""
    plab, pt = _paddle_title_info(paddle_blocks)
    gt = _gemma_title(gemma_text)
    if not (plab and pt and gt):
        return ""
    companies = _page_companies(paddle_blocks, gemma_text, company_names)
    is_doc = plab == "doc_title"
    if _is_title_junk(pt, companies, is_doc) or _is_title_junk(gt, companies, is_doc):
        return ""
    kg, kp = _KEY_CLEAN(gt), _KEY_CLEAN(pt)
    short, long = (kg, kp) if len(kg) <= len(kp) else (kp, kg)
    if kg == kp or (len(short) >= 4 and len(short) >= 0.6 * len(long) and short in long):
        return gt if len(gt) <= len(pt) else pt
    return ""


def _nums_in(s):
    return {re.sub(r"[^\d.]", "", x).strip(".") for x in NUM.findall(str(s or ""))} - {""}


# ---------------------------------------------------------------- the two readings together
def _norm_text(s):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(s or "")).casefold()).strip()


_MONEY = r"(?:(?:₹|\$|€|£|rs|inr|usd|eur|gbp)\.?\s*)?"
NEGATIVE = re.compile(rf"^\s*[~+]?\s*{_MONEY}[\-–−]|\(\s*{_MONEY}[^\d()a-z]{{0,3}}\d", re.I)
_STRICT_NUM = re.compile(r"(?:(\()|([\-−]))?(\d{1,3}(?:,\d{2,3})*|\d+)(?:\.\d+)?(?(1)\))")
_NOT_ACTUAL = re.compile(
    r"(?<![a-z])(?:est|est\.|estimated?|estimates?|proj|projected|projections?|target|targets|targeted|"
    r"guidance|forecasts?|forecasted|budgets?|budgeted|indicative|preliminary|pro[- ]?forma|"
    r"approx|approx\.|approximate|approximately|circa)(?![a-z])", re.I)
_CUR_TABLE = {"": "", "rs": "INR", "rs.": "INR", "inr": "INR", "₹": "INR", "usd": "USD", "$": "USD",
              "eur": "EUR", "€": "EUR", "gbp": "GBP", "£": "GBP"}
# Whole unit text (after NFKC, casefold, space collapse) -> (currency, scale, kind). Not listed = never agreed=yes.
_UNIT_GROUPS = (
    (("", "%", "rate"), ("%", "percent", "per cent")),
    (("", "bps", "rate"), ("bps", "basis points")),
    (("", "x", "multiple"), ("x", "times")),
    (("", "crore", "money"), ("cr", "cr.", "crs", "crs.", "crore", "crores")),
    (("INR", "crore", "money"), ("rs cr", "rs. cr", "rs cr.", "rs. cr.", "rs crore", "rs crores", "rs. crore", "rs. crores",
                                 "in rs crore", "in rs crores", "inr cr", "inr crore", "inr crores", "₹ cr", "₹ crore", "₹ crores")),
    (("", "lakh", "money"), ("lakh", "lakhs", "lac", "lacs")),
    (("INR", "lakh", "money"), ("rs lakh", "rs lakhs", "inr lakh", "inr lakhs", "₹ lakh", "₹ lakhs")),
    (("", "lakh crore", "money"), ("lakh crore", "lakh crores", "lac crore", "lac crores")),
    (("", "mn", "money"), ("mn", "mm", "million", "millions")),
    (("INR", "mn", "money"), ("rs mn", "rs. mn", "rs million", "rs millions", "inr mn", "inr million", "₹ mn", "in ₹ mn")),
    (("USD", "mn", "money"), ("usd mn", "usd million", "usd millions", "$ mn", "$ million")),
    (("", "bn", "money"), ("bn", "billion", "billions")),
    (("USD", "bn", "money"), ("usd bn", "usd billion", "usd billions", "$ bn", "$ billion")),
    (("", "thousand", "money"), ("thousand", "thousands")),
    (("INR", "per_share", "money"), ("rs per share", "rs. per share", "inr per share", "₹ per share",
                                     "rs/share", "rs./share", "inr/share", "₹/share")),
)
_UNIT_TABLE = {k: val for val, keys in _UNIT_GROUPS for k in keys}
_MONTH_FULL = {"jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3, "apr": 4, "april": 4,
               "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7, "aug": 8, "august": 8,
               "sep": 9, "sept": 9, "september": 9, "oct": 10, "october": 10, "nov": 11, "november": 11,
               "dec": 12, "december": 12}
_P_FISCAL = re.compile(r"(?:(q[1-4]|h[12]|3m|6m|9m|12m|15m)\s*)?(fy|cy)\s*'?\s*(\d{2}|\d{4})(?:\s*-\s*(\d{2}|\d{4}))?")
_P_YEAR = re.compile(r"(19|20)\d{2}")
_P_MDY = re.compile(r"([a-z]+)\s+(\d{1,2}),?\s+(\d{2}|\d{4})")
_P_DMY = re.compile(r"(\d{1,2})[\s\-]+([a-z]+)[\s\-]+(\d{2}|\d{4})")
_P_MY = re.compile(r"([a-z]+)[\s\-]+(\d{2}|\d{4})")


def _full_year(s):
    y = int(s)
    return 2000 + y if y < 100 else y


def _period_proof(p):
    """Full-match period parser -> (type, start, end), or None when anything needs guessing."""
    t = _norm_text(p).replace("’", "'")
    if not t:
        return None
    if m := _P_FISCAL.fullmatch(t):
        y1 = _full_year(m[3])
        if m[4]:
            y2 = _full_year(m[4]) if len(m[4]) == 4 else (y1 // 100) * 100 + int(m[4])
            if y2 != y1 + 1:
                return None
            y1 = y2
        tag = f"{m[2]}{y1}"
        return (m[1] or m[2], tag, tag)
    if _P_YEAR.fullmatch(t):
        return ("year", t, t)
    if (m := _P_MDY.fullmatch(t)) and m[1] in _MONTH_FULL:
        try:
            d = datetime.date(_full_year(m[3]), _MONTH_FULL[m[1]], int(m[2])).isoformat()
            return ("date", d, d)
        except ValueError:
            return None
    if (m := _P_DMY.fullmatch(t)) and m[2] in _MONTH_FULL:
        try:
            d = datetime.date(_full_year(m[3]), _MONTH_FULL[m[2]], int(m[1])).isoformat()
            return ("date", d, d)
        except ValueError:
            return None
    if (m := _P_MY.fullmatch(t)) and m[1] in _MONTH_FULL:
        ym = f"{_full_year(m[2]):04d}-{_MONTH_FULL[m[1]]:02d}"
        return ("month", ym, ym)
    return None


def _unit_proof(r):
    """Explicit table lookup -> (currency, scale, kind), or None."""
    u = _UNIT_TABLE.get(_norm_text(r.get("5")))
    c = _CUR_TABLE.get(_norm_text(r.get("6")))
    if u is None or c is None:
        return None
    u_cur, scale, kind = u
    if u_cur and c and u_cur != c:
        return None
    cur = u_cur or c
    if kind == "money" and not cur or kind != "money" and cur:
        return None
    return (cur, scale, kind)


def _currency(c):
    return _CUR_TABLE.get(_norm_text(c), _norm_text(c))


def _facts(r):
    cell = r.get("4", "")
    value = tuple(float(x.replace(",", "")) for x in NUM.findall(cell))
    sign = bool(NEGATIVE.search(cell))
    label = " ".join(r.get(k, "") for k in ("3", "9", "10"))
    words = frozenset(re.findall(r"[a-z]{2,}", A_PERIOD.sub(" ", label.lower()))) - {"fy", "cy", "the", "of", "in"}
    per = r.get("7", "")
    per = period(per) or re.sub(r"\W+", "", per.lower())
    unit = r.get("5", "")
    unit = unit_of(unit) or re.sub(r"\W+", "", unit.lower())
    return value, sign, words, per, unit, r.get("8", "").lower(), _proof(r), _currency(r.get("6", ""))


def _proof(r):
    """Whitelist proof for agreed=yes: only when nothing needs interpretation, else None."""
    if r.get("12", "printed") != "printed":
        return None
    if any(_NOT_ACTUAL.search(str(v)) for k, v in r.items() if k not in ("1", "_src")):
        return None
    labels = tuple(_norm_text(r.get(k)) for k in ("3", "9", "10", "11"))
    if not labels[0]:
        return None
    up = _unit_proof(r)
    per = _period_proof(r.get("7"))
    if up is None or per is None:
        return None
    raw = unicodedata.normalize("NFKC", str(r.get("4") or "")).strip()
    if up[1] == "%" and raw.endswith("%"):
        raw = raw[:-1]
    m = _STRICT_NUM.fullmatch(raw)
    if not m:
        return None
    mag = Decimal(raw.strip("()-−").replace(",", ""))
    neg = bool(m[1] or m[2])
    return (neg, mag, labels, up, per, _norm_text(r.get("8")))


def _differs(p, g):
    """What Paddle read otherwise than the row that is served, for cell 13."""
    uk = lambda x: _UNIT_TABLE[_norm_text(x)][1] if _norm_text(x) in _UNIT_TABLE else _norm_text(x)
    said = (("3", "name", _norm_text), ("7", "period", lambda x: _period_proof(x) or _norm_text(x)), ("5", "unit", uk))
    return ", ".join(f"{n} '{p[k]}'" for k, n, key in said if p.get(k) and key(p[k]) != key(g.get(k, "")))


# words that name no measure: Paddle's chart and serial-column headings ('Value', 'Series 1', 'up by', 'Red')
NO_NAME = frozenset("value values amount series up down by in rs inr cr crore crores mn million millions red blue green gray grey orange".split())


def _unnamed(r):
    return not set(re.findall(r"[a-z]{2,}", re.sub(r"\([^()]*\)", " ", r.get("3", "").lower()))) - NO_NAME


def _near(a, b):
    both = a & b
    return bool(both) and len(both) * 2 >= min(len(a), len(b))


def _maybe(a, b):
    return not a or not b or a == b


def combine(paddle, gemma, gemma_text="", paddle_blocks=None, company_names=()):
    """-> (rows to serve, paddle chart rows not served). ``paddle`` from ``paddle_page``; ``gemma`` from ``expand`` or None.
    A figure both read is served once with Gemma's labels, period and unit (a cell Gemma left blank is Paddle's); what Paddle
    read otherwise stands in cell 13. Only two different values for one label stay as two rows. Where Gemma did not read the
    page, Paddle's rows are served as they are.

    Cell 15 gets ``read_by`` and ``agreed``. "yes" is a proof mark: both readers state the same value, sign, unit scale,
    currency, period and basis (basis: or neither) and the same label words. "no": the readings differ. Else
    "one reader only"."""
    p_blocks = paddle_blocks if paddle_blocks is not None else []
    s_title = _slide_title(p_blocks, gemma_text, company_names)
    pad = [r for r in paddle if r["_src"] != "text"]
    gem = [dict(r) for r in gemma or [] if r.get("3") != "text" and FIG.search(r.get("4", ""))]
    is_badge = [("_badge" in g or (g.get("3") == "change" and g.get("13") == "measure not proven")) for g in gem]
    for g in gem:
        if "_badge" in g:
            _refine_badge_with_paddle(g, p_blocks)
    pf, gf = [_facts(r) for r in pad], [_facts(r) for r in gem]
    pair, state, why = {}, {}, {}          # gemma index -> paddle index; agreed per pair; note
    nameless = [_unnamed(r) for r in pad]

    def match(test, agreed, note=""):
        for j, g in enumerate(gf):
            if j in pair:
                continue
            for i, p in enumerate(pf):
                if i not in pair.values() and test(i, p, g):
                    pair[j], state[j], why[j] = i, agreed, note
                    break

    same = lambda p, g: p[0] == g[0] and p[1] == g[1]
    fits = lambda p, g: all(_maybe(p[k], g[k]) for k in (3, 4, 5, 7))      # no stated fact differs
    match(lambda i, p, g: p[6] is not None and p[6] == g[6], "yes")
    match(lambda i, p, g: same(p, g) and _near(p[2], g[2]) and fits(p, g), "one reader only",
          "the other reader has the same figure without its full label")
    match(lambda i, p, g: same(p, g) and nameless[i] and p[0] and fits(p, g), "one reader only")
    match(lambda i, p, g: same(p, g) and _near(p[2], g[2]) and p[3] and g[3] and p[3] != g[3] and _maybe(p[4], g[4]), "no", "period")
    match(lambda i, p, g: not same(p, g) and p[2] == g[2] and p[2] and p[3] and p[3] == g[3] and _maybe(p[4], g[4]) and p[5] == g[5],
          "no", "value")
    match(lambda i, p, g: same(p, g) and p[0] and _maybe(p[3], g[3]) and _maybe(p[4], g[4]), "no", "label or unit")
    match(lambda i, p, g: same(p, g) and p[0] and _near(p[2], g[2]) and _maybe(p[3], g[3]), "no", "label or unit")

    def mark(r, who, agreed, note=""):
        r = {k: v for k, v in r.items() if k not in ("_src", "_badge")}
        if note:
            r["13"] = "; ".join(x for x in (r.get("13"), note) if x)
        r["15"] = "; ".join(x for x in (r.get("15"), f"read_by={who}; agreed={agreed}") if x)
        return r

    by_paddle = {i: j for j, i in pair.items()}
    out, dropped = [], []
    for r in paddle:
        if r["_src"] == "text":
            out.append(mark(r, "paddle", "one reader only"))
    if s_title:
        st_key = _KEY_CLEAN(s_title)
        hit = next((r for r in out if r.get("3") == "text" and _KEY_CLEAN(r.get("4", "")) == st_key), None)
        if hit is not None:
            hit["2"] = "slide_title"
        else:
            pg = next((r.get("1") for r in (*paddle, *(gemma or ())) if r.get("1")), "1")
            out.insert(0, {"1": str(pg), "2": "slide_title", "3": "text", "4": s_title, "12": "printed",
                           "15": "read_by=paddle; agreed=one reader only"})
    for i, r in enumerate(pad):
        j = by_paddle.get(i)
        if j is None:
            if r["_src"] == "chart" and gemma is not None:
                dropped.append(r)
            else:
                out.append(mark(r, "paddle", "one reader only"))
            continue
        g, agreed = gem[j], state[j]
        if agreed == "no" and why[j] == "value":
            out.append(mark(r, "paddle", "no", "unsure: readers differ on value; gemma's reading is the other row"))
            out.append(mark(g, "gemma", "no", "unsure: readers differ on value; paddle's reading is the other row"))
            continue
        filled = {} if is_badge[j] else {k: r[k] for k in ("3", "5", "6", "7", "8") if r.get(k) and (not g.get(k) or k == "3" and _unnamed(g) and not nameless[i])}
        if g.get("5") == "%":
            filled.pop("6", None)
        served = {**g, **filled}
        other = _differs(r, served)
        note = [f"unsure: readers differ on {why[j]}" if agreed == "no" else why[j],
                f"cells {', '.join(filled)} from paddle" if filled else "", f"paddle has {other}" if other else ""]
        out.append(mark(served, "gemma", agreed, "; ".join(x for x in note if x)))
    out += [mark(g, "gemma", "one reader only") for j, g in enumerate(gem) if j not in pair]
    if not any(r["_src"] == "text" for r in paddle):
        out += [mark(r, "gemma", "one reader only") for r in gemma or [] if r.get("3") == "text"]
    else:
        seen_nums = set().union(*(_nums_in(r.get("4", "")) for r in out), set())
        for r in gemma or []:
            if r.get("3") != "text":
                continue
            txt = r.get("4", "").strip()
            if re.fullmatch(r"\d{1,3}", txt):
                continue
            missing = _nums_in(txt) - seen_nums
            if missing:
                out.append(mark(r, "gemma", "one reader only"))
                seen_nums |= missing
    return out, [{k: v for k, v in r.items() if k != "_src"} for r in dropped]
