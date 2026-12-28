"""Second look at presentation pages the strong reader's own check put in quarantine. No model call, no new reading.

The reader's check (`validate` in subq_deck_archive.py) compares the reply with the PDF's text layer. That layer is wrong
in three common ways, and then a complete reply fails:
  - letter-spaced headings ("Q 1 F Y 2 4") look like separate figures;
  - tick labels of a chart axis are asked for although they are not facts;
  - a scan carries a hidden OCR text with misread digits.
`check` repeats the comparison without the first two and treats a hidden OCR text as a second opinion, not as the truth.
A page still fails when printed figures are really missing. On a scan, figures that are one digit away from the hidden
text come back in `doubtful` as (reader, hidden text): they stay out of served facts until something else, such as a
printed total, settles them.
"""

from __future__ import annotations

import re
import unicodedata

HIDDEN_SHARE = 0.5  # above this the text layer is OCR output, not the slide's own text
MISSING_OK, MISSING_SHARE = 2, 0.05  # unchanged from the reader's check
OCR_MISSING_SHARE = 0.05  # the same share for figures of a hidden OCR text with no counterpart in the reply
_FIGURE = re.compile(r"(?<![A-Za-z0-9=+/_.,])(?<!\d:)\d[\d,]*(?:\.\d+)?(?![A-Za-z0-9=+/_]|\.\d|:\d)")
_SPACED = re.compile(r"(?<!\S)(?:\S[ \u00a0]{1,2}){3,}\S(?!\S)")


def join_spaced(text: str) -> str:
    """Join letter-spaced words. Runs of single digits only ("1 2 3 4") may be real figures and stay apart."""
    def one(m):
        run = m.group(0)
        return re.sub(r"[ \u00a0]", "", run) if re.search(r"[A-Za-z]", run) else run
    return _SPACED.sub(one, text or "")


def figures(text: str) -> set[str]:
    s = re.sub(r"(?<=\d)(?: ?× ?|[xX])(?=\d)", " ", join_spaced(text))
    s = re.sub(r"(?<=\d)\+", " ", s)  # "300+" is the figure 300
    return {re.sub(r"[,\s]", "", x).rstrip(".") for x in _FIGURE.findall(s)}


_NUMBER = re.compile(r"\d+(?:,\d+)*(?:\.\d+)?")
_YEAR_CODE = re.compile(r"(?<![A-Za-z])(?:(?:FY|CY)\s*['’]?|[QH])$", re.I)  # the 24 of FY24 is not a printed 24
_SMALL_DIGITS = re.compile("[\u00b2\u00b3\u00b9\u2070-\u209f]")  # footnote marks must not glue to a figure
TEXT_WORDS = 15  # fewer words than this and the slide has no usable text layer


def _plain(s: str) -> str:
    return re.sub(r"(?<!\d)(?<!\d\s)\.(?=\d)", "0.", unicodedata.normalize("NFKC", _SMALL_DIGITS.sub(" ", s)))


def _canon(x: str) -> str:
    x = x.replace(",", "")  # any grouping, Indian included
    return (x.rstrip("0").rstrip(".") if "." in x else x).lstrip("0") or "0"


def _whole(s: str) -> list[str]:
    """Every number of a string, leaving out the digits of year and quarter codes."""
    return [_canon(m[0]) for m in _NUMBER.finditer(s) if not _YEAR_CODE.search(s[max(0, m.start() - 6):m.start()])]


def slide_numbers(text: str) -> tuple[set[str], str, bool]:
    """Every whole number printed on a slide, its normalised text, and whether the text layer is usable."""
    t = _plain(text)
    # as printed, with letter-spacing removed, and with "1, 234" or "12 .5" closed up: a number counts in any of the three
    forms = (t, join_spaced(t), re.sub(r"(?<=\d)(?:\s+([,.])\s*|([,.])\s+)(?=\d)", r"\1\2", t))
    found = {n for s in forms for n in _whole(s)}
    return found, t, len(t.split()) >= TEXT_WORDS


