"""Read an investor deck locally: scripts copy every figure, a small model only labels it.

The figure and text always come from the PDF text layer (or RapidOCR inside pictures).
The model never writes a value. It picks labels, and each label it returns is kept only
when its words are printed on the page. See docs/DECK_READ_TWO_PATHS.md.

    python -m reality_engine.scripts.deck_local_read PDF OUT.json [--url http://127.0.0.1:8099] [--slots 4]
"""
from __future__ import annotations

import argparse
import json
import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pymupdf

MON = (r"\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?"
       r"|Nov(?:ember)?|Dec(?:ember)?)\b")
PERIOD = re.compile(
    rf"(?:[HQ][1-4]|[39]M)[ \-]?FY ?'?\d{{2,4}}|FY ?'?\d{{2,4}}(?: ?[-–] ?(?:FY)?\d{{2,4}})?"
    rf"|(?:\d{{1,2}}(?:st|nd|rd|th)? )?{MON}[ \-,']{{1,2}}(?:\d{{1,2}}, ?)?(?:20)?\d{{2}}(?!\d|[.,]\d)"
    rf"|(?<![\d,.])20[1-4]\d(?: ?[-–] ?(?:20)?\d{{2}})?(?![\d,.]\d|\d)", re.I)
NUM = re.compile(
    r"(?<![A-Za-z0-9.,])(?:[~≈<>]\s?)?(?:(?:₹|Rs\.?|INR|USD|US\$|\$|€)\s?)?[(\-–−+]?\s?\d[\d,]*(?:\.\d+)?\+?"
    r"(?:\s?[-–]\s?\d[\d,]*(?:\.\d+)?)?\)?(?:\s?(?:%|x\b|bps\b|k\b|\+))?")
UNIT = re.compile(
    r"%|\bbps\b|\bx\b|(?:₹|Rs\.?|INR|USD|US\$|\$)\s?(?:in\s)?(?:lakh )?(?:Cr(?:ores?)?|Mn|Bn|Lakhs?|billion|million)\b"
    r"|\b(?:Cr(?:ores?)?|Lakhs?|bn|mn|billion|million|MMTPA|KTPA|MTPA|MMT|TMT|MW|GW|KL|kbd|days|years?|Nos\.?|km|acres?"
    r"|fkm|lakh m³|MMSCMD|kWh|TPD|USD/bbl)\b", re.I)
STD = [  # first match wins; order from specific to general
    ("ebitda_margin", r"ebitda.{0,12}margin|margin.{0,10}ebitda"), ("pat_margin", r"(pat|net profit).{0,12}margin"),
    ("gross_margin", r"gross (profit )?margin"), ("ebitda", r"ebitda|ebidta"), ("eps", r"\beps\b|earnings per share"),
    ("pbt", r"profit before .{0,25}tax|\bpbt\b"), ("ebit", r"\bp?ebit\b|\bpbit\b|segment result"),
    ("pat", r"profit after tax|\bpat\b|net profit|profit for the (period|year)"),
    ("total_income", r"total income"), ("other_income", r"other income"),
    ("export_revenue", r"export (revenue|sales|turnover)"),
    ("order_pipeline", r"order.{0,12}pipeline|pipeline.{0,10}order"), ("order_inflow", r"order (inflow|intake|win)|orders? received"),
    ("order_book", r"order ?book|orders? (in hand|position|backlog)"),
    ("inventory_days", r"inventory (turnover|days|holding)|inventory.{0,3}\(days"), ("receivable_days", r"(receivable|debtor).{0,12}(days|turnover)"),
    ("working_capital_days", r"working capital.{0,12}days"), ("inventory", r"\binventor(y|ies)\b"),
    ("receivables", r"receivables|debtors"), ("payables", r"payables|creditors"), ("working_capital", r"working capital"),
    ("debt_equity", r"debt.{0,6}equity|\bd/e\b"), ("net_debt", r"net debt"), ("gross_debt", r"borrowings?|gross debt|total debt"),
    ("net_worth", r"net ?worth|shareholders.? funds"), ("capital_employed", r"capital employed"),
    ("roce", r"\broce\b|return on (average )?capital employed"), ("roe", r"\broe\b|return on (equity|net worth)"),
    ("dividend_payout", r"payout"), ("dividend", r"dividend"), ("market_cap", r"market cap"),
    ("operating_cash_flow", r"(operating cash|cash.{0,12}operat)"), ("free_cash_flow", r"free cash"),
    ("raw_material_cost", r"(raw )?materials? (cost|consum)"), ("employee_cost", r"employee.{0,10}(cost|expense|benefit)"),
    ("finance_cost", r"finance cost|interest (cost|expense)"), ("depreciation", r"depreciation"),
    ("r_and_d_spend", r"\br ?& ?d\b.{0,14}(spend|expen|invest)"), ("capex", r"capex|capital expenditure"),
    ("project_cost", r"project (cost|investment)"), ("project_progress", r"mechanical completion|physical progress|% complete"),
    ("commissioning_date", r"commission|\bcod\b"), ("market_share", r"market share"), ("market_size", r"market size|addressable"),
    ("utilisation", r"utili[sz]ation"), ("headcount", r"(number of|no\. of)? ?employees|headcount"),
    ("outlets", r"retail outlets|\bros?\b planned|stores"), ("capacity", r"capacity"), ("production", r"\bproduction\b"),
    ("volume", r"\bvolumes?\b|throughput"), ("revenue", r"revenue|turnover|net sales|sales value"),
]
SCALE = re.compile(  # units that a title, row or page heading passes on to its figures
    r"(?:₹|Rs\.?|INR|USD|US\$|\$)\s?(?:in\s)?(?:lakh )?(?:Cr(?:ores?)?|Mn|Bn|Lakhs?|billion|million)\b|(?<=\()\s?(?:₹|INR|%|x|days|MMTPA|KTPA|MMT|TMT|MW)\s?(?=\))"
    r"|^(?:%|x|days|Nos\.?|INR|MMTPA|KTPA|MMT|TMT|MW)$|, (?:%|MMTPA|KTPA|MMT|TMT|MW|days)$", re.I)
