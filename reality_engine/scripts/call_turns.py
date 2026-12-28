"""Conference-call turns by script (T-263).

A call is text. This module keeps every speaker turn complete and exact, and serves only two
labels, each with proof: speaker/role, and kind (question / answer / opening remarks).
Words-based tags (topic, forward-looking, period, segment) are search aids, never facts.
No model is called here. Old reader (`call_reader.py`) is untouched.

Store: one SQLite file with FTS5 over turns and statements, built incrementally per document
hash (docs/SSD_WRITE_PROTOCOL.md: rows first, FTS/index after, one transaction per document).
"""
from __future__ import annotations

import datetime as _dt
import difflib
import hashlib
import importlib
import json
import os
import re
import sqlite3
import sys
from collections import Counter, defaultdict

try:
    from reality_engine.scripts.audio_colab_check import guard_audio
    from reality_engine.scripts.call_furniture import furniture_ids
    from reality_engine.scripts import call_unsplit
except ImportError:  # run as a plain script
    from audio_colab_check import guard_audio
    from call_furniture import furniture_ids
    import call_unsplit

# ---------------------------------------------------------------------------------------------
# normalisation and small helpers
# ---------------------------------------------------------------------------------------------

def norm_space(s: str) -> str:
    s = str(s or "").replace("\u00ad", "")
    # private-use bullet glyphs from PDF symbol fonts -> space
    s = re.sub(r"[\ue000-\uf8ff]", " ", s)
    s = s.replace("\u2018", "'").replace("\u2019", "'").replace("\u201c", '"').replace("\u201d", '"')
    s = s.replace("\u2013", "-").replace("\u2014", "-").replace("\u2212", "-")
    s = s.replace("\u00a0", " ").replace("\u200b", "").replace("\ufeff", "")
    s = s.replace("\u202d", "").replace("\u202c", "")
    return " ".join(s.split())


HONORIFIC_RE = re.compile(r"(?i)^(mr|ms|mrs|dr|shri|smt|sri|prof|ca|er)(?:\.\s*|\.?\s+)")
HONORIFIC_START = re.compile(r"(?i)^(mr|ms|mrs|dr|shri|smt|sri|prof|ca)(?:\.\s*|\.?\s+)\S")
NAME_TOKEN = re.compile(r"^[A-Z][A-Za-z.'’\-]*$")
FIELD_RE = re.compile(
    r"(?i)^(date\b|dated\b|subject\b|sub\b|ref\.?\b|reference\b|encl\.?\b|cc\b|to\b|from\b|dear\b|"
    r"regards\b|cin\b|din\b|gstin\b|l\d{5}|symbol\b|scrip\b|security\s+code\b|isin\b|phone\b|fax\b|email\b|e-mail\b|"
    r"website\b|www\.|https?://|address\b|registered\s+office\b|corporate\s+office\b|regd\.?\s*office\b|"
    r"note\b|notes\b|disclaimer\b|caution\b|safe\s+harbor\b|highlights\b|page\b|tel\.?\b|tel\s+no\.?\b|"
    r"exchange\b|bse\b|national\s+stock|mumbai\b|bandra\b|dalal\b|floor\b|plot\b|tower\b|"
    r"company\s+secretary\b|listing\b|kind\s+attn\b|attention\b|through\b|pursuant\b|regulation\b|"
    r"analyst\b|analysts\b|management\b|moderator\b|participants?\b|corporate\s+participants?\b|"
    r"speakers?\s+and\s+participants?|q&a\b|question\s+and\s+answer|operator\b|host\b|coordinator\b|"
    r"file\s+name\b|presentation\s+link\b|meeting\s+video\b|meeting\s+audio\b|video\s+link\b|audio\s+link\b|"
    r"recording\s+link\b|webcast(?:\s+link)?\b|transcript\s+link\b|replay\s+link\b|"
    r"event\s+duration\b|call\s+duration\b|duration\b|membership\s+no|mem\.?\s*no|alternate\s+no|investor\s+relations\b|"
    r"key\s+parameters\b|digitally\s+signed|dn:|cn=|title=|pseudonym|serialnumber|pan\b|gst\b|tan\b|"
    r"bcc\b|isd\b)"
)

# words that cannot be a person's name/label token
NON_NAME_STOP = set("""add less note notes total market capitalisation capitalization highlights revenue ebitda pat income
expense expenses assets liabilities cash page date dated subject sub ref reference encl cc dear regards cin symbol
scrip code isin phone fax email website web address registered corporate office limited ltd company corporation inc call
conference earnings transcript results quarter quarterly annual disclaimer safe harbor harbour kind attn attention
overview summary outlook guidance strategy business financial performance update speaker speakers participants
management analyst analysts moderator operator host agenda contents index membership mem tel telephone event duration
investor relations listing department alternate key parameters street fort road marg nagar sector floor building
complex campus village taluk district state india mumbai delhi pune chennai bengaluru bangalore hyderabad kolkata
exchange national stock read answer question important please yes no so now well okay thanks thank hi hello since as
if when while however therefore hence also moreover further firstly secondly finally overall in on at by for from to
with without and or but the this that these those we our you your they their it its he his she her i my me us there
here what how why when where which who whom whose can could will would shall should may might must do does did have
has had is are was were be been being not good morning afternoon evening welcome ladies gentlemen sir madam let like
just also even still yet only very much more most some any all each every other another such same own said says say
told asked according based given regarding concerning pursuant further furtherance hereby thereof therein herein
whereas provided unless until because although though whether either neither nor both few many several various
multiple certain certainl clearly obviously simply actually basically generally typically usually often sometimes
always never ever already almost nearly quite rather too enough indeed perhaps maybe probably possibly certainly
absolutely exactly right correct true false agreed sure fine great excellent wonderful fantastic perfect nice
""".split())

# slide / section heading words that are never a person's name (repair 6: ACTIVE slide heading label).
# Deliberately excludes designation/org words such as "financial" that appear in participant name lines.
SLIDE_WORDS = set("""innovations innovation sustainability certifications certification initiatives initiative
highlights overview outlook strategy roadmap awards recognition esg csr excellence
source sources annexure annexures appendix productivity agenda""".split())
# Common non-person slide headings that can look like a one-word name on a
# bold slide page ("Clients", "Events"). Only reject them as single-word names.
SECTION_HEADING_WORDS = set("""clients events products services customers partners solutions offerings
segments geographies locations people achievements milestones updates announcements publications media
contacts notes risks opportunities challenges business operations financials margins revenues profits
employees team leadership board governance""".split())

ORDINAL_STOP = set("first second third fourth fifth sixth seventh eighth ninth tenth last next final".split())

# Common-word heading tokens seen as bogus speakers in the full store
# (speakers_all.json: consumption/infrastructure/turnover/profitability/subsidy/
# interest/forex/operational focus occur in 1-5 calls each, never as people).
# A token here is supporting evidence only: a label is demoted to a heading in
# speech only with the structural proof in parse_document (no participant,
# introduction, address or dialogue evidence, inside a proven speaker's prose).
HEADING_TOKENS = set("""consumption infrastructure turnover profitability subsidy interest forex operational focus
revenue ebitda outlook guidance segment segments business operations margin margins volumes volume demand growth
capex debt cash tax costs pricing exports imports domestic global market industry sector quarterly annual
performance summary overview highlights strategy roadmap initiatives innovation innovations sustainability
excellence productivity agenda annexure appendix source sources notes note results update
agri schemes disbursements collections beverages buy hold sell accumulate reduce""".split())

FUNC_WORDS = set("the of and to in we is that for on our a you i it this have are be as with so will".split())

LABEL_WORDS = {
    "moderator", "moderators", "operator", "host", "coordinator", "management", "analyst", "analysts",
    "admin", "administrator", "company representative", "company", "investor relations", "ir",
    "conference call host", "conference coordinator", "event manager", "participant", "speaker",
    "investor", "questioner", "caller", "audience", "moderator operator", "host moderator",
    "management representative", "management team", "senior management",
}
MODERATOR_WORDS = {"moderator", "moderators", "operator", "host", "coordinator", "conference call host",
                   "conference coordinator", "event manager", "host moderator", "moderator operator"}
MGMT_WORDS = {"management", "company management", "management team", "management representative",
              "management side", "senior management", "company representative"}
UNKNOWN_WORDS = {"participant", "speaker", "investor", "questioner", "caller", "audience"}
# generic voice labels (no person): kept verbatim as printed, never matched to a participant
GENERIC_VOICES = {"male speaker", "female speaker", "male participant", "female participant",
                  "unidentified speaker", "bt"}


def _is_generic_voice(name: str) -> bool:
    return norm_space(name).strip(" .:").lower() in GENERIC_VOICES


_TIME_IN_LABEL_RE = re.compile(
    r"\[\s*\d{1,2}\s*:\s*\d{2}(?:\s*:\s*\d{2})?\s*\]|"
    r"\(\s*\d{1,2}(?::\d{2}){1,3}\s*[-–—]\s*\d{1,2}(?::\d{2}){1,3}\s*\)|"
    r"\s\d{1,2}(?::\d{2}){1,3}\s*[-–—]\s*\d{1,2}(?::\d{2}){1,3}\b|"
    r"\s\d{1,2}:\d{2}(?::\d{2})?\s*:?\s*$")


def _strip_time_from_label(lab: str) -> str:
    """Printed name without its timing tag/range (never moves the time into speech)."""
    s = norm_space(lab)
    s = re.sub(r"^\s*\[\s*\d{1,2}(?:\s*:\s*\d{2}){1,2}\s*\]\s*", "", s)
    s = re.sub(r"\s*\[\s*\d{1,2}(?:\s*:\s*\d{2}){1,2}\s*\]\s*(?::\s*)?$", "", s)
    s = re.sub(r"\s*\(?\s*\d{1,2}(?::\d{2}){1,3}\s*[-–—]\s*\d{1,2}(?::\d{2}){1,3}\s*\)?"
               r"(?:\s*\([^)]*\))?\s*(?::\s*)?$", "", s)
    s = re.sub(r"\s+\d{1,2}:\d{2}(?::\d{2})?\s*(?::\s*)?$", "", s)
    return s.strip(" :-–—")

DESIGNATION_WORDS = set("""managing director chief executive officer executive director director cfo ceo coo cto
chairman chairperson vice chairman vice-chairman whole time wholetime independent non-executive non executive
president vice president senior deputy general manager general manager head group company secretary compliance
officer founder promoter promoter-director promoter director joint managing joint co founder co-founder
advisor adviser consultant representative partner ir investor relations finance financial commercial business
operations operation strategy products services marketing sales retail wholesale corporate treasury legal
human resources technology digital banking bank cards merchant affluent credit risk capital markets amc
insurance securities broking research equity equities sales trading analyst associates associate assistant
manager leader lead member team board additional executive""".split())
ORG_WORDS = set("""limited ltd llp inc incorporated corp corporation private pvt public securities capital
trust bank finance financial partners advisors advisors advisor research amc asset management insurance broking
equity equities global india indian international technologies technology services solutions industries
enterprises company group holdings holding investments investment ventures labs laboratories systems
consultants consulting communications media networks motors foods food pharma pharmaåˆ¶è¯ cement energy power
infrastructure realty properties real estate hotels retail logistics ports steel textiles chemicals
engineering engineering works auto autoancillaries telecom consumer products brands resources mining sugar
distilleries breweries healthcare hospitals diagnostics educational education financial""".split())


def _name_key(name: str) -> tuple:
    s = norm_space(name)
    s = HONORIFIC_RE.sub("", s)
    # dotted initials without spaces ("K.DIVI", "P.R.HARI") are separate tokens
    s = re.sub(r"(?<=[A-Za-z])\.(?=[A-Za-z])", " ", s)
    s = re.sub(r"[.'’]", "", s.lower())
    toks = [t for t in re.split(r"[^a-z0-9]+", s) if t]
    return tuple(t[:-2] if len(t) > 4 and t.endswith("ji") else t for t in toks)


def _tok_match(x: str, y: str) -> bool:
    """One name token against another: exact, initial vs full token, or one-letter spelling variant."""
    if x == y:
        return True
    if len(x) == 1 and y.startswith(x):
        return True
    if len(y) == 1 and x.startswith(y):
        return True
    if len(x) >= 5 and len(y) >= 5 and abs(len(x) - len(y)) <= 1:
        # edit distance <= 1 (one substitution, insertion or deletion)
        if len(x) == len(y):
            return sum(1 for p, q in zip(x, y) if p != q) <= 1
        if len(x) > len(y):
            x, y = y, x
        i = j = diff = 0
        while i < len(x) and j < len(y):
            if x[i] == y[j]:
                i += 1; j += 1
            else:
                diff += 1; j += 1
                if diff > 1:
                    return False
        return True
    return False


def _key_match(a: tuple, b: tuple) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    # a shorter mention matches only a prefix or suffix of the longer name (first/last name, never a middle token)
    if len(a) < len(b):
        if b[:len(a)] == a or b[-len(a):] == a:
            return True
    elif len(b) < len(a):
        if a[:len(b)] == b or a[-len(b):] == b:
            return True
    # first + last name with middle names/initials dropped or variant-spelled ("Aditya Malkani"
    # against "Aditya Tarachand Malkani"; initials against full tokens)
    if len(a) >= 2 and len(b) >= 2 and _tok_match(a[0], b[0]) and _tok_match(a[-1], b[-1]):
        short, long_ = (a, b) if len(a) <= len(b) else (b, a)
        it = iter(long_)
        if all(any(_tok_match(t, u) for u in it) for t in short):
            return True
    # PDF text layers that lose spaces ("NIKHILCHOUDHARY-NUVAMA..."): compare compacted first two tokens
    ca, cb = "".join(a), "".join(b)
    if len(ca) >= 5 and len(cb) >= 5:
        if cb.startswith(ca) or cb.endswith(ca) or ca.startswith(cb) or ca.endswith(cb):
            return True
    return False


def _keys_match(a: tuple, keys) -> bool:
    return any(_key_match(a, k) for k in keys if k)


# ---------------------------------------------------------------------------------------------
# PDF line extraction with geometry, reading order and strikethrough
# ---------------------------------------------------------------------------------------------

_BIDI_MARKS = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def _bidi_fix_dict(page, d, flags):
    """When a page carries bidi override marks (U+202D/U+202C etc.), rebuild its
    spans from rawdict char bboxes so word gaps stay spaces instead of gluing."""
    has_bidi = False
    for b in d.get("blocks", ()):
        if b.get("type") != 0:
            continue
        for ln in b.get("lines", ()):
            for s in ln.get("spans", ()):
                t = s.get("text") or ""
                if any(c in _BIDI_MARKS for c in t):
                    has_bidi = True
                    break
            if has_bidi:
                break
        if has_bidi:
            break
    if not has_bidi:
        return d
    rd = page.get_text("rawdict", flags=flags)
    for b in rd.get("blocks", ()):
        if b.get("type") != 0:
            continue
        for ln in b.get("lines", ()):
            new_spans = []
            for s in ln.get("spans", ()):
                chars = s.get("chars") or []
                size = float(s.get("size") or 10.0)
                gap_thr = size * 0.17
                out = []
                prev_x1 = None
                prev_ws = False
                vis_x0 = vis_y0 = vis_x1 = vis_y1 = None
                for ch in chars:
                    c = ch.get("c") or ""
                    if c in _BIDI_MARKS:
                        continue
                    bx0, by0, bx1, by1 = ch["bbox"]
                    if c.isspace():
                        if not prev_ws and out:
                            out.append(" ")
                        prev_ws = True
                        prev_x1 = None
                        continue
                    if prev_x1 is not None and not prev_ws and (bx0 - prev_x1) > gap_thr:
                        out.append(" ")
                    out.append(c)
                    prev_x1 = bx1
                    prev_ws = False
                    if vis_x0 is None:
                        vis_x0, vis_y0, vis_x1, vis_y1 = bx0, by0, bx1, by1
                    else:
                        if bx0 < vis_x0: vis_x0 = bx0
                        if by0 < vis_y0: vis_y0 = by0
                        if bx1 > vis_x1: vis_x1 = bx1
                        if by1 > vis_y1: vis_y1 = by1
                txt = "".join(out)
                if not txt:
                    continue
                bbox = (vis_x0, vis_y0, vis_x1, vis_y1) if vis_x0 is not None else s["bbox"]
                ns = {k: v for k, v in s.items() if k != "chars"}
                ns["text"] = txt
                ns["bbox"] = bbox
                new_spans.append(ns)
            ln["spans"] = new_spans
    return rd


def _join_spans(spans):
    """Preserve whitespace spans and gaps across font changes."""
    parts = []
    for i, span in enumerate(spans):
        if i and span["bbox"][0] - spans[i-1]["bbox"][2] > span["size"] * .17:
            parts.append(" ")
        parts.append(span["text"])
    return norm_space("".join(parts))


def _unclip(page, rows):
    """Tiled PDFs paint boundary letters twice. Deduplicate only coincident glyphs.
    v6: a visual line can mix glyph origin-y values that differ by 1-2 px from the
    span baselines used by extract_lines; gather glyph rows within +-2 px of each
    cell baseline so no words are dropped from the rebuilt row text."""
    if sum(len(r["cells"]) >= 5 for r in rows) < 5:
        return
    glyphs = defaultdict(list)
    for block in page.get_text("rawdict", flags=0)["blocks"]:
        for line in block.get("lines", []):
            for span in line["spans"]:
                for ch in span["chars"]:
                    glyphs[round(ch["origin"][1])].append(ch)
    for row in rows:
        cells = row["cells"]
        if len(cells) < 2 or not any(b["x0"]-a["x1"] < 1 for a,b in zip(cells,cells[1:])):
            continue
        ys = set()
        for cell in cells:
            base = round(cell["baseline"])
            for dy in range(-2, 3):
                if glyphs.get(base + dy):
                    ys.add(base + dy)
        chars = sorted((ch for y in ys for ch in glyphs[y]), key=lambda c: c["origin"][0])
        if not chars:
            continue
        out = []
        for ch in chars:
            left = ch["bbox"][0]
            dup = False
            for o in reversed(out):
                if abs(left - o["bbox"][0]) > 1.0:
                    continue
                if ch["c"] == o["c"] and abs(ch["origin"][1] - o["origin"][1]) < 2.6:
                    dup = True
                    break
            if dup:
                continue
            out.append(ch)
        text = ""
        for i,ch in enumerate(out):
            if i and ch["bbox"][0]-out[i-1]["bbox"][2] > .17 * row["h"]:
                text += " "
            text += ch["c"]
        if norm_space(text):
            row["rebuilt"] = norm_space(text)


def extract_lines(pdf_path: str, max_pages: int | None = None,
                  header_only_after: int | None = None) -> list[list[dict]]:
    """Return pages of visual rows. A row merges cells on the same baseline (left to right),
    so a left-column speaker label and a right-column speech start land on one row.
    With header_only_after set, pages after max_pages carry only their top-band lines
    (used by the date-candidate backfill; the full reader never sets it)."""
    import pymupdf
    doc = pymupdf.open(pdf_path)
    pages: list[list[dict]] = []
    for pno, page in enumerate(doc, 1):
        if page.rotation % 180 == 90 and (max_pages is None or pno <= max_pages):
            # Rotated pages are stored sideways in the PDF coordinate space, so
            # grouping text by unrotated y/x interleaves columns into gibberish.
            # PyMuPDF's plain text order follows the page's reading order for
            # these pages; keep that order and give each line a synthetic row.
            try:
                raw_lines = page.get_text("text").splitlines()
            except Exception:
                raw_lines = []
            rows = []
            for i, line in enumerate(raw_lines):
                s = norm_space(line)
                if not s:
                    continue
                rows.append({"pno": pno, "text": s, "font": "", "bold": False, "rebuilt": False,
                             "minus": False, "struck": False, "struck_parts": [],
                             "y0": i * 12.0, "x0": 0.0, "x1": 0.0,
                             "cells": [{"x0": 0.0, "x1": 0.0, "text": s, "struck": False}]})
            if rows:
                pages.append(rows)
                continue
        if max_pages and pno > max_pages:
            if not header_only_after:
                break
            rows = []
            try:
                clip = pymupdf.Rect(0, 0, page.rect.width, 150)
                d = page.get_text("dict", clip=clip,
                                  flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)
                cells_top = []
                for b in d.get("blocks", []):
                    if b.get("type") != 0:
                        continue
                    for ln in b.get("lines", []):
                        spans = [s for s in ln.get("spans", []) if norm_space(s.get("text", ""))]
                        if not spans:
                            continue
                        text = _join_spans(ln["spans"])
                        if not text:
                            continue
                        y0 = min(s["bbox"][1] for s in spans)
                        yc = sum((s["bbox"][1] + s["bbox"][3]) / 2 for s in spans) / len(spans)
                        cells_top.append((yc, y0, text))
                cells_top.sort(key=lambda x: x[0])
                for yc, y0, text in cells_top[:6]:
                    rows.append({"pno": pno, "text": text, "strike": False, "struck": False,
                                 "struck_parts": [], "y0": y0, "x0": 0.0, "x1": 0.0, "cells": []})
            except Exception:
                pass
            if rows:
                pages.append(rows)
            continue
        strikes = []
        try:
            for d in page.get_drawings():
                r = d.get("rect")
                if r is None:
                    continue
                if r.height <= 3.5 and r.width >= 8:
                    strikes.append((r.x0, r.y0, r.x1, r.y1))
            for a in page.annots() or []:
                try:
                    if a.type[1] == "StrikeOut":
                        r = a.rect
                        strikes.append((r.x0, r.y0, r.x1, r.y1))
                except Exception:
                    pass
        except Exception:
            pass
        cells = []
        try:
            _tflags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
            d = _bidi_fix_dict(page, page.get_text("dict", flags=_tflags), _tflags)
        except Exception:
            d = {"blocks": []}
        for b in d.get("blocks", []):
            if b.get("type") != 0:
                continue
            for ln in b.get("lines", []):
                spans = [s for s in ln.get("spans", []) if norm_space(s.get("text", ""))]
                if not spans:
                    continue
                text = _join_spans(ln["spans"])
                if not text:
                    continue
                x0 = min(s["bbox"][0] for s in spans)
                y0 = min(s["bbox"][1] for s in spans)
                x1 = max(s["bbox"][2] for s in spans)
                y1 = max(s["bbox"][3] for s in spans)
                struck_parts = []
                for s in spans:
                    sx0, sy0, sx1, sy1 = s["bbox"]
                    h = sy1 - sy0
                    stext = s.get("text", "")
                    if h <= 0 or not stext.strip():
                        continue
                    for lx0, ly0, lx1, ly1 in strikes:
                        ym = (ly0 + ly1) / 2
                        if sy0 + 0.20 * h <= ym <= sy0 + 0.78 * h:
                            ov = min(lx1, sx1) - max(lx0, sx0)
                            if ov >= max(6.0, 0.10 * (sx1 - sx0)):
                                # mark the overlapped characters of this span
                                w = max(1e-6, sx1 - sx0)
                                i0 = int(max(0.0, (max(lx0, sx0) - sx0) / w) * len(stext))
                                i1 = int(min(1.0, (min(lx1, sx1) - sx0) / w) * len(stext) + 0.999)
                                sub = norm_space(stext[i0:max(i0 + 1, i1)])
                                if not sub:
                                    sub = norm_space(stext)
                                if sub:
                                    struck_parts.append(sub)
                struck = bool(struck_parts)
                cells.append({"minus": any("−" in s["text"] for s in spans), "font": spans[0].get("font"), "baseline": spans[0]["origin"][1], "bold": bool(spans[0]["flags"] & 16), "x0": x0, "y0": y0, "x1": x1, "y1": y1, "yc": (y0 + y1) / 2,
                              "h": max(1.0, y1 - y0), "text": text, "struck": struck,
                              "struck_parts": struck_parts,
                              "size": max(float(s.get("size", 0)) for s in spans)})
        cells.sort(key=lambda c: (c["yc"], c["x0"]))
        rows: list[dict] = []
        for c in cells:
            placed = False
            for row in reversed(rows[-4:]):
                tol = max(3.0, 0.42 * min(row["h"], c["h"]))
                if abs(c["yc"] - row["yc"]) <= tol:
                    row["cells"].append(c)
                    row["yc"] = sum(x["yc"] for x in row["cells"]) / len(row["cells"])
                    row["h"] = max(row["h"], c["h"])
                    placed = True
                    break
            if not placed:
                rows.append({"yc": c["yc"], "h": c["h"], "cells": [c]})
        rows.sort(key=lambda r: r["yc"])
        _unclip(page, rows)
        page_rows = []
        for r in rows:
            r["cells"].sort(key=lambda c: c["x0"])
            text = r.get("rebuilt") or norm_space(" ".join(c["text"] for c in r["cells"]))
            struck_parts = [sp for c in r["cells"] if c.get("struck") for sp in (c.get("struck_parts") or [c["text"]])]
            page_rows.append({
                "pno": pno, "text": text, "font": r["cells"][0]["font"], "bold": r["cells"][0]["bold"], "rebuilt": "rebuilt" in r,
                "minus": any(c["minus"] for c in r["cells"]),
                "struck": bool(struck_parts), "struck_parts": struck_parts,
                "y0": min(c["y0"] for c in r["cells"]),
                "x0": min(c["x0"] for c in r["cells"]),
                "x1": max(c["x1"] for c in r["cells"]),
                "cells": [{"x0": c["x0"], "x1": c["x1"], "text": c["text"], "struck": c["struck"]} for c in r["cells"]],
            })
        pages.append(page_rows)
    doc.close()
    return pages


def pages_from_text(page_texts: list[str]) -> list[list[dict]]:
    """Build row pages from plain page texts (tests / text layers without PDF)."""
    pages = []
    for pno, txt in enumerate(page_texts, 1):
        rows = []
        for i, line in enumerate(str(txt).split("\n")):
            s = norm_space(line)
            if s:
                rows.append({"pno": pno, "text": s, "struck": False, "struck_parts": [], "y0": i * 12.0,
                             "x0": 0.0, "x1": 100.0, "cells": [{"x0": 0.0, "x1": 100.0, "text": s, "struck": False}]})
        pages.append(rows)
    return pages


# ---------------------------------------------------------------------------------------------
# label parsing
# ---------------------------------------------------------------------------------------------

_NOTE_LABELS = frozenset({"contact information", "declaimer", "end of transcript"})


def _label_name(left: str):
    if norm_space(left).strip(" :-*").lower() in _NOTE_LABELS:
        return None
    s = norm_space(left).strip(" -–—")
    if not s or len(s) > 75:
        return None
    if re.search(r"\d", s) or any(c in s for c in "?!") or s.startswith(("http", "www", "@")):
        return None
    if "@" in s or re.search(r"[A-Za-z]&[A-Za-z]", s):
        return None  # "E&OE", "ESG@LTF", "Fintech@Scale" are headings, not names
    low = s.lower().strip(".")
    if low == "unknown speaker" or low in LABEL_WORDS or re.fullmatch(r"(?:mr|ms|mrs|dr|shri|smt|sri)\.?\s+(?:moderator|operator|host)", low):
        return s
    # full line field words
    if re.match(r"(?i)^(date|subject|sub|ref|reference|encl|cc|to|from|dear|regards|note|notes|disclaimer|"
                r"answers?|questions?|q|a|contents|index|highlights|summary|overview|outlook|guidance|strategy|"
                r"performance|financials?|results?|business|speakers?|participants?|management|analyst|analysts|"
                r"moderator|operator|host)\b$", low):
        return s if low in LABEL_WORDS else None
    if FIELD_RE.match(s):
        return None
    # slide heading phrases: hyphen followed by a lowercase word ("Technology-driven") or slide words
    if re.search(r"-(?=[a-z])", s):
        return None
    core = HONORIFIC_RE.sub("", s).strip(" .")
    if not core:
        return None
    # initials like "R." "M.V." "A K"
    toks = core.split()
    if not (1 <= len(toks) <= 6):
        return None
    for t in toks:
        tt = t.strip(".,")
        if not tt:
            return None
        if not re.match(r"^[A-Z]", tt):
            return None
        letters = re.sub(r"[^A-Za-z]", "", tt)
        if not letters:
            return None
        if letters.lower() in NON_NAME_STOP or letters.lower() in DESIGNATION_WORDS or letters.lower() in SLIDE_WORDS:
            return None
    if len(toks) == 1:
        # a single token must be all caps (surname / company role) or a name-like capitalized word ("Neha")
        letters = re.sub(r"[^A-Za-z]", "", toks[0])
        if letters.lower() in ORDINAL_STOP:
            return None
        if toks[0].isupper() and len(letters) >= 2:
            return s
        if len(letters) >= 3 and letters.lower() not in NON_NAME_STOP and letters.lower() not in DESIGNATION_WORDS \
                and toks[0].strip(".")[:1].isupper():
            return s
        return None
    return s


HEADING_FROM_RE = re.compile(
    r"^(?:(?:Mr|Ms|Mrs|Dr|Shri|Smt)\.?\s+)?([A-Z][A-Za-z.'’\-]+(?:\s+[A-Z][A-Za-z.'’\-]+){0,3})\s+from\s+"
    r"([A-Z][A-Za-z0-9&.'’\- ]{1,60})$")


def _heading_from_line(text: str):
    m = HEADING_FROM_RE.match(norm_space(text))
    if not m:
        return None
    name, firm = m.group(1), m.group(2).strip()
    if not _name_key(name):
        return None
    return name, firm


def _designation_only(rest: str) -> bool:
    r = norm_space(rest).strip(" :-–—")
    if not r or len(r) > 90 or any(c in r for c in "?!;"):
        return False
    if re.search(r"[a-z]{3,}", r) and r[-1] == "." and not re.search(r"(?i)\b(ltd|limited|pvt|co|inc)\.$", r):
        return False
    words = [w for w in re.findall(r"[A-Za-z]+", r.lower())]
    if not (1 <= len(words) <= 10):
        return False
    allowed = DESIGNATION_WORDS | ORG_WORDS | {"of", "and", "the", "for", "co", "group", "india", "global",
                                               "private", "pvt", "ltd", "limited", "inc", "relations", "affairs",
                                               "communication", "communications", "secretarial", "strategy"}
    if not all(w in allowed for w in words):
        return False
    return any(w in DESIGNATION_WORDS or w in ORG_WORDS for w in words)


def parse_label(line: str):
    """Parse a line that starts with a speaker label. Returns dict(name, rest, colon, mid=None) or None."""
    s = norm_space(line)
    if not s:
        return None
    s = re.sub(r"^[-–—•·]\s*", "", s)
    s = re.sub(r"^Speaker\s*[lI1]\s*:", "Speaker 1:", s)
    sp = re.fullmatch(r"Speaker\s*([1-9]\d*)\s*:\s*(.*)", s)
    if sp: return {"name": f"Speaker {sp[1]}", "rest": sp[2].strip(), "style": "timestamp"}
    pm = re.fullmatch(r"\((Moderator|Operator|Host|Coordinator|Management|Analyst|Speaker\s*[1-9]\d*)\)\s+(.+)", s, re.I)
    if pm and (_speech_rest(pm[2]) or len(pm[2].split()) >= 6):
        return {"name": pm[1].strip().title() if not pm[1].lower().startswith("speaker") else re.sub(r"(?i)^speaker\s*", "Speaker ", pm[1].strip()),
                "rest": pm[2].strip(), "style": "colon"}
    for rx, gi, gr in (
            (r"\[\s*(\d{1,2}(?:\s*:\s*\d{2}){1,2})\s*\]\s+(.{2,55}?)\s*:\s*(.*)", 2, 3),
            (r"(\d{1,2}:\d{2}(?::\d{2})?)\s+([A-Z][^:]{1,48}?)\s*:\s*(.*)", 2, 3),
            (r"(.{2,55}?)\s*\[\s*\d{1,2}(?:\s*:\s*\d{2}){1,2}\s*\]\s*:\s*(.*)", 1, 2)):
        if (m := re.fullmatch(rx, s)):
            nm = _label_name(m[gi])
            if nm:
                return {"name": nm, "rest": m[gr].strip(), "colon": True}
            if _is_generic_voice(m[gi]):
                return {"name": norm_space(m[gi]).strip(" :"), "rest": m[gr].strip(), "colon": True}
    pmr = re.fullmatch(r"(.{2,55}?)\s+\(\s*\d{1,2}(?::\d{2}){1,3}\s*[-–—]\s*"
                       r"\d{1,2}(?::\d{2}){1,3}\s*\)\s+(.+)", s)
    if pmr and (_label_name(pmr[1]) or _is_generic_voice(pmr[1])):
        return {"name": _label_name(pmr[1]) or norm_space(pmr[1]), "rest": pmr[2].strip(),
                "colon": False, "style": "timestamp"}
    if not s or FIELD_RE.match(s):
        # allow label words even though FIELD_RE lists them (exact label words checked in _label_name)
        if not re.match(r"(?i)^(moderator|operator|host|coordinator|management|analyst|analysts|participant|speaker|admin)\s*:", s):
            return None
    if ":" in s:
        i = s.index(":")
        left = s[:i]
        raw_rest = s[i + 1:]
        rest = raw_rest.strip()
        # slide title format "Packaging Change : Interior Emulsions": space before the colon and a
        # short heading rest, never a spoken sentence. Speaker labels attach the colon to the name.
        if i > 0 and s[i - 1] == " " and len(rest.split()) <= 8 and not re.search(r"[.!?]\s*$", rest):
            return None
        # hyphen-bullet dialogue label: "- Mr. X - Moderator, Firm:" / "- Ms. X - Chief Financial
        # Officer, Company:" — name before the first " - ", designation/firm after it.
        hm = re.match(r"^(.+?)\s+[-–—]\s+(.+)$", left.strip())
        if hm and _label_name(hm.group(1)):
            return {"name": _label_name(hm.group(1)), "rest": rest, "colon": True,
                    "entry_text": left.strip()}
        name = _label_name(left)
        if name:
            return {"name": name, "rest": rest, "colon": True}
        if _is_generic_voice(left):
            return {"name": norm_space(left).strip(" :"), "rest": rest, "colon": True}
    return None


def _designation_only_ext(rest: str) -> bool:
    """Like _designation_only but for all-caps designation lines whose organisation words are
    capitalised names ("FOUNDER & CEO, AURUM VENTURES &", "DIRECTOR, AURUM PROPTECH LIMITED")."""
    if _designation_only(rest):
        return True
    r = norm_space(rest).strip(" :-–—")
    if not r or len(r) > 110 or any(c in r for c in "?!;"):
        return False
    letters = [c for c in r if c.isalpha()]
    if not letters or sum(1 for c in letters if c.isupper()) < 0.7 * len(letters):
        return False
    toks = re.findall(r"[A-Za-z&]+", r)
    if not (3 <= len(toks) <= 12):
        return False
    if r.endswith(".") and not re.search(r"(?i)\b(ltd|limited|pvt|co|inc)\.$", r):
        return False
    if not any(t.lower() in DESIGNATION_WORDS or t.lower() in ORG_WORDS for t in toks):
        return False
    stop_verbs = {"is", "are", "was", "were", "will", "would", "welcome", "thank", "thanks", "please",
                  "good", "morning", "afternoon", "evening", "everyone", "ladies", "gentlemen"}
    return all(t.lower() not in stop_verbs for t in toks)


_TAIL_ABBREV_RE = re.compile(
    r"(?i)\b(mr|ms|mrs|dr|shri|smt|sri|prof|ca|sr|jr|ltd|pvt|co|inc|corp|no|st|rs|vs)\.(?=\s|$)")
_LABEL_GLUE = set("""and of the for in on at to by or a an de du da van von pvt ltd limited
private inc incorporated llp co company &""".split())
QUESTION_LINE_RE = re.compile(r"^\s*(?:Question|QUESTION)\s*(?::\s*|[-–—/]\s+)(.*)$")


def _dash_separators(text, tight=False):
    """Yield (left, tail) at dashes that can separate a label from its tail."""
    s = norm_space(text)
    n = len(s)
    for m in re.finditer(r"[-–—]", s):
        i = m.start()
        if i == 0:
            continue
        prev = s[i - 1]
        nxt = s[i + 1] if i + 1 < n else ""
        spaced = prev.isspace() or (nxt and nxt.isspace())
        if not spaced and not tight:
            continue
        left = re.sub(r"^[-–—•·]\s*", "", s[:i].strip()).strip()
        tail = s[i + 1:].strip()
        if left:
            yield left, tail


def _tail_is_label_part(tail: str) -> bool:
    """True when text after a dash/comma is only a printed name designation or company
    (or empty), false for a spoken remainder. Structure only: casing, sentence
    punctuation, abbreviations and legal/connector words; no speech word list."""
    raw = norm_space(tail).strip(" ,-–—")
    if not raw:
        return True
    low = raw.lower().strip(".")
    if low in LABEL_WORDS or low in MODERATOR_WORDS:
        return True
    body = raw.rstrip(":").strip()
    if not body:
        return True
    cleaned = _TAIL_ABBREV_RE.sub(lambda m: m.group(1), body)
    cleaned = re.sub(r"(?<=\b[A-Z])\.", "", cleaned)
    if re.search(r"[?!;:]", cleaned):
        return False
    if "." in cleaned:
        tail_words = re.findall(r"[A-Za-z]+", cleaned[:-1])
        if not (cleaned.endswith(".") and "." not in cleaned[:-1] and tail_words
                and tail_words[-1].lower() in (DESIGNATION_WORDS | ORG_WORDS | LABEL_WORDS | MODERATOR_WORDS)):
            return False
    core_toks = re.findall(r"[A-Za-z][A-Za-z'’\-]*", body)
    if not core_toks:
        return False
    joined = " ".join(t.lower() for t in core_toks)
    if joined in DESIGNATION_WORDS or joined in MODERATOR_WORDS or joined in ORG_WORDS:
        return True
    if len(core_toks) > 18:
        return False
    meaningful = 0
    brand_lower = 0
    for k, t in enumerate(core_toks):
        if t.lower() in _LABEL_GLUE:
            continue
        meaningful += 1
        if t[0].islower() and not any(c.isupper() for c in t[1:]):
            if k == 0 and len(core_toks) > 1 and core_toks[1][:1].isupper():
                brand_lower += 1
                continue
            return False
    if brand_lower > 1:
        return False
    if not meaningful:
        return False
    if len(core_toks) == 1:
        w = core_toks[0]
        return not (w.lower() in NON_NAME_STOP or w.lower() in ("okay", "ok"))
    first = core_toks[0].lower()
    if first in NON_NAME_STOP and first not in DESIGNATION_WORDS and first not in ORG_WORDS \
            and first not in LABEL_WORDS and first not in MODERATOR_WORDS:
        return False
    return True


def _label_valid(label: str) -> bool:
    # A missing checker must stop the build: it used to pass every label unseen.
    names = ("reality_engine.scripts.call_build_check", "call_build_check", "build_check")  # the last two: a flat folder
    for name in names:
        try:
            return importlib.import_module(name).label_name_designation(label)[0]
        except ModuleNotFoundError as exc:
            # Only the checker itself may be absent, never something it needs.
            if name == names[-1] or not (exc.name and (name + ".").startswith(exc.name + ".")):
                raise


def split_label_remainder(label: str, speaker: str):
    """Rule (a): for a label v4 accepted, split the printed label into name +
    optional designation (valid label) and the spoken remainder that belongs at
    the start of the turn text. Returns (new_label, remainder_text)."""
    raw = norm_space(label or "")
    if not raw or _label_valid(raw):
        return raw, ""
    s = re.sub(r"^\s*[-–—•·]\s*", "", raw).strip()
    if not s:
        return raw, ""
    if _label_valid(s):
        return s, ""

    def ntok(x):
        return re.sub(r"[^a-z0-9]", "", x.lower())

    def tokenize(x):
        return [(m.group(0), m.start(), m.end())
                for m in re.finditer(r"[A-Za-z0-9][A-Za-z0-9.'’&-]*", x)]

    def match_count(tks, sp_text):
        vt = [ntok(w) for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9.'’&-]*", (sp_text or "").strip())]
        k = 0
        for t, _st, _en in tks:
            nt = ntok(t)
            if k < len(vt) and (nt == vt[k] or nt.rstrip("s") == vt[k].rstrip("s")
                                 or (len(nt) >= 4 and len(vt[k]) >= 4 and nt[:4] == vt[k][:4])):
                k += 1
            else:
                break
        return k

    sp = norm_space(speaker or "")
    intro_re = re.compile(r"(?i)^(i['’]?m|i am|myself|my self|this is|we['’]?re|we are)\b[\s,:-]*")
    intro = ""
    s_match = s
    sp_match = sp
    m = intro_re.match(s)
    if m and (not sp or intro_re.match(sp)):
        intro = s[:m.end()].strip(" ,:-")
        s_match = s[m.end():].strip()
        m2 = intro_re.match(sp)
        sp_match = sp[m2.end():].strip() if m2 else sp

    tks = tokenize(s_match)
    k = match_count(tks, sp_match)
    if k == 0 and sp_match != sp:
        k = match_count(tks, sp)
    if k == 0:
        sp_no = re.sub(r"(?i)^(mr|ms|mrs|dr|shri|smt|sri|prof|ca)\.?\s+", "", sp_match).strip()
        k = match_count(tks, sp_no)
    if k == 0:
        # no usable speaker name in the label: keep the words in the turn text
        return "Unknown Speaker", s

    name_end = tks[k - 1][2]
    name_part = s_match[:name_end].strip(" ,;:-–—")
    if not _label_valid(name_part):
        return "Unknown Speaker", s

    if intro:
        # "I'm Pooja Gohal, Company Secretary ..." -> label Pooja Gohal; the
        # introduction word and the rest of the line start the text.
        tail = s_match[name_end:]
        rem = re.sub(r"\s+", " ", (intro + " " + tail.lstrip(" ,;:-–—")).strip())
        return name_part, rem

    rest = s_match[name_end:]
    tail_clean = rest.lstrip(" ,;:-–—").strip()
    if not tail_clean:
        return name_part, ""
    cand_full = (name_part + rest).strip(" ,;")
    if _tail_is_label_part(tail_clean) and _label_valid(cand_full):
        return cand_full, ""

    # extend the label with a designation phrase only when the tail starts with
    # a structural role/designation word; stop at speech, sentence punctuation,
    # or a comma followed by another name.
    tks_tail = tokenize(tail_clean)
    if tks_tail:
        first_w = tks_tail[0][0].lower().strip(".")
        first_ok = (first_w in DESIGNATION_WORDS or first_w in MODERATOR_WORDS
                    or first_w in LABEL_WORDS)
        if first_ok and "?" not in tail_clean and "!" not in tail_clean:
            allowed_lower = (DESIGNATION_WORDS | ORG_WORDS | MODERATOR_WORDS | LABEL_WORDS |
                             _LABEL_GLUE |
                             {"ceo", "cfo", "md", "coo", "cto", "ir", "wholetime", "whole-time",
                              "non-executive", "non", "joint", "promoter-director", "additional",
                              "deputy", "independent", "executive"})
            bad_caps = {"i", "we", "you", "he", "she", "it", "they", "our", "your", "their",
                        "this", "that", "these", "those", "okay", "ok"}
            last_meaningful = 0
            prev_end = 0
            for i, (w, st, en) in enumerate(tks_tail, 1):
                gap = tail_clean[prev_end:st]
                if re.search(r"[.!?]", gap):
                    break
                wl = w.lower().strip(".")
                wcore = re.sub(r"[^a-z0-9-]", "", wl)
                if "," in gap and i > 1 and wcore not in allowed_lower:
                    break
                if wcore in allowed_lower:
                    if wcore not in _LABEL_GLUE:
                        last_meaningful = i
                    prev_end = en
                    continue
                if w[:1].isupper() and wl not in bad_caps and not re.search(r"[?!;:]", w):
                    last_meaningful = i
                    prev_end = en
                    continue
                break
            if last_meaningful > 0:
                cut_tok = tks_tail[last_meaningful - 1]
                tail_start_in_rest = len(rest) - len(rest.lstrip(" ,;:-–—"))
                abs_cut = name_end + tail_start_in_rest + cut_tok[2]
                cand_ext = s_match[:abs_cut].strip(" ,;:-–—")
                rem = s_match[abs_cut:].lstrip(" ,;:-–—").strip()
                if _label_valid(cand_ext):
                    return cand_ext, rem
    return name_part, tail_clean


def cure_turn_labels(turns):
    """Apply rule (a) to parsed/stored turns in place. Returns number changed."""
    n = 0
    for t in turns:
        lab = t.get("printed_label")
        if not lab or _label_valid(lab):
            continue
        if t.get("label_style") == "timestamp" or _TIME_IN_LABEL_RE.search(lab):
            # A time tag/range is printed label matter: the label stays as printed,
            # and nothing of it moves into the turn text.
            cleaned = _strip_time_from_label(lab)
            sk = _name_key(t.get("speaker") or "")
            ck = _name_key(cleaned) if cleaned else ()
            if cleaned and (_label_valid(cleaned) or _is_generic_voice(cleaned) or
                            ck in (sk, tuple(t.get("speaker_key") or ())) or
                            (sk and ck and ck[:len(sk)] == sk)):
                continue
        new_lab, rem = split_label_remainder(lab, t.get("speaker") or "")
        if new_lab != lab:
            t["printed_label"] = new_lab
            if rem:
                old = t.get("text") or ""
                t["text"] = (rem + (" " + old if old else "")).strip()
            n += 1
    return n


BRACKET_HEADING_RE = re.compile(r"^(.+?)\s*\(([^()]*)\)\s*$")


def _name_line_candidate(text: str):
    """A standalone line that is only a speaker name (no colon): older transcript format where the
    name stands alone and the speech starts on the next line. Returns (name, key, entry_text|None)."""
    if norm_space(text).strip(" :-*").lower() in _NOTE_LABELS:
        return None
    s = norm_space(text).strip(" :-–—•·")
    if not s or len(s) > 75 or re.search(r"\d", s) or any(c in s for c in "?!"):
        return None
    low = s.lower().strip(".")
    if low in LABEL_WORDS:
        return s, _name_key(s), None
    am = re.fullmatch(r"([A-Z][A-Za-z.'’\-]+(?: [A-Z][A-Za-z.'’\-]*){0,2}),\s*Analyst", s)
    if am and _label_name(am.group(1)):
        return am.group(1), _name_key(am.group(1)), s
    if FIELD_RE.match(s):
        return None
    entry_text = None
    bm = BRACKET_HEADING_RE.match(s)
    if bm and len(bm.group(2).strip()) >= 2:
        # "DARSHIL JHAVERI (CROWN CAPITAL)" / "ASHISH DEORA (FOUNDER & CEO, ...)" heading lines
        if _label_name(bm.group(1)):
            return bm.group(1).strip(), _name_key(bm.group(1)), s
        return None
    if not _label_name(s):
        # heading line "Mr. X, Chairman & MD, Company Ltd." / "Mr. X - Chief Financial Officer, ...":
        # the name before the first separator, designation after it; speech starts on the next line
        hm = re.match(r"^(.+?)(?:\s*[-–—]\s+|,\s+)(.+)$", s)
        if hm and _label_name(hm.group(1)) and len(hm.group(1).split()) >= 2:
            tail_toks = [w.lower() for w in re.findall(r"[A-Za-z]+", hm.group(2))]
            if tail_toks and sum(1 for w in tail_toks if w in DESIGNATION_WORDS or w in ORG_WORDS) >= max(1, len(tail_toks) // 3):
                return hm.group(1).strip(), _name_key(hm.group(1)), s
        return None
    if s.endswith(".") and not re.fullmatch(r"(?:[A-Z]\.)+", s.replace(" ", "")):
        return None
    core = HONORIFIC_RE.sub("", s).strip(" .")
    toks = core.split()
    if not (1 <= len(toks) <= 5):
        return None
    for t in toks:
        tt = re.sub(r"[^A-Za-z]", "", t).lower()
        if tt in DESIGNATION_WORDS or tt in SLIDE_WORDS:
            return None
    return s, _name_key(s), entry_text


INLINE_LABEL_RE = re.compile(r"(?i)^(moderator|operator|host|coordinator|management|analyst|analysts)\s+(.+)$")


def _inline_name_split(text: str):
    """Speaker name and first speech words on one extracted line, no colon ("Moderator Ladies and
    gentlemen, good day...", "Vikram Rajput Thank you. Good afternoon..."). Returns (name, key, rest)."""
    s = norm_space(text)
    m = INLINE_LABEL_RE.match(s)
    if m and len(m.group(2)) >= 20 and (m.group(2)[:1].isupper() or m.group(2)[:1].isdigit()):
        name = _label_name(m.group(1))
        if name and not re.search(r"[A-Za-z][-–—]\s", name):
            return name, _name_key(name), m.group(2)
    words = s.split()
    for head_len in range(min(4, len(words)), 1, -1):
        head = " ".join(words[:head_len])
        rest = " ".join(words[head_len:])
        if len(rest) < 20 or not (rest[:1].isupper() or rest[:1].isdigit()):
            continue
        if not _label_name(head) or re.search(r"[A-Za-z][-–—]\s", head):
            continue
        cleaned = _label_name(head)
        if not cleaned:
            continue
        core = HONORIFIC_RE.sub("", cleaned).strip(" .")
        if len(core.split()) < 2:
            continue
        return cleaned, _name_key(cleaned), rest
    return None


def _speech_like(line_text: str) -> bool:
    t = norm_space(line_text)
    return len(t) >= 30 and not FIELD_RE.match(t)


def _valid_mid_label(text: str, known_keys, participant_keys):
    """Find speaker labels appearing mid-line after sentence-ending punctuation.
    Returns list of (start_of_label, name, after_colon_pos)."""
    out = []
    # candidate patterns: optional honorific + name tokens, or role word
    pat = re.compile(
        r"(?P<label>(?:(?:Mr|Ms|Mrs|Dr|Shri|Smt|Sri|Prof|CA)\.?\s+)?"
        r"[A-Z][A-Za-z.'’\-]+(?:\s+(?:[A-Z][A-Za-z.'’\-]+|[A-Z]\.?)){0,5}"
        r"|Moderator|Operator|Host|Coordinator|Management|Analyst)\s*:\s+"
    )
    NOT_NAMES = {"sir", "madam", "maam", "mam", "yes", "no", "okay", "ok", "hello", "hi", "thanks", "thank",
                 "bye", "sure", "right", "correct", "well", "so", "now", "then", "here", "there", "however",
                 "therefore", "hence", "moreover", "further", "furthermore", "meanwhile", "additionally",
                 "similarly", "instead", "otherwise", "actually", "basically", "anyway", "alright", "great",
                 "fine", "good", "true", "false", "perfect", "excellent", "wonderful", "fantastic", "indeed",
                 "perhaps", "possibly", "certainly", "absolutely", "exactly", "generally", "typically",
                 "usually", "often", "sometimes", "always", "never", "ever", "also", "still", "yet", "only",
                 "even", "almost", "nearly", "quite", "rather", "enough", "overall", "firstly", "secondly",
                 "finally", "lastly", "together", "maybe", "probably", "obviously", "clearly", "simply",
                 "specifically", "particularly", "especially", "importantly", "unfortunately", "fortunately",
                 "hopefully", "apparently", "presumably", "admittedly", "granted", "suppose", "imagine",
                 "look", "listen", "see", "come", "go", "let", "give", "take", "make", "keep", "put", "set",
                 "get", "got", "know", "think", "feel", "want", "need", "say", "said", "tell", "told", "ask",
                 "asked", "call", "called", "meet", "welcome", "congratulations", "congrats", "morning",
                 "afternoon", "evening", "night", "day", "week", "month", "year", "today", "tomorrow",
                 "yesterday", "question", "answer", "note", "notes", "disclaimer", "operator", "moderator"}
    for m in pat.finditer(text):
        start = m.start()
        if start == 0:
            continue
        prefix = text[:start].rstrip()
        if not prefix or prefix[-1] not in '.!?"\'':
            continue
        # the punctuation must be sentence end, not an abbreviation like "Mr." or initial "R."
        if prefix[-1] == ".":
            tail_tok = re.findall(r"([A-Za-z]+)$", prefix[:-1])
            if tail_tok and tail_tok[0].lower() in ABBREV:
                continue
            if re.search(r"(?:^|\s)[A-Z]\.$", prefix):
                continue
        raw_name = m.group("label")
        if re.match(r"(?i)^(i['’]m|i am|this is)\b", raw_name):
            continue
        name = _label_name(raw_name)
        low = norm_space(raw_name).lower()
        if not name:
            # single capitalized first name mid-line ("... Please go ahead. Neha: Thank you ...")
            if re.fullmatch(r"[A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{1,})?", norm_space(raw_name)):
                if low in NOT_NAMES or low.split()[0] in NON_NAME_STOP or low in NON_NAME_STOP:
                    continue
                name = norm_space(raw_name)
            else:
                continue
        key = _name_key(name)
        if low in LABEL_WORDS:
            out.append((start, name, m.end()))
        elif _keys_match(key, known_keys) or _keys_match(key, participant_keys):
            out.append((start, name, m.end()))
        elif len(toks_ok := norm_space(name).split()) <= 3 and name.lower() not in NOT_NAMES:
            # unknown but valid-looking speaker label mid-line after a sentence end (two speakers in one line)
            out.append((start, name, m.end()))
    return out


# ---------------------------------------------------------------------------------------------
# participant lists and roles
# ---------------------------------------------------------------------------------------------

PARTICIPANT_HEADER_RE = re.compile(
    r"(?i)^\s*(management|corporate\s+participants?|company\s+participants?|management\s+participants?|"
    r"management\s+team|management\s+representatives?|analysts?|analyst\s+participants?|q&a\s+participants?|"
    r"participants?|external\s+participants?|conference\s+call\s+participants?|"
    r"speakers?\s+and\s+participants?|moderators?|host|operator|"
    r"participating\s+members[^:]*)\s*(?::\s*(.*)|\s*)$"
)


def _participant_role_from_header(text: str):
    m = PARTICIPANT_HEADER_RE.match(text)
    if not m:
        return None
    head = m.group(1).lower()
    if any(w in head for w in ("management", "corporate participants", "company participants", "company")):
        return "management"
    if any(w in head for w in ("analyst", "q&a")):
        return "analyst"
    if any(w in head for w in ("moderator", "host", "operator")):
        return "moderator"
    if "participating members" in head:
        return "management" if "management" in head.lower() or "team" in head.lower() else "unknown"
    return "unknown"


def _looks_like_entry(s: str) -> bool:
    s = norm_space(s).lstrip("-–—•· ")
    if not s:
        return False
    if HONORIFIC_START.match(s):
        return True
    if s.isupper() and 2 <= len(s) <= 220 and not FIELD_RE.match(s) and not re.match(r"(?i)^(disclaimer|safe|note|management|analyst|moderator|participants?)\b", s):
        return True
    return False


def _speech_rest(rest: str) -> bool:
    """A header word followed by speech, not a participants list: the rest is
    a sentence ("Mr. Bansal, its early days, but we are optimistic...",
    "Mr. Chief Executive Officer, thank you. And over to you, sir.")."""
    if not rest:
        return False
    if re.search(r"(?i)\b(thank you|thankyou|over to you|go ahead|you may now disconnect)\b", rest):
        return True
    lower = [w for w in rest.split() if w[:1].islower()
             and re.sub(r"[^a-z]", "", w.lower()) not in ("of", "and", "the", "for", "de", "a", "an", "to", "in", "on", "at", "as")]
    return len(lower) >= 4


def _is_participant_header_line(lines, idx):
    text = lines[idx]["text"]
    m = PARTICIPANT_HEADER_RE.match(text)
    if not m:
        return None
    rest = (m.group(2) or "").strip()
    if rest and (_speech_rest(rest) or rest.endswith("?")):
        return False
    if rest and _looks_like_entry(rest):
        return True
    if not rest or rest in (":", "-"):
        for j in range(idx + 1, min(idx + 4, len(lines))):
            t = lines[j]["text"]
            if not t:
                continue
            if _looks_like_entry(t):
                return True
            return False
    return None


_WELCOME_START_RE = re.compile(
    r"(?i)^(?:(?:a\s+)?(?:very\s+)?warm\s+welcome\b|good\s*(?:morning|afternoon|evening|day)|welcome\b|greetings\b|hello\b|hi\b|"
    r"thank(?:s|\s+you)\b|ladies\s+and\s+gentlemen\b)"
)


def _speech_after_label(lines, i, lab):
    """True when a parsed label is immediately followed by spoken sentences
    (or a moderator's welcome), not a participant/designation entry."""
    rest = norm_space((lab or {}).get("rest") or "")
    if rest:
        if _designation_only(rest) or _designation_only_ext(rest):
            return False
        if _speech_rest(rest):
            return True
        if _WELCOME_START_RE.match(rest) and len(rest.split()) >= 2:
            return True
        return bool(len(rest.split()) >= 4 and re.search(r'[.!?]["”’)]?$', rest)
                    and re.search(r"\b(?:we|our|you|us|i|my|is|are|was|were|have|has|had|will|would|"
                                 r"can|could|should|thank|welcome|joined|start|let|please|good|"
                                 r"morning|afternoon|evening|with)\b", rest, re.I))
    for j in range(i + 1, min(i + 4, len(lines))):
        if lines[j]["pno"] != lines[i]["pno"]:
            break
        t = norm_space(lines[j]["text"])
        if not t:
            continue
        if FIELD_RE.match(t) or _designation_only(t) or _designation_only_ext(t):
            return False
        if _speech_rest(t):
            return True
        if _WELCOME_START_RE.match(t) and len(t.split()) >= 3:
            return True
        return bool(len(t.split()) >= 4 and re.search(r'[.!?]["”’)]?$', t)
                    and re.search(r"\b(?:we|our|you|us|i|my|is|are|was|were|have|has|had|will|would|"
                                 r"can|could|should|thank|welcome|joined|start|let|please|good|"
                                 r"morning|afternoon|evening|with)\b", t, re.I))
    return False


def _dialogue_name_candidate(row):
    """Standalone speaker-name line that can start dialogue: never a sentence-ending
    fragment ("management.") or a bare role word."""
    text = row["text"]
    if text.rstrip().endswith((".", ",", ";", ":")):
        return None
    nc = _name_line_candidate(text)
    if not nc:
        return None
    if len(nc[0].split()) == 1 and nc[0].strip(".").lower() in SECTION_HEADING_WORDS:
        return None
    first = (nc[0] or "").strip().lower().strip(".")
    if first in ("presentation", "management") or (first in LABEL_WORDS and not nc[0].strip()[:1].isupper()):
        return None
    if not (row.get("bold") or len(nc[0].split()) >= 2 or nc[0].isupper()):
        return None
    return nc


def _dash_heading_label(text: str):
    """Bold heading 'Name - Role' / 'Name, Role:' and 'Moderator - welcome...' lines."""
    s = norm_space(text)
    m = re.match(r"^(.{2,72}?)\s*[-–—]\s+(.+)$", s)
    if not m or len(m.group(1).split()) > 7:
        return None
    head, tail = m.group(1).strip(" :-–—"), m.group(2).strip()
    if head.lower() in ("moderator", "operator", "host", "coordinator") and len(tail.split()) >= 2:
        if _speech_rest(tail) or _WELCOME_START_RE.match(tail) or re.search(r"(?i)\b(?:welcome|call|conference|earnings)\b", tail[:160]):
            return dict(name=head.title(), rest=tail, colon=False, style="heading")
        return None
    if not _label_name(head):
        return None
    toks = [w.lower() for w in re.findall(r"[A-Za-z]+", tail)]
    if not toks or len(toks) > 14 or re.search(r"[.!?;]", tail.rstrip(".")):
        return None
    if re.search(r"(?i)\b(?:thank|thanks|please|you|your|we|our|us|over|sir|madam|welcome|to|from|"
                 r"is|are|was|were|will|would|can|could|have|has|had|am|i|me|my|he|she|they|their)\b", tail):
        return None
    head_toks = [w.lower() for w in re.findall(r"[A-Za-z]+", HONORIFIC_RE.sub("", head))]
    role_head = {"audit", "committee", "chair", "chairperson", "board", "managing", "director", "chief",
                 "executive", "officer", "investor", "relations", "team", "company", "secretary", "president",
                 "vice", "head", "manager", "partner", "analyst", "participant", "participants", "management",
                 "leadership", "founder", "promoter", "group", "limited", "ltd", "inc", "llp", "corporation",
                 "bank", "finance", "financial", "operations", "strategy", "business", "sales", "marketing",
                 "human", "resources", "legal", "compliance", "risk", "technology", "information", "tax",
                 "treasury", "accountant", "controller", "general", "counsel"}
    if not head_toks or any(w in role_head for w in head_toks):
        return None
    role_words = DESIGNATION_WORDS | ORG_WORDS | {"moderator", "operator", "host", "analyst", "investor", "participant"}
    if not any(w in role_words for w in toks):
        return None
    return dict(name=head, rest="", colon=False, style="heading")


def _alt_label(text: str):
    """Speaker labels with role in parentheses or comma before the colon:
    'Anand Dama (Host - Emkay Global): ...' / 'N. S. Kannan, Managing Director & CEO: ...'."""
    s = norm_space(text)
    m = re.match(r"^(.{2,72}?)\s*\(([^()]{2,80})\)\s*:\s*(.*)$", s)
    if m and _label_name(m.group(1).strip()):
        return dict(name=m.group(1).strip(), rest=m.group(3).strip(), colon=True, style="colon")
    m = re.match(r"^(.{2,72}?)\s*,\s*([^:]{2,140}?)\s*:\s*(.*)$", s)
    if m and _label_name(m.group(1).strip()):
        toks = [w.lower() for w in re.findall(r"[A-Za-z]+", m.group(2))]
        role_words = DESIGNATION_WORDS | ORG_WORDS | {"moderator", "operator", "host", "analyst", "investor", "participant", "ceo", "cfo", "md"}
        if any(w in role_words for w in toks):
            return dict(name=m.group(1).strip(), rest=m.group(3).strip(), colon=True, style="colon")
    return None


def _line_starts_dialogue(lines, i):
    """A speaker label followed by speech sentences, or a moderator's welcome."""
    row = lines[i]
    if _is_participant_header_line(lines, i):
        return False
    if row.get("dash_name"):
        return _speech_after_label(lines, i, {"rest": ""})
    lab = parse_label(row["text"]) or _alt_label(row["text"]) or _dash_heading_label(row["text"])
    if lab:
        return _speech_after_label(lines, i, lab)
    nc = _dialogue_name_candidate(row)
    return bool(nc and _speech_after_label(lines, i, {"rest": ""}))


def _unlabelled_welcome(text: str, lookahead: str = "") -> bool:
    """A moderator's welcome line whose speaker label is missing from the text layer."""
    t = norm_space(text)
    if len(t) < 35 or FIELD_RE.match(t) or not t[:1].isupper():
        return False
    if re.search(r"(?i)\b(?:concludes?|concluding|closing|you may now disconnect|"
                 r"thank you for (?:joining|attending|participating))\b", t):
        return False
    if not re.search(r"(?i)\b(?:good\s*(?:morning|afternoon|evening)|welcome\s+(?:to|everyone|all)|"
                     r"ladies\s+and\s+gentlemen)\b", t[:90]):
        return False
    head = (t + " " + norm_space(lookahead))[:420]
    return bool(re.search(r"(?i)\b(?:welcome|start\s+(?:the|this)\s+call|earnings?\s+call|"
                                 r"conference\s+call|analyst\s+meet|investor\s+(?:call|meet))\b", head))


def _parse_participant_entries(text: str, section_role: str):
    """Extract participant entries from one participant line. Returns list of dicts."""
    out = []
    text = norm_space(text)
    if not text:
        return out
    # split on honorific occurrences that begin a new person
    chunks = []
    matches = list(re.finditer(r"(?i)(?:^|(?<=\s))(?=(?:Mr|Ms|Mrs|Dr|Shri|Smt|Sri|Prof|CA)\.?\s+[A-Z])", text))
    # simpler: collect positions of honorifics preceded by start/space/;/&/and/,
    positions = []
    for m in re.finditer(r"(?i)(?<![A-Za-z])(?:Mr|Ms|Mrs|Dr|Shri|Smt|Sri|Prof|CA)\.?\s+", text):
        positions.append(m.start())
    # an honorific followed by a lowercase pitch word ("mr. x said") is unlikely in a list; keep all
    if positions:
        # merge chunks: a chunk starts at an honorific, but only if it is at 0 or preceded by separator/and
        starts = [0]
        for p in positions:
            if p == 0:
                continue
            prev = text[max(0, p - 12):p].strip().lower()
            if prev.endswith((",", ";", "&", "and", ":", "-", "–")) or re.search(r"\band\s*$", prev) or p in positions and positions[0] == 0 and len(starts) == 1:
                # new person if preceded by separator/and, or if the previous chunk already has a designation
                if not starts or p - starts[-1] > 4:
                    starts.append(p)
        starts = sorted(set(starts))
        for i, st in enumerate(starts):
            en = starts[i + 1] if i + 1 < len(starts) else len(text)
            chunk = text[st:en].strip(" ,;-–—&")
            if chunk:
                chunks.append(chunk)
    else:
        chunks = [text.strip(" ,;-–—&")]
    for chunk in chunks:
        chunk = norm_space(chunk)
        if not chunk or len(chunk) < 3:
            continue
        # split name from the rest: at first , ; – — or " - " or "("
        sepm = re.search(r"\s*[–—]\s*|\s*,\s*|\s+-\s+|;\s*|\s*\(|\s+-\s*", chunk)
        head = chunk[:sepm.start()].strip() if sepm else chunk
        rest = chunk[sepm.start():].strip(" ,;–—-") if sepm else ""
        # drop honorific from head for validation
        core = HONORIFIC_RE.sub("", head).strip(" .")
        toks = core.split()
        # name must be <= 5 tokens before a designation word
        clean = []
        for t in toks:
            if re.sub(r"[^A-Za-z]", "", t).lower() in DESIGNATION_WORDS:
                rest = t + " " + rest
                break
            clean.append(t)
            if len(clean) == 5:
                rest = " ".join(toks[len(clean):]) + " " + rest if len(toks) > len(clean) else rest
                break
        name_part = " ".join(clean).strip(" .,")
        if not name_part:
            continue
        # validate name-ish
        ok = all(re.match(r"^[A-Z]", t) or t.isupper() for t in name_part.split())
        if not ok:
            continue
        if any(re.sub(r"[^A-Za-z]", "", t).lower() in
               ("limited", "ltd", "llp", "inc", "corporation", "company", "industries", "enterprises",
                "securities", "services", "bank", "private", "pvt", "foods", "specialities")
               for t in name_part.split()):
            continue
        # role refinement
        designation = rest
        lowd = designation.lower()
        role = section_role or "unknown"
        if re.search(r"(?i)\b(moderator|operator|host|coordinator)\b", lowd):
            role = "moderator"
        elif role == "unknown":
            if re.search(r"(?i)\b(managing director|chief|director|chairman|chairperson|president|company secretary|"
                         r"cfo|ceo|coo|cto|executive|promoter|founder|head|manager|investor relations|officer)\b", lowd):
                role = "management"
            elif re.search(r"(?i)\b(analyst|research|securities|capital|broking|equity|equities|amc|asset management|"
                           r"institutional|fund|investments?|advisors?|consultants?)\b", lowd):
                role = "analyst"
        # firm: segments after name, pick last segment that looks like organisation
        segs = [s.strip(" ,;–—-") for s in re.split(r"\s*[–—]\s*|\s*,\s*|\s*;\s*|\s+-\s+", rest) if s.strip(" ,;–—-")]
        firm = None
        for seg in reversed(segs):
            seg_low = seg.lower()
            toks_seg = seg_low.split()
            first = toks_seg[0] if toks_seg else ""
            if first in DESIGNATION_WORDS or re.match(r"^(and|&|of|the|for)$", first):
                continue
            # reject pure designation segment
            if all(re.sub(r"[^a-z]", "", w) in DESIGNATION_WORDS for w in toks_seg if w):
                continue
            seg_words = set(re.sub(r"[^a-z]", "", w) for w in toks_seg)
            if seg_words & ORG_WORDS or re.search(r"(?i)\b(limited|ltd|llp|inc|pvt|private|securities|capital|"
                                                   r"trust|bank|finance|partners|advisors?|research|amc|"
                                                   r"asset|management|insurance|broking|equity|equities|"
                                                   r"global|india|group|holdings|ventures|motilal|jefferies|"
                                                   r"goldman|morgan|citigroup|barclays|ubs|nomura|macquarie|"
                                                   r"centrum|antique|emkay|nuvama|iifl|axis|hdfc|icici|kotak|"
                                                   r"edelweiss|spark|ambit|dalal|incred|trivantage|idbi|"
                                                   r"b&k|batlivala|phillip|s-anclal|s-anclal|stifel|hsbc|"
                                                   r"j\.?p\.?|citi|bofa|bofaml|morgan|stanley|daiwa|mirae|"
                                                   r"investec|jm|systematix|sharekhan|sbi|lic|mutual|fund)\b", seg):
                firm = seg
                break
        # an equity-desk head at a securities/broking firm is an analyst-side speaker even when the
        # designation word "head" alone would read as management; company officers keep management
        if role == "management" and section_role != "management" and firm and \
                re.search(r"(?i)\b(securities|broking|asset management|amc|research|capital markets|institutional)\b", firm) and \
                re.search(r"(?i)\b(institutional equities|equity research|research analyst|sales|trading|broking)\b", designation):
            role = "analyst"
        out.append({"name_printed": head, "name_key": _name_key(head), "role": role,
                    "firm": firm, "designation": segs[0] if segs else None, "raw": chunk})
    return out


def parse_participants(lines: list[dict]):
    """Scan header-region lines for participant headings and entries.
    Returns (entries, consumed_line_indices)."""
    entries = []
    consumed = set()
    role = None
    for i, ln in enumerate(lines):
        t = ln["text"]
        m = PARTICIPANT_HEADER_RE.match(t)
        if m and _is_participant_header_line([x for x in lines], i):
            role = _participant_role_from_header(t) or "unknown"
            consumed.add(i)
            rest = (m.group(2) or "").strip()
            if rest and _looks_like_entry(rest):
                # rest may itself contain several entries
                ents = _parse_participant_entries(rest, role)
                # drop entries whose name equals the header word (e.g. "Management")
                for e in ents:
                    if e["name_key"] and e["name_key"][0] in ("management", "analyst", "analysts", "moderator", "participants"):
                        continue
                    entries.append(e)
            continue
        if role is not None:
            if _looks_like_entry(t) or HONORIFIC_START.match(t) or re.match(r"(?i)^(and|mr|ms|mrs|dr|shri|smt|sri|prof|ca)\b", t):
                # entry continuation or new entry
                # stop if line looks like a section header of another kind
                if PARTICIPANT_HEADER_RE.match(t) and not _looks_like_entry(t):
                    role = None
                    continue
                if len(t) > 200:
                    role = None
                    continue
                consumed.add(i)
                ents = _parse_participant_entries(t, role)
                entries.extend(ents)
                continue
            # non-entry line ends the block
            role = None
        # fallback: standalone honorific name line even without a header
        if HONORIFIC_START.match(t) and len(t) <= 140 and not FIELD_RE.match(t):
            lab_pl = parse_label(t)
            if lab_pl and not _designation_only(lab_pl["rest"]):
                pass
            else:
                text_pl = t if not lab_pl else (lab_pl["name"] + ", " + lab_pl["rest"])
                ents = _parse_participant_entries(text_pl, None)
                if ents and all(e["role"] in ("management", "moderator", "unknown") for e in ents):
                    if re.search(r"[,–—:]| - |\b(managing director|director|chief|chairman|cfo|ceo|head|company secretary)\b", t, re.I):
                        consumed.add(i)
                        entries.extend(ents)
    # dedupe by name key keeping first
    seen = set()
    uniq = []
    for e in entries:
        k = e["name_key"]
        if not k or k in seen:
            continue
        seen.add(k)
        uniq.append(e)
    return uniq, consumed


# ---------------------------------------------------------------------------------------------
# header fields: company, date, quarter as printed
# ---------------------------------------------------------------------------------------------

MONTHS = {"january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3, "april": 4, "apr": 4,
          "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7, "august": 8, "aug": 8, "september": 9,
          "sep": 9, "sept": 9, "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12}
_MONTH_PAT = r"(?:January|February|March|April|May|June|July|August|September|October|November|December|" \
              r"Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\.?"
DATE_PATTERNS = [
    ("dmy_word", re.compile(r"\b(\d{1,2})(?:st|nd|rd|th|[\"”\'’®º°])?\s*(?:of\s+)?(" + _MONTH_PAT + r")(?:,\s*|\s+)(\d{4})\b", re.I)),
    ("mdy_word", re.compile(r"\b(" + _MONTH_PAT + r")\s*(\d{1,2})(?:st|nd|rd|th|[\"”\'’®º°])?(?:,\s*|\s+)(\d{4})\b", re.I)),
    ("num", re.compile(r"\b(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})\b")),
]
_FY_YEAR = r"(?:F[YV]|CY|Calendar\s+Year|Financial\s+Year)\s*['’\-]?\s*\d{2,4}(?:\s*[-–—]\s*['’]?\s*\d{2,4})?"
QUARTER_PATTERNS = [
    # a printed list stays whole: "Q1, Q2 and H1 FY27"
    re.compile(r"(?i)\b(?:Q\s*[1-4]\s*,\s*)+Q\s*[1-4]\s*(?:(?:and|&)\s*H[12]\s*)?" + _FY_YEAR + r"\b"),
    re.compile(r"(?i)\bQ\s*[1-4]\s*['’\-]?\s*(?:(?:and|&)\s*)?(?:(?:9M|Nine\s+Months|9\s*-?\s*Months?)\s*)?(?:H[12]\s*)?" + _FY_YEAR + r"\b"),
    re.compile(r"(?i)\bQ\s*[1-4]\s*(?:and|&)\s*H[12]\s*" + _FY_YEAR + r"\b"),
    re.compile(r"(?i)\b[1-4]\s*Q\s*(?:(?:and|&)\s*(?:[1-4]\s*H|H\s*[1-4]|9M)\s*)?" + _FY_YEAR + r"\b"),
    re.compile(r"(?i)\bQ\s*[1-4]\s*['’\-]?\s*FY\s*\d{4}(?:\s*[-–—]\s*\d{2,4})?\b"),
    re.compile(r"(?i)\bQ\s*[1-4]\s*\d{4}\b"),
    re.compile(r"(?i)\b(?:Q\s*[1-4]\s*(?:and|&)\s*H[12]|H[12])\s*" + _FY_YEAR + r"\b"),
    re.compile(r"(?i)\b(?:first|second|third|fourth|1st|2nd|3rd|4th)\s+quarter\b[^.\n]{0,40}?\d{4}(?:\s*[-–—]\s*\d{2,4})?"),
    re.compile(r"(?i)\b(?:9M|Nine\s+Months|9\s*-\s*Month)\s*(?:FY|Financial\s+Year)\s*['’\-]?\s*\d{2,4}(?:\s*[-–—]\s*\d{2,4})?"),
    re.compile(r"(?i)\bQ\s*[1-4]\b"),
]


def _date_from_match(kind, m):
    try:
        if kind == "dmy_word":
            d, mon, y = int(m.group(1)), MONTHS[m.group(2).lower().rstrip(".")], int(m.group(3))
        elif kind == "mdy_word":
            mon, d, y = MONTHS[m.group(1).lower().rstrip(".")], int(m.group(2)), int(m.group(3))
        else:
            a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if y < 100:
                y += 2000 if y < 80 else 1900
            # Indian transcripts: dd.mm.yyyy
            d, mon = a, b
            if mon > 12 and d <= 12:
                d, mon = b, a
        if not (1 <= d <= 31 and 1 <= mon <= 12 and 1990 <= y <= 2035):
            return None
        return _dt.date(y, mon, d)
    except Exception:
        return None


TITLE_KW_RE = re.compile(
    r"(?i)(earnings?\s+(conference\s+)?call|conference\s+call|earnings?\s+call|results?\s+call|"
    r"investors?'?\s+(conference\s+)?call|analysts?'?\s+meet|analyst\s+meet|analyst\s+conference\s+call|"
    r"conference\s+transcript|call\s+transcript|earnings\s+transcript|transcript\s+of|post\s+results|"
    r"earnings\s+call\s+transcript|webinar|web\s*cast|press\s+conference|con[\s-]?call|"
    r"earnings?\s+release)")

COVER_LETTER_RE = re.compile(
    r"(?i)^(to\s*[,:]\s*(to\b.*)?$|to\s+(the|bse|national|bank|manager|listing|vice|secretary|sir|madam)|"
    r"dear\s+(sir|madam)|sub\s*:|subject\s*:|ref\b|reference\b|scrip\s+(code|symbol)|"
    r"security\s+code|bse\s+(limited|ltd)|b\s*s\s*e\b|national\s+stock\s+exchange|the\s+(manager|vice|secretary|listing)|"
    r"listing\s+department|corporate\s+relationship|exchange\s+plaza|dalal\s+street|phiroze|"
    r"kind\s+attn|pursuant\s+to\s+regulation|the\s+vice-president|mumbai\s*[-–]?\s*\d{3}|"
    r"bandra|floor\s+\d|plot\s+no|p\.?j\.?\s*towers|national\s+stock\s+exchange\s+of\s+india\s+ltd)")


def extract_header(raw_pages: list[list[dict]], n_pages: int, known_at=None):
    """Company, call date and quarter as printed, from the title page (headers included)."""
    lines = []
    for pg in raw_pages[:4]:
        for r in pg:
            lines.append((r["pno"], r["text"]))
    page_score = Counter()
    seen_pages = sorted({p for p, _ in lines})[:4]
    for pno in seen_pages:
        pts = [t for p, t in lines if p == pno]
        # positives count only in the first lines: a title block sits at the
        # top of its page, while speech pages repeat the title words in
        # running headers and footers
        head = pts[:12]
        sc = 0
        if any(TITLE_KW_RE.search(t) for t in head):
            sc += 3
        if any(any(q.search(t) for q in QUARTER_PATTERNS) for t in head):
            sc += 4
        if any(PARTICIPANT_HEADER_RE.match(t) and len(t) <= 140 for t in head):
            sc += 4
        if any(re.search(r"(?i)\b(limited|ltd)\b", t) for t in head):
            sc += 1
        if any(re.search(r"(?i)page\s+\d+\s+of\s+\d+", t) for t in head):
            sc += 1
        if any(any(p.search(t) for _, p in DATE_PATTERNS) for t in head):
            sc += 1
        for t in pts:
            if COVER_LETTER_RE.search(t):
                sc -= 4
            if re.search(r"(?i)^(cin\b|tel\b|fax\b|email\b|website\b|registered\s+office|corp\.?\s*off)", t):
                sc -= 1
        if any(re.search(r"(?i)^(dear\s+(sir|madam)|yours\s+(faithfully|sincerely)|thanking you)", t.strip()) for t in pts):
            sc -= 6  # a covering letter page is never the title page
        # a title page is rarely the first (cover-letter) page when a later page also scores
        if pno == 1 and len(seen_pages) > 1:
            sc -= 1
        page_score[pno] = sc
    if page_score and max(page_score.values()) > 0:
        best_sc = max(page_score.values())
        # earliest page within one point of the best: the title page, not a later page quoting the same words
        title_page = min(p for p in seen_pages if page_score[p] >= best_sc - 1 and page_score[p] > 0)
    else:
        title_page = 1
    tlines = [(pno, t) for pno, t in lines if pno == title_page]
    # quarter as printed: only from the title page or the cover pages before
    # it, never from an answer in the speech. Two different quarters printed
    # there leave the quarter empty rather than guessing.
    quarter = None
    _qsrc_lines = []
    _qsrc_pnos = set()
    for _pno, _t in lines:
        if _pno > title_page:
            break
        _pm = PARTICIPANT_HEADER_RE.match(_t)
        if _pm and not _speech_rest((_pm.group(2) or "").strip()):
            break  # title block ends where the participants list begins
        _qsrc_lines.append(_t)
        _qsrc_pnos.add(_pno)
    _letter = {p for p, t in lines if re.search(r"(?i)^(dear\s+(sir|madam)|yours\s+(faithfully|sincerely)|thanking you)", t.strip())}
    # the title itself: short lines of the title page (and earlier non-letter
    # pages) before the first dialogue line; reference numbers are not titles
    _title_lines, _stopped = [], set()
    for _pno, _t in lines:
        if _pno > title_page:
            break
        if _pno in _letter or _pno in _stopped:
            continue
        _pm = PARTICIPANT_HEADER_RE.match(_t)
        _lab = parse_label(_t)
        if (_pm and not _speech_rest((_pm.group(2) or "").strip())) or \
                (_lab and len(_lab["rest"].split()) >= 4):
            _stopped.add(_pno)
            continue
        if len(_t) <= 110 and not re.match(r"(?i)^(ref\b|reference\b|our\s+ref)", _t):
            _title_lines.append(_t)

    def _find_quarters(src):
        found = []
        for p in QUARTER_PATTERNS:
            for m in p.finditer(src):
                if any(not (m.end() <= s or m.start() >= e) for s, e, _ in found):
                    continue
                found.append((m.start(), m.end(), norm_space(m.group(0))))
        return sorted(found)

    def _qparts(s):
        low = re.sub(r"(9m|h[12])(?=f[yv])", r"\1 ", s.lower())
        toks = re.findall(r"[a-z0-9]+", low)
        qnum = None
        for tok in toks:
            mq = re.fullmatch(r"q([1-4])", tok) or re.fullmatch(r"([1-4])q(?:fy\d{2,4})?", tok)
            if mq:
                qnum = int(mq.group(1))
        if qnum is None:
            mw = re.search(r"\b(first|second|third|fourth|1st|2nd|3rd|4th)\s+quarter\b", low)
            if mw:
                qnum = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3,
                        "fourth": 4, "4th": 4}[mw.group(1)]
        period = None
        if "9m" in toks or ("nine" in toks and "months" in toks) or re.search(r"9\s*-\s*month", low):
            period = "9m"
            qnum = 3 if qnum is None else qnum
        elif "6m" in toks or ("six" in toks and "months" in toks):
            period = "6m"
            qnum = 2 if qnum is None else qnum
        elif "h1" in toks:
            period = "h1"
        elif "h2" in toks:
            period = "h2"
        fy = None
        for i, tok in enumerate(toks):
            digits = None
            if tok == "fv":
                tok = "fy"
            if tok in ("cy", "calendar") and toks[i + 1:]:
                y = next((int(x) for x in toks[i + 1:i + 3] if x.isdigit()), None)
                if y is not None:
                    fy = ("cy", y + 2000 if y < 100 else y)
                    break
            if tok == "fy" and i + 1 < len(toks) and toks[i + 1].isdigit():
                digits = toks[i + 1:]
            elif tok.startswith("fy") and tok[2:].isdigit():
                digits = [tok[2:]] + toks[i + 1:]
            if digits:
                yrs = []
                for d in digits[:2]:
                    if not d.isdigit():
                        break
                    y = int(d)
                    yrs.append(y + 2000 if y < 100 and y < 80 else y + 1900 if y < 100 else y)
                if len(yrs) == 2 and yrs[1] < 100:
                    yrs[1] += (yrs[0] // 100) * 100
                if len(yrs) == 1:
                    yrs = [yrs[0] - 1, yrs[0]]  # FY27 is the year ending 2027: FY26-27
                fy = tuple(yrs)
                break
        return qnum, period, fy

    def _conflicting(found):
        parts = [_qparts(txt) for _, _, txt in found]
        for i in range(len(parts)):
            for j in range(i + 1, len(parts)):
                (q1, p1, f1), (q2, p2, f2) = parts[i], parts[j]
                if (q1 is not None and q2 is not None and q1 != q2) or (f1 is not None and f2 is not None and f1 != f2) \
                        or (p1 in ("h1", "h2") and p2 in ("h1", "h2") and p1 != p2):
                    return True
        return False

    def _best(found):
        return max((txt for _, _, txt in found),
                   key=lambda t: (1 if _qparts(t)[2] else 0, 1 if _qparts(t)[0] else 0, len(t)))

    # the call naming itself ("welcome to our Q3 FY19 earnings conference
    # call", "earnings call for our Q4 FY24") on the first pages
    _early = " ".join(t for p, t in lines if p <= title_page + 1 and p not in _letter)[:6000]
    _naming = []
    for s_, e_, txt in _find_quarters(_early):
        after, before = _early[e_:e_ + 70], _early[max(0, s_ - 70):s_]
        if re.match(r"(?i)\s*(?:(?:and|&)\s*[\w'’\- ]{0,20}?)?[\s,]*(?:post[- ]results\s+)?"
                    r"(?:(?:results?|ea(?:rn|m)ings?)\s+)?(?:(?:conference|investors?'?|analysts?'?)\s+)?call\b|"
                    r"\s*(?:(?:and|&)\s*[\w'’\- ]{0,20}?)?[\s,]*(?:results?\s+)?ea(?:rn|m)ings?\b", after) \
                or re.search(r"(?i)\b(?:(?:ea(?:rn|m)ings?|conference|results?)\s+call\s+(?:for|to\s+discuss)|"
                             r"welcome\s+(?:you\s+)?(?:all\s+)?to\s+(?:the|our))\s+(?:(?:the|our|its)\s+)?$", before):
            _naming.append((s_, e_, txt))
    _titled_q = _find_quarters(" ".join(_title_lines))
    _accepted = _find_quarters(" ".join(_qsrc_lines))
    _old = _best(_accepted) if _accepted and not _conflicting(_accepted) else None
    if _old and _qparts(_old)[2]:
        quarter = _old
    elif _titled_q:
        if not _conflicting(_titled_q):
            quarter = _best(_titled_q)
            _tq = _qparts(quarter)
            if _tq[2] is None:  # the title prints no year: take it from the same quarter as named in the call
                _fuller = [n for n in _naming if _qparts(n[2])[0] == _tq[0] and _qparts(n[2])[2]]
                if _fuller and not _conflicting(_fuller):
                    quarter = _best(_fuller)
    elif _naming and not _conflicting(_naming):
        quarter = _best(_naming)
    else:
        quarter = _old
    # a title the call itself contradicts (a stale subtitle) is no proof
    _stale = False
    if quarter and _qparts(quarter)[2]:
        _q, _, _fy = _qparts(quarter)
        _title_text = norm_space(" ".join(_title_lines))
        _said = [_qparts(n[2]) for n in _naming if n[2] not in _title_text]  # the title is no witness for itself
        _said = [x for x in _said if x[2] and x[0] == _q]
        if _said and all(x[2] != _fy for x in _said):
            quarter, _stale = None, True
    if not quarter and not _stale and not _conflicting(_titled_q):
        # last resort: a dated long form on the first pages, when all agree
        _long = [f for f in _find_quarters(_early) if re.search(r"(?i)quarter\b.*(?:19|20)\d\d", f[2])]
        _ended = re.findall(r"(?i)\bquarter\s*(?:and|&|/)\s*(?:the\s+)?half[- ]?year\s+ended\s+(?:\d{1,2}(?:st|nd|rd|th)?\s+)?"
                            r"(?:" + _MONTH_PAT + r")\s*(?:\d{1,2},?\s*)?\d{4}", _early)
        if _long and not _conflicting(_long) and len({f[2].lower()[-4:] for f in _long}) == 1:
            quarter = _best(_long)
        elif not _long and _ended and len({e.lower()[-4:] for e in _ended}) == 1:
            quarter = norm_space(_ended[0])
    # Require a date tied to the event. A covering notice can explicitly
    # identify when the call was held, but its own date is never evidence.
    candidates = []
    date_reason = None
    weekday_mismatch = None
    mismatch_day = None
    rescue_candidates = []
    _EXCL_PAT = (r"(?i)\bboard\b|\bagm\b|\begm\b|general\s+meeting|investor\s+day|plant\s+visit|"
                 r"site\s+visit|record\s+date|\bdividend\b|shareholders?\b|\bconvened\b|\bnclt\b|"
                 r"\bmembers\b|call\s+option")
    _FUTURE_PAT = (r"(?i)\bwill\s+(?:host|hold|conduct|organi[sz]e|be\s+held|meet)\b|"
                   r"\bis\s+scheduled\b|\bis\s+to\s+be\s+held\b|"
                   r"\bnext\s+(?:earnings\s+|conference\s+|investor\s+|analysts?\s+)?call\b")
    _FIG_PAT = r"(?i)(?:\brs\.?\s*[\d]|₹\s*[\d]|\$\s*[\d]|\b[\d][\d,]*\.?\d*\s*(?:crores?|million|billion|lakhs?)\b)"
    _WEEKDAYS = {"monday": 0, "mon": 0, "tuesday": 1, "tue": 1, "tues": 1, "wednesday": 2, "wed": 2,
                 "thursday": 3, "thu": 3, "thur": 3, "thurs": 3, "friday": 4, "fri": 4,
                 "saturday": 5, "sat": 5, "sunday": 6, "sun": 6}
    for pno in seen_pages:
        page = [t for p, t in lines if p == pno]
        title = [j for j, t in enumerate(page[:10]) if TITLE_KW_RE.search(t) or re.search(
            r"(?i)\b(?:press conference|webinar|investors? meet|call duration)\b", t)]
        letter = any(re.match(r"(?i)^(?:dear (?:sir|madam)|yours (?:faithfully|sincerely)|"
                              r"thanking you|to all stock exchanges|sub\s*:)", t) for t in page)
        for idx, text in enumerate(page):
            previous = " ".join(page[max(0, idx - 3):idx])  # 3-line lookback: held-on forms only
            # OCR sometimes prints the ordinal suffix as a quotation mark.
            scan = re.sub(r'(?<=\d)"(?= [A-Za-z]+ \d{4})', ' ', text)
            scan = re.sub(r"(?<=\d)(st|nd|rd|th),(?= [A-Za-z]+,? \d{4})", r"\1 ", scan)
            for kind, pattern in DATE_PATTERNS:
                for m in pattern.finditer(scan):
                    day = _date_from_match(kind, m)
                    if not day:
                        continue
                    prefix = text[:m.start()]
                    wm = re.search(r"(?i)\b(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|"
                                   r"Mon|Tue|Tues|Wed|Thu|Thur|Thurs|Fri|Sat|Sun)\.?,?\s*$", prefix)
                    if wm and _WEEKDAYS[wm.group(1).lower().rstrip(".")] != day.weekday():
                        weekday_mismatch = (f"printed weekday {wm.group(1)} does not match "
                                            f"date {day.isoformat()}")
                        if mismatch_day is None:
                            mismatch_day = day
                        continue
                    if re.search(r"(?i)\b(?:call|concall|meeting|meet|webinar|conference)\b", prefix):
                        rescue_candidates.append((day, text[m.start():m.end()], prefix))
                    context = (previous + " " + prefix).strip()
                    if re.search(r"(?i)\b(?:ended|ending|as on|effective from|as of|signed on|adopted on)"
                                 r"(?: on| as at)?\s*[:, -]*$", context):
                        continue
                    explicit = re.search(r"(?i)\b(?:event date|call date|date */ *time)(?: */ *time)?\s*[: -]*$", context)
                    if re.search(r"(?i)\b(?:rs\.?|inr|\$|crores?|million|billion|lakhs?)\b[^.]{0,40}\bon\s*$", prefix):
                        continue  # a balance-sheet amount dated "on ..." is never the call date
                    _calltok = (r"conference\s+call|earnings\s+(?:conference\s+)?call|"
                                r"investors?'?\s+(?:conference\s+)?call|analysts?'?\s+(?:conference\s+)?call|"
                                r"call(?!\s+option)|webinar|earnings\s+discussion")
                    # pick the thing-word nearest the verb/"on" whose between-text is clean
                    # (an earlier mention in a heading must not poison a later clean cue)
                    m_held = None
                    _dirty_tok = None
                    for _tm in reversed(list(re.finditer(
                            r"(?i)\b(?P<tok>" + _calltok + r"|conference|meets?(?:ing)?)\b", context))):
                        _seg = context[_tm.end():]
                        _vm = re.search(r"(?i)\b(?:held on|conducted on|scheduled (?:for|on)|"
                                        r"took place on|organised|organized)(?:\s+\w+day,?)?\s*$", _seg)
                        if not _vm or len(_seg[:_vm.start()]) > 300 or ". " in _seg[:_vm.start()]:
                            continue
                        if _dirty_tok is None:
                            _dirty_tok = _tm
                        if not re.search(_EXCL_PAT, _seg[:_vm.start()]) \
                                and not re.search(_FIG_PAT, _seg[:_vm.start()]):
                            m_held = _tm
                            break
                    m_held = m_held or _dirty_tok
                    # the bare "on" form: one line only (or the previous line ending in
                    # "on"/weekday when the date wraps to this line), never with a bare meeting
                    _bare_src = prefix
                    _bare_cands = [prefix]
                    if idx and re.search(r"(?i)\b(?:on(?:\s+\w+day,?)?|\w+day,?)\s*$", page[idx - 1]) \
                            and ". " not in ((page[idx - 1] + " " + prefix)):
                        _bare_cands.append(page[idx - 1] + " " + prefix)
                    m_bare = None
                    for _bs in _bare_cands:
                        for _tm in reversed(list(re.finditer(r"(?i)\b(?P<tok>" + _calltok + r")\b", _bs))):
                            _seg = _bs[_tm.end():]
                            _om = re.search(r"(?i)\bon(?:\s+\w+day,?)?\s*$", _seg)
                            if _om and len(_seg[:_om.start()]) <= 80 and ". " not in _seg[:_om.start()]:
                                m_bare = _tm
                                _bare_src = _bs
                                break
                        if m_bare:
                            break
                    held = m_held or m_bare
                    held_strong = bool(m_bare) or bool(
                        m_held and re.search(r"(?i)call|webinar|discussion", m_held.group("tok")))
                    # Judge the whole text the cue used: the held form may read three lines
                    # back, the bare form its own line(s). The date counts only when the
                    # call/meeting itself is the thing held, in the past, with nothing
                    # between the thing-word and the verb (or its "on") that is another
                    # event, a figure, or a banned bare-form word.
                    _span_src = context if m_held else (_bare_src.strip() if m_bare else
                                                        ((page[idx - 1] if idx else "") + " " + prefix).strip())
                    _span = _span_src[_span_src.rfind(". ") + 2:] if ". " in _span_src else _span_src
                    _between = ""
                    if m_held:
                        _vm = re.search(r"(?i)\b(?:held on|conducted on|scheduled (?:for|on)|"
                                        r"took place on|organised|organized)\b", context[m_held.end("tok"):])
                        _between = context[m_held.end("tok"):m_held.end("tok") + _vm.start()] if _vm else ""
                    elif m_bare:
                        _om = re.search(r"(?i)\bon\b", _bare_src[m_bare.end("tok"):])
                        _between = _bare_src[m_bare.end("tok"):m_bare.end("tok") + _om.start()] if _om else ""
                    _between_excl = bool(re.search(_EXCL_PAT, _between))
                    if m_bare and not m_held:
                        _stop = {"the", "a", "an", "and", "or", "for", "with", "to", "of", "at", "by",
                                 "was", "is", "are", "were", "be", "been", "its", "our", "your",
                                 "analyst", "analysts", "investor", "investors"}
                        _noparen = re.sub(r"\([^)]*\)", " ", _between)
                        _bwords = [w for w in re.findall(r"[A-Za-z]+", _noparen)
                                   if len(w) > 1 and not w[:1].isupper() and w.lower() not in _stop]
                        _bare_bad = len(_bwords) > 3 or any(
                            w in {"results", "published", "stood", "scheduled", "intimation", "next", "to", "be"}
                            for w in re.findall(r"[a-z]+", _between.lower()))
                    else:
                        _bare_bad = False
                    bad_event = bool(
                        re.search(_FUTURE_PAT, _span)
                        or re.search(r"(?i)\b(?:after|following)\s+(?:the\s+)?"
                                     r"(?:board\s+meeting|meeting\s+of\s+(?:the\s+)?board)\b", _between)
                        or re.search(_FIG_PAT, _between)
                        or _between_excl
                        or _bare_bad
                        or (re.search(_EXCL_PAT, _span)
                            and not (held_strong and not _between_excl))
                        or (m_held and not held_strong
                            and not re.search(r"(?i)analyst|investor|institutional|earnings", context)))
                    if bad_event:
                        held = None
                    if re.search(r"(?i)\b(?:accounting standard|ind[- ]?as|digitally signed|period ending|"
                                 r"quarter end(?:ed|ing)?|year end(?:ed|ing)?)\b", prefix) and not held:
                        continue
                    dist = min((abs(j-idx) for j in title), default=99)
                    standalone = re.fullmatch(r"(?i)[\s{|:,–-]*(?:date\s*:?\s*|(?:on )?(?:\w+day,? *)?|"
                                              r"\d\d?:\d\d [ap]m |[a-z]{3,20}, )", prefix)
                    in_speech = any(re.match(r"(?i)^(?:moderator|operator) *:", t) for t in page[:idx])
                    header = idx <= 3 and any(re.search(
                        r"(?i)\b(?:ltd|limited|moderator|management|analyst)\b", t) for t in page[:6])
                    block = not letter and not in_speech and idx < 10 and (dist <= 4 or header)
                    if pno == title_page and idx < 10 and not letter and not in_speech \
                            and standalone and len(text) <= 40 and wm:
                        block = True  # a lone weekday-date line on the title page (205)
                    if idx == 0 and re.fullmatch(r"[\w. ]+ - ", prefix) and any(
                            "moderator" in t.lower() for t in page[1:4]):
                        standalone = True
                    if (explicit and not letter and idx < 12) or (held and (pno < title_page or idx < 18)):
                        # a strong cue (call named) always beats a weaker meeting cue
                        rank = 0 if explicit else (2 if held_strong else 3)
                    elif block and not bad_event and (standalone or (idx in title and len(text) < 110
                            and not re.search(r"(?i)quarter|ended|ending|results for", prefix))):
                        rank = 1
                    else:
                        continue
                    candidates.append((rank, pno != title_page, dist, idx, day, text[m.start():m.end()]))
    if not candidates and mismatch_day is not None:
        # a wrong printed weekday is rescued when the same date is printed again
        # as the call/meeting date without the wrong weekday
        for _d, _printed, _pfx in rescue_candidates:
            if _d == mismatch_day and not re.search(_EXCL_PAT, _pfx):
                candidates.append((4, True, 99, 99, _d, _printed))
                break
    date_printed = date_iso = None
    if candidates:
        *_, day, date_printed = min(candidates)
        date_iso = day.isoformat()
        if known_at:
            try:
                filed = _dt.date.fromisoformat(str(known_at)[:10])
            except ValueError:
                date_reason = "invalid filing date"
            else:
                gap = (filed - day).days
                if not 0 <= gap <= 45:
                    date_reason = "call after filing" if gap < 0 else "call more than 45 days before filing"
            if date_reason:
                date_printed = date_iso = None
    else:
        date_reason = weekday_mismatch or "no date tied to the call"
    # company as printed
    def clean_company(s):
        s = norm_space(s).strip(' "\'“”‘’:-–—|,')
        s = re.sub(r"(?i)^(transcript\s+of\s+|transcript\s*[-:]\s*)", "", s).strip(' "\'“”‘’:-–—|,')
        s = re.sub(r"(?i)\s+[1-4]\s*q\s*fy\s*['’]?\s*\d{2,4}.*$", "", s)
        s = re.sub(r"(?i)\s+(?:first|second|third|fourth)\s+quarter\b.*$", "", s)
        s = re.sub(r"(?i)\s+(earnings?|conference|call|transcript|results?|q\d|h\d|quarter|edited|analysts?'?\s+meet|"
                   r"investors?\s+(?:call|update|meet)|post\s+results).*$", "", s).strip(' "\'“”‘’:-–—|,')
        # a cut can leave the next phrase's first word behind ("... Limited First")
        s = re.sub(r"(?i)(?:\s+(?:first|second|third|fourth|edited|final))+\s*$", "", s).strip(' "\'“”‘’:-–—|,')
        s = re.sub(r"(?i)(limited|ltd\.?)\s+\S*[®™].*$", r"\1", s)
        s = re.sub(r"(?i)(limited|ltd)\s*'s$", r"\1", s)
        return s
    company = None
    bad_co = re.compile(r"(?i)^(the manager|the vice|bse|national stock|listing|exchange|mumbai|dalal|phiroze|"
                        r"to,?$|dear|sub|ref|scrip|security|cin|tel|fax|email|website|registered|corporate|"
                        r"management|analyst|moderator|participant|speaker|he|she|we|it|they|this|that|there|"
                        r"our|your|i\b|so\b|and|but|as\b|at\b|in\b|on\b|for\b|with|will|would|has|have|is\b|are\b|"
                        r"was\b|were\b|you\b|their|its\b|his\b|her\b|welcome|thank|please|good)\b")
    _CO_SUFFIX = {"limited", "ltd", "inc", "corp", "corporation", "company", "and", "&", "of", "the", "for", "de"}
    # designation/title words: a candidate holding one is a participant-grid or
    # title fragment, not the printed company name
    _CO_REJECT = {"officer", "director", "ceo", "cfo", "coo", "cto", "chief", "managing", "chairman",
                  "chairperson", "president", "secretary", "relations", "compliance", "manager", "head",
                  "founder", "promoter", "call", "earnings", "conference", "transcript", "edited",
                  "quarter", "webinar", "event", "date"}

    def _co_reject(cand):
        for w in cand.split():
            lw = re.sub(r"[^A-Za-z0-9]", "", w).lower()
            if lw in _CO_REJECT or re.fullmatch(r"q[1-4]|h[12]|fy\d{2,4}|\d+[a-z]+[0-9a-z]*", lw):
                return True
        return False

    def _co_substantive(cand):
        return [w for w in cand.split()
                if re.sub(r"[^A-Za-z]", "", w).lower() and re.sub(r"[^A-Za-z]", "", w).lower() not in _CO_SUFFIX]

    _CO_FRAG_START = {"of", "and", "securities", "stock", "brokers", "brokerage", "broking"}

    def _co_fragment_start(cand):
        # a name beginning with a suffix/connecting word is the tail of a
        # longer printed name ("of Kopran Limited", "& Stock Brokers Limited",
        # the host firm's wrapped second line "Securities India Private Limited")
        toks = cand.split()
        if not toks:
            return True
        first = toks[0].strip('("\'“”‘’')
        return first == "&" or re.sub(r"[^A-Za-z]", "", first).lower() in _CO_FRAG_START

    def _co_one_letter(cand):
        # spaced-out logo lettering ("SEAMEC LIMITED C H O R L L") is no name
        return sum(1 for w in cand.split() if len(re.sub(r"[^A-Za-z]", "", w)) == 1) >= 3

    def _co_valid(cand):
        _end_toks = [re.sub(r"[^A-Za-z]", "", w).lower() for w in cand.split()]
        return bool(3 <= len(cand) <= 90 and 1 <= len(cand.split()) <= 10 and re.search(r"[A-Za-z]", cand)
                    and not re.search(r"[^\x00-\x7F]|\|", cand)
                    and not (_end_toks and _end_toks[-1] in ("and", "of", "the", "for", "de", ""))
                    and _co_substantive(cand) and not bad_co.match(cand)
                    and "," not in cand and not re.search(r"\s[-–—]\s|\s[-–—]\S|[^.\s][-–—]\s", cand)
                    and not (cand.endswith(".") and not re.search(r"(?i)\b(?:ltd|corp|inc)\.$", cand))
                    and not _co_reject(cand) and not _co_fragment_start(cand) and not _co_one_letter(cand)
                    and all(w.strip('("“”.,\'')[:1].isupper() or w.lower() in ("of", "and", "&", "(", "the", "for", "de")
                            or w.isupper() or w.strip('("“”.,\'').isdigit()
                            for w in cand.split() if w.strip('("“”.,\'')))

    def _co_norm(cand):
        return tuple(w for w in (re.sub(r"[^a-z0-9]", "", x.lower()) for x in cand.split())
                     if w and w not in ("limited", "limite", "limit", "ltd", "corp", "corporation", "inc", "private", "pvt"))

    co_state = {"ambiguous": False}

    def pick_company(cand_lines):
        """Company from printed title-page lines, joining a wrapped next line
        when the name wraps ("...Corporation" / "Limited"). Round 9 proof
        tiers: a candidate proved by a title-keyword or quoted title line
        outranks unproved ones (most-substantive-wins alone picked host-broker
        fragments and logo tails); among proved candidates a fuller name that
        contains the others wins. If two distinct candidates stand and none
        is proved, the company stays empty rather than guessing. A candidate
        of suffix words alone ("Limited") is no company."""
        def _ok_line(t):
            if COVER_LETTER_RE.match(t) or FIELD_RE.match(t):
                return False
            if re.match(r"(?i)^(participating\s+members|management|corporate\s+participants|analyst|participants|"
                        r"speakers?\s+and)", t):
                return False
            if ":" in t and not TITLE_KW_RE.search(t):
                return False
            if HONORIFIC_START.match(t):
                return False
            return len(t) <= 140

        seqs = []
        oks = [_ok_line(t) for t in cand_lines]
        for i, t in enumerate(cand_lines):
            if oks[i]:
                seqs.append((t, i))
            # join a wrapped name only: a line already ending in Limited/Ltd is
            # complete, and the next line is a separate title/logo element. A
            # wrap shows itself: the first line ends in "&"/"and", or the next
            # line begins with a suffix word ("Limited", "Corporation ...").
            if i + 1 < len(cand_lines) and oks[i] and oks[i + 1] \
                    and not re.search(r"(?i)\b(?:limited|ltd\.?)\.?\s*[\"'”’)]*\s*$", t) \
                    and (re.search(r"(?i)(?:&|\band)\s*[\"'”’)]*\s*$", t)
                         or re.match(r"(?i)\s*[\"'“”‘’(\[]*\s*(?:limited|ltd\.?|corporation|corp\.?|inc\.?|company)\b", cand_lines[i + 1])) \
                    and len(t) + len(cand_lines[i + 1]) <= 180:
                seqs.append((t + " " + cand_lines[i + 1], i))
        records = []
        for t, i in seqs:
            if not re.search(r"(?i)\b(limited|ltd\.?|bank|corporation|corp\.?|company)\b", t):
                continue
            cand = clean_company(t)
            # handle "Bank of Baroda" style without a suffix cut
            mb = re.match(r"(?i)^((?:the\s+)?(?:state\s+)?bank\s+of\s+[A-Z][A-Za-z&.\s]{1,40}?)(?=\s+(?:q\d|h\d|earnings|conference|call|results|analysts|investors|transcript|on\b|held\b|at\b|,|$))", cand)
            if mb:
                cand = norm_space(mb.group(1))
            if not _co_valid(cand):
                continue
            proved = bool(TITLE_KW_RE.search(t)) or t.lstrip()[:1] in ('"', "“", "‘", "'")
            records.append((cand, i, proved, t))
        if not records:
            return None
        proved_pool = [r for r in records if r[2]]
        if proved_pool:
            pool = proved_pool
        else:
            # unproved only: a host/broker firm's own name is never the company
            pool = [r for r in records
                    if not re.search(r"(?i)\b(securities|stock brokers|brokerage|broking)\b", r[3])]
        if not pool:
            return None
        distinct = {}
        for r in pool:
            distinct.setdefault(_co_norm(r[0]), []).append(r)

        def _best_variant(recs):
            return max(recs, key=lambda r: (len(r[0].split()), -r[1]))[0]

        co_state["proved"] = bool(proved_pool)
        if len(distinct) == 1:
            return _best_variant(next(iter(distinct.values())))

        def _subseq(a, b):
            j = 0
            for x in b:
                if j < len(a) and x == a[j]:
                    j += 1
            return j == len(a)

        supers = [nm for nm in distinct
                  if all(_subseq(other, nm) for other in distinct if other != nm)]
        if proved_pool and len(supers) == 1:
            return _best_variant(distinct[supers[0]])
        co_state["ambiguous"] = True
        return None

    def _signoff_company():
        """The cover letter's sign-off ("For <Company Limited>") prints the
        exact legal name; when every sign-off agrees it outranks title-page
        fragments and logo tails. A name wrapped onto the next line joins."""
        found = {}
        for _i, (_pno, t) in enumerate(lines):
            m = re.match(r"(?i)^for\s*,?\s+([A-Z0-9][^:]{2,88})$", t.strip())
            if not m:
                continue
            cand = clean_company(m.group(1))
            _ends_suffix = bool(cand.split()) and re.sub(r"[^a-z]", "", cand.split()[-1].lower()) in \
                ("limited", "ltd", "corporation", "corp", "inc", "company", "bank")
            if not _ends_suffix and _i + 1 < len(lines) and lines[_i + 1][0] == _pno:
                nxt = lines[_i + 1][1].strip()
                if nxt and len(nxt) <= 100 and ":" not in nxt and not FIELD_RE.match(nxt) \
                        and not COVER_LETTER_RE.match(nxt):
                    joined = clean_company(m.group(1) + " " + nxt)
                    if _co_valid(joined) and _co_valid(cand) \
                            and all(w in [re.sub(r"[^a-z0-9]", "", x.lower()) for x in joined.split()]
                                    for w in _co_norm(cand)):
                        cand = joined
            # A truncated signature can run into the signer's name.
            # Only a legal suffix and a title witness can corroborate it.
            cand = re.sub(r"(?i)^m/s\.?\s+", "", cand)
            witness = _co_norm(cand)[:1]
            if (_co_valid(cand) and re.search(r"(?i)\b(?:limited|ltd|corporation|corp|inc|company|bank)\.?$", cand)
                    and witness and any(witness[0] in _co_norm(other)
                            for _, other in lines if not re.match(r"(?i)^for\b", other))):
                found.setdefault(_co_norm(cand), []).append(cand)
        if len(found) == 1:
            return max(next(iter(found.values())), key=lambda c: len(c.split()))
        return None
    titled = [t for _, t in tlines if TITLE_KW_RE.search(t) or re.search(r"(?i)\b(limited|ltd|bank)\b", t)]
    # consecutive title-page lines, so a wrapped name joins its real next line;
    # the cover letter's "For <Company>" sign-off prints the exact legal name.
    # A fuller proved title name containing the sign-off wins over the sign-off.
    co_state["proved"] = False
    company_title = pick_company([t for _, t in tlines])
    title_proved = co_state["proved"]
    company_sign = _signoff_company()
    company = None
    if company_title and company_sign:
        # the title / page header leads; the sign-off only confirms it or
        # completes a title that lost words to wrapping
        _tn, _sn = _co_norm(company_title), _co_norm(company_sign)
        _fold = lambda nm: tuple(w.replace("l", "i") for w in nm)

        def _within(a, b):
            j = 0
            for x in b:
                if j < len(a) and x == a[j]:
                    j += 1
            return j == len(a)

        _doc_words = Counter(w for pg in raw_pages for r in pg for w in re.findall(r"[a-z0-9]+", r["text"].lower()))
        _page_words = set(w for _, t in tlines for w in re.findall(r"[a-z0-9]+", t.lower()))

        def _support(nm):
            return min((_doc_words[w] for w in nm), default=0)

        _cs, _ct = "".join(_sn), "".join(_tn)
        if _fold(_tn) == _fold(_sn) or _within(_sn, _tn) or _ct == _cs:
            company = company_title
        elif _within(_tn, _sn):
            company = company_sign
        elif len(_tn) == len(_sn) and all(a == b or a + "s" == b for a, b in zip(_tn, _sn)):
            company = company_sign  # the title only drops a plural "s" of the legal name
        elif len(_tn) == 1 and len(_tn[0]) >= 3 and _tn[0] == "".join(w[0].lower() for w in company_sign.split()
                                                            if w.lower() not in ("and", "of", "limited", "ltd", "ltd."))[:len(_tn[0])]:
            company = company_sign  # the title prints the initials of the sign-off's name
        elif difflib.SequenceMatcher(None, _ct, _cs).ratio() >= 0.85:
            # one of the two is misprinted: the spelling the document itself repeats
            company = company_sign if _support(_sn) > _support(_tn) else company_title
        elif title_proved:
            company = company_title
        elif _sn and all(w in _page_words for w in _sn):
            company = company_sign
        else:
            co_state["ambiguous"] = True
    else:
        company = company_title or company_sign
    if not company and not co_state["ambiguous"]:
        # title line without a legal suffix, e.g. "Fractal Q1 FY2027 Earnings Conference Call"
        for t in titled:
            cand = clean_company(t)
            if 2 <= len(cand) <= 60 and 1 <= len(cand.split()) <= 6 and _co_substantive(cand) and not bad_co.match(cand) \
                    and not _co_fragment_start(cand) and not _co_one_letter(cand) and not _co_reject(cand) \
                    and not TITLE_KW_RE.match(cand) and not re.match(r"(?i)^(q\d|h\d|transcript|conference|earnings)", cand) \
                    and all(w.strip('("“”.,\'')[:1].isupper() or w.lower() in ("of", "and", "&", "the", "for")
                            for w in cand.split() if w.strip('("“”.,\'')):
                company = cand
                break
    if not company and not co_state["ambiguous"]:
        company = pick_company([t for _, t in lines])
    if not company and not co_state["ambiguous"]:
        # e.g. "Bank of Baroda" without a suffix on the title page
        joined = " ".join(t for _, t in lines)
        mb = re.search(r"\b([A-Z][A-Za-z&.]+\s+Bank(?:\s+of\s+[A-Z][A-Za-z]+)?)\b", joined)
        if mb:
            company = norm_space(mb.group(1))
    if not company:
        # A company on a title line confirmed independently in the welcome
        # or in the legal name after a director's designation.
        title = " ".join(t for _, t in tlines[:4]).strip('“" ')
        m = re.match(r"([A-Z][\w.&' ]{2,55}?) Q[1-4]\b.*?(?:Results|Earnings) Conference Call", title, re.I)
        if m and _co_valid(m[1]) and not bad_co.match(m[1]):
            name = m[1]
            pattern = re.escape(name).replace(r"\&", "(?:and|&)")
            if re.search(r"(?i)\bwelcome\b.{0,100}?\b" + pattern + r"\b", _early):
                company = name
            elif legal := re.search(r"(?i), (" + pattern + r" (?:Limited|Ltd\.?))(?= |$)", _early):
                company = legal[1]
    if not quarter and not _stale:
        m = re.search(r"(?i)\bperformance of the company for (Q[1-4], 20\d\d)\b", _early)
        reverse = re.search(r"(?i)\bFY(\d\d) (Q[1-4]) - Earnings Call\b", _early)
        if m:
            quarter = m[1]
        elif reverse:
            witness = re.search(r"(?i)\b(" + reverse[2] + r" and FY" + reverse[1] + r") Earnings\b", _early)
            if witness:
                quarter = witness[1]
    # The legal suffix bounds the issuer. Check wrapped or mixed-case
    # titles against the actual title lines, never the ticker.
    title_rows = [t.strip('"“” ') for p, t in lines if p == title_page][:6]
    if company:
        company = re.sub(r"(?i)(\b(?:limited|ltd\.?)) (?:institutional )?investors?$", r"\1", company)
        company = re.sub(r"(?i)(\b(?:limited|ltd\.?)) institutional$", r"\1", company)
    for j, row in enumerate(title_rows):
        if company and re.fullmatch(r"[a-z][a-z]*[A-Z]\w* " + re.escape(company), row):
            company = row
        if company and row.endswith(" Limited") and company.startswith(row + " ") and re.search(r"[~�]", company):
            company = row
        if not company and re.fullmatch(r"[A-Z][\w&. ]{2,65} Limited", row) and (
                j+1 < len(title_rows) and TITLE_KW_RE.search(title_rows[j+1])
                and row.lower() + " call" in _early.lower()):
            company = row
        if company and j and row.startswith(company) and re.search(r", and [A-Z]\w+$", title_rows[j-1]):
            prefix = title_rows[j-1]
            if re.search(r"(?i)\b(?:ltd\.?|limited),", prefix):
                company = prefix + " " + company
    # A legal name directly above an event heading or preceding
    # "Analyst Meet" outranks a person signing or a parent in the roster.
    for i, row in enumerate(title_rows[:3]):
        direct = re.fullmatch(r"(.+? Limited) Analyst Meet", row, re.I)
        if direct:
            company = direct[1]
            break
        if (i+1 < len(title_rows) and re.fullmatch(r"[A-Z][\w&. ]{2,65} Limited", row)
                and (re.match(r"(?i)^FY\s*\d+ Earnings Conference Call", title_rows[i+1])
                     or not company and row.lower() in _early.lower().split("moderator:")[-1]
                     and "moderator:" in _early.lower())):
            company = row
            break
    if not quarter and not _stale:
        opening = norm_space(" ".join(t for _, t in tlines[:45]))
        q = re.search(r"(?i)\bdiscuss the (first|second|third|fourth) quarter FY(\d\d)\b", opening)
        if q:
            printed = "Q" + str(["first", "second", "third", "fourth"].index(q[1].lower()) + 1) + " FY" + q[2]
            if printed in opening:
                quarter = printed
    return {"company_printed": company, "call_date_reason": date_reason, "call_date_printed": date_printed,
            "call_date_iso": date_iso, "reader_date": date_iso, "reader_date_printed": date_printed,
            "reader_date_reason": date_reason,
            "call_date_candidates": extract_date_candidates(raw_pages, n_pages),
            "quarter_printed": quarter, "title_page": title_page}


# ---------------------------------------------------------------------------------------------
# printed date candidates (step 1 of the two-witness date rule)
# ---------------------------------------------------------------------------------------------

_CAND_MONTHS = MONTHS
_CALL_WORD_PAT = (
    r"(?:earnings?\s+(?:conference\s+)?(?:call|meeting|webinar|release)|"
    r"(?:conference|analyst|analysts|investor|investors)\s+(?:conference\s+)?call|"
    r"conference\s*/\s*earnings?\s+call|earnings?\s*/\s*conference\s+call|"
    r"conference\s+(?:or\s+)?earnings?\s+call|results?\s+call|"
    r"(?:analysts?|investors?|institutional\s+investors?)\s+earnings?\s+call|"
    r"(?:analysts?|investors?|institutional\s+investors?)"
    r"(?:\s+(?:and|&)\s+|\s*[/&,-]\s*)?(?:analysts?|investors?)?"
    r"\s*(?:conference\s+)?(?:call|meeting|meet|webinar|conference)|"
    r"analyst\s*/\s*investor\s+meet|investor\s*/\s*analyst\s+meet|"
    r"analysts?'?\s+(?:conference\s+)?meet|investors?'?\s+(?:conference\s+)?meet|"
    r"virtual\s+meeting|virtual\s+meet|earnings?\s+discussion|earnings?\s+webinar|"
    r"conference\s+webinar|webinar|press\s+conference|con[\s-]?call|meeting|conference)"
)
_HELD_PAT = r"(?:held|conducted|hosted|organi[sz]ed|arranged|took\s+place)"
_CALL_WHEN = (r"(?:\s*,\s*|\s+)(?:(?:on|at|for)\b(?:\s+the)?(?:\s+\w+day\b)?"
              r"|\w+day\b)")
_STRONG_A = re.compile(
    r"(?i)\b" + _CALL_WORD_PAT + r"\b[^.!?]{0,150}?\b" + _HELD_PAT + r"\b"
    r"[^.!?]{0,70}?" + _CALL_WHEN + r"\s*[,:\-–]?\s*$")
_STRONG_B = re.compile(
    r"(?i)\b" + _HELD_PAT + r"\b[^.!?]{0,110}?\b" + _CALL_WORD_PAT + r"\b"
    r"[^.!?]{0,60}?" + _CALL_WHEN + r"\s*[,:\-–]?\s*$")
_EXCL_CUE_RE = re.compile(
    r"(?i)\b(?:board|agm|egm|general\s+meeting|shareholders?|record\s+date|dividend|investor\s+day|"
    r"plant\s+visit|site\s+visit|call\s+option|nclt|creditors?|tribunal|court|auditors?|committee)\b")
_OTHER_BOARD = re.compile(
    r"(?i)\b(?:board\s+meeting|meeting\s+of\s+(?:the\s+)?board|board\s+of\s+directors|"
    r"board\s+(?:meeting\s+)?(?:held|approved|considered)|outcome\s+of\s+(?:the\s+)?board)\b")
_OTHER_QUARTER = re.compile(
    r"(?i)(?:\b(?:quarter|half[- ]?year|period|year|9m|6m|nine\s+months?|six\s+months?|three\s+months?|"
    r"months?)\b[^.!?]{0,70}?\b(?:ended|ending)\b)|"
    r"(?:\b(?:results\s+for\s+(?:the\s+)?(?:quarter|year|period)|for\s+the\s+(?:quarter|year|period))\b)")
_OTHER_QUARTER_BEFORE = re.compile(
    r"(?i)(?:\b(?:ended|ending)\b[^.!?]{0,30}$|\bas\s+(?:at|of|on)\s*$|"
    r"\b(?:quarter|half[- ]?year|period|year)\s+end(?:ed|ing)?\s*$)")
_OTHER_RECORD = re.compile(r"(?i)\brecord\s+date\b")
# a date in a sentence about a future or changed call proves nothing about when this call was held
_FUTURE_CALL_RE = re.compile(
    r"(?i)\b(?:postponed|rescheduled|preponed|cancelled|"
    r"will\s+(?:now\s+)?(?:be\s+(?:held|conducted|hosted|organi[sz]ed|arranged)|discuss|take\s+place)|"
    r"(?:is|are|was|were|has\s+been|have\s+been|will\s+be|shall\s+be|to\s+be)\s+(?:now\s+)?(?:scheduled|to\s+be\s+held)|"
    r"next\s+(?:[\w-]+\s+){0,3}(?:call|conference))\b")
_LETTER_DATES_RE = re.compile(
    r"(?i)\bletters?\s+dated\s+(?:(?:[a-z]+\s*\d{1,2}|\d{1,2}[^,;.]{0,14}),?\s*\d{4}\s*(?:,|and|&)\s*)*$")
_SENT_END_RE = re.compile(r"(?<=[a-z0-9)]{2}[.!?])\s+")
_OTHER_LETTER = re.compile(
    r"(?i)(?:^|\b)(?:letters?\s+dated\b|intimations?\s+dated\b|"
    r"(?:our|earlier|above)\s+(?:letters?|intimations?|communications?)\b|"
    r"letter\s+date\b|signed\s+on\b|"
    r"(?:with\s+)?reference\s+to\s+(?:our|the)\s+letter\b)")
_DATE_LABEL_RE = re.compile(r"(?i)(?:^|\b)date\s*[:：]")
_NOTE_RE = re.compile(
    r"(?i)\b(?:prevail|discrepancy|uploaded|recordings?|recorded|edited|disclaimer|forward[- ]looking|"
    r"e&oe)\b")
_FOOTER_RE = re.compile(
    r"(?i)(?:all\s+rights\s+reserved|reproduction|©|copyright|page\s+\d+\s+of\s+\d+|^\s*\d+\s*$)")
_CAND_TITLE_KW_RE = re.compile(
    r"(?i)(?:" + TITLE_KW_RE.pattern.replace("(?i)", "", 1) + r")|"
    r"webinar|web\s*cast|press\s+conference|con[\s-]?call|earnings?\s+release|"
    r"earnings?\b|investor\s+call|analyst\s+call|virtual\s+meeting|"
    r"(?:investors?|analysts?|institutional\s+investors?)\s+(?:meeting|meet|call)")


def _parse_candidate_date(kind, m):
    """Return (dt.date|None, year, month, day) for a DATE_PATTERNS match."""
    try:
        if kind == "dmy_word":
            d, mon, y = int(m.group(1)), MONTHS[m.group(2).lower().rstrip(".")], int(m.group(3))
        elif kind == "mdy_word":
            mon, d, y = MONTHS[m.group(1).lower().rstrip(".")], int(m.group(2)), int(m.group(3))
        else:
            a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if y < 100:
                y += 2000 if y < 80 else 1900
            d, mon = a, b
            if mon > 12 and d <= 12:
                d, mon = b, a
        if not (1 <= d <= 31 and 1 <= mon <= 12 and 1800 <= y <= 2200):
            return None, None, None, None
        return _dt.date(y, mon, d), y, mon, d
    except Exception:
        return None, None, None, None


def _candidate_scan_rows(raw_pages, max_pages: int = 4):
    """Yield (pno, page_rows, row_idx, row, header_only) for the first max_pages
    pages (title blocks, cover letters, page headers and footers), plus running
    page headers on later pages: repeated top-of-page rows (same text after
    digit masking on two or more pages)."""
    pages = list(raw_pages or [])
    top_counts = Counter()
    for pg in pages:
        for row in pg[:3]:
            t = norm_space(row.get("text") or "")
            if t:
                top_counts[re.sub(r"\d+", "#", t.lower())] += 1
    for pi, pg in enumerate(pages):
        if not pg:
            continue
        pno = pg[0].get("pno", pi + 1)
        if pno <= max_pages:
            for idx, row in enumerate(pg):
                yield pno, pg, idx, row, False
        else:
            for idx, row in enumerate(pg[:3]):
                t = norm_space(row.get("text") or "")
                key = re.sub(r"\d+", "#", t.lower())
                if t and top_counts.get(key, 0) >= 2:
                    yield pno, pg, idx, row, True


def _page_speech_start(page_texts):
    """Index of the first dialogue row on a page, or None when the page has no dialogue."""
    for i, t in enumerate(page_texts):
        if re.match(r"(?i)^(?:moderator|operator|management|analyst|participant|speaker)\s*:", t):
            return i
    head_low = " ".join(page_texts[:25]).lower()
    if re.search(r"\b(?:dear\s+(?:sir|madam)|subject\s*:|sub\s*:|transcript\s+of|intimation|"
                 r"pursuant\s+to\s+regulation)\b", head_low):
        return None  # cover letters/front matter are not dialogue
    for i, t in enumerate(page_texts):
        if i > 4 and re.match(r"^[A-Z][A-Za-z .,'&'-]{2,45}\s*:(?:\s|$)", t) and not re.match(
                r"(?i)^(?:sub|subject|ref|reference|date|dated|to|dear|scrip|security|cin|tel|fax|e-?mail|"
                r"url|web|website|for|yours|thanking|text|source|highlights|registered|regd|office|corporate|"
                r"gst|membership|company|secretary|compliance|encl|annexure|exchange|bse|nse|listing|"
                r"symbol|isin|kind\s+attn|pursuant|regulation|through|manager|deptt?|department)\b", t):
            return i
    return None


def _candidate_segment(page_texts, idx, row_text, start, prev_end):
    if prev_end is not None:
        base = row_text[prev_end:start]
    else:
        base = row_text[:start]
        if idx > 0:
            prev = page_texts[idx - 1]
            # keep the tail of the previous line; cut after a prior printed date
            tail = prev[-180:]
            prev_dates = []
            for kind, pat in DATE_PATTERNS:
                for pm in pat.finditer(tail):
                    prev_dates.append(pm.end())
            if prev_dates:
                tail = tail[max(prev_dates):]
            base = tail + " " + base
    parts = re.split(r"(?<=[.!?])\s+", base)
    seg = parts[-1] if parts else base
    return seg[-320:]


def extract_date_candidates(raw_pages, n_pages=None, max_pages: int = 4) -> list[dict]:
    """Collect ALL printed dates of the first four pages and running page headers.

    No choosing: every occurrence is kept with page, words around it and its cue
    class. Cue classes:
      strong     -- an explicit call/meet held-on phrase ("conference call held on ...")
      weak       -- title, header or subject line (or a call-related transcript note)
      other event-- board meeting, quarter/period end, record date, letter date,
                    page footer, speech date or any other printed date
    """
    out = []
    top_counts = Counter()
    for pg in (raw_pages or []):
        for row in pg[:3]:
            t = norm_space(row.get("text") or "")
            if t:
                top_counts[re.sub(r"\d+", "#", t.lower())] += 1
    month_names = "|".join(sorted(MONTHS, key=len, reverse=True))
    wrap_tail = re.compile(r"(?i)(?:\b\d{1,2}(?:st|nd|rd|th)?\s+(?:" + month_names + r")\.?|"
                           r"\b(?:" + month_names + r")\s+\d{1,2}(?:st|nd|rd|th)?,?|"
                           r"\b(?:" + month_names + r")\.?|"
                           r"\b\d{1,2}(?:st|nd|rd|th)?|\b\d{1,2}[./-]\d{1,2}[./-])\s*$")
    wrap_next = re.compile(r"(?i)\s*(?:\d{1,4}|(?:" + month_names + r")\b)")
    for pno, pg, idx, row, header_only in _candidate_scan_rows(raw_pages, max_pages):
        text = norm_space(row.get("text") or "")
        if not text:
            continue
        page_texts = [norm_space(x.get("text") or "") for x in pg]
        speech_start = _page_speech_start(page_texts)
        title_near = any(_CAND_TITLE_KW_RE.search(t) for t in page_texts[max(0, idx - 10):idx + 4])
        row_title_kw = bool(_CAND_TITLE_KW_RE.search(text))
        in_speech_row = (speech_start is not None and idx >= speech_start
                         and not (idx <= 6 and (title_near or row_title_kw) and len(text) <= 130))
        sources = [(text, None)]
        if idx + 1 < len(pg) and wrap_tail.search(text):
            nxt = page_texts[idx + 1]
            if wrap_next.match(nxt):
                sources.append((text + " " + nxt, len(text)))
        hits = []
        for src_text, cross_after in sources:
            for kind, pattern in DATE_PATTERNS:
                for m in pattern.finditer(src_text):
                    if cross_after is not None and m.end() <= cross_after:
                        continue
                    if any(not (m.end() <= h[0] or m.start() >= h[1]) for h in hits):
                        continue
                    day, y, mon, d = _parse_candidate_date(kind, m)
                    if day is None:
                        continue
                    hits.append((m.start(), m.end(), kind, m, day, y, mon, d, src_text))
        hits.sort(key=lambda h: h[0])
        for hi, (start, end, kind, m, day, y, mon, d, src_text) in enumerate(hits):
            prev_end = hits[hi - 1][1] if hi else None
            seg = _candidate_segment(page_texts, idx, src_text, start, prev_end)
            right = src_text[end:end + 100]
            printed = norm_space(src_text[start:end])
            if re.fullmatch(r"\d{1,2}[./-]\d{1,2}[./-]\d{2}", printed) and (
                    re.search(r"\b[0-9a-f]{10,}\b", src_text, re.I) or
                    "DN:" in src_text or "pseudonym" in src_text.lower()):
                continue
            low_seg = seg.lower()
            low_row = src_text.lower()
            # local window for context subtypes
            nearby_prev = " ".join(page_texts[max(0, idx - 2):idx])
            nearby = (nearby_prev + " " + src_text).lower()
            y0 = row.get("y0")
            is_footer = bool(
                (y0 is not None and y0 >= 760) or
                (idx >= len(pg) - 1 and _FOOTER_RE.search(src_text)) or
                (y0 is not None and y0 >= 700 and _FOOTER_RE.search(src_text)))
            is_top_header = bool(
                (header_only and len(src_text.split()) <= 22) or
                (idx <= 2 and pno > 1 and (y0 is None or y0 <= 125) and len(src_text.split()) <= 16 and
                 top_counts.get(re.sub(r"\d+", "#", text.lower()), 0) >= 2))
            cover_transcript = bool(
                re.search(r"(?i)\btranscript\b", nearby + " " + src_text) and
                re.search(r"(?i)\bheld on\b", nearby + " " + src_text) and
                pno <= 2 and idx <= 24 and not _NOTE_RE.search(src_text))
            seg_norm = low_seg.strip()
            full_left = (" ".join(page_texts[max(0, idx - 2):idx])[-320:] + " " + src_text[:start])
            full_left = re.sub(r"\s+", " ", full_left).strip()[-480:]
            strong = False
            if not re.search(r"(?i)call\s+option", full_left):
                m_strong = _STRONG_A.search(full_left) or _STRONG_B.search(full_left)
                if (m_strong and not _EXCL_CUE_RE.search(m_strong.group(0))
                        and not _OTHER_QUARTER_BEFORE.search(seg_norm)
                        and not re.search(r"(?i)\b(?:is|are|will\s+be|shall\s+be|would\s+be|to\s+be)\s+(?:scheduled|held|conducted|hosted|organi[sz]ed|arranged)\b", m_strong.group(0))):
                    strong = True
            after = src_text[end:] + " " + " ".join(page_texts[idx + 1:idx + 3])
            sentence = _SENT_END_RE.split(full_left + " ")[-1] + printed + _SENT_END_RE.split(after)[0]
            future = bool(_FUTURE_CALL_RE.search(sentence))
            if future:
                strong = False
            cue_class = None
            subtype = None
            if in_speech_row and not is_footer:
                cue_class = "other event"
                if _OTHER_BOARD.search(seg_norm):
                    subtype = "board meeting"
                elif _OTHER_QUARTER.search(seg_norm) or _OTHER_QUARTER_BEFORE.search(seg_norm):
                    subtype = "quarter ended"
                elif _OTHER_RECORD.search(seg_norm):
                    subtype = "record date"
                elif _OTHER_LETTER.search(seg_norm):
                    subtype = "letter date"
                else:
                    subtype = "speech"
            elif strong:
                cue_class, subtype = "strong", "held on"
            elif future:
                cue_class, subtype = "other event", "other date"
            elif _LETTER_DATES_RE.search(full_left):
                cue_class, subtype = "other event", "letter date"
            if cue_class is None:
                if _OTHER_BOARD.search(seg_norm) or (pno <= 4 and idx <= 12 and _OTHER_BOARD.search(nearby) and
                                                     _OTHER_BOARD.search(seg_norm + " " + right.lower())):
                    cue_class, subtype = "other event", "board meeting"
                elif (_OTHER_QUARTER.search(seg_norm) or _OTHER_QUARTER_BEFORE.search(seg_norm) or
                      _OTHER_QUARTER.search((seg_norm + " " + right.lower())[:300])):
                    cue_class, subtype = "other event", "quarter ended"
                elif _OTHER_RECORD.search(seg_norm) or _OTHER_RECORD.search(low_row):
                    cue_class, subtype = "other event", "record date"
                elif is_footer:
                    cue_class, subtype = "other event", "page footer"
                elif is_top_header and not _NOTE_RE.search(seg_norm):
                    cue_class, subtype = "weak", "header"
                elif ((_OTHER_LETTER.search(seg_norm) or _DATE_LABEL_RE.search(seg_norm)) or (
                        pno == 1 and idx <= 6 and not title_near and not row_title_kw and
                        not re.search(r"(?i)\b(?:dear|subject\s*:|sub\s*:|to,?\s*$)", nearby))) and not (
                        _DATE_LABEL_RE.search(seg_norm) and not _OTHER_LETTER.search(seg_norm)
                        and pno >= 2 and (row_title_kw or title_near or is_top_header)):
                    cue_class, subtype = "other event", "letter date"
                elif re.search(r"(?i)\b(?:agm|egm|general\s+meeting|shareholders?|dividend|nclt)\b",
                               seg_norm) and not cover_transcript:
                    cue_class, subtype = "other event", "other event"
                else:
                    standalone = len(re.sub(r"(?i)\b(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
                                             r"mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)\.?,?\b", "",
                                             re.sub(DATE_PATTERNS[0][1], "", re.sub(DATE_PATTERNS[1][1], "", re.sub(
                                                 DATE_PATTERNS[2][1], "", src_text)))).strip(" ,.-")) <= 24
                    note_like = bool(_NOTE_RE.search(seg_norm) or _NOTE_RE.search(src_text))
                    is_subject = bool(re.search(r"(?i)\b(?:subject|sub)\.?\s*:", nearby + " " + src_text))
                    event_cue = bool(re.search(r"(?i)\b(?:event\s+date|call\s+date|date\s*/\s*time|"
                                              r"earnings?\s+call|conference\s+call|earning\s+conf|"
                                              r"earnings?\s+conference|investors?'?\s+conference|"
                                              r"analysts?'?\s+conference|e-?arnings?\s+call)\b", src_text))
                    company_top = any(re.search(r"(?i)\b(?:limited|ltd)\b", t) for t in page_texts[:idx + 1])
                    weak = bool(
                        (is_top_header and not note_like) or
                        (row_title_kw and not note_like) or
                        (event_cue and len(src_text) <= 180 and not note_like) or
                        (cover_transcript and not _OTHER_BOARD.search(seg_norm) and
                         not _OTHER_QUARTER.search(seg_norm) and not _OTHER_QUARTER_BEFORE.search(seg_norm)) or
                        (is_subject and not note_like and (title_near or len(src_text) <= 180)) or
                        (title_near and idx <= (24 if pno == 1 else 12) and len(src_text) <= 140 and not note_like) or
                        (standalone and idx <= 4 and (title_near or row_title_kw or is_subject or company_top)
                         and not note_like))
                    if weak:
                        if is_top_header:
                            subtype = "header"
                        elif title_near or row_title_kw:
                            subtype = "title"
                        elif is_subject:
                            subtype = "subject line"
                        else:
                            subtype = "header"
                        cue_class = "weak"
                    else:
                        cue_class, subtype = "other event", "other date"
            words = norm_space(seg[-110:] + " " + printed + " " + right[:90])[:240]
            out.append({
                "page": pno,
                "printed": printed,
                "date_iso": day.isoformat(),
                "year": y, "month": mon, "day": d,
                "cue_class": cue_class,
                "cue_subtype": subtype,
                "words": words,
            })
    return out


# ---------------------------------------------------------------------------------------------
# sentence splitting and statement triggers
# ---------------------------------------------------------------------------------------------

ABBREV = {"mr", "mrs", "ms", "dr", "shri", "smt", "sri", "prof", "ca", "rs", "ltd", "co", "inc", "corp", "pvt",
          "no", "nos", "vs", "etc", "fy", "q1", "q2", "q3", "q4", "h1", "h2", "st", "nd", "rd", "th", "jan", "feb",
          "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec", "approx", "ref", "fig", "cr", "mn",
          "bn", "am", "pm", "a.m", "p.m", "e.g", "i.e", "u.s", "u.k", "viz", "ie", "eg", "crore", "lakh", "lakhs",
          "inr", "usd", "mt", "kg", "km", "sq", "ft", "dr", "eng", "govt", "dept", "univ", "assn", "bros", "plc",
          "llp", "llc", "gmbh", "s.a", "n.a", "ph.d", "m.d", "b.e", "m.b.a", "b.com", "m.com", "b.tech", "m.tech"}


def sentence_spans(text: str) -> list[tuple[int, int]]:
    """Split into sentence spans [start, end) over the exact text."""
    text = text or ""
    n = len(text)
    spans = []
    start = 0
    i = 0
    while i < n:
        ch = text[i]
        if ch in ".!?":
            j = i + 1
            # consume repeated terminators and closing quotes/brackets
            while j < n and text[j] in ".!?":
                j += 1
            k = j
            while k < n and text[k] in "\"')]”’":
                k += 1
            # decimal or abbreviation check
            boundary = k >= n or text[k].isspace()
            if not boundary:
                i += 1
                continue
            if ch == ".":
                before = text[:i]
                m = re.search(r"([A-Za-z][A-Za-z.]*)$", before)
                tok = m.group(1).lower().strip(".") if m else ""
                if tok in ABBREV:
                    i += 1
                    continue
                # single letter initial: "R."
                if re.search(r"(?:^|\s)[A-Za-z]\.$", before):
                    i += 1
                    continue
                # digits with dot like "3.5" handled by boundary (next not space)
            # next non-space char should start a new sentence (uppercase, digit, quote)
            m2 = k
            while m2 < n and text[m2].isspace():
                m2 += 1
            if m2 < n:
                nxt = text[m2]
                if not (nxt.isupper() or nxt.isdigit() or nxt in "\"'“”‘’(["):
                    i += 1
                    continue
            end = j
            while end < n and text[end] in "\"')]”’":
                end += 1
            span_text = text[start:end].strip()
            if span_text:
                s0 = start + (len(text[start:end]) - len(text[start:end].lstrip()))
                s1 = end - (len(text[start:end]) - len(text[start:end].rstrip()))
                spans.append((s0, s1))
            start = m2 if m2 < n else n
            i = k
            continue
        i += 1
    if start < n:
        seg = text[start:n].strip()
        if seg:
            s0 = start + (len(text[start:n]) - len(text[start:n].lstrip()))
            s1 = n - (len(text[start:n]) - len(text[start:n].rstrip()))
            spans.append((s0, s1))
    return spans


FIGURE_RE = re.compile(
    r"(?<![\w.])(?:Rs\.?\s*|INR\s*|US\$\s*|\$\s*|₹\s*)?\d[\d,]*(?:\.\d+)?"
    r"(?:\s*(?:%|percent|per\s+cent|bps|bp|basis\s+points?|crores?|cr\b|lakhs?|lacs?|million|mn|billion|bn|"
    r"trillion|tonnes?|tons?|units?|kg|mw|gw|kwh|mtpa|ktpa|tpa|x\b|times|shares?|acres?|sq\.?\s*ft|"
    r"employees?|stores?|branches?|outlets?|cities|towns?|villages?|days?|months?|years?|quarters?))?", re.I)

FL_RE = re.compile(
    r"(?i)\b(will|shall|would|expect|expects|expected|expecting|plan|plans|planned|planning|intend|intends|"
    r"intended|guidance|guided|outlook|target|targets|targeted|targeting|project|projects|projected|projection|"
    r"projections|anticipate|anticipates|anticipated|likely|unlikely|should|going\s+forward|going\s+ahead|"
    r"next\s+(?:year|quarter|month|fiscal|few|two|three|four|five)|coming\s+(?:year|quarter|months?|days?)|"
    r"future|upcoming|proposed|aim|aims|aiming|hope|hopes|hoping|believe|believes|estimate|estimates|estimated|"
    r"budget|budgeted|pipeline|commission|commissioned|commissioning|ramp|ramp-?up|expansion|expand|expanding|"
    r"on\s+track|on-track|by\s+end\s+of|by\s+the\s+end\s+of|from\s+next|we\s+are\s+looking\s+at|"
    r"expectation|expectations|visibility|visible|aspiration|aspire|aspires|ambition|plan\s+to)\b")

RELATIVE_FUTURE_RE = re.compile(
    r"(?i)\b(next|coming|following)\s+(?:year|quarter|month|fiscal|financial\s+year|week|half)|"
    r"\bfrom\s+the\s+(?:first|second|third|fourth|next|coming)\s+quarter|\bby\s+the?\s*year[-\s]?end\b|"
    r"\bby\s+end\s+of\s+(?:this\s+year|next\s+year|the\s+year|the\s+financial\s+year)\b|\bfrom\s+(?:next|next\s+year)")

YEAR_RE = re.compile(r"\b(20[1-4]\d)\b")
FY_RE = re.compile(r"(?i)\bFY\s*['’]?\s*(\d{2,4})\b|\b(?:Q\s*[1-4]|H[12])\s*FY\s*['’]?\s*(\d{2,4})\b|\bFY\s*(\d{2,4})\b")
_QTR_RE = re.compile(r"(?i)\bQ\s*([1-4])\s*(?:FY\s*['’]?\s*(\d{2,4}))?\b|"
                     r"\b([1-4])\s*Q\s*FY\s*['’]?\s*(\d{2,4})\b|\b(?:first|second|third|fourth|1st|2nd|3rd|4th)\s+quarter\b")
MONTH_YEAR_RE = re.compile(r"(?i)\b(" + _MONTH_PAT + r")\s+(\d{4})\b")
_CNUM = {"first": 1, "second": 2, "third": 3, "fourth": 4, "1st": 1, "2nd": 2, "3rd": 3, "4th": 4}


def _fy_end_year(y):
    y = int(y)
    if y < 100:
        return 2000 + y
    return y


def _parse_call_date(date_iso):
    if not date_iso:
        return None
    try:
        return _dt.date.fromisoformat(date_iso)
    except Exception:
        return None


def extract_figures(text: str) -> list[str]:
    out = []
    for m in FIGURE_RE.finditer(text or ""):
        s = norm_space(m.group(0))
        # trim trailing plain article/word glued by optional unit? regex only consumes unit list
        if s and re.search(r"\d", s):
            out.append(s)
    return out


def _date_ahead_triggers(sentence: str, call_date):
    """Return list of printed triggers for a date ahead: year/FY/quarter/month+year later than call date."""
    found = []
    cd = call_date
    # explicit years
    for m in YEAR_RE.finditer(sentence):
        y = int(m.group(1))
        if cd is None or y > cd.year:
            found.append(m.group(0))
    for m in FY_RE.finditer(sentence):
        raw = m.group(0)
        ytxt = m.group(1) or m.group(2) or m.group(3)
        if not ytxt:
            continue
        ey = _fy_end_year(ytxt)
        # Indian FY ends 31 March of end year
        if cd is None or _dt.date(ey, 3, 31) >= cd:
            found.append(raw)
    for m in _QTR_RE.finditer(sentence):
        raw = m.group(0)
        q = None
        fy = None
        if m.group(1):
            q = int(m.group(1)); fy = m.group(2)
        elif m.group(3):
            q = int(m.group(3)); fy = m.group(4)
        else:
            low = raw.lower().split()[0]
            q = _CNUM.get(low)
            ym = re.search(r"\b(20\d{2})\b", sentence[m.start():m.start() + 80])
            if ym:
                fy = ym.group(1)
                raw = sentence[m.start():m.start() + 80].split(".")[0]
        if q and fy and cd is not None:
            ey = _fy_end_year(fy)
            # quarter q of FY ending March ey: Q4 ends Mar ey, Q1 ends Jun ey, Q2 ends Sep ey, Q3 ends Dec ey
            end_month = {4: 3, 1: 6, 2: 9, 3: 12}[q]
            ey2 = ey if q == 4 else ey + 1
            if _dt.date(ey2, end_month, 28) >= cd:
                found.append(raw)
        elif q and cd is None:
            found.append(raw)
        elif q and fy is None and cd is not None:
            # quarter without FY: ahead if this/next quarter words present
            if re.search(r"(?i)\b(next|coming|following)\b", sentence[max(0, m.start() - 15):m.start()]):
                found.append(raw)
    for m in MONTH_YEAR_RE.finditer(sentence):
        try:
            mon = MONTHS[m.group(1).lower().rstrip(".")]
            y = int(m.group(2))
            if cd is not None and _dt.date(y, mon, 28) >= cd:
                found.append(m.group(0))
            elif cd is None:
                found.append(m.group(0))
        except Exception:
            pass
    for m in RELATIVE_FUTURE_RE.finditer(sentence):
        found.append(m.group(0))
    # de-dup preserving order
    return list(dict.fromkeys(found))


def sentence_page(turn: dict, start: int, end: int) -> int:
    spans = turn.get("spans") or []
    if not spans:
        return turn.get("page_start", 1)
    mid = (start + end) // 2
    for s, e, p in spans:
        if s <= mid < e:
            return p
    for s, e, p in spans:
        if e > start:
            return p
    return spans[-1][2]


def extract_statements(turns: list[dict], call_date_iso=None) -> list[dict]:
    """Script statements: management-turn sentences with a figure, a date ahead or a forward-looking word,
    with the sentence before and after, turn, page and figures as printed."""
    cd = _parse_call_date(call_date_iso)
    out = []
    for t in turns:
        if t.get("role") != "management":
            continue
        text = t["text"]
        spans = sentence_spans(text)
        sents = [text[s:e] for s, e in spans]
        for i, (s, e) in enumerate(spans):
            sent = sents[i]
            figs = extract_figures(sent)
            fls = [m.group(0) for m in FL_RE.finditer(sent)]
            ahead = _date_ahead_triggers(sent, cd)
            if not figs and not fls and not ahead:
                continue
            triggers = [f"figure:{f}" for f in figs] + [f"forward:{w}" for w in dict.fromkeys(w.lower() for w in fls)] + \
                       [f"date_ahead:{w}" for w in ahead]
            out.append({
                "speaker_sure": t["speaker_sure"], "speaker_reason": t["speaker_reason"],
                "turn_no": t["turn_no"], "stmt_no": len(out) + 1,
                "sentence": sent, "sentence_prev": sents[i - 1] if i > 0 else "",
                "sentence_next": sents[i + 1] if i + 1 < len(sents) else "",
                "page": sentence_page(t, s, e), "figures": figs, "triggers": triggers,
                "offset_start": s, "offset_end": e,
            })
    return out


# ---------------------------------------------------------------------------------------------
# word tags (search aids only)
# ---------------------------------------------------------------------------------------------

TOPIC_WORDS = {
    "growth": r"\b(growth|grow|grew|grown|growing|increase[ds]?|increasing|higher|rise|rose|risen|up|expand(?:ing|ed)?|expansion)\b",
    "margin": r"\b(margin|margins|ebitda|profitability|pricing|realization|realisation|gross\s+profit)\b",
    "capex": r"\b(capex|capital\s+expenditure|capital\s+spend|plant|plants|capacity|capacities|expansion)\b",
    "orders": r"\b(order\s+book|orders?|backlog|inflow|inflows|pipeline|tender|tenders|bid|bids)\b",
    "new_business": r"\b(launch(?:ed|es|ing)?|new\s+business|new\s+product|foray|entry|new\s+segment|diversif\w*)\b",
    "competition": r"\b(competition|competitive|competitor|competitors|peers?|market\s+share)\b",
    "balance_sheet": r"\b(debt|borrowing|borrowings|net\s+worth|cash\s+flow|receivable|receivables|inventory|"
                     r"working\s+capital|loans?|npa|npas|provision|provisions)\b",
    "regulation": r"\b(regulation|regulatory|tariff|gst|sebi|rbi|policy|licen[cs]e|approval|approvals|compliance)\b",
    "delivery": r"\b(execution|delivery|delivered|deliveries|commissioned|commissioning|dispatches?)\b",
    "one_off": r"\b(one[-\s]?time|one[-\s]?off|exceptional|impairment|write[-\s]?off|write[-\s]?back)\b",
    "governance": r"\b(board|auditor|auditors|governance|dividend|buyback|bonus|split)\b",
    "cost": r"\b(cost|costs|opex|expense|expenses|efficiency|efficiencies|input\s+cost)\b",
}
TOPIC_RES = {k: re.compile(v, re.I) for k, v in TOPIC_WORDS.items()}

TAG_PERIOD_RES = [
    re.compile(r"(?i)\bQ\s*[1-4]\s*(?:[&/]\s*H[12]\s*)?FY\s*['’]?\s*\d{2,4}\b"),
    re.compile(r"(?i)\b(?:Q\s*[1-4]|H[12])\s*FY\s*['’]?\s*\d{2,4}\b"),
    re.compile(r"(?i)\b[1-4]\s*Q\s*FY\s*['’]?\s*\d{2,4}\b"),
    re.compile(r"(?i)\bFY\s*['’]?\s*\d{2,4}\b"),
    re.compile(r"(?i)\bQ\s*[1-4]\s*(?:FY\s*['’]?\s*\d{2,4})?\b"),
    re.compile(r"(?i)\bH[12]\s*(?:FY\s*['’]?\s*\d{2,4})?\b"),
    re.compile(r"(?i)\b(?:January|February|March|April|May|June|July|August|September|October|November|December|"
               r"Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\.?\s+(?:19|20)\d{2}\b"),
    re.compile(r"(?i)\b9M\s*(?:FY\s*['’]?\s*\d{2,4})?\b"),
    re.compile(r"(?i)\b(?:this|current|next|coming|last|previous|these)\s+(?:two|three|four|five|\d+)?\s*"
               r"(?:quarter|quarters|year|years|month|months|week|weeks|day|days|fiscal|financial\s+year|half)\b"),
    re.compile(r"(?i)\b(?:nine|six|three|twelve|9|6|3|12)\s+months\s+ended\b[^.,;\n]{0,30}"),
    re.compile(r"(?i)\b(?:first|second|third|fourth)\s+quarter\b[^.,;\n]{0,30}"),
    re.compile(r"(?i)\byear[-\s]?end\b"),
    re.compile(r"(?i)\b(?:calendar\s+year|CY)\s*\d{2,4}\b"),
]

TAG_SEGMENT_RE = re.compile(
    r"(?i)\b((?:[A-Z][A-Za-z0-9&.'-]+\s+){0,2}(?:segment|segments|business|vertical|division|brand|brands|"
    r"category|product|products|subsidiary|arm|unit|plant|facility|portfolio|market|markets|geography|"
    r"region|regions|country|countries|operations))\b")

TAG_SEGMENT_WORDS = re.compile(
    r"(?i)\b(domestic|international|overseas|export|exports|rural|urban|retail|wholesale|corporate|"
    r"commercial|standalone|consolidated|india|us|usa|uk|europe|china|japan|africa|middle\s+east|"
    r"asia|americas|latam|north\s+america|south\s+africa|australia|canada|germany|brazil|russia|"
    r"adani|tata|reliance|mahindra|bajaj|godrej|dabur|hul|itc|nestle)\b")


def word_tags(text: str) -> list[tuple[str, str, str]]:
    """Return (kind, tag, word) found purely by words. Search aids only, never served as facts."""
    out = []
    seen = set()
    def add(kind, tag, word):
        tag = norm_space(tag).lower()
        k = (kind, tag, norm_space(word).lower())
        if tag and k not in seen:
            seen.add(k)
            out.append((kind, tag, norm_space(word)))
    for m in FL_RE.finditer(text):
        add("forward_looking", m.group(0).lower(), m.group(0))
    for rx in TAG_PERIOD_RES:
        for m in rx.finditer(text):
            add("period", m.group(0), m.group(0))
    for m in TAG_SEGMENT_RE.finditer(text):
        add("segment", m.group(0), m.group(0))
    for m in TAG_SEGMENT_WORDS.finditer(text):
        add("segment", m.group(0), m.group(0))
    for topic, rx in TOPIC_RES.items():
        for m in rx.finditer(text):
            add("topic", topic, m.group(0))
            break
    return out


# ---------------------------------------------------------------------------------------------
# main document parser
# ---------------------------------------------------------------------------------------------

PAGE_MARK_RE = re.compile(r"(?i)^page\s+\d+(?:\s*(?:of|/)\s*\d+)?$|^\d{1,3}$|^[-–—]\s*\d+\s*[-–—]$|"
                          r"^\|\s*\d+\s*\|$|^\d{1,3}\s*\|\s*p\s*a\s*g\s*e$")


def _dedupe_key(s: str) -> str:
    return re.sub(r"\d+", "#", norm_space(s).lower())


# repair 3: relay / courtesy / backchannel detection. Such a turn gets no question or answer link.
FILLER_TOKENS = set("""thank thanks thanking you so very much a lot sir madam maam mam ji everyone all for your time
update call presentation answer answers question questions taking my joining attending participating detailed explanation
information this opportunity that's that is it okay ok yes yeah no right correct sure fine great good morning afternoon
evening hi hello bye got understood alright welcome pleasure nice to meet have day next please go ahead over we will now
take the and i hope appreciate appreciated best luck again join queue back side from our today wish wishes care looking
forward more later continue done congratulations congrats results result end conclude concludes concluding closing wrap
wrapping here session today's""".split())
COURTESY_MARKERS = {"thank", "thanks", "thanking", "welcome", "bye", "congratulations", "congrats", "morning",
                    "afternoon", "evening", "that's", "got", "understood", "pleasure", "appreciate", "appreciated",
                    "luck", "wish", "wishes", "care", "next", "please", "ahead", "forward", "looking", "hope", "best"}
SHORT_FILLER = {"hmm", "huh", "uh", "haan", "accha", "achha", "perfect", "excellent", "wonderful", "fantastic",
                "righto", "ya", "yep", "nope", "nah", "yup", "absolutely", "exactly", "definitely", "certainly"}
RELAY_RE = re.compile(
    r"(?i)\b(follow[- ]?up question|next question|question (?:is )?from|"
    r"(?:there(?:'s| is)|we have|we also have|i have|has) (?:also |a |one |another |some )*"
    r"(?:follow[- ]?up )?questions? (?:from|on|for|with)|"
    r"questions? (?:have|has) been (?:asked|received|piled|submitted)|"
    r"(?:a host of|several|couple of|few|lot of|many) questions? (?:have|has|were|are|piled|asked))\b")
NAME_ASKING_RE = re.compile(r"\b(?:[A-Z][a-z]+\s+){1,2}(?:is asking|has (?:also )?asked)\b")
HOUSEKEEPING_RE = re.compile(
    r"(?i)^\s*(?:hello|hi|good (?:morning|afternoon|evening))?[\s,.!-]*(?:am i audible|can you hear me|"
    r"is my (?:audio|voice|line) (?:ok|okay|clear|audible)|can you see me|am i clear|is the audio (?:ok|okay|clear))"
    r"(?:\s+(?:now|please))?[\s?.!]*$")


def _is_courtesy(text: str) -> bool:
    """True for a courtesy / closing / backchannel turn with no substantive content (no '?', no digit)."""
    t = norm_space(text)
    if not t or "?" in t or re.search(r"\d", t):
        return False
    toks = re.findall(r"[A-Za-z']+", t)
    if not toks:
        return True
    low = [x.lower() for x in toks]
    if len(low) <= 3:
        return all(w in FILLER_TOKENS or w in SHORT_FILLER for w in low)
    if not any(w in COURTESY_MARKERS for w in low):
        return False
    unknown = [i for i, w in enumerate(low) if w not in FILLER_TOKENS and w not in SHORT_FILLER]
    if not unknown:
        return True
    # allow addressed names ("Thank you, Gaurav.")
    return len(unknown) <= 2 and all(toks[i][:1].isupper() for i in unknown)


def _is_relay(text: str) -> bool:
    t = text or ""
    return bool(RELAY_RE.search(t) or NAME_ASKING_RE.search(t))


def _is_backchannel(text: str) -> bool:
    t = norm_space(text)
    if not t:
        return True
    if _is_courtesy(t):
        return True
    if "?" in t or re.search(r"\d", t):
        return False
    return len(re.findall(r"[A-Za-z0-9']+", t)) <= 3


def marked_text(text: str, struck) -> str:
    """Reconstruct the struck-through marked text from plain text and struck spans (derived at read time)."""
    if not struck:
        return text
    parts = []
    last = 0
    for sp in sorted(struck, key=lambda x: x.get("start", 0)):
        s, e = sp.get("start"), sp.get("end")
        if not isinstance(s, int) or not isinstance(e, int) or s < last or e > len(text) or s >= e:
            continue
        parts.append(text[last:s])
        parts.append("~~" + text[s:e] + "~~")
        last = e
    parts.append(text[last:])
    return "".join(parts)


def _dash_labels(lines):
    """A bullet introduces both labels and speech. Learn the indent from
    distinct name–affiliation pairs and keep any wrapped suffix on the label."""
    pattern = re.compile(r"^[-–—] ((?:Mr|Mrs|Ms|Dr)\.? [A-Z][\w.'’ ]{1,44}?)\s*[-–—]\s*(.+)$")
    forms = defaultdict(set)
    for row in lines:
        if m := pattern.match(row["text"]):
            forms[round(row["x0"])].add(m[1])
    for i, row in enumerate(lines):
        if len(forms.get(round(row["x0"]), ())) < 2:
            continue
        m = pattern.match(row["text"])
        if m and _label_name(m[1]) and ":" not in row["text"]:
            row["dash_name"] = m[1]
            if i+1 < len(lines) and re.fullmatch(r"(?i)limited|ltd\.?", lines[i+1]["text"]):
                row["text"] += " " + lines[i+1]["text"]
                lines[i+1]["joined"] = True
        elif row["text"][2:].lower() in MODERATOR_WORDS and row["text"].startswith("- "):
            row["dash_name"] = row["text"][2:]
    lines[:] = [r for r in lines if not r.get("joined")]


def _joint_names(text):
    names = re.split(r"\s+(?:and|&)\s+", text)
    if len(names) > 1 and all(2 <= len(n.split()) <= 4 and _label_name(n)
                              and all(w[:1].isupper() for w in n.split()) for n in names):
        return names
    return []


# Words that hand the turn to the name after them; "turn to Refining" and "move over to Refining" do not.
_NOT_MOVED = "".join(rf"(?<!{w} )" for w in "move moves moving moved shift shifts shifting shifted switch switches switching switched".split())
_HANDS_TO = (r"\b(?:from(?:\s+the\s+line\s+of)?|"
             + _NOT_MOVED + r"over\s+to|(?:hand|pass)(?:s|ed|ing)?"
             r"(?:\s+(?:it|this|on|the\s+(?:call|floor|mic|line)))*(?:\s+over)?\s+to)\s+"
             r"(?:(?:mr|ms|mrs|dr|shri)\b\.?\s*)?")


def _proves_affiliation(words, key, participants):
    """True when this call's participant list gives that person exactly these words as firm."""
    def tokens(s):
        return re.findall(r"[a-z0-9&]+", (s or "").lower())
    want = tokens(words)
    return bool(want) and any(e.get("name_key") and _key_match(e["name_key"], key)
                              and tokens(e.get("firm")) == want for e in participants)


def _heading_or_name_label(lines, i):
    """v6 labels: a 'Name - Role' heading, or a bold line that is only a name."""
    row = lines[i]
    text = row["text"]
    # A bulleted label keeps its printed role through the ordinary label rules.
    if not re.match(r"[-–—•] ", text) and (dl := _dash_heading_label(text)) \
            and _speech_after_label(lines, i, dl) \
            and not (len(dl["name"].split()) == 1 and i and lines[i-1]["pno"] == row["pno"]
                     and re.search(r"(?i)\b(?:mr|ms|mrs|dr|shri|smt)\.?\s+[A-Z][A-Za-z]+\.?\s*$", lines[i-1]["text"])):
        return dl
    if not (row.get("bold") and (nc := _dialogue_name_candidate(row))):
        return None
    name = nc[0].strip()
    if name.lower() in ("moderator", "operator", "host", "coordinator", "analyst", "analysts") \
            and sum(1 for k in range(max(0, i-4), i) if lines[k]["pno"] == row["pno"]) > 1:
        return None
    # One bold word seen once is a section heading inside the speech, not a person.
    # A one-word name the speech just handed over to ("from Nikush") is a person.
    if len(name.split()) == 1 and name.lower() not in LABEL_WORDS \
            and not re.search("(?i)" + _HANDS_TO + re.escape(name) + r"\b",
                              " ".join(o["text"] for o in lines[max(0, i-2):i])) \
            and sum(o["text"] == text or o["text"].startswith(name + ":") for o in lines) < 2:
        return None
    if not _speech_after_label(lines, i, {"rest": ""}):
        return None
    return dict(name=nc[0], rest="", style="name_line")


def _boundaries(lines, title_page):
    """Recognize repeated visual patterns independently of the participant list."""
    candidates, labels = {}, {}
    qa_names = set()
    for row in lines:
        m = re.fullmatch(r"[QA] - ([A-Z][a-zA-Z ]{1,52})(?:[.].*)?", row["text"])
        if m and _label_name(m[1]):
            qa_names.add(m[1])
    columns, headings = Counter(), Counter()
    late = {}  # v6 labels that must not pre-empt the repeated-pattern rules
    qa_names = sorted(qa_names, key=len, reverse=True)
    lc_timed = Counter(m[1] for row in lines
                       if (m := re.fullmatch(r"([a-z][A-Za-z.&' -]{2,40}?)\s+\d{1,2}:\d{2}(?::\d{2})?", row["text"])))
    timed_colon_count = sum(1 for row in lines
                            if re.match(r"^\[?\d{1,2}(?::\d{2}){1,2}\]?\s+[A-Za-z][^:]{1,48}?:", row["text"]))

    def _special_form(text):
        if re.match(r"^\[\s*\d{1,2}(?:\s*:\s*\d{2}){1,2}\s*\]\s+.+?:\s", text):
            return "lead_bracket"
        if re.match(r"^.+?\s*\[\s*\d{1,2}(?:\s*:\s*\d{2}){1,2}\s*\]\s*:\s", text):
            return "bracket_time"
        if re.match(r"^.+?\s+\(\s*\d{1,2}(?::\d{2}){1,3}\s*[-–—]\s*\d{1,2}(?::\d{2}){1,3}\s*\)(\s+|$)", text):
            return "paren_range"
        if re.match(r"^.+?\s+\(?\d{1,2}(?::\d{2}){1,3}\s*[-–—]\s*\d{1,2}(?::\d{2}){1,3}\)?"
                    r"(?:\s*\([^)]*\))?$", text):
            return "range_stamp"
        if re.match(r"^[A-Za-z][A-Za-z .&'/-]{1,40}\s+\d{1,2}:\d{2}(?::\d{2})?\s*$", text):
            return "time_stamp"
        return None

    special_counts = Counter(_special_form(r["text"]) for r in lines)
    special_counts.pop(None, None)
    generic_counts = Counter()
    for r in lines:
        m = re.match(r"(?i)^\s*(male speaker|female speaker|male participant|female participant|"
                     r"unidentified speaker|bt)\b", r["text"])
        if m:
            generic_counts[m[1].lower()] += 1

    def _loose_name(sn):
        if not sn or len(sn) > 45 or re.search(r"\d", sn) or FIELD_RE.match(sn):
            return False
        toks = sn.split()
        if not (1 <= len(toks) <= 4):
            return False
        for tok in toks:
            w = re.sub(r"[^A-Za-z]", "", tok)
            if len(w) < 2 or w.lower() in NON_NAME_STOP or w.lower() in DESIGNATION_WORDS \
                    or w.lower() in SLIDE_WORDS:
                return False
        return True
    for i, row in enumerate(lines):
        text, cells = row["text"], row.get("cells", [])
        if _is_participant_header_line(lines, i):
            continue
        if v6 := _heading_or_name_label(lines, i):
            late[i] = v6
        qm = QUESTION_LINE_RE.match(text)
        if qm:
            labels[i] = dict(name="Unknown Speaker", rest=qm.group(1).strip(), style="question")
            continue
        new_stamp = None
        stamp = re.fullmatch(r"(.*?)\s*\[\d+:\d\d:\d\d[^]]*\]", text)
        if not stamp and not re.match(r"^[•·]\s+", text):
            new_stamp = stamp = re.fullmatch(r"(.+?)\s+(?:\(?\d{1,2}(?::\d{2}){1,3}\s*[-–]\s*\d{1,2}(?::\d{2}){1,3}\)?(?:\s*\([^)]*\))?|\d{1,2}:\d{2}(?::\d{2})?)", text)
        sn = ""
        stamp_name = ""
        if stamp:
            sn = stamp[1].strip(" •,-–—")
            if sn:
                if _label_name(sn):
                    stamp_name = _label_name(sn)
                elif _is_generic_voice(sn) and generic_counts.get(sn.lower(), 0) >= 2:
                    stamp_name = norm_space(sn).strip(" :")
                elif lc_timed.get(stamp[1].strip(), 0) >= 2 and _label_name(sn.title()):
                    stamp_name = sn.title()
                elif len(parts := re.split(r"\s+[-–—]\s+", sn, maxsplit=1)) == 2 and _label_name(parts[0]):
                    sn = parts[0].strip()
                    stamp_name = _label_name(sn)
                elif row.get("bold") and special_counts.get("time_stamp", 0) >= 2 and _loose_name(sn):
                    stamp_name = sn.title()
                else:
                    stamp = None
        lc_inline = None
        if timed_colon_count >= 3 and (lm := re.fullmatch(r"\[?\d{1,2}(?::\d{2}){1,2}\]?\s+([a-z][A-Za-z.'’ -]{1,48}?)(?:\s*[-–—]\s*[^:]{1,36})?\s*:\s*(.*)", text)):
            base_lc = lm[1].strip(" -–—")
            if (nm_lc := _label_name(base_lc.title())):
                lc_inline = dict(name=nm_lc, rest=lm[2].strip(), style="colon", colon=True)
        if row["pno"] < title_page:
            pre = parse_label(text) or lc_inline
            if not pre and stamp and sn:
                pre = {"name": stamp_name or sn, "rest": "", "colon": False}
            if row.get("dash_name"):
                pre = {"name": row["dash_name"], "rest": "", "colon": True}
            if not pre and (nc_pre := _dialogue_name_candidate(row)):
                pre = {"name": nc_pre[0], "rest": "", "colon": False}
            if not pre or not _speech_after_label(lines, i, pre):
                continue
        spm = re.fullmatch(r"Speaker\s*([1-9]\d*)(?:\s*\([^)]*\))?", text)
        sld = re.fullmatch(r"Slide\s+\d+\s*[-–—]\s*([^:]+?)\s*:?", text)
        teams = re.fullmatch(r"\d+(?::\d+)+(?:\.\d+)?\s*-->\s*\d+(?::\d+)+(?:\.\d+)?,\s*(.+)", text)
        qa = next((n for n in qa_names
                   if re.match(r"[QA] - " + re.escape(n) + r"(?:[. ]|$)", text)), None) if text.startswith(("A - ", "Q - ")) else None
        heading = re.fullmatch(r"(.{2,45}?) - (.{2,130})", text)
        left, colon, speech = text.partition(":")
        if colon and len(left) <= 84 and _joint_names(left):
            labels[i] = dict(name=left, rest=speech.strip(), style="joint")
        elif (opening := re.fullmatch(r"(.{2,47})['’]s opening remarks", text)) and _label_name(opening[1]):
            labels[i] = dict(name=opening[1], rest="", style="opening")
        elif row.get("bold") and (host := re.fullmatch(r"(.+?)\s*[-–—]\s*(Moderator|Operator):", text, re.I)) and _label_name(host[1]):
            labels[i] = dict(name=host[1], rest="", style="heading")
        elif row.get("dash_name"):
            labels[i] = dict(name=row["dash_name"], rest="", style="heading")
        elif row.get("bold") and norm_space(text).strip(" :").lower() in MODERATOR_WORDS:
            labels[i] = dict(name=norm_space(text).strip(" :"), rest="", style="name_line")
        elif text.startswith(": "):
            labels[i] = dict(name="Unknown Speaker", rest=text[2:], style="colon")
        elif stamp:
            labels[i] = dict(name=stamp_name if sn else "Unknown Speaker", rest="", style="timestamp", **({"nt": 1} if new_stamp else {}))
        elif lc_inline:
            labels[i] = lc_inline
        elif spm:
            labels[i] = dict(name=f"Speaker {spm[1]}", rest="", style="timestamp")
        elif sld and _label_name(sld[1].strip()):
            labels[i] = dict(name=sld[1].strip(), rest="", style="heading")
        elif teams:
            labels[i] = dict(name=teams[1].strip(), rest="", style="timestamp")
        elif qa:
            labels[i] = dict(name=qa, rest=text[4+len(qa):].removeprefix(".").strip(), style="qa")
        elif row.get("rebuilt") and row.get("bold") and (nc := _name_line_candidate(text)):
            labels[i] = dict(name=nc[0], rest="", style="name_line")
        elif row.get("bold") and (sp := re.fullmatch(r"(.+?)\s+:\s*", text)) \
                and (HONORIFIC_START.match(sp[1].strip())
                     or norm_space(sp[1]).strip().lower() in LABEL_WORDS) \
                and (snm := _label_name(sp[1].strip())):
            labels[i] = dict(name=snm, rest="", colon=True)
        elif (lab := parse_label(text)) and not _designation_only(lab["rest"]):
            labels[i] = lab
        elif (al := _alt_label(text)) and not _designation_only(al["rest"]):
            labels[i] = al
        elif len(cells) >= 2 and not row.get("rebuilt") and cells[1]["x0"]-cells[0]["x0"] >= 45:
            name = cells[0]["text"].rstrip(":")
            if name.count("(") == name.count(")") and "[" not in name \
                    and not re.search(r"\[[A-Z0-9]\W|\[[A-Z0-9]\s", row["text"]) \
                    and len(name.split()) <= 5 and re.fullmatch(r"[A-Z][A-Za-z .’'()-]{0,54}", name):
                key = (round(cells[0]["x0"]/5), round(cells[1]["x0"]/5))
                columns[key] += 1
                candidates[i] = ("column", key, name, " ".join(c["text"] for c in cells[1:]))
        elif (heading and _label_name(heading[1]) and not text.isupper()
              and not text.endswith(".")
              and not re.search(r"(?i)\b(?:mr|mrs|ms|dr)\.", heading[2])):
            key = round(row["x0"]/5)
            headings[key] += 1
            candidates[i] = ("heading", key, heading[1], "")
        elif not labels and not any(j in candidates for j in range(max(0, i-8), i)
                                    if lines[j]["pno"] == row["pno"]) \
                and not any(lines[j]["pno"] == row["pno"] and lines[j].get("bold")
                            and (_dialogue_name_candidate(lines[j]) or lines[j].get("dash_name"))
                            for j in range(max(0, i-4), i)) \
                and _unlabelled_welcome(text, " ".join(
                    lines[j]["text"] for j in range(i+1, min(i+3, len(lines))) if lines[j]["pno"] == row["pno"])):
            labels[i] = dict(name="Unknown Speaker", rest=text, style="welcome")
    # A whole bold line "Name: words": parse_document clears the words only if the
    # participant list proves them a firm. "Section: Name" just before "Name:" is
    # a heading that announces the next speaker.
    for i, v6 in late.items():
        lab = labels.get(i)
        if not lab or not lab.get("rest") or v6["name"] != f'{lab["name"]}: {lab["rest"]}':
            continue
        if i+1 < len(lines) and lines[i+1]["text"].startswith(lab["rest"] + ":"):
            del labels[i]
        else:
            lab["bold_tail"] = True
    # A line that already has the repeated "name - affiliation" shape stays with
    # that rule; the v6 label is its fallback when the shape does not recur.
    late = {i: lab for i, lab in late.items() if i not in labels and ":" not in lab["name"]}
    first_explicit = min(labels, default=0)
    for i, (style, key, name, rest) in candidates.items():
        row = lines[i]
        if re.fullmatch(r"(?i)speakers|participants", name):
            continue  # the heading of a list, never a person
        if style == "column" and re.fullmatch(r"Speaker\s*\d+", name):
            style = "timestamp"
        if style == "heading":
            if i < first_explicit or headings[key] < 3 or i+1 >= len(lines) or i+1 in candidates:
                continue
            if not (row.get("bold") or _speech_like(lines[i+1]["text"])):
                continue
        elif (not re.search(r"[A-Za-z]{2}", rest) and not row.get("bold")) or (not _label_name(name) and not row.get("bold")
                and name.lower() not in ("investor", "participant", "unknown")):
            continue
        elif columns[key] < 2 and not any(
                j in labels and abs(lines[j]["x0"]-row["x0"]) < 4 for j in range(max(0,i-15),i+15)):
            continue
        if style == "column" and not row.get("bold") and not labels:
            nearby = lines[max(0, i-25):i+26]
            if not any(abs(other["x0"] - key[1]*5) < 4 for other in nearby):
                continue
        labels[i] = dict(name=name, rest=rest, style=style)
    for i, lab in late.items():
        labels.setdefault(i, lab)
    labels = dict(sorted(labels.items()))
    # Time-tagged and generic-voice label forms are accepted only when the form
    # repeats in this document (and a generic voice itself repeats).
    for i in list(labels):
        fam = _special_form(lines[i]["text"])
        if fam and special_counts.get(fam, 0) < 2:
            del labels[i]
            continue
        nm = norm_space(labels[i]["name"]).lower()
        if nm in GENERIC_VOICES and generic_counts.get(nm, 0) < 2:
            del labels[i]
    # Learn label geometry from different speakers, before treating
    # bracketed timing or an unfamiliar left cell as ordinary speech.
    def form(row):
        cells = row.get("cells", [])
        if len(cells) >= 2 and cells[0]["text"].endswith(":") and cells[1]["x0"]-cells[0]["x0"] >= 45:
            return (round(cells[0]["x0"]/4), round(cells[1]["x0"]/4), row.get("bold"), row.get("font"))

    speakers = defaultdict(set)
    left_labels = defaultdict(set)
    for i, lab in labels.items():
        if shape := form(lines[i]):
            speakers[shape].add(lab["name"])
            left_labels[shape[0], *shape[2:]].add(lab["name"])
    for i, row in enumerate(lines):
        shape = form(row)
        if row["pno"] < title_page or not shape:
            continue
        left = row["cells"][0]["text"][:-1].strip()
        # A long label can push the speech cell to the next tab stop.
        if len(speakers[shape]) < 2 and left not in left_labels[shape[0], *shape[2:]]:
            continue
        if not re.fullmatch(r"[A-Z][\w .’'()-]{1,52}", left) or FIELD_RE.match(left):
            continue
        if i not in labels:
            labels[i] = dict(name=left, rest=row["text"].partition(":")[2].strip(), style="column")
        labels[i]["matched_column"] = True

    # An introduced alphanumeric identifier is also a printed label.
    for i, row in enumerate(lines):
        if i not in labels and (m := re.match(r"^([A-Z][a-z]+\d+): (.+)", row["text"])):
            if any("line of " + m[1] in prev["text"] for prev in lines[max(0, i-3):i]):
                labels[i] = dict(name=m[1], rest=m[2], style="colon")
    for i in _column_headings(lines, labels):
        del labels[i]
        lines[i]["column_heading"] = True
    if sum(1 for l in labels.values() if not l.get("nt")) >= 8:
        _first_non_nt = min((i for i, l in labels.items() if not l.get("nt")), default=None)
        labels = {i: l for i, l in labels.items()
                  if not l.get("nt") or (_first_non_nt is not None and i < _first_non_nt and lines[i]["pno"] >= title_page)}
    return labels


def _column_headings(lines, labels):
    """In a two-column transcript (labels left, speech right) a label alone on a
    line at the speech column is a section heading inside the speech."""
    pairs = []
    for i, lab in labels.items():
        c = lines[i].get("cells", [])
        if len(c) >= 2 and c[0]["text"].rstrip().endswith(":") and c[1]["x0"] - c[0]["x0"] >= 45:
            pairs.append((c[0]["x0"], c[1]["x0"]))
    if len(pairs) < 3:
        return []
    speech = Counter(round(p[1] / 4) for p in pairs).most_common(1)[0][0] * 4
    spoken = {_name_key(lab["name"]) for i, lab in labels.items() if len(lines[i].get("cells", [])) >= 2}
    return [i for i, lab in labels.items()
            if not lab["rest"] and lines[i]["text"].endswith(":") and len(lines[i].get("cells", [])) == 1
            and abs(lines[i]["x0"] - speech) <= 8 and lab["name"].lower() not in LABEL_WORDS
            and not HONORIFIC_START.match(lab["name"]) and not _keys_match(_name_key(lab["name"]), spoken)]


_STACK_WORD = re.compile(r"[A-Za-z][A-Za-z.'’\-]*:?(?: [A-Za-z][A-Za-z.'’\-]*:?){0,2}")


def _join_stacked_labels(lines):
    """A speaker label wrapped over several lines of a narrow left column
    ("Ramesh" / "Kumar" / "Singh" beside one speech) becomes one label on its
    first line; the other lines keep only their speech."""
    def left(r):
        c = r.get("cells", [])
        if not c or r.get("rebuilt") or not _STACK_WORD.fullmatch(c[0]["text"]):
            return None
        if len(c) > 1 and c[1]["x0"] - c[0]["x0"] < 45:
            return None
        return c[0]["text"].rstrip(":")

    stacks, i = [], 0
    while i < len(lines):
        first = lines[i]
        if left(first) is None or len(first["cells"]) < 2 \
                or len(" ".join(c["text"] for c in first["cells"][1:]).split()) < 4:  # speech, not a name grid
            i += 1
            continue
        x, speech_x = first["cells"][0]["x0"], first["cells"][1]["x0"]
        rows = [i]
        for j in range(i + 1, len(lines)):
            r, prev = lines[j], lines[rows[-1]]
            if r["pno"] != prev["pno"] or left(r) is None or not 0 < r["y0"] - prev["y0"] <= 19 \
                    or abs(r["cells"][0]["x0"] - x) > 4 \
                    or (len(r["cells"]) > 1 and abs(r["cells"][1]["x0"] - speech_x) > 6):
                break
            rows.append(j)
        if 2 <= len(rows) <= 4:
            words = [w for k in rows for w in left(lines[k]).split()]
            if not any(w.lower().strip(".") in LABEL_WORDS or w.lower() in NON_NAME_STOP for w in words):
                stacks.append((rows, " ".join(w[:1].upper() + w[1:] for w in words)))
        i = rows[-1] + 1
    if not stacks:
        return lines
    seen = Counter(name.lower() for _, name in stacks)
    stacked = {k for rows, _ in stacks for k in rows}
    alone = {w.lower() for k, r in enumerate(lines) if k not in stacked and left(r) is not None
             and len(r["cells"]) == 2 and len(r["cells"][1]["text"].split()) >= 4 for w in [left(r)]}
    drop, out = set(), list(lines)
    for rows, name in stacks:
        unfinished = not re.search(r"[.?!]$", lines[rows[0]]["text"])
        if not _label_name(name) or any(left(lines[k]).lower() in alone for k in rows) \
                or not (seen[name.lower()] >= 2 or unfinished
                        or any(len(lines[k]["cells"]) == 1 for k in rows[1:])):  # a name line under a name
            continue
        for n, k in enumerate(rows):
            r = dict(lines[k])
            speech = r["cells"][1:]
            if n == 0:
                head = dict(r["cells"][0], text=name)
                r["cells"] = [head] + speech
                r["text"] = " ".join([name] + [c["text"] for c in speech])
            elif speech:
                r["cells"] = speech
                r["x0"] = speech[0]["x0"]
                r["text"] = " ".join(c["text"] for c in speech)
            else:
                drop.add(k)
            out[k] = r
    return [r for k, r in enumerate(out) if k not in drop]


_SECTION = re.compile(
    r"(?i)^(?:outlook|(?:q[1-4]\s+)?highlights|segment(?:\s+performance|[- ]+[ivx0-9]+)|"
    r"notes?|(?:financial|operational) (?:review|performance)|(?:product|channel|revenue) mix|"
    r"summary|appendix|guidance|sources?)\s*(?::| - |$)")
_HANDOVER = re.compile(
    r"(?i:\b(?:" + _NOT_MOVED + r"over to|thank you|thanks|welcome|line of|question from|this is|my name is|"
    r"introduce|invite|joined by|hand (?:it )?to))[, ]+(?:(?:Mr|Ms|Mrs|Dr)\.? +)?"
    r"([A-Z][\w'-]*(?: [A-Z][\w'-]*){0,3})")
_STAMP = re.compile(r"(?i)^(?:(?:classification|sensitivity)\s*:\s*)?(?:public|internal|confidential|restricted)(?: \(.+\))?$")


def _page_positions(lines):
    """Per line: (lines before it, lines after it) on the same page, in reading order."""
    pos = {}
    by_page = defaultdict(list)
    for r in lines:
        by_page[r["pno"]].append(r)
    for rs in by_page.values():
        for i, r in enumerate(rs):
            pos[id(r)] = (i, len(rs) - 1 - i)
    return pos


def _is_continuation(prev, cur, before, after):
    """A wrapped speech continuation: same page as the previous line (which has
    no full stop yet), a short lowercase fragment below the header band, framed
    by other speech lines on the page -- never the first or last lines, where
    headers/footers stand, and never a contact/URL fragment."""
    return bool(prev) and prev["pno"] == cur["pno"] \
        and not re.search(r"[.!?:;\"'’”)\]]\s*$", prev["text"]) \
        and cur["text"][:1].islower() and len(cur["text"].split()) <= 4 \
        and cur.get("y0", 0) > 100 and before >= 1 and after >= 2 \
        and not re.search(r"(?i)(www\.|https?://|\b[\w.+-]+@[\w-]+\.)", cur["text"])


def _page_furniture(lines, layout):
    """Separate repeated page stamps and pre-call contact grids from speech."""
    stamps, positions = set(), defaultdict(set)
    page_count = len({r["pno"] for r in lines})
    for r in lines:
        if len(r["text"]) <= 125:
            positions[(r["text"], round(r["y0"]))].add(r["pno"])
    _pos = _page_positions(lines)
    prev_row = None
    for r in lines:
        text = r["text"]
        lab = layout.get(id(r))
        copies = len(positions.get((text, round(r["y0"])), ()))
        repeated = copies >= 3
        # A wrapped speech continuation (previous line ends without a full stop,
        # this line starts lowercase, e.g. "Please go" / "ahead.") is speech,
        # never furniture, however often the same fragment recurs.
        _b, _a = _pos.get(id(r), (0, 0))
        continuation = _is_continuation(prev_row, r, _b, _a)
        prev_row = r
        if continuation:
            continue
        # The same words at the same height on most pages are the page header (a logo word too), never a speaker.
        if repeated and text.lower() not in LABEL_WORDS and ":" not in text and (
                (r["y0"] < (80 if text.isupper() and copies < 5 else 130) and copies >= max(3 if text.isupper() else 5, 0.6 * page_count)) or (text.isupper() and text.startswith("OF "))):
            stamps.add(id(r))
        # A dated running header near the top (company/logo words + the call date)
        # repeated at the same height is furniture even when the column shape
        # made it look like a speaker label.
        if repeated and r["y0"] < 80 and ":" not in text and any(p.search(text) for _, p in DATE_PATTERNS):
            stamps.add(id(r))
        if (_STAMP.fullmatch(text) and (repeated or ":" in text)) or (repeated and lab and lab["name"].lower() not in LABEL_WORDS
                and (lab.get("style") == "column" and re.search(r"(?i)\b(?:ltd|limited)\b", text)
                     or lab.get("rest") and len(text.split()) <= 5 and not text.endswith((".", "?", "!")))):
            stamps.add(id(r))
    opening = next((r["pno"] for r in lines if id(r) in layout and
                    layout[id(r)].get("style") != "welcome" and
                    (layout[id(r)]["name"].lower() in MODERATOR_WORDS or
                     re.search(r"(?i)\b(?:ladies and gentlemen|good (?:afternoon|morning|evening)|welcome (?:to|everyone))\b",
                               r["text"]))), None)
    if opening:
        columns = Counter(r["pno"] for r in lines if r["pno"] < opening
                          and layout.get(id(r), {}).get("style") == "column" and len(r["text"].split()) < 50)
        grids = {page for page,count in columns.items() if count >= 2}
        for r in lines:
            if r["pno"] in grids and len(r["text"].split()) < 50:
                layout.pop(id(r), None)
    return stamps


_ROLE_LINE = re.compile(r"(?i)^(?:analyst|management|moderator|operator|ceo|cfo|md|chairman|director|"
                        r"managing director|chief (?:executive|financial) officer)$")


def _layout_doubt(turns, own):
    """Localize weak evidence. Escalate a recurring missed label across the call."""
    warnings = defaultdict(list)
    missed = defaultdict(set)
    speaker_keys = {t["speaker_key"] for t in turns}
    names = {word for t in turns for word in t["speaker_key"]}
    sizes = sorted(len(t["text"]) for t in turns)
    median = sizes[len(sizes)//2] if sizes else 0
    forms = Counter(t.get("label_style") for t in turns)
    for i, t in enumerate(turns):
        rows = own[t["turn_no"]]
        for r in rows[1:]:
            m = re.fullmatch(r"([A-Z][\w.'’ /&-]{1,65}?)\s*[:–—-]", r["text"])
            if m and not _SECTION.match(m[1]) and not FIELD_RE.match(m[1]):
                missed[m[1]].add(i)
                if not t.get("heading_in_speech"):
                    warnings[i].append("possible embedded label")
        if any(_name_key(m[1]) in speaker_keys for m in re.finditer(
                r"[.?!]([A-Z][\w.'’\-]*(?: [A-Z][\w.'’\-]*){0,4}):", t["text"])):
            warnings[i].append("glued speaker label")
        if t.get("joint_label"):
            warnings[i].append("joint label cannot identify individual")
        text = t["text"]
        if len(text) > max(1800, 10 * median) and re.search(
                r"(?i)\?.{0,24}\b(?:yes|no|we|our|it is|that is|sure|correct)\b", text):
            warnings[i].append("long turn contains question and reply")
        if t["role"] == "moderator" and len(text) > max(3500, 15 * median):
            warnings[i].append("unusually long moderator turn")
        if i+1 == len(turns):
            continue
        nxt = turns[i+1]
        following = own[nxt["turn_no"]]
        if (rows and following and t.get("label_style") == nxt.get("label_style") == "column"
                and len(t["speaker_key"]) == len(nxt["speaker_key"]) == 1
                and rows[-1]["pno"] == following[0]["pno"]
                and 0 < following[0]["y0"] - rows[-1]["y0"] <= 17):
            warnings[i].append("possible stacked column name")
            warnings[i+1].append("possible stacked column name")
        if forms[t.get("label_style")] == 1 and len(turns) >= 12 and t["role"] == "unknown" and len(
                t["speaker_key"]) == 1:
            warnings[i].append("isolated label form")
        invitation = re.search(r"(?i:\b(?:over to|question (?:is )?from)(?: the line of)? (?:Mr\.? |Ms\.? )?)"
                               r"([A-Z][a-z]+) ([A-Z][a-z]+)\b", text[-220:])
        if invitation and t["role"] == "moderator" and not names.intersection(
                w.lower() for w in invitation.groups()) and nxt["role"] == "moderator":
            warnings[i].append("handover without named speaker")
            warnings[i+1].append("handover without named speaker")
        if t["role"] == nxt["role"] == "analyst" and t["speaker_key"] != nxt["speaker_key"] and (
                "?" in text and "?" in nxt["text"]):
            warnings[i].append("two questioners without reply")
            warnings[i+1].append("two questioners without reply")
    if any(len(indices) >= 2 for indices in missed.values()):
        for i in range(len(turns)):
            warnings[i].append("layout: repeated embedded label")
    return warnings


def _doubt(turns, all_lines, final_bucket, participants):
    """Certainty needs proof: tests that hold whatever the layout. A failed test
    marks the speaker unsure with its reason; the text is left as it is."""
    own = defaultdict(list)
    for r in all_lines:
        bucket, no = final_bucket[id(r)]
        if bucket == "turn":
            own[no].append(r)
    names = {t["speaker_key"] for t in turns} | {e["name_key"] for e in participants if e.get("name_key")}
    names = {k for k in names if k and not (len(k) == 1 and k[0] in LABEL_WORDS)}

    warnings = _layout_doubt(turns, own)
    # Scan rejected rows too. A repeated label discarded in different
    # positions cannot be detected by inspecting the surviving prose.
    rejected = defaultdict(set)
    for r in all_lines:
        if final_bucket[id(r)][0] == "page_header_footer" and re.match(
                r"^[-–] (?:Mr|Ms|Mrs|Dr)\.? [A-Z].{2,48} [-–] ", r["text"]):
            rejected[r["text"]].add(round(r["y0"]/24))
    if any(len(bands) >= 3 for bands in rejected.values()):
        for i in range(len(turns)):
            warnings[i].append("layout: speaker labels rejected at varying heights")
    for i, t in enumerate(turns):
        why, text = warnings[i], t["text"]
        rows = own.get(t["turn_no"], [])
        for k, r in enumerate(rows):
            line = r["text"].strip(" :-")
            if r.get("uncertain_line"):
                why.append("unconfirmed page furniture")
            if re.search(r"©|(?i:all rights reserved|republication)", r["text"]):
                why.append("footer inside speech")
            if not k or len(line) > 80 or re.search(r"[.?!]$", line):
                continue
            m = re.match(r"^([A-Z][\w.'’ ]{1,40}?)\s*(?:[|,]|[-–—] )\s*(.+)$", line)
            if _name_key(line) in names or m and _name_key(m[1]) in names:
                why.append("a speaker's name stands alone in the speech")
            if _ROLE_LINE.match(line) or re.match(r"^[A-Z][A-Za-z.' ]{1,30}, ?(?:Analyst|Management|Moderator)$", line):
                why.append("a role line stands in the speech")
        if t["role"] == "management" and re.search(
                r"(?i)\bmy (?:first |next |second )?question\b|congratulations?,? (?:sir|on|to the management|for)|"
                r"thank(?:s| you)(?: so much| very much)? for (?:the|giving me(?: the| this)?) opportunity", text):
            why.append("management turn asks or greets the management")
        label = _name_key(re.sub(r":.*$", "", t.get("printed_label") or ""))
        if label and t["label_style"] != "heading" and label != t["speaker_key"] \
                and t["role_source"] != "participants_list" \
                and (len(t["speaker_key"]) > len(label) or not _key_match(label, t["speaker_key"])):
            why.append("label differs from speaker")
        if re.search(r"\b\w*[a-z][A-Z]\w*\\|\\[A-Z]", text) and len(re.findall(r"\b\w*[a-z][A-Z]\w*", text)) >= 3:
            why.append("broken font")
        if text and not re.search(r"[.?!\"'”’)…\-–]\s*$", text):
            why.append("speech ends mid-sentence")
        nxt = turns[i + 1] if i + 1 < len(turns) else None
        if nxt and nxt.get("label_style") == "name_line" and rows:
            following = own.get(nxt["turn_no"])
            if following and following[0]["pno"] > rows[-1]["pno"] and following[0].get("y0", 999) < 60:
                why.append("next label is a bare line at the top of a page")
        if why:
            old = [x for x in (t.get("speaker_reason") or "").split(", ") if x]
            t["speaker_sure"] = 0
            t["speaker_reason"] = ", ".join(dict.fromkeys(old + why))


_META_SPEAKERS = frozenset({
    "presentation link", "meeting video", "meeting audio", "file name", "din",
    "caution", "video link", "audio link", "recording link", "webcast",
    "webcast link", "transcript link", "replay link", "duration", "call duration",
})
_GLUED_ALPHA_RE = re.compile(r"\b[A-Za-z]{25,}\b")
_SIG_DATE_TEXT_RE = re.compile(r"^Date:\s*20\d\d\.\d\d\.\d\d\b")


_TIMED_LINE_RE = re.compile(
    r"^\[?\d{1,2}(?::\d{2}){1,2}\]?\s+[^:]{1,50}:|^[^\d:][^:]{0,48}?\s+[\[(]?\d{1,2}(?::\d{2}){1,2}[\])]?\s*:?$|^[^\d:][^:]{0,48}?\s+[\[(]\d{1,2}(?::\d{2}){1,2}[\])]\s*:")
_CLOCK_RE = re.compile(
    r"(?i)(?<!inaudible )(?<![\d:])\d{1,2}:\d{2}(?::\d{2})?(?![\d:])(?!\s*(?:[ap]\.?\s?m\b|ist\b|hrs?\b|hours\b))")
_NOT_SPEECH_RE = re.compile(
    r"(?i)\bend\s+of\s+(?:the\s+)?transcript\b|[(\[]\s*audio\s+end|stopped\s+transcription|"
    r"\btranscript\s+(?:has\s+been|was|is)\s+edited\b|\bedited\s+(?:for|to\s+improve)\s+(?:readability|clarity)\b|"
    r"\b(?:meeting|call|event)\s+duration\s*:|\b\d+h\s+\d+m\s+\d+s\b")
# seven or more "First Last," names in a row is a participant roster
_ROSTER_RE = re.compile(r"(?:\b[A-Za-z]{2,} [A-Z][A-Za-z]*, ){7,}")

# --- printed closing notes: a reader hint only; every word stays in its turn ---------------------
_NOTE_PHRASE_RE = re.compile(
    r"(?i)(?:[*(\-–]+\s*)?(?:"
    r"\bend\s+of\s+(?:the\s+)?transcript\b|(?<=\s)-\s*end\s*-(?=\s|$)|"
    r"(?:\bplease\s+)?\b(?:notes?|disclaimer|declaimer)\s*[:\-–]?\s+(?=(?:this|the\s+(?:above\s+|following\s+)?(?:transcript|document)|"
    r"please|certain|blanks|figures|no\s+part|\d+\.)\b)|"
    r"\bthis\s+is\s+a\s+transcription\b|"
    r"\b(?:this|the(?:\s+above|\s+following)?)\s+(?:transcript|document)\s+(?:has\s+been|was|is)\s+(?:edited|auto-generated)\b|"
    r"\bfor\s+further\s+(?:information|details|queries|clarifications?)\s*,?\s*please\s+contact\b|"
    r"\bcontact\s+information\s*:)")
# a "Name:" still standing after the phrase may be a speaker the parser missed; contact fields are not
_LATER_LABEL_RE = re.compile(r"(?<![\w@])([A-Z][A-Za-z.'’\-]*(?: [A-Z][A-Za-z.'’\-]*){0,3}) ?:(?=\s|$)")
_NOT_A_SPEAKER = frozenset("""note notes disclaimer declaimer email e-mail mail tel phone telephone mobile fax contact
contacts website web address cin information relations""".split())


def maybe_note_from(text: str) -> int | None:
    """First offset where a closing-note phrase stands with no later '?' or speaker label.
    Only meaningful for the last turn: any later turn is a later speaker label."""
    for m in _NOTE_PHRASE_RE.finditer(text):
        if "?" in text[m.start():]:
            continue
        if any(x[1].lower().rstrip(".").split()[-1] not in _NOT_A_SPEAKER
               for x in _LATER_LABEL_RE.finditer(text, m.end())):
            continue
        return m.start()
    return None


# speaker-label forms left inside a turn after label parsing
_LABEL_IN_TURN_RES = [
    re.compile(r"(?:^|[.?!]\s+|\s)[A-Z][A-Za-z.'’\-]*(?:\s+[A-Z][A-Za-z.'’\-]*){0,4}\s*"
               r"\[\s*\d{1,2}\s*:\s*\d{2}(?:\s*:\s*\d{2})?\s*\]\s*:"),
    re.compile(r"(?:^|[.?!]\s+|\s)\[\s*\d{1,2}\s*:\s*\d{2}(?::\d{2})?\s*\]\s+[A-Z][A-Za-z.'’\- ]{1,40}:"),
    re.compile(r"(?:^|[.?!]\s+)(?:male|female|unknown|unidentified)\s+(?:speaker|participant)\b[^.]{0,20}:"),
    re.compile(r"(?:^|[.?!]\s+)[A-Z][A-Za-z.'’]*(?:\s+[A-Z][A-Za-z.'’\-]*){1,4}\s*"
               r"\(\s*\d{1,2}:\d{2}(?::\d{2})?\s*[-–—]\s*\d{1,2}:\d{2}(?::\d{2})?\s*\)\s+[A-Z]"),
]


def flag_turns(turns: list[dict], timed: bool = False) -> None:
    """Set each turn's closing_note (a note phrase in the last three turns) and check_text (what
    looks wrong in it), or None. A flag never refuses a call."""
    glued = [[m for m in _GLUED_ALPHA_RE.findall(t.get("text") or "")
              if not m.lower().startswith(("http", "www", "mailto"))] for t in turns]
    many_glued = sum(map(len, glued)) >= 10
    for i, (t, bad) in enumerate(zip(turns, glued)):
        why = []
        spk = norm_space(t.get("speaker") or "")
        txt = t.get("text") or ""
        if len(spk) > 55:
            why.append("sentence-long speaker name")
        if spk.strip(" .:-").lower() in ORDINAL_STOP:
            why.append("ordinal speaker")
        if (t.get("turn_no") or 0) <= 4 and (
                spk.lower() in _META_SPEAKERS or txt.lstrip().startswith(("http://", "https://"))
                or _SIG_DATE_TEXT_RE.match(txt.lstrip())):
            why.append("front-matter or metadata turn")
        at_end = i >= len(turns) - 3
        t["closing_note"] = "closing note inside turn" if at_end and (
            _NOT_SPEECH_RE.search(txt) or _NOTE_PHRASE_RE.search(txt)) else None
        if not at_end and _NOT_SPEECH_RE.search(txt):
            why.append("not speech inside turn")
        if _ROSTER_RE.search(txt):
            why.append("list of names inside turn")
        lead = re.match(r"\s*\d{1,2}(?::\d{1,2}){1,2}(?:\.\d+)?\s(?!\s*(?i:[ap]\.?\s?m\b|ist\b|hrs?\b|hours\b))", txt)
        if lead or timed and _CLOCK_RE.search(txt):
            why.append("clock time or time label inside turn")
        if any(rx.search(txt) for rx in _LABEL_IN_TURN_RES):
            why.append("speaker label form inside turn")
        if many_glued and bad:
            why.append("glued words")
        t["check_text"] = "; ".join(why) or None


def outside_text_flag(title_chars: int, non_hf_chars: int) -> str | None:
    """Flag for a large share of the text standing outside the turns, or None."""
    if title_chars > 2000 and non_hf_chars > 0 and title_chars > 0.30 * non_hf_chars:
        return f"large text outside turns ({title_chars * 100 // non_hf_chars}% of characters)"
    return None


def parse_document(pages: list[list[dict]], symbol: str | None = None, raw_pages=None, known_at=None) -> dict:
    """Parse extracted row-pages into turns, statements, leftovers and accounting."""
    raw_pages = raw_pages if raw_pages is not None else pages
    npages = len(pages)
    all_lines = []
    for pg in pages:
        for r in pg:
            line = dict(r)
            line["is_hf"] = False
            all_lines.append(line)
    _n_lines = [r["text"] for r in all_lines]
    all_lines = _join_stacked_labels(all_lines)
    stacked_labels = _n_lines != [r["text"] for r in all_lines]
    _dash_labels(all_lines)
    # A digital signature can share the last baseline with a real reply.
    # Separate it before classifying the repeated block at the page foot.
    separated = []
    for row in all_lines:
        sig = re.search(r"(?i)\bdigitally signed by\b", row["text"]) if row["y0"] > 650 else None
        if sig and sig.start():
            separated.append(dict(row, text=row["text"][:sig.start()].strip(), cells=[]))
            row = dict(row, text=row["text"][sig.start():], cells=[])
        separated.append(row)
    all_lines = separated

    # Detect boundaries before repeated headers: recurring dialogue labels are not furniture.
    page_sets = defaultdict(set)
    for r in all_lines:
        k = _dedupe_key(r["text"])
        if 2 <= len(k) <= 160:
            page_sets[k].add(r["pno"])
    # Restrict every furniture rule inside dialogue to the page margins.
    # Small changes in pagination can move a footer a few points.
    _line_pos = _page_positions(all_lines)
    edge_pages = defaultdict(set)
    def margin_key(row):
        before, after = _line_pos[id(row)]
        if min(before, after) <= 5 or row["y0"] > 720:
            text = row["text"]
            if after <= 3 and row["y0"] > 600:
                # Only a running page counter can vary, not a figure in speech.
                text = re.sub(r"^\d{1,3}(?=\s*(?:\|\s*page\b|/\d+$|\s+\d+$))", "#", text, flags=re.I)
                text = re.sub(r"\b(?:page +)?\d{1,3}(?= *(?:-|of \d+)?$| +\d{2}[./-]\d{2}[./-]\d{4})",
                              "#", text, flags=re.I)
            return (text, before <= after)
    for row in all_lines:
        if place := margin_key(row):
            edge_pages[place].add(row["pno"])
    # A changing counter in a dated footer is independent of whether
    # its first cell happens to look like a person.
    footer_pages = defaultdict(set)
    footer_key = {}
    for r in all_lines:
        if _line_pos[id(r)][1] <= 2 and (m := re.fullmatch(
                r"(.{3,110}?) [-–] \d+ [-–] \d{1,2}[./-]\d{1,2}[./-]\d{2,4}", r["text"])):
            key = (m[1], round(r["y0"]/12))
            footer_pages[key].add(r["pno"])
            footer_key[id(r)] = key
    _hdr_early = extract_header(raw_pages, npages, known_at=known_at)
    _company_key = _name_key(_hdr_early.get("company_printed") or "")
    layout = {id(all_lines[i]): lab for i, lab in _boundaries(all_lines, _hdr_early.get("title_page") or 1).items()}
    stamps = _page_furniture(all_lines, layout)
    # A running header read as a label: at the top of a page, its "speech" is
    # just the company's name.
    _top, _rank = {}, Counter()
    for r in all_lines:
        _top[id(r)] = _rank[r["pno"]] < 2
        _rank[r["pno"]] += 1
    for r in all_lines:
        lab = layout.get(id(r))
        if not lab or not _top[id(r)] or lab["name"].lower() in LABEL_WORDS or HONORIFIC_START.match(lab["name"]):
            continue
        header = r["pno"] > (_hdr_early.get("title_page") or 1) and _company_key and lab.get("rest") \
            and _name_key(lab["rest"]) == _company_key
        if header:
            stamps.add(id(r))
            del layout[id(r)]
    stamp_count = sum(k in stamps for k in layout)

    # digital-signature stamp blocks are page furniture, never speech,
    # however label-like their first words look ("Digitally signed by Ankur
    # Srivastava DN: c=IN, o=Personal, ... st=Uttar Pradesh, ...")
    _SIG_START = re.compile(r"(?i)^(digitally signed by\b|dn:\s*c=|[A-Z][A-Za-z .]{1,40}?\b(?:dn:\s*c=|digitally signed by\b))")
    _SIG_CONT = re.compile(r"(?i)^(st[=:]|o[=:]|l[=:]|postalcode[=:]|street[=:]|serialnumber[=:]|cn[=:]|2\.5\.4\.|[0-9a-f]{32,}\b)")
    _sig_ids = set()
    _in_stamp = False
    _stamp_pno = None
    for _r in all_lines:
        _t = _r["text"]
        if _r["pno"] != _stamp_pno:
            _in_stamp = False
            _stamp_pno = _r["pno"]
        _sig_keys = re.findall(r"(?i)\b(st|o|l|cn|serialnumber|postalcode|street|title|2\.5\.4\.\d+)[=:]", _t)
        if _SIG_START.match(_t) or len(_sig_keys) >= 2:
            _in_stamp = True
            _sig_ids.add(id(_r))
        elif _in_stamp and (_SIG_CONT.match(_t)
                            or re.search(r"(?i)\b(st|o|l|cn|serialnumber|postalcode|street)[=:]", _t)
                            or (re.search(r"(?i)\bemail[=:]", _t) and re.search(r"(?i)\bcn[=:]|[0-9a-f]{32,}\b", _t))
                            or re.search(r"[0-9a-f]{32,}\b", _t)
                            or (len(_t.split()) <= 12 and not re.search(r"[.!?]\s*$", _t))):
            _sig_ids.add(id(_r))
        elif len(_t.split()) > 12:
            _in_stamp = False

    def is_hf(r, prev_row=None):
        if r.get("dash_name") or layout.get(id(r), {}).get("style") in ("joint", "opening"):
            return False
        if id(r) in stamps or id(r) in _sig_ids:
            return True
        t = r["text"]
        if re.search(r"(?i)all rights reserved|republication or redistribution|^\s*©\s*(?:19|20)\d\d", t):
            return True
        if id(r) in layout:
            return False
        if PAGE_MARK_RE.match(t):
            return True
        # a wrapped continuation of the previous speech line (no full stop yet,
        # lowercase start) is speech even when the same fragment recurs on
        # many pages ("Please go" / "ahead." was lost exactly here)
        _b, _a = _line_pos.get(id(r), (0, 0))
        if _is_continuation(prev_row, r, _b, _a):
            return False
        k = _dedupe_key(t)
        npg = len(page_sets.get(k, ()))
        if npg >= 3 and npg >= 0.30 * max(1, npages) and min(_b, _a) <= 4 and not re.search(r"(?i)\b(?:go ahead|please proceed|kindly proceed)\.$", t):
            # never strip a speaker label line, in either format: colon labels and standalone
            # name lines (a chat-format speaker heading repeated on most pages is dialogue, not furniture).
            # The company name itself as a running header is furniture even though it looks name-like.
            if parse_label(t) and not (PARTICIPANT_HEADER_RE.match(t) and _is_participant_header_line([r], 0)):
                return False
            cand = _name_line_candidate(t)
            if cand and not (_company_key and _key_match(cand[1], _company_key)):
                return False
            return True
        return False
    for _ri, r in enumerate(all_lines):
        r["is_hf"] = is_hf(r, all_lines[_ri - 1] if _ri else None)
    # a standalone "name" that only ever stands at the very top of a page, on
    # two or more pages, is a logo (OCR reads it differently from page to page)
    _cands = defaultdict(list)
    for r in all_lines:
        _c = _name_line_candidate(r["text"])
        # "CA" is a logo's letters as often as a title, so only Mr/Ms/Mrs/Dr vouch for a person
        if _c and _c[0].lower() not in LABEL_WORDS and ":" not in r["text"] \
                and not re.match(r"(?i)^(mr|ms|mrs|dr)\b", _c[0]):
            _cands[_c[1]].append(r)
    _at = {id(r): i for i, r in enumerate(all_lines)}
    for rows in _cands.values():
        if len({x["pno"] for x in rows}) >= 2 and all(_top[id(x)] for x in rows):
            for x in rows:
                x["is_hf"] = True
                layout.pop(id(x), None)
                # the running head under the logo: company name and call date
                for y in all_lines[_at[id(x)] + 1:_at[id(x)] + 4]:
                    _t = y["text"]
                    if y["pno"] != x["pno"] or y.get("y0", 0) > 100 or not (
                            re.sub(r"[^a-z]", "", _t.lower()).endswith("limited") and len(_t) <= 60
                            or any(k.fullmatch(_t) for _, k in DATE_PATTERNS)
                            or re.fullmatch(r"[A-Z][a-z]{2,8}\.? ?\d{1,2}, ?\d{4}", _t)):
                        break
                    y["is_hf"] = True
                    layout.pop(id(y), None)
    # A repeated signature block spans multiple rows and may overlap
    # the page number. Prove its anchor separately on each page.
    anchors = defaultdict(set)
    for r in all_lines:
        if r["y0"] > 650 and (m := re.match(r"(?i)digitally signed by (.+?)(?: DN:|$)", r["text"])):
            anchors[m[1]].add(r["pno"])
    signature_pages = set().union(*(pages for pages in anchors.values() if len(pages) >= 2))
    for r in all_lines:
        if r["pno"] in signature_pages and r["y0"] > 650 and re.search(
                r"(?i)\b(?:serialnumber|postalcode|2\.5\.4\.20)=", r["text"]):
            r["is_hf"] = True
            continue
        if not r["is_hf"] or PAGE_MARK_RE.match(r["text"]):
            continue
        if id(r) in _sig_ids and r["y0"] > 650 and len(signature_pages) >= 2 and r["pno"] in signature_pages:
            continue
        if len(edge_pages.get(margin_key(r), ())) < 2 or re.search(r"(?i)\b(?:go ahead|please proceed)\.$", r["text"]):
            if r["pno"] < (_hdr_early.get("title_page") or 1):
                continue
            r["is_hf"] = False
            r["uncertain_line"] = True
    for r in all_lines:
        if len(footer_pages.get(footer_key.get(id(r)), ())) >= 2:
            r["is_hf"] = True
    # Header and footer rows that stand at one height on most pages, in a block
    # from the page edge, are furniture even when they look like a name.
    # A label seen at three or more heights, or one followed by a sentence, is speech.
    _heights = defaultdict(set)
    for r in all_lines:
        if lab := layout.get(id(r)):
            _heights[lab["name"]].add(round(r["y0"] / 8))
    _spoken = {id(r) for r in all_lines if (lab := layout.get(id(r))) and (
        len(_heights[lab["name"]]) >= 3 or str(lab.get("rest") or "").rstrip().endswith((".", "!", "?")))}
    _furniture = furniture_ids(all_lines, keep=_spoken)
    for r in all_lines:
        if id(r) in _furniture:
            r["is_hf"] = True
            layout.pop(id(r), None)
    # OCR can split a logo into different scraps on every page.
    # Require a repeated company/date anchor below the same narrow band.
    logos = defaultdict(list)
    for i, r in enumerate(all_lines[:-1]):
        date = all_lines[i+1]
        if (not r["is_hf"] or not date["is_hf"] or r["y0"] > 110 or date["pno"] != r["pno"]
                or not _company_key or _name_key(r["text"]) != _company_key
                or not any(p.fullmatch(date["text"]) for _, p in DATE_PATTERNS)):
            continue
        before = _line_pos[id(r)][0]
        scraps = all_lines[i-before:i]
        if (0 < before <= 6 and all(len(x["text"]) <= 24 and ":" not in x["text"]
                                    and x["x0"] + 100 < r["x0"] for x in scraps)
                and any(re.search(r"[=~()<>]", x["text"]) for x in scraps)):
            logos[round(r["y0"]/10)].append(scraps)
    for blocks in logos.values():
        if len(blocks) >= 3:
            for block in blocks:
                for r in block:
                    r["is_hf"] = True
    content = [r for r in all_lines if not r["is_hf"]]
    # an attendance table appended after the call ("Conference Name", "Sr. No.")
    # ends where dialogue begins: a second conference in the same file starts
    # its own turns instead of being swallowed by this non-speech bucket.
    _table = next((i for i, r in enumerate(content) if r["pno"] > max(2, npages // 2)
                   and re.match(r"(?i)^(conference name\b|sr\.? ?no\.? +name\b|main speaker\(s\)|participating members from the management team\b)", r["text"])), None)
    attendance = []
    if _table is not None:
        _end = len(content)
        for _j in range(_table + 1, len(content)):
            if _line_starts_dialogue(content, _j):
                _end = _j
                break
        attendance = content[_table:_end]
        _att_ids = {id(r) for r in attendance}
        content = [r for r in content if id(r) not in _att_ids]

    hdr = _hdr_early
    title_page = hdr.get("title_page") or 1

    labels = {i: layout[id(r)] for i,r in enumerate(content) if id(r) in layout}
    # A roster heading, signature block, link/metadata header, or Safe Harbour
    # notice before the first spoken line is front matter. Never discard inside dialogue.
    _safe_harbour = re.compile(r"(?i)^safe\s+harbou?r\b")
    _meta_re = re.compile(r"(?i)(?:https?://|www\.|\b(?:duration|file\s+name|presentation\s+link|meeting\s+video)\s*:|\bdin\s*:?\s*\d{6,}|\bdigitally\s+signed\b|\bdate\s*:\s*\d{4}\.\d{2}\.\d{2})")
    _transcript_hdr = re.compile(r"(?i)^transcript\s*:?$")
    _lead_ts = re.compile(r"^(?:\[?\d{1,2}(?::\d{2}){1,2}\]?\s*|\(\d{1,2}(?::\d{2}){1,2}[^)]*\)\s*)")
    def _front_speech(t):
        t2 = _lead_ts.sub("", norm_space(t)).strip()
        return _speech_rest(t2) or bool(_WELCOME_START_RE.match(t2) and len(t2.split()) >= 2)
    while labels:
        first = min(labels)
        lab = labels[first]
        nxt = min((k for k in labels if k > first), default=None)
        between = [r["text"].strip() for r in content[first + 1:nxt]] if nxt is not None else []
        sh_idx = next((j for j, t in enumerate(between) if _safe_harbour.match(t)), None)
        pno_f = content[first]["pno"]
        rest_f = norm_space(lab.get("rest") or "")
        all_f = [rest_f, *between] if rest_f else list(between)
        no_speech = not any(_front_speech(t) for t in all_f if t)
        is_roster = (pno_f == title_page and re.fullmatch(
            r"(?i)management|moderators|analysts|participants|speakers", lab["name"])
            and _looks_like_entry(rest_f))
        is_sh = (nxt is not None and pno_f <= title_page + 1
                 and not _speech_rest(rest_f)
                 and (_safe_harbour.match(lab["name"])
                      or (sh_idx is not None and not any(_speech_rest(t) for t in between[:sh_idx]))))
        _sig_meta = re.compile(r"(?i)(?:\bdin\s*:?\s*\d{6,}|\bdigitally\s+signed\b|\bdate\s*:\s*\d{4}\.\d{2}\.\d{2})")
        look_ahead = []
        if pno_f <= title_page and no_speech:
            for r_la in content[first + 1:first + 13]:
                if r_la["pno"] > pno_f or _front_speech(r_la["text"]):
                    break
                look_ahead.append(r_la["text"].strip())
        is_front_meta = (nxt is not None and pno_f <= title_page + 1 and no_speech
                         and not (lab["name"].lower() in LABEL_WORDS and re.match(r"(?i)https?://", rest_f))
                         and (any(_meta_re.search(t) for t in all_f)
                              or any(_sig_meta.search(t) for t in look_ahead)
                              or any(re.search(r"(?i)\btranscript\s*:$", t) for t in between)
                              or (bool(rest_f) and re.search(r"(?i)\btranscript\s*:$", rest_f))
                              or (pno_f <= title_page and (
                                  bool(re.match(r"^[-–—•·]\s*", rest_f) and _designation_only_ext(rest_f.lstrip("-–—•· ")))
                                  or any(re.match(r"^[-–—•·]\s*", t) and _designation_only_ext(t.lstrip("-–—•· ")) for t in between[:2])
                                  or (any("|" in t for t in all_f) and any(_designation_only_ext(p.strip()) for t in all_f for p in t.split("|")))
                              ))))
        if not (is_roster or is_sh or is_front_meta):
            break
        del labels[first]
    first_idx = min(labels, default=None)
    dash_dialogue = False
    if first_idx is None:
        # With no explicit boundaries, anchor a recurring shape to a speech line.
        for detect, minimum in ((_name_line_candidate, 2), (_inline_name_split, 3)):
            found = {i: candidate for i, r in enumerate(content) if r["pno"] >= title_page
                     and (candidate := detect(r["text"])) and not _is_participant_header_line(content, i)}
            counts = Counter(c[1] for c in found.values())
            for i, (name, key, rest) in found.items():
                if detect is _name_line_candidate:
                    if i+1 >= len(content) or i+1 in found or not _speech_like(content[i+1]["text"]):
                        continue
                    if _designation_only_ext(content[i+1]["text"]):
                        continue
                if name.lower().strip(".") in LABEL_WORDS or counts[key] >= minimum or (
                        detect is _name_line_candidate and rest):
                    first_idx = i
                    break
            if first_idx is not None:
                break
    if first_idx is None:
        # Dash-style transcripts ("Name- speech" / "Name - speech") have no
        # colon or standalone label rows; accept only a recurring multi-speaker
        # exchange with question marks, never a single list or notice.
        dash_re = re.compile(r"^([A-Z][\w.'’]*(?: [A-Za-z][\w.'’]*){0,3})\s*[-–—]\s+(.+)$")
        pairs = {}
        for i, row in enumerate(content):
            m = dash_re.fullmatch(row["text"])
            if m and not FIELD_RE.match(m[1]) and not _SECTION.match(m[1]):
                pairs[i] = dict(name=m[1], rest=m[2].strip(), style="heading", colon=False)
        keys = [_name_key(lab["name"]) for i, lab in sorted(pairs.items())]
        returns = Counter()
        prev_key = None
        for k in keys:
            if k != prev_key:
                returns[k] += 1
            prev_key = k
        if sum(n >= 2 for n in returns.values()) >= 2 and any("?" in r["text"] for r in content):
            first_dash = next(i for i, lab in sorted(pairs.items())
                              if returns[_name_key(lab["name"])] >= 2)
            first_idx = first_dash
            labels = {i: lab for i, lab in pairs.items() if i >= first_dash}
            dash_dialogue = True
    header_region = content[:first_idx] if first_idx is not None else content
    body_lines = content[first_idx:] if first_idx is not None else []

    # participants from header region
    participants, p_consumed = parse_participants(header_region)

    # leftover bucket per line id (use id(r) for content lines and hf lines)
    line_bucket = {}
    for r in all_lines:
        if r["is_hf"]:
            line_bucket[id(r)] = "page_header_footer"
    for r in attendance:
        line_bucket[id(r)] = "participants"
    for i, r in enumerate(header_region):
        line_bucket[id(r)] = "participants" if i in p_consumed else ("front_matter" if r["pno"] < hdr.get("title_page", 1) else "title")
    # any content line before title page that is participant-consumed keeps participants bucket

    boundaries = {i-first_idx: lab for i, lab in labels.items()}
    for i, lab in boundaries.items():
        if lab.pop("bold_tail", False):
            # A next line in small letters carries the sentence on: "Nomura / has cut its forecast".
            goes_on = i+1 < len(body_lines) and body_lines[i+1]["text"][:1].islower()
            if not goes_on and _proves_affiliation(lab["rest"], _name_key(lab["name"]), participants):
                lab["rest"] = ""
            else:
                lab["unproven_tail"] = True
    known_keys = {_name_key(lab["name"]) for lab in labels.values()}
    part_keys = {e["name_key"] for e in participants if e["name_key"]}
    known_keys.update(part_keys)
    names = [None if r.get("column_heading") else _name_line_candidate(r["text"]) for r in body_lines]
    name_line_counts = Counter(n[1] for n in names if n)
    inline = [_inline_name_split(r["text"]) if len(labels) < 3 or r.get("bold") else None
              for r in body_lines]
    known_keys.update(k for k,n in Counter(v[1] for v in inline if v).items() if n >= 2)
    bullets = Counter(round(r["x0"]) for r in body_lines if re.match(r"^[-•·] +[A-Za-z]", r["text"]))
    qa_names = sorted({lab["name"] for lab in labels.values() if lab.get("style") == "qa"}, key=len, reverse=True)
    hyphen_doc = any(lab.get("entry_text") for lab in labels.values())

    # Accept direct handovers, not incidental mentions in a sentence about a business.
    handovers = set()
    for row in body_lines:
        for m in _HANDOVER.finditer(row["text"]):
            key = _name_key(m[1])
            handovers.update(key[:n] for n in range(1, len(key)+1))
    label_counts = Counter(_name_key(lab["name"]) for lab in labels.values())
    proven = part_keys | handovers

    def is_section(i, row, lab):
        text = row["text"]
        if _SECTION.match(text) or (lab and _SECTION.fullmatch(lab["name"])):
            return True
        if lab:
            if lab["rest"] or lab.get("style"):
                return False
            # A separate speaker column remains a boundary even for an unknown name.
            if not any(abs(row["x0"]-prev["x0"]) < 4 for prev in body_lines[max(0, i-5):i]
                       if len(prev["text"]) > 50):
                return False
            candidate = lab["name"]
        elif row.get("bold") and names[i]:
            candidate = names[i][0]
        else:
            return False
        key = _name_key(candidate)
        return (len(key) == 1 and candidate.lower() not in LABEL_WORDS and not HONORIFIC_START.match(candidate)
                and key not in proven and max(label_counts[key], name_line_counts[key]) <= 1)


    # Preserve the established layout. Suppress only whole, repeated
    # numbered footer rows when appending speech.
    footer_rows = defaultdict(list)
    for row in body_lines:
        if _line_pos[id(row)][1] == 0 and re.match(r"(?i)^(?:\d+ *\||page \d+ of \d+ )", row["text"]):
            key = re.sub(r"(?i)^(page )?\d+", "#", row["text"])
            footer_rows[key, round(row["y0"]/5)].append(row)
    numbered = {id(row) for rows in footer_rows.values() if len(rows) >= 3 for row in rows}

    # turn building
    turns = []
    cur = None

    def start_turn(name_printed, name_key, label_pno, line, style="colon", rest=""):
        nonlocal cur
        if cur is not None:
            turns.append(cur)
        if line is not None and style == "column" and line.get("cells"):
            label_text = norm_space(line["cells"][0]["text"])
        else:
            label_text = line["text"].removesuffix(rest).strip() if line else name_printed
        label_text = re.sub(r"\s*[-–—]\s*$", "", label_text).strip()
        if style == "question":
            label_text = "Question:"
        cur = {"printed_label": label_text, "speaker": name_printed, "speaker_key": name_key, "page_start": label_pno,
               "parts": [], "spans": [], "text": "", "struck": [], "label_style": style}
        return cur

    def add_segment(turn, text, pno, struck_parts=None):
        text = norm_space(text)
        if not text:
            return
        if turn["text"]:
            turn["text"] += " "
        start = len(turn["text"])
        turn["text"] += text
        turn["spans"].append([start, len(turn["text"]), pno])
        if struck_parts:
            for sp in struck_parts:
                sp = norm_space(sp)
                if not sp:
                    continue
                idx = text.find(sp)
                if idx >= 0:
                    turn["struck"].append({"start": start + idx, "end": start + idx + len(sp), "text": sp})

    def consume_text(turn, text, pno, struck_parts=None, allow_mid=True):
        """Add text to turn, splitting out known mid-line speaker labels."""
        nonlocal cur
        text = norm_space(text)
        if not text:
            return
        if allow_mid and qa_names:
            mid = re.search(r"(?<=[.?!]) +([QA]) - (.+)", text)
            if mid:
                add_segment(turn, text[:mid.start()], pno, struck_parts)
                tail = mid[2]
                name = next((n for n in qa_names if tail.startswith(n + " ") or tail.startswith(n + ".")), "")
                turn = start_turn(name or "Unknown Speaker", _name_key(name or "Unknown Speaker"), pno, None, "qa")
                text = tail[len(name):].removeprefix(".").strip()
        if allow_mid:
            mids = _valid_mid_label(text, known_keys, part_keys - known_keys)
            if mids:
                pos = 0
                for start, name, after in mids:
                    if _SECTION.match(name):
                        turn["heading_in_speech"] = True
                        continue
                    seg = text[pos:start].strip()
                    if seg:
                        add_segment(turn, seg, pno, struck_parts if pos == 0 else None)
                    key = _name_key(name)
                    turn = start_turn(name, key, pno, None, style="mid")
                    cur = turn
                    pos = after
                seg = text[pos:].strip()
                if seg:
                    add_segment(turn, seg, pno, None)
                return
        add_segment(turn, text, pno, struck_parts)

    if first_idx is not None:
        heading_entries = []
        prev_ends = True  # previous body line ended a sentence (or was a label/heading line)
        for i, r in enumerate(body_lines):
            text = r["text"]
            pno = r["pno"]
            _phm = PARTICIPANT_HEADER_RE.match(text)
            if i not in boundaries and _phm and _speech_rest((_phm.group(2) or "").strip()):
                # "Management: Mr. Bansal, its early days..." once the
                # conversation has begun is a dialogue label, not a list
                lab2 = parse_label(text)
                if lab2:
                    turn = start_turn(lab2["name"], _name_key(lab2["name"]), pno, r,
                                      lab2.get("style", "colon"), lab2["rest"])
                    cur = turn
                    line_bucket[id(r)] = ("turn", turn)
                    if lab2["rest"]:
                        consume_text(turn, lab2["rest"], pno, r.get("struck_parts"))
                    prev_ends = bool(re.search(r"[.!?:;\"'’”)\]]\s*$", text))
                    continue
            if cur is None and i not in boundaries and _is_participant_header_line(body_lines, i):
                line_bucket[id(r)] = "participants"
                prev_ends = True
                continue
            lab = boundaries.get(i)
            # The analyst heading announces the next explicit label.
            # Keep both printed lines on that turn, never in the prior answer.
            if i+1 in boundaries and r.get("bold") and (announcement := _heading_from_line(text)):
                if _name_key(announcement[0]) == _name_key(boundaries[i+1]["name"]):
                    heading_entries.append({"name_printed": announcement[0], "name_key": _name_key(announcement[0]),
                                            "role": "analyst", "firm": announcement[1],
                                            "designation": None, "raw": text})
                    boundaries[i+1]["announcement"] = r
                    continue
            # During a spoken introduction, preserve contiguous lists of
            # names and designations verbatim, including the last entry.
            if cur and not lab and names[i] and names[i][2] and re.search(
                    r"(?i)\b(?:director|chairman|chief|president|officer)\b", text) and (
                    cur.get("intro_list") or re.search(r"(?i)\b(?:with us|honoured to have)\b.{0,120}:$", cur["text"])):
                cur["intro_list"] = True
                line_bucket[id(r)] = ("turn", cur)
                add_segment(cur, text, pno, r.get("struck_parts"))
                continue
            if cur:
                cur.pop("intro_list", None)
            if cur and not (lab and lab.get("matched_column")) and is_section(i, r, lab):
                cur["heading_in_speech"] = True
                line_bucket[id(r)] = ("turn", cur)
                add_segment(cur, text, pno, r.get("struck_parts"))
                prev_ends = True
                continue
            hd = _heading_from_line(text)
            if hd and i not in boundaries:
                hk = _name_key(hd[0])
                name_toks = [t for t in hd[0].split() if t]
                full_name = len(name_toks) >= 2 or hd[0].strip().lower() in LABEL_WORDS
                exact_name = hk in known_keys or hk in part_keys
                # repair 2: a heading-looking line is only a heading when it stands alone (previous line
                # ended a sentence), is a full name (not a surname-only fragment) and matches a speaker.
                if prev_ends and text[:1].isupper() and (full_name or exact_name) and \
                        (_keys_match(hk, known_keys) or _keys_match(hk, part_keys)):
                    cur = start_turn(hd[0], hk, pno, r, "heading")
                    line_bucket[id(r)] = ("turn", cur)
                    heading_entries.append({"name_printed": hd[0], "name_key": hk, "role": "analyst",
                                            "firm": hd[1], "designation": None, "raw": text})
                    known_keys.add(hk)
                    prev_ends = True
                    continue
            if lab:
                if lab.get("entry_text"):
                    heading_entries.extend(_parse_participant_entries(lab["entry_text"], None))
                key = _name_key(lab["name"])
                turn = start_turn(lab["name"], key, pno, r, lab.get("style", "colon"), lab["rest"])
                if lab.get("announcement"):
                    prior = lab["announcement"]
                    turn["printed_label"] = prior["text"] + " " + turn["printed_label"]
                    line_bucket[id(prior)] = ("turn", turn)
                if lab.get("style") == "joint":
                    turn["joint_label"] = True
                turn["matched_column"] = lab.get("matched_column", False)
                turn["unproven_tail"] = lab.get("unproven_tail", False)
                cur = turn
                line_bucket[id(r)] = ("turn", turn)
                if lab["rest"]:
                    consume_text(turn, lab["rest"], pno, r.get("struck_parts"))
                elif lab.get("style") == "column" and r.get("cells") and len(r["cells"]) >= 2:
                    # rule (c): two-column row right-hand speech cells on the same turn
                    consume_text(turn, " ".join(c["text"] for c in r["cells"][1:]),
                                 pno, r.get("struck_parts"))
                prev_ends = bool(re.search(r"[.!?:\"'\u201d)\]]\s*$", text))
                continue
            # Text-only fallback for single-column transcripts.
            cand = names[i] or inline[i]
            if cand:
                name, key, extra = cand
                previous = body_lines[i-1]["text"] if i else ""
                separate = prev_ends and not re.search(r"\b(?:Mr|Ms|Mrs|Dr|[A-Z])\.$", previous)
                introduced = name.lower() in previous.lower() and re.search(
                    r"(?i)\b(from|questions?|go[- ]ahead|please|next|welcome)\b", previous)
                repeated = name_line_counts[key] >= 2 or _keys_match(key, known_keys)
                standalone = names[i] and i+1 < len(names) and not names[i+1]
                isolated = standalone and (r.get("bold") or
                    (i and r["y0"]-body_lines[i-1]["y0"] > 20 and len(key) >= 2))
                if (separate or (introduced and extra and r.get("bold"))) and (repeated or introduced or isolated or name.lower() in LABEL_WORDS or
                                 (standalone and extra)):
                    if names[i] and extra:
                        heading_entries.extend(_parse_participant_entries(extra, None))
                    cur = start_turn(name, key, pno, r, "name_line" if names[i] else "inline", "" if names[i] else extra)
                    line_bucket[id(r)] = ("turn", cur)
                    if not names[i]:
                        consume_text(cur, extra, pno, r.get("struck_parts"))
                    prev_ends = bool(names[i]) or text.endswith((".", "!", "?"))
                    continue
            if hyphen_doc and bullets[round(r["x0"])] >= 2 and not r.get("minus"):
                text = re.sub(r"^[-•·]\s+(?=[A-Za-z])", "", text)
            if cur is None:
                line_bucket[id(r)] = "gap"
                prev_ends = bool(re.search(r"[.!?:\"'\u201d)\]]\s*$", text))
                continue
            if id(r) in numbered:
                line_bucket[id(r)] = "page_header_footer"
                continue
            line_bucket[id(r)] = ("turn", cur)
            consume_text(cur, text, pno, r.get("struck_parts"))
            prev_ends = bool(re.search(r"[.!?:\"'\u201d)\]]\s*$", text))
        if cur is not None:
            turns.append(cur)

    if first_idx is not None:
        participants.extend(heading_entries)
        seen_pk = set()
        participants = [e for e in participants if not (e["name_key"] in seen_pk or seen_pk.add(e["name_key"]))]
    # A run of bare labels in a spoken introduction can contain titles
    # and names. Retain them with the introducing speaker, in source order.
    kept = []
    for t in turns:
        if t["text"]:
            kept.append(t)
        elif kept:
            prev = kept[-1]
            add_segment(prev, t["printed_label"], t["page_start"])
            prev["heading_in_speech"] = True
            for lk, lv in line_bucket.items():
                if isinstance(lv, tuple) and lv[1] is t:
                    line_bucket[lk] = ("turn", prev)
    turns = kept

    # Heading labels in the middle of a proven speaker's speech (round 8):
    # a new label with no speaker evidence of its own -- never in the
    # participants list, never introduced or handed over to, never addressed
    # by name -- whose following prose is not a question to anyone else,
    # either stands in a consecutive run of distinct such labels inside the
    # previous speaker's speech, or is made only of common heading words.
    # Its words stay with the previous speaker, marked unsure ("heading in
    # speech"). The word list alone never demotes: every candidate also
    # needs the structural absence of evidence above.
    if turns:
        _part_keys_now = {e["name_key"] for e in participants if e.get("name_key")}
        _exch = Counter(t["speaker_key"] for i, t in enumerate(turns)
                        if not i or turns[i - 1]["speaker_key"] != t["speaker_key"])
        _cue_re = re.compile(r"(?i)\b(?:thank(?:s| you)?|welcome|over to|question from|line of|introduce|joined by|with us|go ahead)\b[^.]{0,15}$")
        # introduction evidence, as in role_proof below: the name stands in a
        # header/first-turns/moderator sentence beside a title or a question cue
        _intro_sents = []
        for i, r in enumerate(header_region):
            if i not in p_consumed and norm_space(r["text"]):
                _intro_sents += [(norm_space(s), None) for s in re.split(r"(?<=[.!?])\s+|\n", r["text"]) if norm_space(s)]
        for i, t in enumerate(turns):
            if i < 12 or t["speaker"].lower() in MODERATOR_WORDS:
                _intro_sents += [(norm_space(s), i) for s in re.split(r"(?<=[.!?])\s+|\n", t["text"]) if norm_space(s)]
        def _intro_proven(name, key, skip_idx):
            if len(key) == 1 and (key[0] in HEADING_TOKENS or key[0] in NON_NAME_STOP):
                return False  # a common word in a sentence is no introduction
            full = norm_space(name)
            if not full:
                return False
            nm = re.escape(full)
            # the name as subject/addressee beside a cue or title -- not merely
            # mentioned in a sentence that also holds a cue ("MD and CEO of
            # Biocon Biologics" introduces the person, not the segment)
            pats = [
                r"(?i)\b(?:question from|line of|welcome|introduce|with us|joined by|over to|hand over to|thank you|thanks|next question)\b[^.]{0,40}" + nm + r"\b",
                r"(?i)\b" + nm + r"\b\s*,\s*[^.]{0,40}\b(?:director|chief|chairman|chairperson|president|secretary|cfo|ceo|cmo|coo|cto|founder|promoter|executive|head|manager|officer|moderator|analyst)\b",
                r"(?i)\b" + nm + r"\b\s+(?:from|of|at)\s+[A-Z]",
                r"(?i)\b(?:mr|ms|mrs|dr|shri|smt|sri|prof|ca)\.?\s+" + nm + r"\b",
            ]
            for sent, owner in _intro_sents:
                # a heading is named inside the speech that follows it; that
                # self-mention is no introduction
                if owner == skip_idx or len(sent) > 700:
                    continue
                if any(re.search(p, sent) for p in pats):
                    return True
            return False

        def _addressed(key, name, skip):
            # addressed/introduced by name as printed (case-sensitive): a bare
            # lowercase common word in prose ("interest income") is no address
            pats = []
            full = norm_space(name)
            if full:
                pats.append(full)
            if full.split() and len(full.split()[-1]) >= 3:
                pats.append(full.split()[-1])
            for pat in pats:
                for j, other in enumerate(turns):
                    if j == skip:
                        continue
                    for m in re.finditer(r"\b" + re.escape(pat) + r"\b", other["text"]):
                        if _cue_re.search(other["text"][:m.start()]):
                            return True
            return False

        def _proven(t, idx):
            key, name = t["speaker_key"], t["speaker"]
            # "Name - Role/Firm" heading labels are this format's speaker
            # evidence (webinar transcripts label every speaker that way)
            if t.get("label_style") in ("heading", "joint", "opening") or t.get("matched_column"):
                return True
            if name.lower() in LABEL_WORDS or HONORIFIC_START.match(name):
                return True
            if _keys_match(key, _part_keys_now):
                return True
            if any(key[:n] in handovers for n in range(1, len(key) + 1)):
                return True
            if _intro_proven(name, key, idx):
                return True
            # returning after other speakers is dialogue evidence -- unless the
            # label is made only of common heading words, which can recur as
            # section headings without ever being a speaker
            if len(key) >= 2 and not all(w in HEADING_TOKENS for w in key) and _exch[key] >= 2:
                return True
            return _addressed(key, name, idx)

        def _heading_candidate(t, idx):
            if t.get("label_style") in ("qa", "timestamp", "heading"):
                return False
            # a question to someone else (a "?" up front) or a courtesy opener
            # is a speaker turn, never a heading in speech; a rhetorical "?"
            # deep inside a long monologue does not protect a heading. Heading
            # prose runs long, so a short intervention stays its speaker's
            # turn -- unless the label itself is made only of common heading
            # words (a rating definition "BUY: ..."), which needs less prose.
            _lex = bool(t["speaker_key"]) and len(t["speaker_key"]) <= 3 and \
                all(w in HEADING_TOKENS for w in t["speaker_key"])
            if "?" in t["text"][:300] or len(t["text"]) < (30 if _lex else 120) or _proven(t, idx):
                return False
            if re.match(r"(?i)^\s*(yes|yeah|yep|no|okay|ok|right|correct|sure|thanks|thank|hmm)\b", t["text"]):
                return False
            return True

        _merged = []
        for idx, t in enumerate(turns):
            demote = False
            if _merged and _merged[-1].get("_proven_speaker") and _heading_candidate(t, idx):
                key = t["speaker_key"]
                lexicon = bool(key) and len(key) <= 3 and all(w in HEADING_TOKENS for w in key)
                nxt = turns[idx + 1] if idx + 1 < len(turns) else None
                grouped = bool(nxt) and nxt["speaker_key"] != key and _heading_candidate(nxt, idx + 1)
                demote = lexicon or grouped
            if not demote:
                t["_proven_speaker"] = _proven(t, idx)
                _merged.append(t)
                continue
            prev = _merged[-1]
            label = norm_space(t.get("printed_label") or t["speaker"]).strip()
            if t.get("label_style") in ("colon", "mid") and label and not label.endswith(":"):
                label += ":"
            base = len(prev["text"]) + (1 if prev["text"] else 0)
            add = label + ((" " + t["text"]) if t["text"] else "")
            for sp in t.get("struck", []):
                sp = dict(sp)
                sp["start"] += base
                sp["end"] += base
                prev["struck"].append(sp)
            shift = base + len(label) + 1
            prev["spans"].extend([s + shift, e + shift, p] for s, e, p in t.get("spans", []))
            prev["text"] = prev["text"] + (" " if prev["text"] else "") + add
            prev["heading_in_speech"] = True
            for lk, lv in list(line_bucket.items()):
                if isinstance(lv, tuple) and lv[0] == "turn" and lv[1] is t:
                    line_bucket[lk] = ("turn", prev)
        turns = _merged
        for t in turns:
            t.pop("_proven_speaker", None)

    # Rosters are no turns: a MANAGEMENT:/ANALYSTS: name list before anyone speaks,
    # an introduction's designation list ("- CEO of ..."), and words that hand
    # the call over to the very name they are filed under.
    def _move(src, dst):
        if dst is not None:
            base = len(dst["text"]) + 1
            label = norm_space(src.get("printed_label") or src["speaker"])
            add = (label + " " + src["text"]).strip()
            shift = base + len(label) + 1
            dst["spans"].extend([a + shift, b + shift, p] for a, b, p in src["spans"])
            dst["struck"].extend(dict(x, start=x["start"] + shift, end=x["end"] + shift) for x in src["struck"])
            dst["text"] = dst["text"] + " " + add
        for lk, lv in list(line_bucket.items()):
            if isinstance(lv, tuple) and lv[0] == "turn" and lv[1] is src:
                line_bucket[lk] = ("turn", dst) if dst is not None else "participants"

    _kept = []
    for n, t in enumerate(turns):
        plain = re.sub(r"(?i)\b(?:mr|ms|mrs|dr|shri|smt|prof|ca|co|ltd|pvt|[a-z])\.", "", t["text"])
        if not _kept and n < 4 and re.fullmatch(r"(?i)management|analysts|participants|speakers", t["speaker"]) \
                and not re.search(r"[.?!](?:\s|$)", plain):
            _move(t, None)
            continue
        handed = re.findall(r"(?i:over to you,? +(?:sir,? +)?|hand (?:over )?(?:the )?(?:call|conference)(?: call)? (?:over )?to +)"
                            r"(?:(?:Mr|Ms|Mrs|Dr)\.? *)?([A-Z][\w'’]*\.?(?: [A-Z][\w'’]*\.?){1,3})", t["text"])
        own = t["speaker_key"]
        if _kept and not t.get("matched_column") and (re.match(r"^[-–] ?(?:CEO|CFO|COO|MD|Managing|Chief|Executive|Director|President|Head)\b", t["text"])
                      or len(own) >= 2 and any(_key_match(_name_key(h.rstrip(".")), own) for h in handed)):
            _move(t, _kept[-1])
            continue
        _kept.append(t)
    turns = _kept

    # participant/role evidence
    part_by_key = {}
    for e in participants:
        part_by_key.setdefault(e["name_key"], e)

    # introduction evidence text: header region text + all non-analyst turns? use header + first 8 turns + moderator turns
    intro_pool = []
    for i, r in enumerate(header_region):
        if i in p_consumed:
            continue
        if norm_space(r["text"]):
            intro_pool.append(r["text"])
    mod_keys = {k for k, e in part_by_key.items() if e["role"] == "moderator"}
    HOST_HINT_RE = re.compile(
        r"(?i)\b(question[- ]and[- ]answer|q\s*&\s*a|question\s+session|first\s+question|next\s+question|"
        r"line\s+of|questions?\s+from\s+the|we\s+will\s+now\s+begin|open\s+(up\s+)?the\s+(floor|forum)|"
        r"open\s+to\s+take\s+questions|take\s+the\s+first\s+question|we\s+have\s+a\s+question)")
    for i, t in enumerate(turns):
        if i < 12 or t["speaker"].lower() in MODERATOR_WORDS or _keys_match(t["speaker_key"], mod_keys) \
                or HOST_HINT_RE.search(t["text"]):
            intro_pool.append(t["text"])
    intro_text = "\n".join(intro_pool)
    MGMT_TITLE_RE = re.compile(r"(?i)\b(managing director|joint managing director|chief executive|chief financial|"
                               r"chief operating|chief technology|chief strategy|executive director|director\s*[-–(]|"
                               r"director\s+finance|director\s*\(finance\)|chairman|chairperson|vice\s+chairman|"
                               r"company secretary|whole[- ]time director|promoter|founder|cfo|ceo|coo|cto|"
                               r"president|vice\s+president|group\s+head|business\s+head|head\s*[-–]\s*|"
                               r"investor\s+relations|senior\s+management|management\s+team|management\s+is\s+represented|"
                               r"represented\s+by|joined\s+by|we\s+have\s+with\s+us|with\s+us\s+today|"
                               r"on\s+the\s+call|management\s+side)\b")
    intro_sents = [norm_space(s) for s in re.split(r"(?<=[.!?])\s+|\n", intro_text) if norm_space(s)]
    MGMT_TITLE_RE2 = re.compile(
        r"(?i)\b(managing director|joint managing director|chief executive|chief financial|chief operating|"
        r"chief technology|chief strategy|executive director|director\b|chairman|chairperson|vice\s+chairman|"
        r"company secretary|whole[- ]time director|promoter|founder|cfo|ceo|coo|cto|president|"
        r"group\s+head|business\s+head|head\s*[-–,]|investor\s+relations|senior\s+management|"
        r"management\s+team|represented\s+by|joined\s+by|management\s+side)\b")
    ANALYST_CTX_RE = re.compile(
        r"(?i)\b(question|query|line\s+of|from\s+the\s+line|go\s+ahead|ask\s+a\s+question|"
        r"questions?\s+(?:is|will|from)|we\s+have\s+.*\s+from|over\s+to\s+you)\b")
    FIRM_HINT_RE = re.compile(r"(?i)\b(securities|capital|research|broking|equities|equity|amc|asset\s+management|"
                              r"institutional|investments?|fund|advisors?|consultants?|global|india\s+private)\b")
    def role_proof(name_key, name_printed):
        # 1. printed role label words (Moderator/Operator/Management/Analyst)
        low = norm_space(name_printed).lower()
        if low in MODERATOR_WORDS or (len(low) >= 8 and _tok_match(low, "moderator")) or re.fullmatch(r"(?:mr|ms|mrs|dr|shri|smt|sri)\.?\s+(?:moderator|operator|host)", low):
            return "moderator", "label", f"speaker label is '{name_printed}'"
        if low in MGMT_WORDS or low == "cmd":
            return "management", "label", f"speaker label is '{name_printed}'"
        if low in {"unidentified analyst", "analyst", "analysts", "research analyst", "investor analyst"}:
            return "analyst", "label", f"speaker label is '{name_printed}'"
        # 2. participant list (incl. printed "Name from Firm" analyst headings). Name variants
        # (initials, dropped middle names, one-letter spellings) join a listed
        # person only when every matching entry agrees on the role; a variant matching listed
        # people of different roles stays unknown rather than guessing a person.
        # A first name alone is no proof of a moderator: "Avinash:" must not
        # inherit the moderator role of the listed "MR. AVINASH KARUMANCHI -
        # MOTILAL OSWAL" when the speech itself is an analyst's question. But
        # a first name belonging to exactly one listed person, used by nobody
        # else in the list, keeps that person's non-moderator role ("Sandeep:"
        # for the one listed Sandeep Barasia, ED & Chief Business Officer).
        # A surname-only label (last listed token) still joins the person.
        def _pm_match(ek, erole):
            if not _key_match(name_key, ek):
                return False
            if len(name_key) == 1 and len(ek) > 1 and ek[0] == name_key[0] and ek[-1] != name_key[0]:
                if erole == "moderator":
                    return False
                firsts = {e2["name_key"][0] for e2 in participants
                          if e2.get("name_key") and _tok_match(name_key[0], e2["name_key"][0])}
                if len(firsts) > 1:
                    return False
            return True

        pm = [e for e in participants if e.get("name_key") and _pm_match(e["name_key"], e.get("role"))]
        pm_roles = {e["role"] for e in pm if e["role"] in ("management", "analyst", "moderator")}
        if pm and len(pm_roles) == 1:
            e = next(x for x in pm if x["role"] in pm_roles)
            proof = e.get("raw") or e.get("name_printed")
            return e["role"], "participants_list", f"participant list: {proof}"
        # 3. introduction in text: same sentence, name beside a title or a question invite
        toks = [w for w in norm_space(name_printed).lower().split()
                if len(w) >= 3 and w.strip(".") not in ("mr", "ms", "mrs", "dr", "shri", "smt", "sri", "prof", "ca")]
        if toks:
            for sent in intro_sents:
                if len(sent) > 700:
                    continue
                positions = []
                for tk in toks:
                    for m in re.finditer(r"\b" + re.escape(tk) + r"\b", sent, re.I):
                        positions.append((m.start(), m.end()))
                if not positions or sum(1 for tk in toks if re.search(r"\b" + re.escape(tk) + r"\b", sent, re.I)) < len(toks):
                    continue
                p0 = min(x[0] for x in positions)
                p1 = max(x[1] for x in positions)
                # sentence must not be about someone else: use window around name mention
                after = sent[p1:p1 + 80]
                before = sent[max(0, p0 - 40):p0]
                if re.search(r"(?i)\bmoderator\b", sent) and re.search(r"(?i)\b(i\s+am|this\s+is|my\s+name\s+is|moderator\s+for|moderator\s+of|moderator\s+on)\b", sent):
                    return "moderator", "introduction", sent[:260]
                if MGMT_TITLE_RE2.search(after) or MGMT_TITLE_RE2.search(before):
                    return "management", "introduction", sent[:260]
                if ANALYST_CTX_RE.search(sent):
                    return "analyst", "introduction", sent[:260]
                if re.search(r"(?i)\bfrom\b", after[:40]) and FIRM_HINT_RE.search(sent):
                    return "analyst", "introduction", sent[:260]
        return "unknown", "none", None

    # assign roles
    for t in turns:
        role, rsrc, rproof = role_proof(t["speaker_key"], t["speaker"])
        t["role"] = role
        t["role_source"] = rsrc
        t["role_proof"] = rproof

    # A question invitation is local to the exchange. It proves a role,
    # never a surname. Stop carrying the cue at the next invitation.
    invited = None
    for i, turn in enumerate(turns):
        key = turn["speaker_key"]
        label = turn["printed_label"]
        if turn["label_style"] == "heading" and re.search(r"(?i)[-–—]\s*(moderator|operator):$", label):
            turn.update(role="moderator", role_source="label", role_proof=label)
        elif turn["label_style"] == "heading" and MGMT_TITLE_RE.search(label):
            turn.update(role="management", role_source="label", role_proof=label)
        if i and key:
            cue = turns[i-1]["text"]
            invitation = re.search(
                r"(?i:\b(?:questions? (?:is |comes )?from(?:,? the line of)?|line of)\s+"
                r"(?:(?:mr|ms|mrs|dr)\.?\s+)?)"
                r"([A-Z][\w'’.-]*(?: [A-Z][\w'’.-]*){0,3})", cue)
            if invitation:
                invited = None
                named = _name_key(invitation[1])
                if named and _key_match(named, key):
                    invited = (key, cue[invitation.start():][:260])
            if turn["role"] == "moderator" and re.search(
                    r"(?i)\b(?:we can conclude|closing remarks|follow ups? from any|hand (?:it |the call )?over)\b",
                    turn["text"]):
                invited = None
            if invited and _key_match(invited[0], key) and turn["role_source"] != "label" and (
                    turn["role"] == "unknown" or invited[0] == key):
                turn.update(role="analyst", role_source="introduction", role_proof=invited[1])

    # A repeated joint reply identifies the answering side only.
    replies = Counter(t["speaker"] for i, t in enumerate(turns) if i and t.get("joint_label")
                      and turns[i-1]["role"] == "analyst" and "?" in turns[i-1]["text"])
    for label, count in replies.items():
        if count >= 2:
            for t in turns:
                if t["speaker"] in [label, *_joint_names(label)] and t["role_source"] != "participants_list":
                    t.update(role="management", role_source="joint_replies",
                             role_proof=f"{label} replies to {count} analyst questions")

    # A spelling variant may share independently supported role evidence.
    # Do not chain inferences or join people by initials or first name.
    evidence = {t["speaker_key"]: t for t in turns if t["role"] in ("management", "analyst")
                and t["role_source"] in ("participants_list", "introduction")}
    for turn in turns:
        key = turn["speaker_key"]
        if turn["role"] != "unknown" or len(key) < 2 or min(map(len, key)) < 2:
            continue
        peers = [t for other, t in evidence.items() if len(other) == len(key)
                 and min(map(len, other)) >= 2 and _tok_match("".join(key), "".join(other))]
        if len(peers) == 1:
            peer = peers[0]
            turn.update(role=peer["role"], role_source="variant",
                        role_proof=f'{peer["speaker"]}: {peer["role_proof"]}')

    # Keep completion separate from the printed speaker, roles and FTS.
    # Require a unique, exact surname and agreement with a printed roster role.
    for turn in turns:
        turn.update(speaker_hint=None, speaker_hint_reason=None)
        key = turn["speaker_key"]
        if len(key) != 1 or turn["role"] != "management" or turn["role_source"] != "participants_list":
            continue
        matches = [e for e in participants if key[0] in e["name_key"]]
        if len(matches) != 1 or any(
                key[0] in other["speaker_key"] and (other["role"] == "analyst" or
                len(other["speaker_key"]) > 1 and other["speaker_key"] != matches[0]["name_key"])
                for other in turns):
            continue
        if matches[0]["name_key"][-1:] == key and len(matches[0]["name_key"]) > 1:
            turn.update(speaker_hint=matches[0]["name_printed"],
                        speaker_hint_reason="unique surname in management roster: " + turn["role_proof"])

    # Count returns after another speaker, not consecutive repetitions of one label.
    exchanges = Counter(t["speaker_key"] for i, t in enumerate(turns)
                        if not i or turns[i-1]["speaker_key"] != t["speaker_key"])
    dialogue_keys = {k for k, n in exchanges.items() if n >= 2}
    presentation = stamp_count >= 2 and stamp_count > len(layout)/2 and not any(
        t["role"] == "moderator" or ("?" in t["text"] and t["speaker_key"] in dialogue_keys) for t in turns)
    for t in turns:
        name, key, speech = t["speaker"], t["speaker_key"], t["text"]
        reasons = []
        if name.lower() in ("investor relations", "ir") and ("@" in speech or re.search(r"(?i)tel:|contact|e-?mail", speech)):
            reasons.append("contact information")
        elif re.fullmatch(r"(?i)unknown(?: speaker| person)?|unidentified.*|investor|participant|speaker", name):
            reasons.append("unknown speaker")
        elif name.lower() not in LABEL_WORDS:
            organization = (any(w in ORG_WORDS for w in key) or ":" in name or
                            name.lower().endswith("limited") or "of" in key or
                            any(w in ("college", "university", "foundation", "association") for w in key))
            evidence = (t["role_source"] == "participants_list" or key in handovers
                        or HONORIFIC_START.match(name)
                        or (t["label_style"] == "heading" and MGMT_TITLE_RE2.search(t["printed_label"]))
                        or (t["role_source"] == "introduction" and len(key) >= 2 and
                            re.search(r"(?i)\b(?:from|line of|welcome|introduce|with us|joined by|speaker|"
                                      r"over to|invite|question from|thank you|mr|ms|mrs|dr)\b", t["role_proof"]))
                        or (key in dialogue_keys and _label_name(name)))
            if organization or not evidence or presentation:
                reasons.append("unverified printed label")
        if t.get("unproven_tail"):
            reasons.append("words after a bold name not proven an affiliation")
        if t.get("heading_in_speech"):
            reasons.append("heading in speech")
        if any(_name_key(speech[a:b]) in part_keys for a,b,_ in t["spans"] if b-a < 50):
            reasons.append("participant name inside speech")
        if key and any(m[1].lower() in key for m in re.finditer(
                r"(?i:\bthank you),? +(?:(?:Mr|Ms|Mrs|Dr)\.? +)?([A-Z][a-z]+)\b", speech)):
            reasons.append("addressed thanks")
        intro = re.search(r"\b[Tt]his is ([A-Z][\w.]+(?: [A-Z][\w.]+)?) from\b", speech)
        if intro and not _keys_match(_name_key(intro[1]), [key]):
            reasons.append("other self-introduction")
        if t["role"] == "management" and re.search(r"(?i)\b(next question (?:is|comes) from|please go ahead|line of .+ is open)\b", speech):
            reasons.append("moderator cue in management speech")
        if re.search(r"(?i)\?\s+(?:yes|no|sure|correct|absolutely|we (?:do|have|are)|it (?:is|was))\b", speech):
            reasons.append("question followed by possible reply")
        t.update(speaker_sure=int(not reasons), speaker_reason=", ".join(reasons) or None)

    # A second speaker's label the boundary rules missed (call_unsplit).
    if found := call_unsplit.find(turns, all_lines, participants):
        before, turns = turns, call_unsplit.split(turns, found)
        parts = defaultdict(list)
        for t in turns:
            t["speaker_key"] = _name_key(t["speaker"])
            parts[id(before[t["_src"]])].append(t)
        # Every row follows its words to the piece that now holds them.
        at = Counter()
        for r in all_lines:
            b = line_bucket.get(id(r))
            if not isinstance(b, tuple) or b[0] != "turn" or id(b[1]) not in parts:
                continue
            own, k = parts[id(b[1])], at[id(b[1])]
            if k + 1 < len(own) and r["pno"] >= own[k + 1]["page_start"] and r["text"].startswith(own[k + 1]["_label"]):
                k = at[id(b[1])] = k + 1
            line_bucket[id(r)] = ("turn", own[k])

    for n, t in enumerate(turns, 1):
        t["turn_no"] = n
        pages_seen = sorted({p for _, _, p in t["spans"]}) or [t["page_start"]]
        t["page_start"] = pages_seen[0]
        t["page_end"] = pages_seen[-1]
        t["pages"] = pages_seen
        # marked text is derived at read time, never stored as a second copy
        t["text_marked"] = marked_text(t["text"], t["struck"])

    # kind labels with proof and question numbering
    # question detection: analyst turn with ? or question opener, or unknown role with ?
    Q_OPENER_RE = re.compile(r"(?i)^\s*(what|how|why|when|where|which|who|whom|could|can\s+you|can\s+we|would\s+you|"
                             r"will\s+you|do\s+you|does\s+the|did\s+you|is\s+it|is\s+there|are\s+there|any\s+update|"
                             r"just\s+wanted?\s+to|if\s+you\s+can|if\s+you\s+could|would\s+like\s+to|please\s+(?:share|give|let|explain)|"
                             r"one\s+question|first\s+question|my\s+question|question\s+is|could\s+you|how\s+do\s+you)\b")
    # identify which turns are questions
    n_turns = len(turns)
    for i, t in enumerate(turns):
        t["kind"] = None
        t["kind_proof"] = None
        t["question_no"] = None
        t["answers_question"] = None
    q_count = 0
    last_q_turn = None
    saw_any_question = False
    # Q&A opening marker: moderator/any turn that starts the question session
    QA_OPEN_RE = re.compile(
        r"(?i)\b(question[- ]and[- ]answer|q\s*&\s*a|question\s+session|questions?\s+from\s+the\s+(line|floor|"
        r"participants)|open\s+(up\s+)?(the\s+)?(floor|forum|session|interactive)|we\s+(will|shall|can)\s+now\s+"
        r"(begin|start|open|take)\b.{0,40}\bquestion|we\s+(will|shall|can)\s+take\s+(the\s+)?(first|next|questions?)|"
        r"first\s+question|begin\s+the\s+question|start\s+with\s+the\s+q\s*&\s*a|now\s+open\s+to\s+take\s+questions|"
        r"take\s+questions\s+from|questions?\s+and\s+answers?\s+session|open\s+the\s+call\s+for\s+questions|"
        r"happy\s+to\s+take\s+questions|take\s+the\s+questions?)\b")
    qa_open_idx = None
    first_mgmt_idx = next((i for i, t in enumerate(turns) if t["role"] == "management"), None)
    for i, t in enumerate(turns):
        if t["role"] != "moderator":
            continue
        tx = t["text"]
        if not QA_OPEN_RE.search(tx) and not re.search(r"(?i)\bstart\s+with\s+the\s+q\s*&", tx):
            continue
        if first_mgmt_idx is not None and i < first_mgmt_idx and not re.search(
                r"(?i)\b(now\s+begin|now\s+start|open\s+the\s+floor|open\s+to\s+take|first\s+question|"
                r"questions?\s+from\s+the\s+line|take\s+the\s+first\s+question|we\s+will\s+take)\b", tx):
            continue
        qa_open_idx = i
        break
    # precompute questionness
    q_flags = []
    for i, t in enumerate(turns):
        role = t["role"]
        tx = t["text"]
        has_qm = "?" in tx
        opener = bool(Q_OPENER_RE.match(tx))
        is_q = False
        proof = None
        if role == "moderator":
            is_q = False
        elif role == "analyst":
            if has_qm or opener:
                if HOUSEKEEPING_RE.match(tx):
                    is_q, proof = False, None
                else:
                    is_q, proof = True, f"role analyst ({t['role_source']}); " + ("'?' in turn" if has_qm else "question opener")
            elif qa_open_idx is not None and i > qa_open_idx and len(tx.split()) >= 5 and \
                    not _is_courtesy(tx) and not _is_relay(tx) and not HOUSEKEEPING_RE.match(tx) and \
                    not re.match(r"(?i)^\s*(yes|yeah|no|okay|ok|right|correct|thanks|thank|sure|got it|alright|fine|"
                                 r"sir|please|that's right|that is right)\b", tx):
                is_q, proof = True, f"role analyst ({t['role_source']}); analyst turn in Q&A"
            elif qa_open_idx is not None and i > qa_open_idx and i + 1 < len(turns) \
                    and turns[i + 1]["role"] == "management" and len(tx.split()) >= 12 \
                    and re.match(r"(?i)^\s*(right|sir|okay|ok)\b[,.]", tx) \
                    and re.search(r"(?i)\b(question|follow[- ]?up|if we|wanted to (?:understand|know|ask|check))\b", tx[:300]) \
                    and not re.search(r"(?i)\b(all the best|no (?:more|further) questions?|if i have a follow|i'll ask)\b", tx):
                is_q, proof = True, f"role analyst ({t['role_source']}); follow-up after an acknowledgement"
        elif role == "unknown":
            if has_qm and not HOUSEKEEPING_RE.match(tx) and not re.match(r"(?i)^\s*(thank|thanks|okay|ok|yes|correct|right|great|sure)\b", tx) and tx.count("?") >= 1:
                is_q, proof = True, "role unknown; '?' in turn"
        q_flags.append((is_q, proof))

    saw_q_anywhere = any(f[0] for f in q_flags)
    first_q_idx = next((i for i, f in enumerate(q_flags) if f[0]), None)
    exchange_ok = False
    for i, t in enumerate(turns):
        is_q, proof = q_flags[i]
        # second chance for analyst sandwich once questions have started (not a short yes/okay/thanks reply)
        if not is_q and t["role"] == "analyst" and q_count > 0 and qa_open_idx is not None and i > qa_open_idx \
                and i > 0 and i + 1 < n_turns and turns[i - 1]["role"] == "management" and turns[i + 1]["role"] == "management" \
                and len(t["text"].split()) >= 6 and not _is_courtesy(t["text"]) and not _is_relay(t["text"]) \
                and not re.match(r"(?i)^\s*(yes|yeah|no|okay|ok|right|correct|thanks|thank|sure|got it|alright|fine|"
                                 r"sir|please|that's right|that is right)\b", t["text"]):
            is_q, proof = True, f"role analyst ({t['role_source']}); analyst turn between management turns"
        if is_q:
            q_count += 1
            t["kind"] = "question"
            t["question_no"] = q_count
            t["kind_proof"] = proof
            last_q_turn = t
            exchange_ok = True
            continue
        if t["role"] == "management":
            tx = t["text"]
            before_first_q = (first_q_idx is not None and i < first_q_idx) or \
                             (first_q_idx is None and (qa_open_idx is None or i < qa_open_idx))
            if _is_backchannel(tx):
                # short courtesy/backchannel: no served kind; does not break a live exchange
                pass
            elif _is_relay(tx):
                # management relaying a question or handing back: no question/answer link, exchange ends
                exchange_ok = False
            elif q_count == 0 and before_first_q and len(tx.split()) >= 8:
                t["kind"] = "opening remarks"
                if saw_q_anywhere:
                    t["kind_proof"] = "management turn before question 1"
                else:
                    t["kind_proof"] = "management turn before any question detected in call"
            elif exchange_ok and q_count > 0:
                t["kind"] = "answer"
                t["answers_question"] = q_count
                t["kind_proof"] = f"management turn adjacent to question {q_count} (turn {last_q_turn['turn_no'] if last_q_turn else '?'})"
            else:
                exchange_ok = False
                # else: management turn after Q&A opened without a numbered question -> no served kind
        elif t["role"] == "moderator":
            # moderator turns (introductions, handbacks, closings) always break adjacency
            exchange_ok = False
        else:
            # a short analyst/unknown backchannel ("Hmm.", "Okay.") does not break a live exchange;
            # any other non-question turn does
            if not _is_backchannel(t["text"]):
                exchange_ok = False

    # compiled format (round 5): questions pooled with no answers attributed to them is a
    # compiled question list / edited Q&A, not a live call. Marked, never served as live.
    call_format = "live"
    _n_q = sum(1 for t in turns if t.get("kind") == "question")
    _n_a = sum(1 for t in turns if t.get("kind") == "answer")
    _pooled_heading = any(
        re.fullmatch(r"(?i)(questions?|answers?|q\s*&\s*a|question\s+and\s+answer)s?\s*:?",
                     norm_space(r["text"]).strip(" :-"))
        for r in content)
    _first_q = next((i for i, t in enumerate(turns) if t.get("kind") == "question"), None)
    _post = turns[_first_q:] if _first_q is not None else []
    _pooled_seq = bool(_post) and \
        sum(1 for t in _post if t.get("kind") == "question" or t["role"] == "moderator") >= 0.8 * len(_post)
    if _n_q >= 3 and _n_a == 0 and _pooled_heading and _pooled_seq:
        call_format = "compiled"


    # word tags for turns
    for t in turns:
        t["tags"] = word_tags(t["text"])

    # map turn objects to turn_no for line accounting
    turn_no_by_id = {id(t): t["turn_no"] for t in turns}
    final_bucket = {}
    for r in all_lines:
        b = line_bucket.get(id(r), "unassigned")
        if isinstance(b, tuple) and b[0] == "turn":
            tn = turn_no_by_id.get(id(b[1]))
            final_bucket[id(r)] = ("turn", tn) if tn is not None else ("gap", None)
        else:
            final_bucket[id(r)] = (b, None)
    if first_idx is None:
        # document not split: all non-header-footer lines are a named leftover
        for r in all_lines:
            if final_bucket[id(r)][0] in ("title", "front_matter", "gap", "participants"):
                final_bucket[id(r)] = ("unsplit", None)

    cure_turn_labels(turns)
    for _t in turns:
        if _t.get("label_style") == "question":
            _t["speaker_sure"] = 0
            _t["speaker_reason"] = "question line: speaker unknown (rule 2)"
    _doubt(turns, all_lines, final_bucket, participants)
    for _t in turns:
        if _t.get("label_style") == "question":
            _t["speaker_sure"] = 0
            _t["speaker_reason"] = "question line: speaker unknown (rule 2)"

    # exact character accounting
    by_bucket = Counter()
    total_chars = 0
    for r in all_lines:
        n = len(r["text"])
        total_chars += n
        b = final_bucket[id(r)][0]
        by_bucket[b] += n
    # Line accounting alone cannot see a lost word: every line lands in some
    # bucket, so a speech continuation misfiled as page furniture still sums
    # equal. Count those explicitly -- a lowercase continuation line right
    # after a turn line with no full stop, bucketed as furniture, is lost
    # speech, and the accounting must say so.
    continuation_lost_chars = 0
    _prev_r = None
    for r in all_lines:
        _b, _a = _line_pos.get(id(r), (0, 0))
        if _prev_r is not None and final_bucket[id(_prev_r)][0] == "turn" \
                and final_bucket[id(r)][0] == "page_header_footer" \
                and _is_continuation(_prev_r, r, _b, _a):
            continuation_lost_chars += len(r["text"])
        _prev_r = r
    accounting = {
        "total_chars": total_chars,
        "turn_chars": by_bucket.get("turn", 0),
        "leftover_chars": total_chars - by_bucket.get("turn", 0),
        "by_bucket": dict(by_bucket),
        "continuation_lost_chars": continuation_lost_chars,
        "equal": sum(by_bucket.values()) == total_chars and continuation_lost_chars == 0,
    }
    n_turns = len(turns)
    status = "ok"
    status_reason = None
    non_hf_chars = sum(len(r["text"]) for r in content)
    cover_hits = sum(1 for r in content if COVER_LETTER_RE.search(r["text"]))
    is_cover_only = npages <= 2 and cover_hits >= 3 and total_chars < 9000
    if first_idx is None or n_turns == 0:
        if total_chars < 50 * max(1, npages):
            status, status_reason = "unsplittable", "no text layer (image-only scan)"
        elif is_cover_only:
            status, status_reason = "unsplittable", "no transcript (cover letter/intimation with link, not a call transcript)"
        else:
            status, status_reason = "unsplittable", "no speaker label line found"
    elif is_cover_only:
        status, status_reason = "unsplittable", "no transcript (cover letter/intimation with link, not a call transcript)"
    elif n_turns < 3:
        status, status_reason = "unsplittable", f"only {n_turns} turn(s) found"
    elif len({t["speaker_key"] for t in turns}) < 2:
        status, status_reason = "unsplittable", "only one speaker found"
    elif non_hf_chars and accounting["turn_chars"] < 0.20 * non_hf_chars:
        status, status_reason = "unsplittable", f"turns cover only {accounting['turn_chars'] * 100 // max(1, non_hf_chars)}% of text"
    elif total_chars < 3000:
        # one-page cover letters / notices with a few colon lines are not call transcripts
        status, status_reason = "unsplittable", "too short (cover letter or notice, not a call transcript)"
    opening = "\n".join(r["text"] for r in content if r["pno"] <= 3)
    for kind, pattern in (("interview", r"transcript of (?:the |an )?interview"),
                          ("complaints", r"complaint search|statement of investor complaints|grievances pending"),
                          ("remarks", r"(?m)^\s*(?:chairman['’]?s\s+speech|prepared\s+remarks\s+only)\s*:?\s*$")):
        if re.search(pattern, opening, re.I):
            status, status_reason, call_format = "unsplittable", kind, kind
            break
    dialogue = sum(t["label_style"] in ("colon", "timestamp", "qa") for t in turns)
    standalone = sum(t["label_style"] == "name_line" for t in turns)
    if status == "ok" and dialogue < 3 and standalone < 4 and not stacked_labels and not any(
            "?" in t["text"] or t["role"] == "moderator" for t in turns):
        status, status_reason, call_format = "unsplittable", "no exchange in presentation", "remarks"
    if status == "ok" and not any(t["speaker_sure"] and re.search(r"[.?!]", t["text"])
                                  for t in turns) and not any(t["label_style"] in ("timestamp", "qa") for t in turns):
        # A layout warning can invalidate attribution without invalidating the
        # transcript. Refuse only when there is no structural multi-speaker
        # exchange independent of speaker_sure.
        _speech = " ".join(t["text"] for t in turns)
        _distinct = len({t["speaker_key"] for t in turns})
        _punct = sum(1 for t in turns if re.search(r"[.?!]", t["text"]) and len(t["text"].split()) >= 3)
        _colon = sum(1 for t in turns if t["label_style"] in (
            "colon", "timestamp", "qa", "heading", "name_line", "inline", "mid", "joint", "opening", "column"))
        _layout = sum(1 for t in turns if "layout:" in (t["speaker_reason"] or ""))
        _known_role = any(t["role"] != "unknown" for t in turns)
        _asked = dash_dialogue or all("layout:" in (t["speaker_reason"] or "") for t in turns) \
            or sum(t["role"] != "unknown" and "?" in t["text"] for t in turns) >= 2
        _supported = dash_dialogue or (_asked and len(_speech.split()) >= 350) or (
            len(turns) >= 8 and _distinct >= 2
            and _punct >= max(3, len(turns) // 5)
            and _colon >= max(3, len(turns) // 2)
            and _known_role
            and len(_speech.split()) >= 300
        ) or (
            len(turns) >= 20 and _distinct >= 5
            and _punct >= max(8, len(turns) // 4)
            and _colon >= max(8, len(turns) // 2)
            and len(_speech.split()) >= 500
        )
        if _supported and "?" in _speech \
                and not re.match(r"(?i)https?://|.*digitally signed", _speech[:200]):
            for t in turns:
                t["speaker_sure"] = 0
                t["speaker_reason"] = t["speaker_reason"] or "dialogue without confident attribution"
        else:
            status, status_reason = "unsplittable", "no supported dialogue"
    if n_turns and len({t["speaker_key"] for t in turns}) == 1 and call_format == "live":
        call_format = "remarks"
    if presentation:
        status, status_reason, call_format = "unsplittable", "page stamps without dialogue", "presentation"
    # a broken-font text layer reads as gibberish while the page looks clean:
    # function words nearly vanish (whole-store median share 0.349; broken
    # layers stand below 0.22 with a gap before good short calls at ~0.23)
    _speech_words = re.findall(r"[a-z]+", " ".join(t["text"] for t in turns)[:30000].lower())
    if len(_speech_words) >= 500:
        _share = sum(w in FUNC_WORDS for w in _speech_words) / len(_speech_words)
        if _share < 0.22:
            if len(turns) < 20:
                status, status_reason = "unreadable_text", (
                    f"function-word share {_share:.3f} of {len(_speech_words)} words "
                    f"in first 30000 characters of speech (broken text layer)")
            elif status == "ok":
                # Long, multi-turn numeric/slide-heavy transcripts can have a low
                # function-word rate without being an unreadable call; keep the
                # turns, mark all speakers unsure instead of refusing the document.
                for t in turns:
                    t["speaker_sure"] = 0
                    t["speaker_reason"] = t["speaker_reason"] or "low function-word share (possible broken text layer)"
    flag_turns(turns, timed=sum(bool(_TIMED_LINE_RE.match(r["text"])) for r in all_lines) >= 5)
    for t in turns:
        t["maybe_note_from"] = None
    if turns:
        turns[-1]["maybe_note_from"] = maybe_note_from(turns[-1]["text"])
    if outside := outside_text_flag(by_bucket["title"], non_hf_chars):
        for t in turns:
            t["check_text"] = "; ".join(filter(None, (t["check_text"], outside)))
    if status != "ok":
        for t in turns:
            t["speaker_sure"] = 0
            t["speaker_reason"] = t["speaker_reason"] or "refused document"
    hdr["call_format"] = call_format
    statements = [] if call_format in ("interview", "complaints", "remarks", "presentation") else extract_statements(turns, hdr.get("call_date_iso"))
    unknown_turns = sum(1 for t in turns if t["role"] == "unknown")
    return {"header": hdr, "date_candidates": hdr.get("call_date_candidates") or [],
            "participants": participants, "turns": turns, "statements": statements,
            "all_lines": all_lines, "final_bucket": final_bucket, "accounting": accounting,
            "call_format": call_format,
            "status": status, "status_reason": status_reason, "n_pages": npages,
            "n_turns": n_turns, "n_unknown_role": unknown_turns,
            "n_statements": len(statements),
            "leftovers": [{"bucket": final_bucket[id(r)][0], "page": r["pno"], "text": r["text"],
                           "chars": len(r["text"])} for r in all_lines
                          if final_bucket[id(r)][0] != "turn"]}



# NOTE: turn-line attribution for accounting is filled by parse_call() which runs parse_document and
# assigns every line to a bucket or turn using spans. To keep accounting exact, we instead record
# per-line assignment during turn construction in parse_call (see below helper).

def account_lines(all_lines, line_bucket, turns):
    """Exact character accounting: every line's text chars belong to exactly one turn or named leftover.
    Turn line assignment is by order: lines in body after first label belong to the turn whose span page
    and text match; we record it during parse in line_bucket as ('turn', turn_no) in parse_document_full."""
    buckets = Counter()
    total = 0
    for r in all_lines:
        n = len(r["text"])
        total += n
        b = line_bucket.get(id(r), ("unassigned",))
        if isinstance(b, tuple) and b[0] == "turn":
            buckets["turn"] += n
        else:
            buckets[b if isinstance(b, str) else b[0]] += n
    return {"total_chars": total, "by_bucket": dict(buckets),
            "covered_chars": buckets.get("turn", 0),
            "leftover_chars": total - buckets.get("turn", 0),
            "equal": sum(buckets.values()) == total}


# ---------------------------------------------------------------------------------------------
# document entry point, SQLite store, lookup
# ---------------------------------------------------------------------------------------------

def file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_call(pdf_path: str, symbol: str | None = None, known_at=None) -> dict:
    pages = extract_lines(pdf_path)
    res = parse_document(pages, symbol=symbol, raw_pages=pages, known_at=known_at)
    res["doc_hash"] = file_sha256(pdf_path)
    res["source_path"] = os.path.abspath(pdf_path)
    res["symbol"] = symbol
    res["file_size"] = os.path.getsize(pdf_path)
    res["built_at"] = _dt.datetime.now().isoformat(timespec="seconds")
    return res


SCHEMA = [
    """CREATE TABLE IF NOT EXISTS documents(
        doc_id INTEGER PRIMARY KEY, doc_hash TEXT UNIQUE, source_path TEXT, symbol TEXT, file_size INTEGER,
        n_pages INTEGER, company_printed TEXT, call_date_printed TEXT, call_date_iso TEXT,
        quarter_printed TEXT, status TEXT, status_reason TEXT, n_turns INTEGER,
        n_unknown_role INTEGER, n_statements INTEGER, total_chars INTEGER, turn_chars INTEGER,
        leftover_chars INTEGER, accounting_json TEXT, participants_json TEXT, header_json TEXT,
        call_format TEXT, n_leftovers INTEGER, built_at TEXT,
        reader_date TEXT, reader_date_printed TEXT, call_date_state TEXT, call_date_reason TEXT,
        call_date_page INTEGER, call_date_words TEXT)""",
    """CREATE TABLE IF NOT EXISTS call_date_candidates(
        candidate_id INTEGER PRIMARY KEY, doc_id INTEGER, doc_hash TEXT, page INTEGER,
        printed TEXT, date_iso TEXT, year INTEGER, month INTEGER, day INTEGER,
        cue_class TEXT, cue_subtype TEXT, words TEXT)""",
    """CREATE VIEW IF NOT EXISTS call_dates AS
        SELECT doc_hash, symbol, call_date_iso AS call_date, call_date_printed AS printed,
               call_date_state, call_date_reason AS reason, call_date_page AS page,
               call_date_words AS words, reader_date, reader_date_printed
        FROM documents""",
    """CREATE TABLE IF NOT EXISTS turns(
        turn_id INTEGER PRIMARY KEY, doc_id INTEGER, turn_no INTEGER, speaker TEXT, role TEXT,
        speaker_sure INTEGER NOT NULL, speaker_reason TEXT, printed_label TEXT, speaker_hint TEXT, speaker_hint_reason TEXT,
        role_source TEXT, role_proof TEXT, kind TEXT, kind_proof TEXT, question_no INTEGER,
        answers_question INTEGER, page_start INTEGER, page_end INTEGER,
        text TEXT, struck_json TEXT, maybe_note_from INTEGER, check_text TEXT, closing_note TEXT)""",
    """CREATE TABLE IF NOT EXISTS statements(
        stmt_id INTEGER PRIMARY KEY, doc_id INTEGER, stmt_no INTEGER, turn_no INTEGER, page INTEGER,
        offset_start INTEGER, offset_end INTEGER)""",
    """CREATE TABLE IF NOT EXISTS leftovers(
        leftover_id INTEGER PRIMARY KEY, doc_id INTEGER, page INTEGER, bucket TEXT, text TEXT, chars INTEGER)""",
    """CREATE VIRTUAL TABLE IF NOT EXISTS turns_fts USING fts5(
        text, speaker, content='turns', content_rowid='turn_id', detail=none, columnsize=0, tokenize='unicode61')""",
    """CREATE VIRTUAL TABLE IF NOT EXISTS statements_fts USING fts5(
        sentence, content='', detail=none, columnsize=0, tokenize='unicode61')""",
    """CREATE VIRTUAL TABLE IF NOT EXISTS leftovers_fts USING fts5(
        text, content='leftovers', content_rowid='leftover_id', detail=none, columnsize=0, tokenize='unicode61')""",
]

INDEXES = [
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_turns_doc ON turns(doc_id, turn_no)",
    "CREATE INDEX IF NOT EXISTS idx_docs_symbol ON documents(symbol)",
    "CREATE INDEX IF NOT EXISTS idx_docs_date ON documents(call_date_iso)",
    "CREATE INDEX IF NOT EXISTS idx_candidates_doc ON call_date_candidates(doc_id, page)",
    "CREATE INDEX IF NOT EXISTS idx_candidates_hash ON call_date_candidates(doc_hash)",
    "CREATE INDEX IF NOT EXISTS idx_stmts_doc ON statements(doc_id, turn_no)",
    "CREATE INDEX IF NOT EXISTS idx_left_doc ON leftovers(doc_id)",
]


def connect_build(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    # ssd-ok: scratch build file per SSD_WRITE_PROTOCOL A; journal OFF, rows then indexes/FTS, closed DELETE
    conn.execute("PRAGMA journal_mode=OFF")
    conn.execute("PRAGMA synchronous=OFF")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.execute("PRAGMA cache_size=-200000")
    return conn


def _insert_document(conn: sqlite3.Connection, res: dict) -> None:
    h = res["doc_hash"]
    hdr = res["header"]
    acc = res["accounting"]
    cur = conn.execute(
        "INSERT INTO documents(doc_hash, source_path, symbol, file_size, n_pages, company_printed,"
        " call_date_printed, call_date_iso, quarter_printed, status, status_reason, n_turns,"
        " n_unknown_role, n_statements, total_chars, turn_chars, leftover_chars, accounting_json,"
        " participants_json, header_json, call_format, n_leftovers, built_at,"
        " reader_date, reader_date_printed, call_date_state, call_date_reason, call_date_page,"
        " call_date_words) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (h, res.get("source_path"), res.get("symbol"), res.get("file_size"), res.get("n_pages"),
         hdr.get("company_printed"), hdr.get("call_date_printed"), hdr.get("call_date_iso"),
         hdr.get("quarter_printed"), res["status"], res["status_reason"], res["n_turns"],
         res["n_unknown_role"], res["n_statements"], acc["total_chars"], acc["turn_chars"],
         acc["leftover_chars"], json.dumps(acc, ensure_ascii=False),
         json.dumps(res["participants"], ensure_ascii=False, default=list),
         json.dumps(hdr, ensure_ascii=False), res.get("call_format"), len(res["leftovers"]), res.get("built_at"),
         hdr.get("reader_date", hdr.get("call_date_iso")),
         hdr.get("reader_date_printed", hdr.get("call_date_printed")),
         hdr.get("call_date_state"), hdr.get("call_date_reason",
                                               hdr.get("reader_date_reason")),
         hdr.get("call_date_page"), hdr.get("call_date_words")))
    doc_id = cur.lastrowid
    for cand in (res.get("date_candidates") or hdr.get("call_date_candidates") or []):
        conn.execute(
            "INSERT INTO call_date_candidates(doc_id, doc_hash, page, printed, date_iso, year, month, day,"
            " cue_class, cue_subtype, words) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (doc_id, h, cand.get("page"), cand.get("printed"), cand.get("date_iso"),
             cand.get("year"), cand.get("month"), cand.get("day"), cand.get("cue_class"),
             cand.get("cue_subtype"), cand.get("words")))
    # rows first (turns, statements, tags, leftovers), FTS rows after them.
    # Text is stored once only: turns.text, leftovers.text. Marks are derived from struck_json;
    # statements store position in the turn; FTS uses external content / contentless index.
    for t in res["turns"]:
        tn = t["turn_no"]
        c2 = conn.execute(
            "INSERT INTO turns(doc_id, turn_no, speaker, role, role_source,"
            " role_proof, kind, kind_proof, question_no, answers_question, page_start, page_end,"
            " text, struck_json, speaker_sure, speaker_reason, printed_label, speaker_hint, speaker_hint_reason,"
            " maybe_note_from, check_text, closing_note) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (doc_id, tn, t["speaker"], t["role"], t["role_source"],
             t.get("role_proof"), t.get("kind"), t.get("kind_proof"), t.get("question_no"),
             t.get("answers_question"), t["page_start"], t["page_end"],
             t["text"], json.dumps(t["struck"], ensure_ascii=False),
             t["speaker_sure"], t["speaker_reason"], t["printed_label"], t["speaker_hint"], t["speaker_hint_reason"],
             t["maybe_note_from"], t["check_text"], t["closing_note"]))
        conn.execute("INSERT INTO turns_fts(rowid, text, speaker) VALUES(?,?,?)",
                     (c2.lastrowid, t["text"], t["speaker"]))
    for s in res["statements"]:
        c3 = conn.execute(
            "INSERT INTO statements(doc_id, stmt_no, turn_no, page, offset_start, offset_end)"
            " VALUES(?,?,?,?,?,?)",
            (doc_id, s["stmt_no"], s["turn_no"], s["page"], s["offset_start"], s["offset_end"]))
        if s.get("sentence"):
            conn.execute("INSERT INTO statements_fts(rowid, sentence) VALUES(?,?)",
                         (c3.lastrowid, s["sentence"]))
    for lf in res["leftovers"]:
        c4 = conn.execute("INSERT INTO leftovers(doc_id, page, bucket, text, chars) VALUES(?,?,?,?,?)",
                          (doc_id, lf["page"], lf["bucket"], lf["text"], lf["chars"]))
        if lf.get("text"):
            conn.execute("INSERT INTO leftovers_fts(rowid, text) VALUES(?,?)",
                         (c4.lastrowid, lf["text"]))


def build_store(items: list[dict], db_path: str) -> dict:
    """Skip a previously stored hash only after verifying all child counts."""
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    new_file = not os.path.exists(db_path)
    conn = connect_build(db_path)
    for stmt in SCHEMA:
        conn.execute(stmt)
    if "n_leftovers" not in {r[1] for r in conn.execute("PRAGMA table_info(documents)")} or not \
            {"speaker_hint", "speaker_hint_reason", "maybe_note_from", "check_text", "closing_note"} <= {r[1] for r in conn.execute("PRAGMA table_info(turns)")}:
        conn.close()
        raise ValueError("older call schema: build a fresh store")
    # Check all child tables once, including interrupted writes with a committed parent.
    have = {}
    for doc_id, digest, nt, ns, nl in conn.execute(
            "SELECT doc_id, doc_hash, n_turns, n_statements, n_leftovers FROM documents"):
        have[digest] = [doc_id, nt, ns, nl]
    remaining = {v[0]: v for v in have.values()}
    for idx, table in enumerate(("turns", "statements", "leftovers"), 1):
        for doc_id, count in conn.execute(f"SELECT doc_id, COUNT(*) FROM {table} GROUP BY doc_id"):
            remaining[doc_id][idx] -= count
    added, skipped, failed = [], [], []
    for it in items:
        path = it["path"]
        try:
            h = file_sha256(path)
            if h in have:
                if any(have[h][1:]):
                    raise ValueError("incomplete call: row counts differ; rebuild in a fresh store")
                skipped.append({"path": path, "doc_hash": h})
                continue
            res = parse_call(path, symbol=it.get("symbol"), known_at=it.get("known_at") or it.get("filing_date"))
            res["doc_hash"] = h
            conn.execute("BEGIN")
            _insert_document(conn, res)
            conn.commit()
            have[h] = [None, 0, 0, 0]
            added.append({"path": path, "doc_hash": h, "symbol": it.get("symbol"), "call_format": res.get("call_format"),
                          "status": res["status"], "status_reason": res["status_reason"],
                          "n_turns": res["n_turns"], "n_unknown_role": res["n_unknown_role"],
                          "n_statements": res["n_statements"], "company": res["header"].get("company_printed"),
                          "date": res["header"].get("call_date_iso"),
                          "quarter": res["header"].get("quarter_printed")})
        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass
            failed.append({"path": path, "error": f"{type(e).__name__}: {e}"})
    for stmt in INDEXES:
        conn.execute(stmt)
    conn.execute("ANALYZE")
    conn.commit()
    conn.execute("PRAGMA journal_mode=DELETE")
    conn.close()
    return {"db": os.path.abspath(db_path), "new_file": new_file, "added": added, "skipped": skipped, "failed": failed}


DATE_STATES = ("checked by filing", "printed only", "not sure", "unknown")
_CUE_PRIORITY = {"strong": 0, "weak": 1, "other event": 2}


def ensure_date_schema(conn: sqlite3.Connection) -> None:
    """Add the date settlement columns/table/view to an existing store (no turns touched)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(documents)")}
    for name, decl in (("reader_date", "TEXT"), ("reader_date_printed", "TEXT"),
                       ("call_date_state", "TEXT"), ("call_date_reason", "TEXT"),
                       ("call_date_page", "INTEGER"), ("call_date_words", "TEXT")):
        if name not in cols:
            conn.execute(f"ALTER TABLE documents ADD COLUMN {name} {decl}")
    conn.execute("""CREATE TABLE IF NOT EXISTS call_date_candidates(
        candidate_id INTEGER PRIMARY KEY, doc_id INTEGER, doc_hash TEXT, page INTEGER,
        printed TEXT, date_iso TEXT, year INTEGER, month INTEGER, day INTEGER,
        cue_class TEXT, cue_subtype TEXT, words TEXT)""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_candidates_doc ON call_date_candidates(doc_id, page)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_candidates_hash ON call_date_candidates(doc_hash)")
    conn.execute("""CREATE VIEW IF NOT EXISTS call_dates AS
        SELECT doc_hash, symbol, call_date_iso AS call_date, call_date_printed AS printed,
               call_date_state, call_date_reason AS reason, call_date_page AS page,
               call_date_words AS words, reader_date, reader_date_printed
        FROM documents""")
    # Preserve the reader's chosen date once, before settlement overwrites call_date_iso.
    conn.execute("UPDATE documents SET reader_date=call_date_iso, reader_date_printed=call_date_printed "
                 "WHERE reader_date IS NULL AND reader_date_printed IS NULL AND call_date_state IS NULL")


# ---------------------------------------------------------------------------------------------
# two-witness call-date settlement (round 2: title/running-header vs held-on line)
# ---------------------------------------------------------------------------------------------



def _date_iso(value):
    if not value:
        return None
    try:
        return _dt.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None

_FULL_WD = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
    "friday": 4, "saturday": 5, "sunday": 6,
    "mon": 0, "tue": 1, "tues": 1, "wed": 2, "thu": 3, "thur": 3,
    "thurs": 3, "fri": 4, "sat": 5, "sun": 6,
}
_WD_ANY_RE = re.compile(
    r"(?i)\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
    r"mon|tues?|wed|thur?s?|fri|sat|sun)\.?\b")

MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9, "oct": 10, "october": 10,
    "nov": 11, "november": 11, "dec": 12, "december": 12,
}

_CALL_HELD_CUE_RE = re.compile(
    r"(?i)\b(?:held|conducted|organi[sz]ed|took\s+place)\s+(?:on|at)\b|"
    r"\bhosted\s+(?:by\b[^.!?]{0,45}?)?\b(?:on|at)\b")
CALL_DATED_RE = re.compile(
    r"(?i)\b(?:call|conference|transcript|meeting|webinar|earnings?)\s+dated\b")
_LETTER_NOUN_RE = re.compile(
    r"(?i)\b(?:intimations?|letters?|communications?|disclosures?|correspondence|"
    r"submissions?|references?|ref|letter\s+no|audio\s+link)\b")
_CALLISH_RE = re.compile(
    r"(?i)\b(?:call|conference|transcript|meeting|webinar|earnings?|presentation)\b")
_LETTER_LIST_RE = re.compile(
    r"(?i)\b(?:letters?|intimations?|communications?|disclosures?)\s*"
    r"(?:dated|filed|submitted)\s+")
_PUB_TAIL_RE = re.compile(
    r"(?i)\b(?:made\s+available|available|uploaded|posted|published|filed|submitted)\s+on\s*$")
_REF_CODE_TAIL_RE = re.compile(r"(?:^|\s)[A-Za-z0-9&.-]+(?:/[A-Za-z0-9&.-]*)+\s*$")
_DEAR_RE = re.compile(r"(?i)\bdear\s+(?:sir|madam|sir\s*/\s*madam)\b")
_BOARD_RECORD_RE = re.compile(
    r"(?i)\b(?:board\s+meeting|meeting\s+of\s+(?:the\s+)?board|board\s+of\s+directors?\b[^.!?]{0,25}\bmeeting|record\s+date|"
    r"annual\s+general\s+meeting|agm|egm|nclt|equity\s+shareholders?|"
    r"unsecured\s+creditors?|tribunal\s+convened|shareholders?\s+meeting|"
    r"creditors?\s+meeting)\b")
_ANOTHER_CALL_RE = re.compile(
    r"(?i)\b(?:another|other|different)\s+(?:earnings?\s+)?(?:call|conference|meeting)\b")
_PAGE1_KEEP_RE = re.compile(
    r"(?i)\b(?:call|conference|transcript|earnings|webinar|meeting|held\s+on|"
    r"conducted\s+on|presentation|analyst|subject\s*:|sub\s*:)\b")
_TITLEISH_RE = re.compile(
    r"(?i)\b(?:earnings?|conference\s+call|results?\s+call|investor|analyst|"
    r"transcript|webinar|meeting|held\s+on|conducted\s+on|quarter\s+call|"
    r"post\s+results)\b")
_COVER_TABLE_RE = re.compile(r"(?i)\bannexure\b|\bsr\.?\s*(?:no\.?)?\s*\d|\bfollowing transcript\b")
LETTER_EVENT_RE = re.compile(
    r"(?i)\b(?:intimations?|letters?|communications?|disclosures?|correspondence|"
    r"submissions?|references?|ref|letter\s+no|audio\s+link)\b[^.!?]{0,95}?"
    r"\b(?:dated|given|filed|submitted|issued|sent|on)\b")
PUB_EVENT_RE = re.compile(
    r"(?i)\b(?:made\s+available|available|uploaded|posted|published|filed|submitted|"
    r"submission|upload|filing)\b[^.!?]{0,45}?\bon\b")

DATE_TEXT_PATTERNS = [
    re.compile(r"(?i)\b(\d{1,2})(?:st|nd|rd|th)?\s+(" + "|".join(sorted(MONTHS, key=len, reverse=True)) + r")\.?,?\s+(\d{4})\b"),
    re.compile(r"(?i)\b(" + "|".join(sorted(MONTHS, key=len, reverse=True)) + r")\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b"),
    re.compile(r"\b(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})\b"),
]


def parse_any_dates(text: str) -> set[str]:
    out = set()
    t = text or ""
    for pi, pat in enumerate(DATE_TEXT_PATTERNS):
        for m in pat.finditer(t):
            try:
                if pi == 0:
                    d, mon, y = int(m.group(1)), MONTHS[m.group(2).lower().rstrip(".")], int(m.group(3))
                elif pi == 1:
                    mon, d, y = MONTHS[m.group(1).lower().rstrip(".")], int(m.group(2)), int(m.group(3))
                else:
                    a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
                    if y < 100:
                        y += 2000 if y < 80 else 1900
                    d, mon = a, b
                    if mon > 12 and d <= 12:
                        d, mon = b, a
                out.add(_dt.date(y, mon, d).isoformat())
            except Exception:
                pass
    return out


def _resolve_year_token(tok: str) -> int | None:
    tok = (tok or "").strip()
    if not tok:
        return None
    if len(tok) == 4:
        return int(tok)
    if len(tok) == 2:
        y = int(tok)
        return y + (2000 if y < 80 else 1900)
    if len(tok) == 3:
        return None  # truncated year: resolve against the reference date below
    return None


def _quarter_end_from_label(label: str, ref_date=None) -> _dt.date | None:
    """Reported period end from a printed quarter label (Indian FY default, CY if marked)."""
    if not label:
        return None
    s = str(label).upper().replace("’", "'").replace("–", "-").replace("—", "-")
    s = re.sub(r"[^A-Z0-9'&\- ]", " ", s)
    s = re.sub(r"\b(?:FINANCIAL|FIN)\s+YEAR\b", "FY", s)
    s = s.replace("'", " ")
    s = re.sub(r"\s+", " ", s).strip()
    # explicit date inside the label (e.g. quarter and half year ended 30th June 2026)
    for kind, pat in DATE_PATTERNS:
        m = pat.search(s)
        if m:
            d, _y, _mo, _da = _parse_candidate_date(kind, m)
            if d is not None:
                return d
    _my = re.search(r"\b(JANUARY|FEBRUARY|MARCH|APRIL|MAY|JUNE|JULY|AUGUST|SEPTEMBER|OCTOBER|NOVEMBER|DECEMBER|JAN|FEB|MAR|APR|JUN|JUL|AUG|SEP|SEPT|OCT|NOV|DEC)\.?\s*,?\s*((?:19|20)\d{2})\b", s)
    if _my:
        _mon = MONTHS.get(_my.group(1).lower(), 0)
        if _mon:
            import calendar as _calmod
            _last = _calmod.monthrange(int(_my.group(2)), _mon)[1]
            return _dt.date(int(_my.group(2)), _mon, _last)
    cal = bool(re.search(r"\bC\s*Y\b|\bC\s*Y(?=\s*\d)|\bCALENDAR(?:\s+YEAR)?\b|\bCY(?=\s*\d)", s))
    # split glued labels like 9MFY24 / Q1FY24 / Q1FY '24 so FY/CY is a token
    s = re.sub(r"(?<=[0-9A-Z])(?=(?:FY|CY)\s*\d)", " ", s)
    s = re.sub(r"\bQ([1-4])(?=\d{4}\b)", r"Q\1 ", s)
    s = re.sub(r"\s+", " ", s).strip()
    q = None
    m = re.search(r"(?:^|[^A-Z0-9])Q\s*([1-4])(?![0-9])", s)
    if not m:
        m = re.search(r"(?:^|[^A-Z0-9])([1-4])\s*Q(?![A-Z])", s)
        if m:
            q = int(m.group(1))
    else:
        q = int(m.group(1))
    if q is None:
        m = re.search(r"\b(FIRST|1ST|SECOND|2ND|THIRD|3RD|FOURTH|4TH)\s+QUARTER\b", s)
        if m:
            q = {"FIRST": 1, "1ST": 1, "SECOND": 2, "2ND": 2, "THIRD": 3, "3RD": 3,
                 "FOURTH": 4, "4TH": 4}[m.group(1)]
    if q is None:
        if re.search(r"\bH\s*2\b|\bSECOND\s+HALF\b", s):
            q = 4
        elif re.search(r"\bH\s*1\b|\bFIRST\s+HALF\b", s):
            q = 2
        elif re.search(r"\b9\s*M\b|\bNINE\s+MONTHS?\b|\b9\s+MONTHS?\b", s):
            q = 3
        elif re.search(r"\bFULL\s+YEAR\b|\bFY\b", s):
            q = 4
    if q is None:
        return None
    end_year = None
    m = re.search(r"\b(?:FY|CY)\s*[-:]?\s*(\d{2,4})(?:\s*[-/]\s*(\d{2,4}))?(?!\d)", s)
    if m:
        if m.group(2):
            end_year = _resolve_year_token(m.group(2))
        else:
            end_year = _resolve_year_token(m.group(1))
    if end_year is None:
        m = re.search(r"\b((?:19|20)\d{2})\s*[-/]\s*(\d{2,4})\b", s)
        if m:
            end_year = _resolve_year_token(m.group(2))
    if end_year is None:
        m = re.search(r"\bQ\s*[1-4]\s*(\d{4})\b", s)
        if not m:
            m = re.search(r"\b((?:19|20)\d{2})\b", s)
        if m:
            end_year = int(m.group(1))
    if end_year is not None:
        if cal:
            y, mo, da = end_year, {1: 3, 2: 6, 3: 9, 4: 12}[q], {1: 31, 2: 30, 3: 30, 4: 31}[q]
        else:
            y = end_year - 1 if q in (1, 2, 3) else end_year
            mo, da = {1: (6, 30), 2: (9, 30), 3: (12, 31), 4: (3, 31)}[q]
        try:
            return _dt.date(y, mo, da)
        except ValueError:
            return None
    # No usable year (bare Q1 / truncated FY 202): most recent quarter end
    # of that number on or before the reference date.
    ref = ref_date or _dt.date.today()
    month, day = ({1: (3, 31), 2: (6, 30), 3: (9, 30), 4: (12, 31)}[q] if cal
                  else {1: (6, 30), 2: (9, 30), 3: (12, 31), 4: (3, 31)}[q])
    for y in range(ref.year, ref.year - 8, -1):
        try:
            d = _dt.date(y, month, day)
        except ValueError:
            continue
        if d <= ref:
            return d
    return None


_CAL_QEND = {(3, 31), (6, 30), (9, 30), (12, 31)}


def _is_cal_qend_prod(d: _dt.date) -> bool:
    return (d.month, d.day) in _CAL_QEND


def _quarter_labels_from_text(text: str):
    out = []
    t = text or ""
    pats = [
        r"(?i)\b(?:Q\s*[1-4lI|]|[1-4]\s*Q)(?:\s*(?:&|and)\s*(?:H\s*[12]|9\s*M|Nine\s+Months))?[^.,;]{0,35}",
        r"(?i)\b(?:H\s*[12]|9\s*M|Nine\s+Months)(?:\s*(?:&|and)\s*(?:FY|CY)[^\d]{0,3}\d{2,4}(?:\s*[-–/]\s*\d{2,4})?)",
        r"(?i)\b(?:FY|CY)[^\d]{0,4}\d{2,4}(?:\s*[-–/]\s*\d{2,4})?",
    ]
    for pat in pats:
        for m in re.finditer(pat, t):
            seg = m.group(0).strip()
            if seg and seg not in out:
                out.append(seg)
    return out


def _doc_quarter_end(doc: dict, cands: list[dict], witness_days: list[str], today: _dt.date) -> tuple[_dt.date | None, str]:
    filed_day = doc.get("filed_day")
    ref = filed_day or today
    wd0 = []
    for x in witness_days:
        try:
            wd0.append(_dt.date.fromisoformat(x))
        except ValueError:
            pass
    label_ref = filed_day or (max(wd0) if wd0 else today)
    q = _quarter_end_from_label(doc.get("quarter_printed") or "", label_ref)
    if q and filed_day and q > filed_day:
        q = None
    # alternative labels from call cue words
    alt_qs = []
    texts = []
    for c in cands:
        if c.get("cue_class") in ("strong", "weak") and c.get("words"):
            texts.append(c["words"])
    for t in texts:
        for lab in _quarter_labels_from_text(t):
            qq = _quarter_end_from_label(lab, ref)
            if qq and (not filed_day or qq <= filed_day):
                alt_qs.append(qq)
    wd = []
    for x in witness_days:
        try:
            wd.append(_dt.date.fromisoformat(x))
        except ValueError:
            pass
    if q is not None and wd and q > max(wd):
        # primary makes every witness impossible: try alternative label that fits
        opts = [d for d in alt_qs if d <= max(wd)]
        if opts:
            q = max(opts)
    if q is None:
        opts = [d for d in alt_qs if not wd or d <= max(wd)]
        if opts:
            q = max(opts)
    if q is None:
        qes = []
        for c in cands:
            ds = c.get("date_iso")
            if not ds or c.get("cue_subtype") not in ("quarter ended", "quarter end", "period ended"):
                continue
            try:
                d = _dt.date.fromisoformat(ds)
            except ValueError:
                continue
            if _is_cal_qend_prod(d):
                qes.append(d)
        if qes:
            valid = [d for d in qes if d <= ref]
            if valid:
                q = max(valid)
    return q, (q.isoformat() if q else None)


def _split_words(c: dict):
    w = (c.get("words") or "")
    p = c.get("printed") or ""
    if not p:
        return w, ""
    pos = w.lower().find(p.lower())
    if pos < 0:
        return "", w
    return w[:pos], w[pos + len(p):]


def _row_weekday_bad(c: dict, day: _dt.date) -> bool:
    left, _ = _split_words(c)
    # weekday immediately before the printed date (last ~55 chars)
    m = None
    for mm in _WD_ANY_RE.finditer(left[-70:]):
        if len(left[-70:]) - mm.end() <= 22:
            m = mm
    if not m:
        return False
    wd = m.group(1).lower().rstrip(".")
    return _FULL_WD.get(wd) != day.weekday()


def _bare_date_only(c: dict) -> bool:
    w = (c.get("words") or "").strip()
    p = c.get("printed") or ""
    if not p:
        return False
    rest = re.sub(re.escape(p), "", w, flags=re.I).strip(" ,.;:-'\"")
    rest = re.sub(r"(?i)\b(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
                  r"mon|tues?|wed|thur?s?|fri|sat|sun)\.?,?\b", "", rest)
    rest = re.sub(r"(?i)\b(?:on|the|date)\b", "", rest)
    rest = rest.strip(" ,.;:-'\"")
    return len(rest) <= 2


def _aux_words(context: str, raw: dict) -> bool:
    return False


def classify_date_candidates(doc: dict, cands: list[dict]):
    raw = []
    for c in cands:
        if not c.get("date_iso"):
            continue
        try:
            d = _dt.date.fromisoformat(c["date_iso"])
        except ValueError:
            continue
        cc = c.get("cue_class")
        sub = c.get("cue_subtype")
        if cc == "strong" and sub == "held on":
            pass
        elif cc == "weak" and sub in ("title", "header", "subject line"):
            pass
        else:
            continue
        raw.append((c, d))

    other_call_cue = any(c.get("cue_class") == "strong" for c, _ in raw) or len(raw) > 1
    # letter-list segments per page
    letter_segments = defaultdict(list)
    for c, _ in raw:
        w = c.get("words") or ""
        for m in _LETTER_LIST_RE.finditer(w):
            tail = w[m.end():]
            cut = re.split(r"(?i)\b(?:regarding|in respect|pursuant|please|for the)\b|[.!?]",
                           tail, maxsplit=1)[0]
            if cut.strip():
                letter_segments[c.get("page")].append(cut.lower())

    witnesses = []
    excluded = []
    for c, d in raw:
        page = c.get("page")
        sub = c.get("cue_subtype")
        w = c.get("words") or ""
        wl = w.lower()
        left, right = _split_words(c)
        ll = left.lower()
        printed = c.get("printed") or ""
        reason = None

        # false date inside a reference code like 04/22-23 or attached to a code
        if re.fullmatch(r"\d{1,2}/\d{1,2}-\d{2,4}", printed):
            reason = "reference code, not a date"

        # body noise: weak/title on page >=3 without title/call words
        if reason is None and page and page >= 3 and sub == "title":
            if not _TITLEISH_RE.search(w):
                headerish = (len(w.strip()) <= 90 and not re.search(r"(?<![A-Za-z])[a-z]{3,}", w))
                if not headerish:
                    reason = "body date, not a title/header"

        # page-1 cover-letter / cover-table dates when another call cue exists
        if reason is None and page == 1 and c.get("cue_class") == "weak" and other_call_cue:
            if _bare_date_only(c) and not _TITLEISH_RE.search(w):
                reason = "cover-letter date line"
            elif _COVER_TABLE_RE.search(w):
                reason = "cover-letter list/table date"
            elif not _PAGE1_KEEP_RE.search(w):
                reason = "cover-letter date line"

        # 'dated' context
        if reason is None:
            dated_positions = [m.start() for m in re.finditer(r"(?i)\bdated\b", ll)]
            if dated_positions:
                dp = dated_positions[-1]
                after_dated = ll[dp + 5:]
                # if there is an explicit held/conducted call cue after 'dated', the
                # current date follows that call cue, not 'dated'
                if not _CALL_HELD_CUE_RE.search(after_dated):
                    pre = ll[max(0, dp - 130):dp]
                    if (_LETTER_NOUN_RE.search(pre) or
                            _REF_CODE_TAIL_RE.search(pre) or
                            not _CALLISH_RE.search(pre)):
                        reason = "letter/reference date"

        # publication / availability date (not hosted on, that is a call cue)
        if reason is None and _PUB_TAIL_RE.search(ll[-55:]):
            reason = "publication/availability date"

        # greeting of an embedded cover letter (no held-on after greeting)
        if reason is None and _DEAR_RE.search(ll):
            gm = list(_DEAR_RE.finditer(ll))[-1]
            if not _CALL_HELD_CUE_RE.search(ll[gm.end():]) and not c.get("cue_class") == "strong":
                reason = "letter date"

        # letter-list continuation on the same page (no call cue in its own left)
        if reason is None and (not _CALL_HELD_CUE_RE.search(ll) and c.get("cue_class") != "strong"):
            segs = letter_segments.get(page) or []
            if any(printed.lower() in seg for seg in segs):
                reason = "letter list date"

        # board / record / another call tied date
        if reason is None and _BOARD_RECORD_RE.search(ll[-110:]):
            reason = "board/record date"
        if reason is None and _ANOTHER_CALL_RE.search(ll[-110:]):
            reason = "another call"

        if reason is None:
            role = "held" if c.get("cue_class") == "strong" else "title"
            if role == "title" and (_CALL_HELD_CUE_RE.search(ll) or re.search(
                    r"(?i)\b(?:held|conducted|organi[sz]ed|hosted)\s+(?:on|at)\b[^.!?]{0,40}$", ll)):
                role = "held"
            running_header = bool(role == "title" and page and page >= 3 and not (
                sub == "title" and _TITLEISH_RE.search(w) and len(w) > 25))
            item = dict(c)
            item["role"] = role
            item["running_header"] = running_header
            item["weekday_bad"] = _row_weekday_bad(c, d)
            witnesses.append(item)
        else:
            item = dict(c)
            item["exclude_reason"] = reason
            excluded.append(item)
    return witnesses, excluded


def _date_roles_days(rows_by_day):
    out = {}
    for iso, rows in rows_by_day.items():
        roles = {r.get("role") for r in rows}
        own_title = any(r.get("role") == "title" and not r.get("running_header") for r in rows)
        run_hdr = any(r.get("role") == "title" and r.get("running_header") for r in rows)
        held = "held" in roles
        out[iso] = {"own_title": own_title, "run_header": run_hdr, "held": held}
    return out


def _settle_one_core(doc: dict, cands: list[dict], today: _dt.date) -> dict:
    filing = doc.get("filing")
    filed_day = None
    sure = False
    if filing and filing.get("filed_at"):
        try:
            filed_day = _dt.date.fromisoformat(str(filing["filed_at"])[:10])
        except ValueError:
            filed_day = None
        try:
            sure = int(filing.get("sure")) == 1
        except (TypeError, ValueError):
            sure = False
    sure_filing = bool(filed_day and sure)
    doc2 = dict(doc)
    doc2["filed_day"] = filed_day if sure_filing else None

    witnesses, excluded = classify_date_candidates(doc, cands)
    all_witness_days = sorted({w["date_iso"] for w in witnesses})
    qend, qend_s = _doc_quarter_end(doc2, cands, all_witness_days, today)

    by_day = defaultdict(list)
    for w in witnesses:
        by_day[w["date_iso"]].append(w)

    # day-level impossibility before role selection
    possible_rows = {}
    impossible = {}
    for iso, rows in by_day.items():
        d = _dt.date.fromisoformat(iso)
        reasons = []
        if sure_filing and d > filed_day:
            reasons.append("after filing")
        if _is_cal_qend_prod(d):
            reasons.append("quarter end")
        if qend and d < qend:
            reasons.append(f"before reported quarter end {qend.isoformat()}")
        good_rows = [r for r in rows if not r.get("weekday_bad")]
        if not good_rows:
            reasons.append("printed weekday mismatch")
        reasons = list(dict.fromkeys(reasons))
        if reasons:
            impossible[iso] = (rows, reasons)
        else:
            possible_rows[iso] = good_rows

    role_info = _date_roles_days(possible_rows)
    own_title_days = sorted(iso for iso, ri in role_info.items() if ri["own_title"])
    header_days = sorted(iso for iso, ri in role_info.items() if ri["run_header"] and not ri["own_title"])
    held_days = sorted(iso for iso, ri in role_info.items() if ri["held"])
    all_possible_days = sorted(possible_rows)

    # selection / conflict
    selected_days = []
    ignored_header_days = []
    conflict = False
    if own_title_days:
        if len(own_title_days) > 1:
            selected_days = sorted(set(own_title_days) | set(held_days))
            conflict = True
            ignored_header_days = [d for d in header_days if d not in selected_days]
        else:
            t = own_title_days[0]
            bad_held = [d for d in held_days if d != t]
            if bad_held:
                selected_days = sorted({t} | set(held_days))
                conflict = True
                ignored_header_days = [d for d in header_days if d not in selected_days]
            else:
                selected_days = [t]
                ignored_header_days = [d for d in header_days if d != t]
    else:
        sel = sorted(set(header_days) | set(held_days))
        if len(sel) > 1:
            selected_days = sel
            conflict = True
        elif len(sel) == 1:
            selected_days = sel
        else:
            selected_days = []

    raw_call_cues = [c for c in cands if c.get("date_iso") and c.get("cue_class") in ("strong", "weak")
                     and c.get("cue_subtype") in ("held on", "title", "header", "subject line")]

    out = {"call_date": None, "call_date_printed": None, "call_date_state": "unknown",
           "call_date_reason": None, "call_date_page": None, "call_date_words": None,
           "_possible": all_possible_days, "_selected": selected_days,
           "_impossible": {k: v[1] for k, v in impossible.items()},
           "_excluded": {r["date_iso"] + "/" + r.get("cue_subtype", ""): r["exclude_reason"] for r in excluded},
           "_qend": qend_s, "_own": own_title_days, "_header": header_days, "_held": held_days,
           "_ignored_header": ignored_header_days}

    def show_rows(rows):
        seen = set()
        parts = []
        for c in sorted(rows, key=lambda x: (x.get("date_iso") or "",
                                             0 if x.get("cue_class") == "strong" else 1,
                                             x.get("page") or 0)):
            key = (c.get("date_iso"), c.get("cue_subtype"), c.get("page"), c.get("printed"))
            if key in seen:
                continue
            seen.add(key)
            parts.append(f"{c.get('printed')} ({c.get('date_iso')}, {c.get('cue_class')}/{c.get('role')}, "
                         f"p{c.get('page')}): {c.get('words')}")
        return " | ".join(parts)

    def describe_exclusions():
        bits = []
        for r in excluded:
            bits.append(f"{r.get('printed')} ({r.get('date_iso')}): {r.get('exclude_reason')}")
        for iso, (rows, reasons) in sorted(impossible.items()):
            printed = "; ".join(dict.fromkeys(r.get("printed") for r in rows))
            bits.append(f"{printed} ({iso}): {', '.join(reasons)}")
        return "; ".join(dict.fromkeys(bits))

    def describe_possible():
        bits = []
        for iso in selected_days:
            rows = possible_rows[iso]
            prs = "; ".join(dict.fromkeys(r.get("printed") for r in rows))
            src = []
            ri = role_info[iso]
            if ri["own_title"]:
                src.append("title")
            if ri["run_header"]:
                src.append("running header")
            if ri["held"]:
                src.append("held on")
            pages = sorted({r.get("page") for r in rows if r.get("page")})
            bits.append(f"{prs} ({iso}, {'+'.join(src)}; p{','.join(map(str, pages))})")
        return "; ".join(bits)

    # displayed dates for reader-loss calculation
    displayed = set(selected_days)
    if not selected_days and not conflict:
        displayed |= set(impossible)

    def reader_note(final_date=None):
        rd = doc.get("reader_date")
        if not rd:
            return ""
        if final_date and final_date == rd:
            return ""
        fate = None
        if rd in impossible:
            fate = ", ".join(impossible[rd][1])
        elif rd in all_possible_days and rd in ignored_header_days:
            fate = "running-header date; call title/held-on controls"
        elif rd in all_possible_days and rd in selected_days:
            fate = "one of the possible dates shown (not settled yet)"
        elif rd in all_possible_days:
            fate = "possible date not selected"
        else:
            for e in excluded:
                if e.get("date_iso") == rd and e.get("exclude_reason"):
                    fate = e["exclude_reason"]
                    break
            if fate is None:
                for c in cands:
                    if c.get("date_iso") == rd and c.get("cue_class") in ("strong", "weak"):
                        fate = f"{c.get('cue_class')}/{c.get('cue_subtype')} date"
                        break
        if fate is None:
            other = [c.get("cue_subtype") for c in cands if c.get("date_iso") == rd
                     and c.get("cue_class") == "other event"]
            if other:
                fate = f"other-event date ({other[0]})"
            else:
                fate = "not among printed candidates"
        return f"; old reader date {rd} not used: {fate}"

    if not witnesses:
        recent = ""
        if raw_call_cues:
            rs = []
            for c in raw_call_cues[:8]:
                ex = next((e for e in excluded if e.get("date_iso") == c.get("date_iso")
                           and e.get("printed") == c.get("printed")), None)
                if ex:
                    rs.append(f"{c.get('printed')} ({c.get('cue_class')}): {ex.get('exclude_reason')}")
            if rs:
                recent = "no usable call-date cue (removed: " + "; ".join(dict.fromkeys(rs)) + ")"
            else:
                recent = "call cues present but none usable"
        if not recent:
            recent = ("no printed call-date cue" if not cands else
                      "only other-event dates (no call-date cue): " +
                      "; ".join(dict.fromkeys(f"{c.get('printed')} ({c.get('cue_subtype')})" for c in cands[:5])))
        out["call_date_state"] = "unknown"
        out["call_date_reason"] = recent + reader_note()
        return out

    if not selected_days:
        all_rows = [r for rows, _ in impossible.values() for r in rows]
        out["call_date_state"] = "not sure"
        out["call_date_printed"] = "; ".join(dict.fromkeys(r.get("printed") for r in all_rows))
        out["call_date_reason"] = ("no possible date: " + describe_exclusions() + reader_note())
        if all_rows:
            out["call_date_page"] = all_rows[0].get("page")
            out["call_date_words"] = show_rows(all_rows)[:4000]
        return out

    if conflict:
        rows = [r for iso in selected_days for r in possible_rows[iso]]
        out["call_date_state"] = "not sure"
        out["call_date_printed"] = "; ".join(dict.fromkeys(
            "; ".join(dict.fromkeys(r.get("printed") for r in possible_rows[iso])) for iso in selected_days))
        extra = []
        if excluded or impossible:
            extra.append("excluded: " + describe_exclusions())
        if ignored_header_days:
            extra.append("running header ignored: " + ", ".join(ignored_header_days))
        out["call_date_reason"] = ("different possible call dates, not sure; show both: " + describe_possible()
                                   + ("; " + "; ".join(extra) if extra else "") + reader_note())
        out["call_date_page"] = rows[0].get("page")
        out["call_date_words"] = show_rows(rows)[:4000]
        return out

    iso = selected_days[0]
    rows = possible_rows[iso]
    best = sorted(rows, key=lambda r: (0 if r.get("role") == "held" else 1,
                                       0 if r.get("cue_class") == "strong" else 1,
                                       r.get("page") or 999))[0]
    ri = role_info[iso]
    state = "checked by filing" if sure_filing else "printed only"
    out["call_date"] = iso
    out["call_date_printed"] = best.get("printed")
    out["call_date_state"] = state
    out["call_date_page"] = best.get("page")
    out["call_date_words"] = best.get("words")
    if ri["own_title"] and ri["held"]:
        lead = f"title/header and held-on line agree on {iso}"
    elif ri["own_title"]:
        lead = f"single possible title/header date {iso}"
    elif ri["run_header"] and ri["held"]:
        lead = f"running-header and held-on line agree on {iso}"
    elif ri["run_header"]:
        lead = f"single possible running-header date {iso}"
    else:
        lead = f"single possible held-on date {iso}"
    if not sure_filing:
        lead += "; no sure filing time to check (printed, not checked)"
    else:
        lead += (f"; inside bounds (after reported quarter end {qend.isoformat() if qend else 'unknown'}, "
                 f"on/before filing {filed_day.isoformat()})")
    if excluded or impossible:
        lead += "; excluded: " + describe_exclusions()
    if ignored_header_days:
        lead += "; running header ignored: " + ", ".join(ignored_header_days)
    lead += reader_note(iso)
    out["call_date_reason"] = lead
    return out




def _settle_one(cands: list[dict], filing: dict | None, today: _dt.date, doc: dict | None = None) -> dict:
    """Apply the round-2 two-witness rules to one document's candidates and filing row."""
    doc2 = dict(doc or {})
    doc2["filing"] = filing
    return _settle_one_core(doc2, cands, today)


def settle_call_dates(db_path: str, today=None) -> dict:
    """Settle call dates from printed candidates + sure filing times (second witness).

    Run after add_filing; reads call_date_candidates and filings, updates only
    documents date columns (reader_date stays the old chosen date; turns untouched).
    """
    if isinstance(today, str):
        today_day = _dt.date.fromisoformat(today[:10])
    elif isinstance(today, _dt.date):
        today_day = today
    else:
        today_day = _dt.date.today()
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=60000")
        ensure_date_schema(conn)
        conn.commit()
        has_fil = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='filings'").fetchone()
        filings = {}
        if has_fil:
            for r in conn.execute("SELECT doc_hash, filed_at, sure FROM filings"):
                filings[r["doc_hash"]] = {"filed_at": r["filed_at"], "sure": r["sure"]}
        cands_by_doc = defaultdict(list)
        for r in conn.execute("SELECT * FROM call_date_candidates ORDER BY candidate_id"):
            cands_by_doc[r["doc_id"]].append(dict(r))
        counts = Counter()
        changed = 0
        conn.execute("BEGIN")
        docs = conn.execute("SELECT doc_id, doc_hash, quarter_printed, reader_date, reader_date_printed, "
                            "call_date_iso, call_date_printed, call_date_state, call_date_reason "
                            "FROM documents").fetchall()
        for d in docs:
            doc = dict(d)
            res = _settle_one(cands_by_doc.get(d["doc_id"], []), filings.get(d["doc_hash"]), today_day, doc=doc)
            counts[res["call_date_state"]] += 1
            old = (d["call_date_iso"], d["call_date_printed"], d["call_date_state"], d["call_date_reason"])
            if old != (res["call_date"], res["call_date_printed"], res["call_date_state"], res["call_date_reason"]):
                changed += 1
            conn.execute(
                "UPDATE documents SET call_date_iso=?, call_date_printed=?, call_date_state=?, "
                "call_date_reason=?, call_date_page=?, call_date_words=? WHERE doc_id=?",
                (res["call_date"], res["call_date_printed"], res["call_date_state"],
                 res["call_date_reason"], res["call_date_page"], res["call_date_words"], d["doc_id"]))
        conn.commit()
        total = sum(counts.values())
        return {"db": os.path.abspath(db_path), "settled": total, "changed": changed,
                "states": {s: counts.get(s, 0) for s in DATE_STATES},
                "today": today_day.isoformat()}
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        conn.close()


def connect_ro(db_path: str) -> sqlite3.Connection:
    uri = "file:" + os.path.abspath(db_path).replace("\\", "/") + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _fts_query(words: str) -> str:
    toks = re.findall(r"[A-Za-z0-9]+", words or "")
    toks = [t for t in toks if t][:20]
    if not toks:
        return ""
    return " AND ".join(f'"{t}"*' for t in toks)


def _norm_quarter(q: str | None) -> str:
    """Canonical form of a printed/asked quarter: Q2 FY22 -> Q2FY2022, 3QFY20 -> Q3FY2020."""
    s = re.sub(r"[^A-Z0-9]", "", norm_space(q or "").upper())
    m = re.match(r"^(?:Q([1-4])(?:AND)?(?:H[12])?|([1-4])Q)(?:FY)?(\d{2,4})?$", s)
    if m:
        qn = m.group(1) or m.group(2)
        yy = m.group(3)
        if yy:
            y = int(yy)
            if y < 100:
                y += 2000 if y < 80 else 1900
            return f"Q{qn}FY{y}"
        return f"Q{qn}"
    m = re.match(r"^(H[12])(?:FY)?(\d{2,4})?$", s)
    if m:
        yy = m.group(2)
        if yy:
            y = int(yy)
            if y < 100:
                y += 2000 if y < 80 else 1900
            return f"{m.group(1)}FY{y}"
        return m.group(1)
    return s


def _quarter_match(printed: str | None, asked: str | None):
    if not asked:
        return None
    pa, pp = _norm_quarter(printed), _norm_quarter(asked)
    if not pa:
        return False
    return pa == pp


@guard_audio
def lookup(db_path: str, company: str | None = None, date_from: str | None = None,
           date_to: str | None = None, words: str | None = None, role: str | None = None,
           kind: str | None = None, quarter: str | None = None, limit: int = 20, offset: int = 0) -> dict:
    """Look up turns (and leftovers: slide pages, notes, dropped words) by company (symbol or printed
    name), call date range, words (FTS), role, kind. Every hit prints call_date and quarter first; when
    an asked quarter is given, hits from another quarter say so. Leftover hits are marked
    'not part of a turn'. Reports total matches and how many were not shown."""
    conn = connect_ro(db_path)
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    fts = _fts_query(words or "")
    base_params = []
    where = ["d.call_format NOT IN ('interview','complaints','remarks','presentation')"]
    base = "FROM turns t JOIN documents d ON d.doc_id=t.doc_id "
    if fts:
        base += "JOIN turns_fts ON turns_fts.rowid = t.turn_id "
        where.append("turns_fts MATCH ?")
        base_params.append(fts)
    if company:
        where.append("(upper(d.symbol) = upper(?) OR upper(d.company_printed) LIKE '%' || upper(?) || '%')")
        base_params.extend([company, company])
    if date_from:
        where.append("d.call_date_iso IS NOT NULL AND d.call_date_iso >= ?")
        base_params.append(date_from)
    if date_to:
        where.append("d.call_date_iso IS NOT NULL AND d.call_date_iso <= ?")
        base_params.append(date_to)
    if role:
        where.append("t.role = ?")
        base_params.append(role)
    if kind:
        where.append("t.kind = ?")
        base_params.append(kind)
    wsql = " AND ".join(where)
    turns_total = conn.execute("SELECT COUNT(*) " + base + " WHERE " + wsql, base_params).fetchone()[0]
    rows = conn.execute(
        "SELECT t.*, d.doc_hash, d.symbol, d.company_printed, d.call_date_printed, d.call_date_iso, "
        "d.quarter_printed, d.status " + base + " WHERE " + wsql +
        " ORDER BY (d.call_date_iso IS NULL), d.call_date_iso, d.doc_hash, t.turn_no LIMIT ?",
        base_params + [offset + limit]).fetchall()
    # leftovers are searched by words (slide pages, notes, dropped words) unless a role/kind filter is set
    include_leftovers = bool(fts) and not role and not kind
    leftover_total = 0
    lrows = []
    if include_leftovers:
        lwhere = ["d.call_format NOT IN ('interview','complaints','remarks','presentation')"]
        lparams = [fts]
        lbase = "FROM leftovers l JOIN documents d ON d.doc_id=l.doc_id JOIN leftovers_fts ON leftovers_fts.rowid=l.leftover_id "
        lwhere.append("leftovers_fts MATCH ?")
        if company:
            lwhere.append("(upper(d.symbol) = upper(?) OR upper(d.company_printed) LIKE '%' || upper(?) || '%')")
            lparams.extend([company, company])
        if date_from:
            lwhere.append("d.call_date_iso IS NOT NULL AND d.call_date_iso >= ?")
            lparams.append(date_from)
        if date_to:
            lwhere.append("d.call_date_iso IS NOT NULL AND d.call_date_iso <= ?")
            lparams.append(date_to)
        lwsql = " AND ".join(lwhere)
        leftover_total = conn.execute("SELECT COUNT(*) " + lbase + " WHERE " + lwsql, lparams).fetchone()[0]
        lrows = conn.execute(
            "SELECT l.*, d.doc_hash, d.symbol, d.company_printed, d.call_date_printed, d.call_date_iso, "
            "d.quarter_printed " + lbase + " WHERE " + lwsql +
            " ORDER BY (d.call_date_iso IS NULL), d.call_date_iso, d.doc_hash, l.leftover_id LIMIT ?",
            lparams + [offset + limit]).fetchall()

    def period_fields(r):
        d = dict(r)
        match = _quarter_match(d["quarter_printed"], quarter) if quarter else None
        qnote = None
        if quarter and not match:
            qnote = (f"from another quarter: hit is {d['quarter_printed'] or 'quarter unknown'} "
                     f"({d['call_date_iso'] or 'date unknown'}), asked {quarter}")
        return d, match, qnote

    out_rows = []
    for r in rows:
        d, match, qnote = period_fields(r)
        struck = json.loads(d["struck_json"]) if d.get("struck_json") else []
        qb = None
        if d["kind"] == "answer" and d["answers_question"] is not None:
            q = conn.execute(
                "SELECT turn_no, speaker, speaker_sure, speaker_reason, printed_label, role, kind, question_no, text, page_start, page_end FROM turns "
                "WHERE doc_id=? AND question_no=? AND kind='question' ORDER BY turn_no LIMIT 1",
                (d["doc_id"], d["answers_question"])).fetchone()
            qb = dict(q) if q else None
        elif d["kind"] != "question":
            q = conn.execute(
                "SELECT turn_no, speaker, speaker_sure, speaker_reason, printed_label, role, kind, question_no, text, page_start, page_end FROM turns "
                "WHERE doc_id=? AND kind='question' AND turn_no < ? ORDER BY turn_no DESC LIMIT 1",
                (d["doc_id"], d["turn_no"])).fetchone()
            qb = dict(q) if q else None
        out_rows.append({
            "call_date": d["call_date_iso"],
            "quarter": d["quarter_printed"],
            "asked_quarter": quarter,
            "quarter_match": match,
            "quarter_note": qnote,
            "part_of_turn": True,
            "note": None if d["speaker_sure"] else "unsure speaker: " + d["speaker_reason"],
            "speaker_sure": d["speaker_sure"], "speaker_reason": d["speaker_reason"],
            "printed_label": d["printed_label"],
            "speaker_hint": d.get("speaker_hint"), "speaker_hint_reason": d.get("speaker_hint_reason"),
            "maybe_note_from": d.get("maybe_note_from"), "check_text": d.get("check_text"),
            "closing_note": d.get("closing_note"),
            "doc_hash": d["doc_hash"], "symbol": d["symbol"], "company": d["company_printed"],
            "call_date_printed": d["call_date_printed"],
            "date_known": d["call_date_iso"] is not None,
            "turn_no": d["turn_no"], "speaker": d["speaker"], "role": d["role"],
            "kind": d["kind"], "question_no": d["question_no"],
            "answers_question": d["answers_question"], "page_start": d["page_start"],
            "page_end": d["page_end"], "text": d["text"],
            "text_marked": marked_text(d["text"], struck),
            "question_before": qb,
        })
    for r in lrows:
        d, match, qnote = period_fields(r)
        out_rows.append({
            "call_date": d["call_date_iso"],
            "quarter": d["quarter_printed"],
            "asked_quarter": quarter,
            "quarter_match": match,
            "quarter_note": qnote,
            "part_of_turn": False,
            "note": "not part of a turn",
            "doc_hash": d["doc_hash"], "symbol": d["symbol"], "company": d["company_printed"],
            "call_date_printed": d["call_date_printed"],
            "date_known": d["call_date_iso"] is not None,
            "turn_no": None, "speaker": None, "role": None, "kind": None,
            "question_no": None, "answers_question": None,
            "page_start": d["page"], "page_end": d["page"],
            "leftover_bucket": d["bucket"], "text": d["text"], "chars": d["chars"],
            "question_before": None,
        })
    def sort_key(x):
        qm = 0 if (not quarter or x["quarter_match"]) else 1
        return (qm, x["call_date"] is None, x["call_date"] or "", x["doc_hash"] or "",
                0 if x["part_of_turn"] else 1, x.get("turn_no") or 0, x.get("page_start") or 0)
    out_rows.sort(key=sort_key)
    total = turns_total + leftover_total
    shown = out_rows[offset:offset + limit]
    # count matches that are from another quarter than the asked one
    other_q = 0
    if quarter:
        q_groups = conn.execute(
            "SELECT d.quarter_printed, COUNT(*) " + base + " WHERE " + wsql +
            " GROUP BY d.quarter_printed", base_params).fetchall()
        other_q += sum(cnt for qp, cnt in q_groups if not _quarter_match(qp, quarter))
        if include_leftovers:
            lq = conn.execute(
                "SELECT d.quarter_printed, COUNT(*) " + lbase + " WHERE " + lwsql +
                " GROUP BY d.quarter_printed", lparams).fetchall()
            other_q += sum(cnt for qp, cnt in lq if not _quarter_match(qp, quarter))
    conn.close()
    return {"asked_quarter": quarter, "other_quarter_matches": other_q,
            "total_matches": total, "turn_matches": turns_total, "leftover_matches": leftover_total,
            "shown": len(shown), "not_shown": total - len(shown),
            "limit": limit, "offset": offset, "rows": shown}


@guard_audio
def get_statements(db_path: str, doc_hash: str, turn_no: int | None = None) -> list[dict]:
    """Statements derived from their stored position (offset_start, offset_end) in the turn text."""
    conn = connect_ro(db_path)
    params = [doc_hash]
    q = ("SELECT s.*, t.speaker, t.speaker_sure, t.speaker_reason, t.text AS turn_text, d.call_date_iso FROM statements s "
         "JOIN documents d ON d.doc_id=s.doc_id JOIN turns t ON t.doc_id=s.doc_id AND t.turn_no=s.turn_no "
         "WHERE d.doc_hash=? AND s.offset_start < s.offset_end")  # empty = only a page header, cut out
    if turn_no is not None:
        q += " AND s.turn_no=?"
        params.append(turn_no)
    q += " ORDER BY s.stmt_no"
    out = []
    cd = None
    for r in conn.execute(q, params):
        d = dict(r)
        cd = _parse_call_date(d["call_date_iso"])
        text = d["turn_text"]
        spans = sentence_spans(text)
        sents = [text[a:b] for a, b in spans]
        idx = next((i for i, (a, b) in enumerate(spans) if a == d["offset_start"] and b == d["offset_end"]), None)
        if idx is None:
            sentence = text[d["offset_start"]:d["offset_end"]]
            prev = next_s = ""
        else:
            sentence = sents[idx]
            prev = sents[idx - 1] if idx > 0 else ""
            next_s = sents[idx + 1] if idx + 1 < len(sents) else ""
        figs = extract_figures(sentence)
        fls = [m.group(0) for m in FL_RE.finditer(sentence)]
        ahead = _date_ahead_triggers(sentence, cd)
        triggers = [f"figure:{f}" for f in figs] + \
                   [f"forward:{w}" for w in dict.fromkeys(w.lower() for w in fls)] + \
                   [f"date_ahead:{w}" for w in ahead]
        out.append({"speaker": d["speaker"], "speaker_sure": d["speaker_sure"], "speaker_reason": d["speaker_reason"],
                    "stmt_no": d["stmt_no"], "turn_no": d["turn_no"], "sentence": sentence,
                    "sentence_prev": prev, "sentence_next": next_s, "page": d["page"],
                    "figures": figs, "triggers": triggers,
                    "offset_start": d["offset_start"], "offset_end": d["offset_end"]})
    conn.close()
    return out


@guard_audio
def store_stats(db_path: str) -> dict:
    conn = connect_ro(db_path)
    docs = [dict(r) for r in conn.execute(
        "SELECT doc_hash, symbol, company_printed, call_date_iso, quarter_printed, status, status_reason,"
        " n_turns, n_unknown_role, n_statements, total_chars, turn_chars, leftover_chars FROM documents"
        " ORDER BY symbol, call_date_iso")]
    n_roles = {r[0]: r[1] for r in conn.execute("SELECT role, COUNT(*) FROM turns GROUP BY role")}
    n_kinds = {(r[0] or "none"): r[1] for r in conn.execute("SELECT kind, COUNT(*) FROM turns GROUP BY kind")}
    db_size = os.path.getsize(db_path)
    conn.close()
    return {"docs": len(docs), "turns": sum(n_roles.values()), "roles": n_roles, "kinds": n_kinds,
            "statements": sum(d["n_statements"] for d in docs), "db_bytes": db_size,
            "documents": docs}


def _summary(res: dict) -> dict:
    return {
        "doc_hash": res.get("doc_hash"), "symbol": res.get("symbol"), "n_pages": res.get("n_pages"),
        "status": res["status"], "status_reason": res["status_reason"],
        "header": res["header"], "accounting": res["accounting"],
        "n_participants": len(res["participants"]),
        "roles": dict(Counter(t["role"] for t in res["turns"])),
        "kinds": dict(Counter(t["kind"] or "none" for t in res["turns"])),
        "n_turns": res["n_turns"], "n_unknown_role": res["n_unknown_role"],
        "n_statements": res["n_statements"],
        "turns": [{"speaker_sure": t["speaker_sure"], "speaker_reason": t["speaker_reason"],
                   "turn_no": t["turn_no"], "speaker": t["speaker"], "role": t["role"],
                   "role_source": t["role_source"], "kind": t["kind"], "question_no": t["question_no"],
                   "answers_question": t["answers_question"], "pages": t["pages"],
                   "page_start": t["page_start"], "page_end": t["page_end"],
                   "chars": len(t["text"]), "text": t["text"][:300],
                   "struck": len(t["struck"])} for t in res["turns"][:60]],
    }


def main(argv=None):
    import argparse
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="Conference-call turns by script (no model).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("extract")
    p.add_argument("pdf")
    p.add_argument("--symbol")
    p.add_argument("--json")
    p.add_argument("--full", action="store_true")
    p = sub.add_parser("build")
    p.add_argument("--db", required=True)
    p.add_argument("--manifest")
    p.add_argument("pdfs", nargs="*")
    p = sub.add_parser("lookup")
    p.add_argument("--db", required=True)
    p.add_argument("--company")
    p.add_argument("--date-from")
    p.add_argument("--date-to")
    p.add_argument("--words")
    p.add_argument("--role")
    p.add_argument("--kind")
    p.add_argument("--quarter")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--offset", type=int, default=0)
    p = sub.add_parser("stats")
    p.add_argument("--db", required=True)
    p = sub.add_parser("settle")
    p.add_argument("--db", required=True)
    p.add_argument("--today")
    a = ap.parse_args(argv)
    if a.cmd == "extract":
        res = parse_call(a.pdf, symbol=a.symbol)
        out = res if a.full else _summary(res)
        txt = json.dumps(out, ensure_ascii=False, indent=1)
        if a.json:
            with open(a.json, "w", encoding="utf-8") as f:
                f.write(txt)
            print(json.dumps({k: v for k, v in _summary(res).items() if k != "turns"}, ensure_ascii=False))
        else:
            print(txt)
    elif a.cmd == "build":
        items = []
        if a.manifest:
            m = json.load(open(a.manifest, encoding="utf-8"))
            for x in m:
                items.append({"path": x.get("path") or x.get("local"), "symbol": x.get("symbol"),
                              "known_at": x.get("known_at") or x.get("filing_date")})
        for pdf in a.pdfs:
            items.append({"path": pdf, "symbol": None})
        r = build_store(items, a.db)
        print(json.dumps({k: v for k, v in r.items() if k != "added"}, ensure_ascii=False))
        for x in r["added"]:
            print(json.dumps(x, ensure_ascii=False))
    elif a.cmd == "lookup":
        r = lookup(a.db, company=a.company, date_from=a.date_from, date_to=a.date_to,
                   words=a.words, role=a.role, kind=a.kind, quarter=a.quarter,
                   limit=a.limit, offset=a.offset)
        print(json.dumps(r, ensure_ascii=False, indent=1))
    elif a.cmd == "stats":
        print(json.dumps(store_stats(a.db), ensure_ascii=False, indent=1))
    elif a.cmd == "settle":
        print(json.dumps(settle_call_dates(a.db, today=a.today), ensure_ascii=False))


if __name__ == "__main__":
    main()