def figure_seen(amount: str | None, slide: tuple[set[str], str, bool]) -> str | None:
    """'text': every number of the amount is printed; 'picture': the slide has text but not that number; 'no_text'; None: no number.
    The sign, brackets, % and units are not compared."""
    want = _whole(_plain(amount or ""))
    if not want:
        return None
    found, text, usable = slide
    for n in want:
        # a long number broken by a space or a line end; short ones would join neighbouring table cells
        if n not in found and not (sum(c.isdigit() for c in n) >= 4 and re.search(
                r"(?<![\d.,])" + r"[\s,]*".join(map(re.escape, n)) + r"(?![\d]|[.,]\d)", text)):
            return "picture" if usable else "no_text"
    return "text"


def axis_ticks(words: list) -> set[str]:
    """Figures that form an evenly stepped scale along one line. words: (x0, y0, x1, y1, text, ...) of the page."""
    nums = []
    for w in words:
        t = w[4].strip().strip("₹$%()")
        if re.fullmatch(r"-?\d[\d,]*(?:\.\d+)?", t):
            nums.append((w, float(t.replace(",", "")), re.sub(r"[,\-]", "", t)))
    out: set[str] = set()
    for across, along in ((lambda w: w[2], 1), (lambda w: w[0], 1), (lambda w: (w[0] + w[2]) / 2, 1), (lambda w: w[3], 0)):
        lines: dict[int, list] = {}
        for n in nums:
            lines.setdefault(round(across(n[0]) / 2), []).append(n)
        for key in lines:
            row = sorted(lines[key] + lines.get(key + 1, []), key=lambda n: n[0][along])
            i = 0
            while i + 3 < len(row):  # at least four values with one step, evenly placed on the page
                step, gap = row[i + 1][1] - row[i][1], row[i + 1][0][along] - row[i][0][along]
                j = i + 1
                while j + 1 < len(row) and step and abs(row[j + 1][1] - row[j][1] - step) < 1e-6 * max(1, abs(step)) and \
                        abs(row[j + 1][0][along] - row[j][0][along] - gap) <= 0.12 * abs(gap) + 1:
                    j += 1
                if j - i >= 3 and gap:
                    out |= {n[2] for n in row[i:j + 1]}
                    i = j
                else:
                    i += 1
    return out


def hidden_share(page) -> float:
    """Share of the page's characters that are drawn invisibly, as OCR tools do under a scan."""
    n = hid = 0
    for t in page.get_texttrace():
        k = len(t["chars"])
        n += k
        hid += k if t["type"] == 3 or t["opacity"] == 0 else 0
    return hid / n if n else 0.0


def one_digit_off(a: str, b: str) -> bool:
    return len(a) == len(b) and sum(c.isdigit() for c in a) >= 3 and sum(x != y for x, y in zip(a, b)) == 1 and all(
        x == y or x.isdigit() and y.isdigit() for x, y in zip(a, b))


def _torn(piece: str, whole: set[str], pieces: set[str]) -> bool:
    """True when the reader has a figure made of this piece and the rest, and the rest is on the page as well."""
    return any(b != piece and (b.startswith(piece) and b[len(piece):] in pieces or b.endswith(piece) and b[:-len(piece)] in pieces) for b in whole
               if not re.fullmatch(r"(19|20)\d\d", b))  # 2021 is a year, not a torn 20 and 21