MONEY = re.compile(r"cr|mn|bn|lakh|billion|million", re.I)
NO_MONEY = {"headcount", "outlets", "market_share", "project_progress", "utilisation", "debt_equity", "inventory_days",
            "receivable_days", "working_capital_days", "ebitda_margin", "pat_margin", "gross_margin", "roe", "roce"}
CATS = ["F1", "F2", "F3", "F4", "F5", "B1", "B2", "B3", "B4", "B5"]
STD_CAT = {"F1": "revenue ebitda pat pbt ebit total_income other_income export_revenue", "F2": "ebitda_margin pat_margin gross_margin raw_material_cost employee_cost finance_cost depreciation r_and_d_spend",
           "F3": "inventory inventory_days receivables receivable_days payables working_capital working_capital_days debt_equity net_debt gross_debt operating_cash_flow free_cash_flow",
           "F5": "eps roe roce net_worth capital_employed dividend dividend_payout market_cap",
           "B1": "capex project_cost project_progress commissioning_date utilisation capacity production", "B2": "order_book order_inflow order_pipeline",
           "B3": "market_share outlets export_revenue", "B4": "market_size", "B5": "headcount"}
CAT_OF = {s: c for c, v in STD_CAT.items() for s in v.split()}


def std_metric(label: str) -> str | None:
    t = label.lower()
    return next((n for n, rx in STD if re.search(rx, t)), None)


def std_period(text: str) -> str | None:
    """Standard period of one printed period, or None when it is not certain."""
    t = text.strip()
    m = re.fullmatch(r"([HQ][1-4]|[39]M)[ \-]?FY ?'?(\d{2,4})", t, re.I)
    if m:
        return m[1].upper() + "FY" + m[2][-2:]
    m = re.fullmatch(r"FY ?'?(\d{2,4})", t, re.I)
    if m:
        return "FY" + m[1][-2:]
    m = re.fullmatch(rf"(?:(\d{{1,2}})(?:st|nd|rd|th)? )?({MON})[ \-,']{{1,2}}(?:(\d{{1,2}}), ?)?((?:20)?\d{{2}})", t, re.I)
    if m:
        mon = "jan feb mar apr may jun jul aug sep oct nov dec".split().index(m[2][:3].lower()) + 1
        day = m[1] or m[3]
        return f"20{m[4][-2:]}-{mon:02d}" + (f"-{int(day):02d}" if day else "")
    return t if re.fullmatch(r"20\d\d", t) else None


def boxes_of(page) -> list[dict]:
    """Text boxes in reading order: lines of one PDF block with one font size, wrapped lines joined."""
    out = []
    for b in page.get_text("dict")["blocks"]:
        cur = None
        for ln in b.get("lines", []):
            # one line can hold table cells far apart: split it on wide gaps
            parts, last = [], None
            for s in ln["spans"]:
                if not s["text"].strip():
                    continue
                if last and s["bbox"][0] - last["bbox"][2] < 1.2 * s["size"]:
                    last["text"] += ("" if last["text"].endswith(" ") or s["text"].startswith(" ")
                                     or s["bbox"][0] - last["bbox"][2] < 0.12 * s["size"] else " ") + s["text"]
                    last["bbox"] = [min(last["bbox"][0], s["bbox"][0]), min(last["bbox"][1], s["bbox"][1]),
                                    max(last["bbox"][2], s["bbox"][2]), max(last["bbox"][3], s["bbox"][3])]
                    last["size"] = max(last["size"], s["size"])
                else:
                    last = {"text": s["text"], "bbox": list(s["bbox"]), "size": s["size"], "color": s["color"]}
                    parts.append(last)
            for p in parts:
                x0, y0, x1, y1 = p["bbox"]
                if (cur and len(parts) == 1 and abs(cur["size"] - p["size"]) < 0.6 and -0.6 * p["size"] < y0 - cur["bbox"][3] < 0.7 * p["size"]
                        and min(x1, cur["bbox"][2]) > max(x0, cur["bbox"][0])):
                    a, z = cur["text"].strip(), p["text"].strip()
                    split_num = (re.fullmatch(r"\d{1,3}(,\d{2,3})*,\d{0,2}", a) or (re.fullmatch(r"\d+\.\d", a) and len(z) == 1)) and z.isdigit()
                    if split_num:                      # a figure broken over two lines in a narrow chart label
                        cur["text"] = a + z
                    elif re.fullmatch(r"[\d,.%()\- ]+", a) and re.fullmatch(r"[\d,.%()\- ]+", z):
                        cur = None                     # stacked table cells stay apart
                    elif re.match(r"[•➢▪✓❑\-–]\s", z):
                        cur = None                     # next bullet
                    else:
                        cur["text"] = a + " " + z
                    if cur:
                        cur["bbox"] = [min(cur["bbox"][0], x0), cur["bbox"][1], max(cur["bbox"][2], x1), y1]
                        continue
                cur = dict(p)
                out.append(cur)
            if len(parts) > 1:
                cur = None
    for o in out:
        o["text"] = re.sub(r"\s+", " ", o["text"]).strip()
        o["src"] = "pdf"
    return [o for o in out if o["text"]]


def ocr_boxes(page, have: list[dict], engine, done: set) -> list[dict]:
    """Text that exists only inside pictures. A picture repeated on many pages is read once."""
    whole, add = page.rect.width * page.rect.height, []
    clips = []
    if sum(len(h["text"].split()) for h in have) < 20:
        clips = [page.rect]
    else:
        for im in page.get_image_info(xrefs=True):
            r = pymupdf.Rect(im["bbox"]) & page.rect
            if im["xref"] in done or r.is_empty or not 0.004 * whole < r.width * r.height < 0.7 * whole:
                continue
            done.add(im["xref"])
            clips.append(r)
    for c in clips:
        res = engine(page.get_pixmap(matrix=pymupdf.Matrix(2, 2), clip=c).tobytes("png"))
        if res is None or res.boxes is None:
            continue
        for quad, txt, score in zip(res.boxes, res.txts, res.scores):
            xs, ys = [q[0] / 2 + c.x0 for q in quad], [q[1] / 2 + c.y0 for q in quad]
            r = [float(min(xs)), float(min(ys)), float(max(xs)), float(max(ys))]
            area = max((r[2] - r[0]) * (r[3] - r[1]), 1)
            cover = sum(max(0, min(r[2], h["bbox"][2]) - max(r[0], h["bbox"][0])) * max(0, min(r[3], h["bbox"][3]) - max(r[1], h["bbox"][1]))
                        for h in have) / area
            if score > 0.8 and cover < 0.3 and len(txt.strip()) > 1:
                add.append({"text": txt.strip(), "bbox": r, "size": r[3] - r[1], "color": 0, "src": "ocr"})
    return add


def is_figure_only(t: str) -> bool:
    return not re.search(r"[A-Za-z]{2,}", re.sub(r"\b(of|to|vs|from|and)\b", "", PERIOD.sub("", UNIT.sub("", t)))) and bool(re.search(r"\d", t))


GROWTH = re.compile(r"[▲▼]|^\s?[+\-–−]\s?\d[\d.,]*\s?(%|x|bps)|\b(growth|YoY|QoQ|CAGR|up|down|increase|decrease)\b", re.I)


def legend_of(page, labels: list[dict]) -> tuple[dict, list]:
    """Legend colour -> series name, and every coloured shape, from the vector drawing itself."""
    shapes = []
    for d in page.get_drawings():
        if d.get("fill"):
            subs, run = [i[1] for i in d["items"] if i[0] == "re"], []
            for i in d["items"]:                       # several bars drawn as one path of straight lines
                if i[0] == "l":
                    if run and abs(run[-1].x - i[1].x) + abs(run[-1].y - i[1].y) > 0.5:
                        subs.append((min(q.x for q in run), min(q.y for q in run), max(q.x for q in run), max(q.y for q in run)))
                        run = []
                    run += [i[1], i[2]]
            if run:
                subs.append((min(q.x for q in run), min(q.y for q in run), max(q.x for q in run), max(q.y for q in run)))
            subs = subs or [d["rect"]]
            shapes += [(tuple(round(c, 2) for c in d["fill"]), tuple(x)) for x in subs]
    legend = {}
    for col, q in shapes:
        w, h = q[2] - q[0], q[3] - q[1]
        if 2 < w < 18 and 2 < h < 18 and 0.6 < w / h < 1.7:
            near = [o for o in labels if 0 <= o["bbox"][0] - q[2] < 14 and o["bbox"][1] - 3 < (q[1] + q[3]) / 2 < o["bbox"][3] + 3 and len(o["text"]) < 45]
            if near:
                legend.setdefault(col, min(near, key=lambda o: o["bbox"][0])["text"])
    return legend, [(c, q) for c, q in shapes if c in legend and (q[2] - q[0] > 18 or q[3] - q[1] > 18)]


def series_at(legend: dict, bars: list, cx: float, cy: float, y1: float) -> str | None:
    inside = [c for c, q in bars if q[0] <= cx <= q[2] and q[1] - 1 <= cy <= q[3] + 1]
    if inside:
        return legend[inside[-1]]
    under = [(q[1] - y1, c) for c, q in bars if q[0] + 1 < cx < q[2] - 1 and -2 <= q[1] - y1 < 26]
    stack = {c for c, q in bars if q[0] + 1 < cx < q[2] - 1 and q[2] - q[0] < 260}
    if under and len(stack) == 1:
        return legend[min(under)[1]]
    return "total of the bar" if under else None