def check(rows: list[list], page) -> dict:
    """rows: the reader's rows of this page (cell 3 = amount, cell 11 = how it was read). page: a PyMuPDF page."""
    have = figures(" ".join(c for r in rows for c in r[1:] if c))
    amounts = set().union(*(figures(r[3] or "") for r in rows), set())
    want = figures(page.get_text())
    ocr = hidden_share(page) > HIDDEN_SHARE
    missing = want - have
    if not ocr:
        missing -= axis_ticks(page.get_text("words"))
        ok = (bool(rows) or not want) and len(missing) <= max(min(MISSING_OK, len(want) // 4), MISSING_SHARE * len(want))
        slips = sorted((a, b) for a in amounts - want for b in missing if one_digit_off(a, b))
        return {"ok": ok and not slips, "ocr_layer": False, "missing": sorted(missing), "doubtful": slips}
    bare = {re.sub(r"\D", "", x).lstrip("0") for x in have}  # OCR drops decimal points
    slips = sorted((a, b) for a in amounts - want for b in missing if one_digit_off(a, b))
    explained = {b for _, b in slips}
    lost = {x for x in missing - explained if len(re.sub(r"\D", "", x)) >= 3 and re.sub(r"\D", "", x).lstrip("0") not in bare}
    pieces = {re.sub(r"\D", "", x) for x in want}  # OCR tears "349,030.62" into "349" and "030.62": both pieces must be there
    whole = {b for b in {re.sub(r"\D", "", x) for x in have} if len(b) > 4}
    lost = {x for x in lost if not _torn(re.sub(r"\D", "", x), whole, pieces)}
    big = [x for x in want if len(re.sub(r"\D", "", x)) >= 3]
    # One-digit figures and torn pieces of longer ones are mostly OCR noise; two-digit figures count, and most must be there.
    small = [x for x in want if len(re.sub(r"\D", "", x)) == 2 and x[0] != "0"]
    read = {re.sub(r"\D", "", x) for x in have}
    gone = [x for x in small if x not in have and not _torn(re.sub(r"\D", "", x), read, pieces)]
    ok = bool(rows) and len(lost) <= max(min(MISSING_OK, len(big) // 4), OCR_MISSING_SHARE * len(big)) and not (
        len(small) >= 3 and len(gone) > len(small) / 2)
    return {"ok": ok, "ocr_layer": True, "missing": sorted(lost), "doubtful": slips}



_NOT_FACT = [
    ("page furniture", r"\b(page|slide|footer|section|chapter|agenda|index|list|serial|sr\.?|item|step)\b.{0,12}\b(no|number|numeral|marker|label)\b|foot ?note (marker|number|ref)|^(page|slide|footnote|s\.? ?no\.?)$"),
    ("axis tick", r"\b(tick|gridline)s?\b|\b[xy][- ]?axis\b|axis (label|scale|value|mark|max|min)"),
    ("contact detail", r"\b(phone|telephone|tel|fax|mobile|contact) ?(no|number|numbers|line)?s?\b\.?$|\bpin ?code\b|postal code|\bzip\b|\bplot no|\baddress(ee)?\b"),
    ("registration or code", r"\b(cin|din|isin|gstin?|llpin)\b|\bpan (no|number|card)\b|(registration|membership|licen[cs]e|certificate|scrip|script|branch|stock|security|symbol|reference|regulation|circular) (code|no|number|id|line)\b|corporate identi"),
    ("picture text", r"\b(logo|wordmark|watermark|brand mark|packaging text|image text|photo text|signage)\b"),
    ("title or date label", r"\b(title|presentation|report|document|cover|heading|label|letter|filing|event|meeting|call) (year|date|period|quarter)\b|year (named|label)|(fiscal|financial) year label|date of (letter|presentation|report)|^(date|year|period|quarter|quarter ended)$"),
]
_NOT_FACT = [(why, re.compile(rx, re.I)) for why, rx in _NOT_FACT]
# "Pin code coverage", "New logo additions" and "Mobile lines" are measures; "Pin code 400055" is not.
_MEASURE = re.compile(r"\b(coverage|covered|served|reach(ed)?|count|additions?|added|new logos?|won|wins|revenue|retention|sold|sales(?! office)|orders?|share"
                      r"|growth|rate|active (logo|mobile|user|subscriber|customer)s?|(mobile|telephone|phone|fixed|stock) lines|per|subscribers?|users?)\b|price index|^tick size$|^call period$", re.I)
_CODED = {"contact detail", "registration or code"}  # only here can the figure itself be a phone number, PIN or code
_BY_NAME_ONLY = {"axis tick", "page furniture", "title or date label"}  # these names carry the measure of their chart or page


def _identifier(amount: str) -> bool:
    """A phone number, PIN or code: six digits or more without a decimal point, or letters and digits in one word."""
    return len(re.sub(r"\D", "", amount)) >= 6 and "." not in amount and "," not in amount or bool(re.search(r"[A-Za-z]\d|\d[A-Za-z]{2}", amount))


def not_a_fact(metric: str | None, amount: str | None) -> str:
    """Why a reader row is no business fact ('' when it is one). Such rows are kept with the reason, never served."""
    if not re.search(r"\d", amount or ""):
        return "no figure"
    name = re.sub(r"\s+", " ", metric or "").strip()
    why = next((why for why, rx in _NOT_FACT if rx.search(name)), "")
    if why and (m := _MEASURE.search(name)) and (why not in _BY_NAME_ONLY or " " in m[0]) and not (
            why in _CODED and _identifier(amount or "") and not (m[0].lower().endswith("lines") and len(re.sub(r"\D", "", amount or "")) < 10)):
        return ""
    return why