def items_of(page, boxes: list[dict]) -> list[dict]:
    """Every figure and milestone date with the labels that the layout puts around it."""
    H, W = page.rect.height, page.rect.width
    rects = []
    for d in page.get_drawings():
        r = d["rect"]
        if d.get("fill") and 0.002 * W * H < r.width * r.height < 0.55 * W * H and r.height > 14:
            rects.append(tuple(r))
    labels = [b for b in boxes if re.search(r"[A-Za-z]|\b20\d\d\b", b["text"]) and (not is_figure_only(b["text"]) or PERIOD.fullmatch(b["text"]))]
    legend, bars = legend_of(page, labels) if len(rects) else ({}, [])
    title = max((b for b in boxes if b["bbox"][1] < 0.25 * H), key=lambda b: b["size"], default={"text": ""})
    items = []
    for b in boxes:
        t, (x0, y0, x1, y1) = b["text"], b["bbox"]
        if y0 > 0.93 * H and re.fullmatch(r"\d{1,3}", t):
            b["furniture"] = True
            continue
        spans = [m.span() for m in PERIOD.finditer(t)]
        found = [("num", m.group().strip(), m.start()) for m in NUM.finditer(t)
                 if not any(a < m.end() and m.start() < z for a, z in spans)]
        if not found and len(t.split()) <= 5:
            found = [("date", m.group(), m.start()) for m in PERIOD.finditer(t) if re.search(MON, m.group(), re.I) or re.fullmatch(r"20\d\d.*", m.group())]
            if len(found) != 1:
                found = []
        elif not found and t in ("–", "-", "—"):
            found = [("num", t, 0)]
        if not found:
            continue
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        inside = sorted((r for r in rects if r[0] <= cx <= r[2] and r[1] <= cy <= r[3]), key=lambda r: (r[2] - r[0]) * (r[3] - r[1]))
        tile = next((r for r in inside if (r[3] - r[1]) > 2.2 * b["size"] and (r[2] - r[0]) < 0.6 * W
                     and any(o is not b and r[0] - 2 <= o["bbox"][0] and o["bbox"][2] <= r[2] + 8 and r[1] - 2 <= o["bbox"][1]
                             and o["bbox"][3] <= r[3] + 4 for o in labels)), None)
        mates = [o for o in labels if tile and tile[0] - 2 <= o["bbox"][0] and o["bbox"][2] <= tile[2] + 8 and tile[1] - 2 <= o["bbox"][1] and o["bbox"][3] <= tile[3] + 4]
        row = [o for o in (mates or labels) if o is not b and o["bbox"][1] - 0.9 * o["size"] <= cy <= o["bbox"][3] + 0.9 * o["size"] and o["bbox"][2] <= x0 + 2]
        units = [o["text"] for o in row if SCALE.fullmatch(o["text"])]
        row = [o for o in row if not PERIOD.fullmatch(o["text"]) and not SCALE.fullmatch(o["text"])]
        gap = lambda o: abs(cy - (o["bbox"][1] + o["bbox"][3]) / 2)
        if row:                                        # tight table rows: only labels on the figure's own line compete
            best = min(map(gap, row))
            row = [o for o in row if gap(o) <= best + 0.35 * b["size"]]
        row.sort(key=lambda o: (o["bbox"][2], -gap(o)))
        above = [o for o in labels if o is not b and o["bbox"][3] <= y0 + 3 and min(o["bbox"][2], x1) - max(o["bbox"][0], x0) > 0.3 * min(o["bbox"][2] - o["bbox"][0], x1 - x0)]
        above.sort(key=lambda o: y0 - o["bbox"][3])
        below = [o for o in labels if o is not b and o["bbox"][1] >= y1 - 3 and o["bbox"][0] - 6 <= cx <= o["bbox"][2] + 6]
        below.sort(key=lambda o: o["bbox"][1])
        axis = [o for o in labels if PERIOD.fullmatch(o["text"]) and o["bbox"][1] >= y1 - 3 and abs((o["bbox"][0] + o["bbox"][2]) / 2 - cx) < 0.06 * W]
        axis.sort(key=lambda o: (round((o["bbox"][1] - y1) / 40), abs((o["bbox"][0] + o["bbox"][2]) / 2 - cx)))
        axis = axis[:1]
        panel = None
        for r in inside:
            tops = [o for o in labels if o is not b and r[0] - 2 <= o["bbox"][0] and o["bbox"][2] <= r[2] + 8 and r[1] - 2 <= o["bbox"][1] and o["bbox"][3] <= r[3] + 4]
            if tops:
                panel = max(tops, key=lambda o: o["size"])
                break
        if tile and tile[3] - tile[1] > 0.4 * H:       # a large card holds several charts: the title over this one wins
            over = [o for o in mates if o["bbox"][3] <= y0 + 3 and o["size"] > b["size"] + 0.8 and not PERIOD.search(o["text"])]
            if over:
                low = max(o["bbox"][1] for o in over if o["size"] >= max(x["size"] for x in over) - 0.5)
                panel = min((o for o in over if abs(o["bbox"][1] - low) < 6), key=lambda o: abs((o["bbox"][0] + o["bbox"][2]) / 2 - cx))
        head = next((o for o in above if o["size"] > b["size"] + 0.8 or re.search(r"\(.*(Cr|%|₹|INR|USD).*\)", o["text"])), None)
        sect = [o for o in mates if o is not b and o["bbox"][3] <= y0 + 4 and not PERIOD.fullmatch(o["text"]) and (std_metric(o["text"]) or SCALE.search(o["text"])) and len(o["text"]) < 70]
        sect = max(sect, key=lambda o: o["bbox"][3])["text"] if sect else None
        if not sect:                                   # title bar: a filled strip above the figure with one text in it
            strips = [(q, o) for q in rects if q[3] - q[1] < 0.12 * H and q[0] <= cx <= q[2] and q[3] <= y0 + 2 and q[1] > 0.12 * H
                      for o in labels if o is not b and q[0] - 2 <= o["bbox"][0] <= q[2] and q[1] - 2 <= o["bbox"][1] and o["bbox"][3] <= q[3] + 3]
            if strips:
                bar = max(strips, key=lambda z: z[0][3])[0]
                sect = " ".join(dict.fromkeys(o["text"] for q, o in strips if q == bar))[:90]
        # a period counts only when it is the whole label: a column head above or an axis label below, in the same tile
        heads = [o for o in above + axis if PERIOD.fullmatch(o["text"]) and (not tile or o in mates)]
        heads.sort(key=lambda o: (y0 - o["bbox"][3]) if o["bbox"][3] <= y0 + 3 else (o["bbox"][1] - y1))
        peri = ([b] if spans else []) + heads[:1]
        # otherwise the nearest heading above it in the tile that names a period
        pers = [o["text"] for o in sorted((o for o in mates if o is not b and o["bbox"][3] <= y0 + 4 and re.search(r"FY|[HQ][1-4]", o["text"]) and PERIOD.search(o["text"])
                                           and not NUM.search(UNIT.sub("", PERIOD.sub("", o["text"])))), key=lambda o: -o["bbox"][3])][:1]
        right = [o for o in (mates or []) if o is not b and o["bbox"][1] - 4 <= cy <= o["bbox"][3] + 4 and 0 <= o["bbox"][0] - x1 < 0.12 * W and not is_figure_only(o["text"])]
        if is_figure_only(t) and not row and right:
            row = right[:1]
        for kind, v, pos in found:
            it = {"kind": kind, "v": v, "box": t if len(t) > len(v) + 1 else None, "row": row[-1]["text"] if row else None,
                  "near": row[-2]["text"] if len(row) > 1 else None, "col": above[0]["text"] if above else None,
                  "below": below[0]["text"] if below and below[0]["bbox"][1] - y1 < 0.45 * H else None,
                  "panel": (panel or head or {}).get("text"), "bbox": [round(q, 1) for q in b["bbox"]], "src": b["src"], "title": title["text"],
                  "sect": sect, "series": series_at(legend, bars, cx, cy, y1),
                  "tile": " / ".join(o["text"] for o in mates if o is not b)[:200] or None}
            it["period_hint"] = None
            it["grid"] = bool(kind == "num" and is_figure_only(t) and row and heads)
            said = re.search(r"\b(first|second|third|fourth)[- ]quarter", t, re.I) if kind == "num" and not spans else None
            if said:                                   # the sentence names its own quarter: a wrong column head must not win
                q = "first second third fourth".split().index(said.group(1).lower()) + 1
                it["period_hint"] = next((m.group() for m in PERIOD.finditer(title["text"]) if f"Q{q}" in m.group()), None)
            elif peri and kind == "num":
                ms = list(PERIOD.finditer(peri[0]["text"]))
                it["period_hint"] = (min(ms, key=lambda m: (m.start() < pos, abs(m.start() - pos))) if peri[0] is b else ms[0]).group()
            if kind == "num" and not peri and not said:
                for o in pers + [it["col"], it["row"], sect, it["panel"], title["text"]]:
                    ps = [m.group() for m in PERIOD.finditer(o or "")]
                    if len(ps) == 2 and re.search(r"\bvs\b|over|from", o):
                        if len(found) == 2 and re.search(r"\bvs\b", t):
                            it["period_hint"] = ps[[f[2] for f in found].index(pos)]
                        elif GROWTH.search(t):
                            it["period_hint"] = " vs ".join(ps)
                        break
                    if ps and len({std_period(x) for x in ps} - {None}) >= 1:
                        # "Quarter ended 30 September 2026 (Q2 FY27)" names one period twice: keep the last, shorter name
                        if len(found) == 2 and re.search(r"\bvs\b", t) and [f[2] for f in found].index(pos) == 1:
                            break                      # the comparison period is not printed
                        if len(ps) == 1 or re.search(re.escape(ps[-1]) + r"\)", o):
                            it["period_hint"] = ps[-1]
                        break
            um = UNIT.search(v) or UNIT.match(t[pos + len(v):].lstrip()) if kind == "num" else None
            um = um or (re.search(r"(?<=" + re.escape(v[-1:]) + r")\s*(years?|months?|days?)\b", t[pos:pos + len(v) + 9], re.I) if kind == "num" else None)
            it["unit"] = um.group().strip() if um else None
            words_in = len(re.findall(r"[A-Za-z]{3,}", PERIOD.sub("", UNIT.sub("", t))))
            if kind == "num" and not um and words_in < 2:
                for o in units[-1:] + [it["row"], sect, it["col"], it["panel"], head and head["text"]]:
                    u = SCALE.search(o or "")
                    if u and len({x.strip().lower() for x in SCALE.findall(o)}) > 1:
                        continue                       # two scales in one title settle nothing
                    if u and std_metric(it["row"] or sect or it["panel"] or "") in NO_MONEY and MONEY.search(u.group()):
                        continue
                    if u:
                        it["unit"] = u.group().strip(", ")
                        break
            it["dir"] = "up" if "▲" in t else "down" if "▼" in t else None
            items.append(it)
        b["has"] = len(found)
    return items


CODES = "Codes: F1 revenue and profit growth, F2 margins and costs, F3 debt cash flow working capital, F4 accounting quality and one-offs, F5 returns valuation shareholders, B1 capacity plants projects capex, B2 products customers orders, B3 markets geography share competitors, B4 sector demand policy, B5 strategy management deals people."
NATURE = "nature: actual (happened or is so now), target (company aims for it), expected (forecast or scheduled), design (rated capacity, approved cost), market (industry figure), none (page number, list number, address)."
SYSTEM = """You label figures copied from one page of an Indian company's investor presentation. Each figure comes with lettered pieces of text printed around it. For every item return "i", "m" = letter of the text that says WHAT is measured, "w" = letter of the text that says WHOSE it is (company part, product, project, place) or "-" when none does, "n" = nature, "c" = code. Never choose a period or a unit for "m".
""" + NATURE + "\n" + CODES
LSYS = """You label figures that stand inside sentences of an Indian company's investor presentation. The figure is in [brackets]. For every item return "i", "m" = what that figure measures, 2 to 7 words taken from the sentence or its heading, without the figure itself, "w" = the company part, product, project or place it belongs to, from the text, or "", "n" = nature, "c" = code.
""" + NATURE + "\n" + CODES
TSYS = """You sort statements from one page of an Indian company's investor presentation. For every numbered statement return "i", "cat" and "kind".
cat codes: F1 revenue and profit growth, F2 margins and costs, F3 debt cash flow working capital, F4 accounting quality and one-offs, F5 returns valuation shareholders, B1 capacity plants projects capex, B2 products customers orders, B3 markets geography share competitors, B4 sector demand policy, B5 strategy management deals people.
kind: fact (something that happened or is so), reason (says why something changed), plan (target, guidance, future step), risk, definition (footnote, formula, abbreviation), junk (disclaimer, contact, logo, page header)."""


def ask(url: str, system: str, user: str, schema: dict, n: int, stats: list) -> list[dict]:
    from reality_engine.reader_input_guard import NO_TEXT_STATE, check_text_input

    payload = user.rsplit("\nItems:\n", 1)[-1].rsplit("\nStatements:\n", 1)[-1]
    if not check_text_input(payload)[0]:
        stats.append({"skip": NO_TEXT_STATE, "items": n})
        return []
    body = {"messages": [{"role": "system", "content": system}, {"role": "user", "content": user}], "temperature": 0,
            "max_tokens": 90 * n + 100, "chat_template_kwargs": {"enable_thinking": False},
            "response_format": {"type": "json_schema", "json_schema": {"name": "r", "schema": schema}}}
    t = time.perf_counter()
    req = urllib.request.Request(url + "/v1/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"})
    try:
        d = json.load(urllib.request.urlopen(req, timeout=180))
        rows = json.loads(d["choices"][0]["message"]["content"])
        use = d["usage"]
        stats.append({"s": round(time.perf_counter() - t, 2), "in": use["prompt_tokens"], "out": use["completion_tokens"], "items": n, "back": len(rows)})
        return rows
    except Exception as e:  # a failed label call leaves script labels in place, never drops a figure
        stats.append({"s": round(time.perf_counter() - t, 2), "error": repr(e)[:200], "items": n})
        return []


def arr(props: dict, n: int) -> dict:
    return {"type": "array", "minItems": n, "maxItems": n, "items": {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}}


def on_page(label: str, words: set[str]) -> bool:
    w = re.findall(r"[a-z0-9&]+", label.lower())
    return bool(w) and sum(x in words for x in w) / len(w) >= 0.8


AIM = re.compile(r"\b(target|aim|guid|plan(?:ned|s)?|expected|proposed|by FY|onwards|to be|envisag|aspir|vision|pipeline)", re.I)


def settle(it: dict) -> None:
    """Label a figure without the model when the layout alone is clear."""
    own = it["box"] and len(re.findall(r"[A-Za-z]{3,}", PERIOD.sub("", UNIT.sub("", it["box"])))) > 1
    it["own"] = bool(own)
    lab = next((c for c in (it["row"], it["sect"], it["panel"], it["col"]) if c and len(c) < 70 and std_metric(c)), None)
    around = " ".join(str(it[k] or "") for k in ("box", "row", "col", "sect", "tile"))
    if not own and lab and it["period_hint"] and it["kind"] == "num" and not AIM.search(around):
        col = it["col"] or ""
        it["ai"] = {"metric": lab, "nature": "actual", "who": col if col not in (lab, it["title"]) and not PERIOD.search(col) and not std_metric(col) and not SCALE.search(col) and len(col) < 40 else ""}
        it["settled"] = True


def label_page(url: str, no: int, items: list[dict], texts: list[dict], stats: list, pool) -> None:
    from reality_engine.reader_input_guard import NO_TEXT_STATE, check_text_input

    S = {"type": "string", "maxLength": 90}
    jobs = []
    title = items[0]["title"] if items else ""
    for it in items:
        settle(it)
    items = [it for it in items if not it.get("settled")]
    nat = {"enum": ["actual", "target", "expected", "design", "market", "none"]}
    plain, sentence = [it for it in items if not it["own"]], [it for it in items if it["own"]]
    for k in range(0, len(plain), 16):
        part, lines, raw_items = plain[k:k + 16], [], []
        for i, it in enumerate(part, 1):
            opts = list(dict.fromkeys(c for c in (it["row"], it["near"], it["col"], it["sect"], it["panel"], it["below"], it["tile"], it["title"]) if c and not is_figure_only(c)))[:7]
            it["opts"] = dict(zip("abcdefg", opts))
            raw_items.append(f"{it['box'] or it['v']} " + " ".join(it["opts"].values()))
            lines.append(f"{i}. {it['box'] or it['v']} -> " + "; ".join(f"{a}) {c[:80]}" for a, c in it["opts"].items()))
        if not any(check_text_input(x)[0] for x in raw_items):
            stats.append({"skip": NO_TEXT_STATE, "items": len(part)})
            continue
        sch = arr({"i": {"type": "integer"}, "m": {"enum": list("abcdefg")}, "w": {"enum": list("abcdefg-")}, "n": nat, "c": {"enum": CATS}}, len(part))
        jobs.append((part, pool.submit(ask, url, SYSTEM, f"Page title: {title}\nItems:\n" + "\n".join(lines), sch, len(part), stats)))
    for k in range(0, len(sentence), 12):
        part, lines = sentence[k:k + 12], []
        if not any(check_text_input(it.get("box"))[0] for it in part):
            stats.append({"skip": NO_TEXT_STATE, "items": len(part)})
            continue
        for i, it in enumerate(part, 1):
            at = it["box"].find(it["v"])
            lines.append(f"{i}. {it['box'][max(0, at - 120):at]}[{it['v']}]{it['box'][at + len(it['v']):at + 120]}" + (f" (heading: {(it['row'] or it['panel'] or it['col'] or '')[:80]})"))
        sch = arr({"i": {"type": "integer"}, "m": S, "w": {"type": "string", "maxLength": 50}, "n": nat, "c": {"enum": CATS}}, len(part))
        jobs.append((part, pool.submit(ask, url, LSYS, f"Page title: {title}\nItems:\n" + "\n".join(lines), sch, len(part), stats)))
    for k in range(0, len(texts), 14):
        part = texts[k:k + 14]
        if not any(check_text_input(t.get("text", "")[:260])[0] for t in part):
            stats.append({"skip": NO_TEXT_STATE, "items": len(part)})
            continue
        user = f"Page title: {title}\n\nStatements:\n" + "\n".join(f"{i}. {t['text'][:260]}" for i, t in enumerate(part, 1))
        sch = arr({"i": {"type": "integer"}, "cat": {"enum": CATS}, "kind": {"enum": ["fact", "reason", "plan", "risk", "definition", "junk"]}}, len(part))
        jobs.append((part, pool.submit(ask, url, TSYS, user, sch, len(part), stats)))
    for part, f in jobs:
        for r in f.result():
            if 1 <= r.get("i", 0) <= len(part):
                it = part[r["i"] - 1]
                if "m" in r:
                    o = it.get("opts")
                    r = {"metric": (o.get(r["m"], "") if o else r["m"]), "who": (o.get(r["w"], "") if o else r["w"]), "nature": r["n"], "cat": r["c"]}
                it["ai"] = r


def read(pdf: str, url: str | None, slots: int, ocr: bool = True) -> dict:
    t0 = time.perf_counter()
    engine = None
    if ocr:
        from rapidocr import RapidOCR
        engine = RapidOCR(params={"Global.log_level": "error"})
    doc, pages, stats, done = pymupdf.open(pdf), [], [], set()
    times = {"load_ocr_s": round(time.perf_counter() - t0, 2)}
    t = time.perf_counter()
    for no, page in enumerate(doc, 1):
        bx = boxes_of(page)
        if engine and page.get_images():
            bx += ocr_boxes(page, bx, engine, done)
        pages.append((no, page, bx))
    times["text_and_ocr_s"] = round(time.perf_counter() - t, 2)
    seen: dict[str, int] = {}
    for _, _, bx in pages:
        for x in {b["text"] for b in bx}:
            seen[x] = seen.get(x, 0) + 1
    t = time.perf_counter()
    work = []
    for no, page, bx in pages:
        for b in bx:
            if seen[b["text"]] >= max(3, 0.4 * len(pages)):
                b["furniture"] = True
        live = [b for b in bx if not b.get("furniture")]
        its = items_of(page, live)
        txt = [b for b in live if len(re.findall(r"[A-Za-z]{2,}", b["text"])) >= 3]
        full = " ".join(b["text"] for b in bx)
        work.append((no, its, txt, bx, full))
    times["layout_s"] = round(time.perf_counter() - t, 2)
    t = time.perf_counter()
    if url:
        with ThreadPoolExecutor(slots) as calls, ThreadPoolExecutor(slots) as per_page:
            list(per_page.map(lambda w: label_page(url, w[0], w[1], w[2], stats, calls), work))
    times["model_s"] = round(time.perf_counter() - t, 2)
    rows = []
    for no, its, txt, bx, full in work:
        words = set(re.findall(r"[a-z0-9&]+", full.lower()))
        basis = {w.lower() for w in re.findall(r"\b(standalone|consolidated)\b", full, re.I)}
        basis = basis.pop() if len(basis) == 1 else None
        all_unit = next((SCALE.search(b["text"]).group() for b in bx if re.search(r"all (numbers|figures|amounts)", b["text"], re.I) and SCALE.search(b["text"])), None)
        pg_unit = next((SCALE.search(b["text"]).group() for b in bx if re.search(r"unless|all (numbers|figures|amounts)|\bin (₹|rs|inr)", b["text"], re.I) and SCALE.search(b["text"])), None)
        for it in its:
            ai = it.pop("ai", {})
            by = {}
            metric = ai.get("metric", "").strip()
            if metric and on_page(metric, words) and not PERIOD.fullmatch(metric) and not is_figure_only(metric) and it["v"] not in metric:
                by["metric"] = "script" if it.get("settled") else "model"
            else:
                cands = [c for c in (it["col"] if it["kind"] == "date" else None, it["box"] if len(re.findall("[A-Za-z]{3,}", it["box"] or "")) > 1 else None, it["row"], it["sect"], it["panel"], it["col"], it["below"], it["title"]) if c and not PERIOD.fullmatch(c) and not is_figure_only(c)]
                metric, by["metric"] = next((c for c in cands if std_metric(c) and c != it["title"]), cands[0] if cands else ""), "script"
            per = it["period_hint"]
            by["per"] = "script"
            m = PERIOD.search(ai.get("period", ""))
            if m and m.group().lower().replace(" ", "") in full.lower().replace(" ", ""):
                if not per:
                    per, by["per"] = m.group(), "model"
                elif std_period(m.group()) != std_period(per):
                    by["per_conflict"] = m.group()
            who = ai.get("who", "").strip()
            who = who if who and on_page(who, words) else None
            if not who and it["row"] and it["row"] != metric and len(it["row"]) < 60 and not std_metric(it["row"]):
                who, by["who"] = it["row"], "script"
            if it["series"] and std_metric(it["series"]):   # "Turnover and PBT" chart: the legend says which one
                metric, by["metric"] = it["series"], "script"
            elif it["series"] and it["sect"] and by["metric"] == "script":
                metric = it["sect"]
            if not who and it["series"] and it["panel"] and it["panel"] not in (metric, it["title"], it["sect"]) and len(it["panel"]) < 30:
                who, by["who"] = it["panel"], "script"
            std = std_metric(metric) if metric != it["title"] and len(metric) < 90 else None
            grow = it["kind"] == "num" and bool(GROWTH.search((it["box"] or it["v"]) if not it.get("own") else it["v"] + (it["box"] or "")[(it["box"] or "").find(it["v"]) + len(it["v"]):][:12])) and "%" in (it["unit"] or "") + it["v"]
            if grow and std:
                std += "_growth"
            unit = it["unit"] or (pg_unit if std and std not in NO_MONEY | {"eps", "roce_growth"} and not grow and not UNIT.search(it["v"]) else None)
            if ai.get("nature") == "none" and is_figure_only(it["box"] or it["v"]) is False and not it["unit"] and not std:
                kind = "junk"
            else:
                kind = it["kind"]
            if not unit and all_unit and it["kind"] == "num" and not it.get("own") and std not in NO_MONEY and not grow:
                unit = all_unit
            rows.append({k: v for k, v in {
                "p": no, "k": kind, "where": it["panel"] or it["title"], "metric": metric[:200], "v": it["v"], "unit": unit,
                "series": it["series"], "per": per if it["kind"] == "num" else it["v"], "who": who, "note": it["box"], "more": it["row"] if it["row"] != metric else None,
                "cat": CAT_OF.get((std or "").replace("_growth", "")) or ai.get("cat"), "std": std, "pstd": "|".join(filter(None, map(std_period, (per or "").split(" vs ")))) if it["kind"] == "num" else std_period(it["v"]),
                "basis": basis, "nature": ai.get("nature") if ai.get("nature") != "none" else None, "dir": it["dir"],
                "how": "grid" if it["grid"] and metric == it["row"] else "series" if it["series"] and metric in (it["series"], it["sect"]) else None,
                "src_text": it["src"], "by": by, "bbox": it["bbox"]}.items() if v})
        for b in txt:
            ai = b.pop("ai", {})
            rows.append({k: v for k, v in {"p": no, "k": "junk" if ai.get("kind") == "junk" else "text", "v": b["text"], "cat": ai.get("cat"),
                                           "say": ai.get("kind"), "basis": basis, "src_text": b["src"], "bbox": [round(q, 1) for q in b["bbox"]]}.items() if v})
        for b in bx:
            if b not in txt and not b.get("has"):
                rows.append({"p": no, "k": "junk" if b.get("furniture") else "label", "v": b["text"], "src_text": b["src"]})
    times["total_s"] = round(time.perf_counter() - t0, 2)
    times["pages"] = len(pages)
    return {"rows": rows, "times": times, "calls": stats}


def main() -> None:
    a = argparse.ArgumentParser()
    a.add_argument("pdf")
    a.add_argument("out")
    a.add_argument("--url")
    a.add_argument("--slots", type=int, default=4)
    a.add_argument("--no-ocr", action="store_true")
    n = a.parse_args()
    d = read(n.pdf, n.url, n.slots, not n.no_ocr)
    Path(n.out).write_text(json.dumps(d, ensure_ascii=False, indent=0), encoding="utf-8")
    calls = d["calls"]
    print(Path(n.pdf).stem, d["times"], "rows", len(d["rows"]), "calls", sum("skip" not in c for c in calls),
          "skipped", sum("skip" in c for c in calls), "errors", sum("error" in c for c in calls),
          "tokens in/out", sum(c.get("in", 0) for c in calls), sum(c.get("out", 0) for c in calls))


if __name__ == "__main__":
    main()
