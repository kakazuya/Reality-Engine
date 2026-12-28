"""Deterministic calculation tool behind `deck_ask.py`'s fifth tool, `calculate`.

Read-only over `decks.db` (and optional `basis_match.db` via `connect_ro`). The gate is
strict on scope: it refuses (`comparable: false, refused: true`, no result) on mismatched or
one-sided scope or basis, contradictory slides, invalid readings/math, point-in-time violations,
non-printed/estimated readings, basis/scope/nature/measure-kind/unit/period/company/event-label
contradictions, contradictory note/heading units, or undefined math (non-positive percentage
base, division by zero). It never returns `sure`: every answered comparison has
`max_confidence: "cautious"`, a plain `comparison` sentence naming what is compared, and raw
operand `differences` covering every stored field not in `DIFFERENCE_EXEMPTIONS` (new store
columns appear by default; missing values say "not stored"); merely unconfirmed conditions
still calculate and are listed in `not_proven`. Printed formulas show operands in the result
unit or write the conversion out, and recompute to the printed result.

Ops: delta, pct_change, guidance_vs_actual, guidance_pct_diff, ratio, margin_pct, spread_bps,
rank, subtract_subperiod, quarter_shift, days_ratio, margin_delta. Inputs are `{"fact_id": ...}`
(as emitted by `deck_ask.read_slides`) or manual slide inputs verified against the slide text layer.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, localcontext
from pathlib import Path
import itertools
import re
import sqlite3
import unicodedata
from typing import Any

from reality_engine.db.readonly import connect_ro
from reality_engine.scripts.deck_labels import NOT_PROVEN_REASON, is_summable
from reality_engine.scripts import deck_answer_store as answers
from reality_engine.scripts import deck_ask_store as ask_store
from reality_engine.scripts import deck_reader_check as reader_check
from reality_engine.scripts.deck_second_order import align, measures, page_scope, periods, store, units

_PREC = 28

_OPERATIONAL_HINTS = re.compile(
    r"(?i)\b(?:order\s*book|order\s*intake|order\s*inflow|backlog|pre-?sales|bookings?|booking\s*value|"
    r"collections?|sales\s*volume|volume|tonnes?|mtpa|spindles?|capacity|utilisation|utilization|"
    r"headcount|employees?|attrition|stores?|outlets?|clinics?|beds?|branches?|customers?|subscribers?|"
    r"aum|disbursements?|assets?\s*under\s*management|production|mined\s*metal|refined\s*metal|silver|"
    r"area\s*sold|sqft|sq\.?\s*ft\.?|msf|mw|gw|units?\s*sold|vehicles?|offices?|pieces?)\b"
)

_FINANCIAL_HINTS = re.compile(
    r"(?i)\b(?:revenue|sales|total\s*income|ebitda|ebidta|ebit|pbt|pat|net\s*profit|profit\s*after\s*tax|"
    r"profit\s*before\s*tax|operating\s*profit|gross\s*profit|margin|eps|cash\s*flow|ocf|fcf|"
    r"operating\s*cash|free\s*cash|net\s*debt|total\s*debt|borrowings|net\s*worth|equity|assets|"
    r"capex|interest|depreciation|nii|nim|net\s*interest|gnpa|nnpa|roa|roe|roce|cost\s*to\s*income|"
    r"segment\s*revenue|ads\s*revenue)\b"
)

_ADJUSTED_HINTS = re.compile(
    r"(?i)(?:\b(?:adjusted|adj\.?|pro-?forma|normali[sz]ed|before\s+exceptional|non-?gaap|underlying)\b|"
    r"(?:\b(?:excluding|excl\.?)\s+|\bex(?:-|\s+))"
    r"(?:exceptional|prior\s*period|incentive|esop|other\s+income|"
    r"one-?off|one-?time|non-?recurring|non-?operating|forex|fx|impairment|restructuring|"
    r"acquisition|m&a|gain|loss|items?)\b)"
)

_MEASURE_CONFLICT_GROUPS = [
    ("margin_change", re.compile(r"(?i)\b(?:margin|margins)\s+(?:expansion|improvement|decline|contraction|change|chg|growth)\b")),
    ("ebitda_growth", re.compile(r"(?i)\b(?:ebitda|ebidta)\s+(?:yoy\s+|qoq\s+)?(?:growth|decline|increase|decrease|cagr|change)\b")),
    ("pat_growth", re.compile(r"(?i)\b(?:pat|net\s+profit|profit\s+after\s+tax)\s+(?:yoy\s+|qoq\s+)?(?:growth|decline|increase|decrease|cagr|change)\b")),
    ("revenue_growth", re.compile(r"(?i)\b(?:revenue|revenues|sales|turnover|total\s+income)\s+(?:yoy\s+|qoq\s+)?(?:growth|decline|increase|decrease|cagr|change)\b")),
    ("ebitda_margin", re.compile(r"(?i)\b(?:ebitda|ebidta)\s+margin\b")),
    ("ebit_margin", re.compile(r"(?i)\bebit\s+margin\b")),
    ("pat_margin", re.compile(r"(?i)\b(?:pat|net\s+profit)\s+margin\b")),
    ("gross_margin", re.compile(r"(?i)\bgross\s+(?:profit\s+)?margin\b")),
    ("operating_margin", re.compile(r"(?i)\boperating\s+(?:profit\s+)?margin\b")),
    ("ebitda", re.compile(r"(?i)\b(?:ebitda|ebidta)\b")),
    ("ebit", re.compile(r"(?i)\bebit\b(?!\s*da)")),
    ("pbt", re.compile(r"(?i)\b(?:pbt|profit\s+before\s+tax)\b")),
    ("pat", re.compile(r"(?i)\b(?:pat|profit\s+after\s+tax|net\s+profit)\b"
                       r"|^\s*(?:\(?[ivxl]+[.)]\s*)?(?:net\s+)?profit(?:\s*/\s*\(?loss\)?)?\s+for\s+the\s+(?:period|quarter|year)\s*(?:\(\w{1,4}\)\s*(?:=.*)?)?$")),
    ("gross_profit", re.compile(r"(?i)\bgross\s+profit\b")),
    ("operating_profit", re.compile(r"(?i)\boperating\s+profit\b")),
    ("nii", re.compile(r"(?i)\b(?:nii|net\s+interest\s+income)\b")),
    ("nim", re.compile(r"(?i)\b(?:nim|net\s+interest\s+margin)\b")),
    ("ocf", re.compile(r"(?i)\b(?:ocf|operating\s+cash\s*flow)\b")),
    ("fcf", re.compile(r"(?i)\b(?:fcf|free\s+cash\s*flow)\b")),
    ("net_debt", re.compile(r"(?i)\bnet\s+debt\b")),
    ("total_debt", re.compile(r"(?i)\b(?:total\s+debt|gross\s+debt|borrowings)\b")),
    ("eps", re.compile(r"(?i)\b(?:eps|earnings\s+per\s+share)\b")),
    ("gross_revenue", re.compile(r"(?i)\bgross\s+(?:revenue|revenues|sales|turnover)\b")),
    ("export_revenue", re.compile(r"(?i)\bexport\s+(?:revenue|revenues|sales)\b")),
    ("segment_revenue", re.compile(r"(?i)\bsegment\s+revenue\b")),
    ("interest_income", re.compile(r"(?i)\binterest\s+(?:income|revenue)\b")),
    ("dividend_income", re.compile(r"(?i)\bdividend\s+income\b")),
    ("other_income", re.compile(r"(?i)\bother\s+income\b")),
    ("total_income", re.compile(r"(?i)\btotal\s+income\b")),
    ("revenue_ops", re.compile(
        r"(?i)\b(?:revenue\s+from\s+(?:operations|contracts\s+with\s+customers)|income\s+from\s+operations)\b"
    )),
    ("revenue", re.compile(
        r"(?i)^(?:total\s+|net\s+|consolidated\s+|standalone\s+|reported\s+|continuing\s+|"
        r"operating\s+|annual\s+|gross\s+|adjusted\s+|segment\s+|ads\s+)*"
        r"(?:revenue(?:\s+from\s+operations)?|revenues|sales|turnover|income\s+from\s+operations)"
        r"(?:\s*\([^)]*\))?$"
    )),
]

_MARGIN_NUMERATOR_GROUPS = {"ebitda", "ebit", "pbt", "pat", "gross_profit", "operating_profit", "nii", "ocf", "fcf"}
_MARGIN_DENOMINATOR_GROUPS = {"revenue", "revenue_ops", "total_income", "nii"}
_HEX_RE = re.compile(r"^[0-9a-f]+$")
_PERIOD_DURATION_DAYS = {
    "quarter": (75, 100),
    "half": (165, 195),
    "nine_months": (255, 290),
    "year": (345, 380),
}
_PERIOD_LENGTH_ORDER = {"month": 1, "quarter": 2, "half": 3, "nine_months": 4, "year": 5, "point": 0}
_FLOW_SUBPERIOD_ORDER = {"quarter": 1, "half": 2, "nine_months": 3, "year": 4}
_SHARED_START_PAIRS = {
    ("fy", "9m"): ((75, 105), (255, 290)),
    ("fy", "h1"): ((165, 195), (165, 195)),
    ("fy", "q1"): ((255, 290), (75, 105)),
    ("9m", "h1"): ((75, 105), (165, 195)),
    ("9m", "q1"): ((165, 195), (75, 105)),
    ("h1", "q1"): ((75, 105), (75, 105)),
    ("h2", "q3"): ((75, 105), (75, 105)),
}
_SHARED_END_PAIRS = {
    ("fy", "h2"): ((165, 195), (165, 195)),
    ("fy", "q4"): ((255, 290), (75, 105)),
    ("9m", "q3"): ((165, 195), (75, 105)),
    ("h1", "q2"): ((75, 105), (75, 105)),
    ("h2", "q4"): ((75, 105), (75, 105)),
}
_VALID_SUBPERIOD_PAIRS = set(_SHARED_START_PAIRS) | set(_SHARED_END_PAIRS)
_CY_PART_END_MONTH = {"q1": 3, "q2": 6, "q3": 9, "q4": 12, "h1": 6, "h2": 12, "9m": 9, "fy": 12}
_DASH_TRANS = str.maketrans({c: "-" for c in "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"})
_BAD_QUARTER_RE = re.compile(r"(?i)\bq\s*(?:0|[5-9]|\d{2,})(?=$|\W|fy|cy)")
_BAD_HALF_RE = re.compile(r"(?i)\bh\s*(?:0|[3-9]|\d{2,})(?=$|\W|fy|cy)")
_YR_SUFFIX = r"(20\d{2}|19\d{2}|\d{2})(?:\s*[-/]\s*(20\d{2}|\d{2}))?"
_Q_LABEL_RE = re.compile(rf"(?i)\bq\s*([1-4])\s*(?:[-]?\s*(fy|cy)\s*'?\s*{_YR_SUFFIX})?\b")
_H_LABEL_RE = re.compile(rf"(?i)\bh\s*([12])\s*(?:[-]?\s*(fy|cy)\s*'?\s*{_YR_SUFFIX})?\b")
_9M_LABEL_RE = re.compile(rf"(?i)\b9\s*m\s*(?:[-]?\s*(fy|cy)\s*'?\s*{_YR_SUFFIX})?\b")
_FY_CY_LABEL_RE = re.compile(rf"(?i)\b(fy|cy)\s*'?\s*{_YR_SUFFIX}\b")
_POINT_LABEL_RE = re.compile(r"(?i)\b(?:as\s+(?:of|at|on)|ending\s+balance|point\s*:)\b")

OPS = ("delta", "pct_change", "guidance_vs_actual", "guidance_pct_diff", "ratio", "margin_pct",
       "spread_bps", "rank", "subtract_subperiod", "quarter_shift", "days_ratio", "margin_delta")
_SINGLE_COMPANY_OPS = {"delta", "pct_change", "guidance_vs_actual", "guidance_pct_diff", "margin_pct",
                       "subtract_subperiod", "quarter_shift", "ratio", "days_ratio", "sum"}
_SAME_MEASURE_OPS = {"delta", "pct_change", "guidance_vs_actual", "guidance_pct_diff", "spread_bps",
                     "rank", "subtract_subperiod", "sum"}
_TOPLINE_OPS = {"margin_delta", "delta", "ratio", "rank"}
_ENTITY_BASIS_SUFFIX_RE = re.compile(r"(?i)\s*\(\s*(consolidated|standalone)\s*\)\s*$")
_LEGAL_SPELLINGS = {"ltd": "limited", "pvt": "private", "co": "company", "corp": "corporation"}
_LEGAL_WORDS = frozenset(_LEGAL_SPELLINGS) | frozenset(_LEGAL_SPELLINGS.values())


_MONTHS = ("jan feb mar apr may jun jul aug sep sept oct nov dec january february march april june july august "
           "september october november december").split()
_WHOLE_WORDS = frozenset(
    "the a our total overall consolidated standalone group company entity level basis revenue revenues net "
    "income turnover results financials performance assets liabilities statement profit loss".split()
)
# Words that say nothing about a part of the company: place on the slide, statement and measure words, periods,
# units. Between two companies every other word, number or letter in a heading refuses, so an unknown word can only
# cost an answer, never give a wrong one. Never add a word that can also name a place, product, customer, facility or
# kind of business ("cash", "sales", "top", "block", "card", "data"); give the harmless phrase in _NEUTRAL_PHRASES_RE.
_NEUTRAL_HEADING_WORDS = frozenset((
    "the an of and or in on at to for from by as with vs under below above during first second third fourth "
    "fifth last full half year years yearly annual annually quarter quarters quarterly month months monthly ended end "
    "ending period fy cy mfy hfy ytd ttm ltm nine three six twelve "
    "waterfall table tables row rows column columns col chart charts panel panels graph left right bottom "
    "middle upper lower main side section page slide body title heading "
    "header headline subtitle label labelled callout badge bullet bullets item items list paragraph note notes "
    "footnote footnotes text icon arrow gauge figure figures "
    "consolidated standalone total overall group company statement statements profit loss "
    "flow flows income assets liabilities current particulars financial financials results result "
    "performance highlights highlight key snapshot summary synopsis glance historical position "
    "comparison trend trends reconciliation bridge movement update updates kpi kpis metric metrics ratio ratios "
    "audited unaudited reported actual actuals amount details overview "
    "revenue revenues turnover topline ebitda ebit ebt pbt pat margin margins expense expenses cost costs "
    "before after tax growth leverage liquidity networth roe roce return profitability yoy qoq change "
    "inr rs cr crs crore crores mn mns mln million millions bn billion lakh lakhs "
    "sustained momentum expanding improving improvement healthy strong robust consistent increasing higher "
    "scale printed dash dashed nil mark marked bold footer amounts are defined up down increase decrease "
    "steady ever highest numbers presentation investor investors earnings percentage approximate gr fiscal calculation days kt mt mnt mtpa mw nos"
).split()) | frozenset(_MONTHS)
_NEUTRAL_PHRASES_RE = re.compile(
    r"(?i)\bp\s*(?:&|and)\s*l\b|\bprofit\s*(?:&|and)\s*loss(?:\s+account)?\b|\bbalance sheets?\b|\bcash flows?\b"
    r"|\b(?:shareholders'?\s+)?equity\s*(?:&|and)\s*liabilities\b|\bnon[- ]current\b|\bnet sales\b"
    r"|\b(?:gross|net)\s+(?:profits?|margins?)\b|\bactuals?\s+(?:vs\.?|versus|against|and|&)\s+targets?\b|\boperat(?:ional|ing)\s+(?:and financial\s+|& financial\s+)?(?:performance|highlights|metrics|results|parameters|review|update|snapshot|summary|expenses|profit|margin)\b"
    r"|\bworking capital\b|\bcash conversion cycle(?:\s*\(ccc\))?|\ball businesses\b"
    r"|\btop(?=[ -]+(?:left|right|row|panel|chart|section|middle|centre|center|half|table|line|of (?:the )?(?:page|slide))\b)"
    r"|(?:\b(?:top|bottom|middle)[ -]+)?\b(?:centre|center)\b(?=\s+(?:panel|column|chart|table)\b)"
    r"|\bbars?(?=\s+(?:chart|graph)s?\b)|(?<=, )bars?\b|\b(?:bars?|box)(?=\s*(?:$|[;,)]))|\by-o-y\b|\bq-o-q\b|\(\d/\d\)|\btrack record\b"
    r"|\bkey performance indicators\b|\b(?:kpi )?tile grid\b|\b(?:revenue|kpi) (?:card|tile)s?\b|\b(?:left|right) tile\b|\blarge figure\b"
    r"|\bprinted as (?:[₹$]|rs\.? ?|inr )?[\d,]+(?:\.\d+)? ?(?:cr|crores?|mn|lakhs?)?\b"
    r"|\bline (?:chart|graph|item)s?\b|\bunit(?=\s*(?:from|in|as|not|and scale|/|:))|(?<=[a-z])\(\d\)")
_HEADING_PERIOD_RE = re.compile(
    r"(?i)\bq[1-4]\s*[-'’]\s*(?:20)?\d\d\b|"
    r"\b(?:q[1-4]|[1-4]q|h[12]|[12]h|(?:3|6|9|12)\s?m)?[\s,'-]*(?:fy|cy)[\s'-]*(?:20)?\d\d(?:\s*[-/–]\s*(?:20)?\d\d)?\b"
    r"|\b(?:q[1-4]|[1-4]q|h[12]|[12]h|(?:3|6|9|12)\s?m)\b|\b(?:3|6|9|12)\s+months\b|\b(?:last|over last|past)\s+\d{1,2}\s+(?:quarters|years|months)\b"
    r"|\b(?:[0-3]?\d(?:st|nd|rd|th)?[\s.-]+)?(?:" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")"
    r"(?:[\s.,'’-]+[0-3]?\d(?:st|nd|rd|th)?(?=[\s,]+20\d\d))?[\s.,'’-]*(?:20)?\d\d\b"
    r"|\b20[0-4]\d(?:\s*[-/–]\s*(?:20)?\d\d)?\b|\b(?:page|slide|table|row|column|note|footnote)\s+\d{1,2}\b")
# Between companies of one group, so the row is the group's total. Never "inter-segment": that may be one company's part.
_GROUP_ELIMINATION_RE = re.compile(r"(?i)\bafter elimination of inter[- ]company (?:transactions|sales)(?: volume)?\b")
_GENERIC_PART_WORDS = frozenset(
    "segment segments division divisions vertical verticals subsidiary subsidiaries plant plants hospital hospitals "
    "unit units facility facilities site sites cluster clusters region regions product products project projects brand "
    "brands geography geographies part others other core base domestic international".split())
_PART_HINT_KINDS = frozenset({"segment", "product", "plant", "geography", "subsidiary", "part", "project", "brand"})


_MARGIN_NAME_RE = re.compile(r"(?i)\b(gross|ebitda|ebidta|ebit|operating|pat|net profit|pbt)\s+margin\b")
_MARGIN_MOVE_RE = re.compile(r"(?i)\b(?:growth|change|expansion|improvement|contraction|decline|increase|decrease|yoy|qoq|bps)\b")
_ROW_REF_RE = re.compile(r"(?i)\(\s*(?:\d{1,2}|[ivxl]+|[a-z])(?:\s*[-+=]\s*(?:\d{1,2}|[ivxl]+|[a-z]))+\s*\)")
_SCALE_ON_PAGE_RE = re.compile(r"(?i)\b(?:crores?|crs?|lakhs?|lacs?|millions?|mns?|mn|billions?|bn)\b")


_LINE_NAME_RE = re.compile(r"(?i)(?:(?:gross|total|net|margin|profit|revenue|sales|income|ebitda|from|operations)(?:\s+|$))*")


def _period_length(r: dict) -> str | None:
    """"q", "h", "9m" or "y" from the printed period label, else the stored period type; None when not said."""
    text = str(r.get("period_raw") or r.get("period") or "").lower()
    short = {name for name, rx in (("q", r"(?<![a-z])q[1-4](?!\d)|quarter|\b3m\b|three months"),
                                   ("h", r"(?<![a-z])h[12](?!\d)|\b6m|half[\s-]?year|six months"),
                                   ("9m", r"(?<![a-z\d])9m|nine months")) if re.search(rx, text)}
    if short:
        return short.pop() if len(short) == 1 else None
    if re.search(r"(?<![a-z\d])12m|(?<![a-z])(?:fy|cy)\s*'?\d\d|year ended|full year|(?<![a-z])(?:ltm|ttm)"
                 r"|^\s*20\d\d(?:\s*[-–/]\s*(?:20)?\d\d)?\s*\*?\s*$|\b(?:this|last) (?:financial |fiscal )?year\b", text):
        return "y"
    return {"quarter": "q", "half": "h", "half_year": "h", "nine_months": "9m", "year": "y",
            "annual": "y"}.get(str(r.get("period_type") or "").lower())


_BLOCK_DROP = frozenset("gross margin profit revenue revenues from operations operation operating sales income total "
                        "net ebitda ebit pbit pbt ebt pat mix and of the expenses section bar bars stacked values".split())


def _block_key(region) -> frozenset:
    """A slide block's own words, without the line names, the row, column and period that pick one figure."""
    s = re.sub(r"'[^']*'", " ", str(region or "").lower())
    s = re.sub(r"\b(?:row|column)\b[^,;>]*", " ", s)
    if re.search(r"\b(?:cards?|tiles?)\b", s):  # sibling cards of one strip differ only by where they sit
        s = re.sub(r"\b(?:top|bottom|upper|lower|middle|centre|center|left|right|first|second|third|fourth)\b", " ", s)
    return frozenset(w for w in re.findall(r"[a-z0-9€₹]+", s)
                     if w not in _BLOCK_DROP and not re.fullmatch(r"\d+|q[1-4]|h[12]|9m|fy\d*|cy\d*", w))


def _same_block(a: dict, b: dict) -> bool:
    return (a.get("deck_sha256") == b.get("deck_sha256") and a.get("page") == b.get("page")
            and bool(_block_key(a.get("region"))) and _block_key(a.get("region")) == _block_key(b.get("region")))


def _no_marks(name) -> str:
    """A printed name without footnote marks: "PAT³", "Gross Profit(1)", "EBITDA1", "Revenue*"."""
    s = re.sub(r"[¹²³⁴⁵⁶⁷⁸⁹⁰*†‡#^]|\(\s*\d{1,2}\s*\)", "", str(name or ""))
    return re.sub(r"(?<=[A-Za-z]{3})\d\b", "", s).strip()


# words that never name a part of a business; a country, region, segment, brand or plant always counts, India too
_NOT_AN_ENTITY = frozenset("limited ltd group company consolidated standalone the of and".split())
# an entity or series made only of these names a statement line, not a part of the company
_LINE_LABEL = frozenset("gross net total margin profit loss revenue revenues sales income ebitda ebit pbit pbt ebt pat eps".split())
# a chart series may also be only a column, unit or period label
_SERIES_LABEL = _LINE_LABEL | frozenset(
    "operating operations from actual actuals guidance target targets plan estimate inr rs crore cr mn million lakh bn "
    "usd percent fy q1 q2 q3 q4 h1 h2".split())


_ACROSS_ALL_RE = re.compile(r"(?i),?\s*\bacross all (?:its )?(?:brands|geographies|segments|businesses)(?: (?:and|&) (?:brands|geographies|segments|businesses))?")


def _one_letter_off(name: str, company: str) -> bool:
    """A reader's slip in a long company name ("ShahiBhadra Finance Limited"): same length or one letter added."""
    a, b = (re.sub(r"[^a-z]", "", str(x).lower()) for x in (name, company))
    if len(b) < 16 or abs(len(a) - len(b)) > 1 or a == b:
        return False
    i = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    return a[i + 1:] == b[i + 1:] or a[i + 1:] == b[i:] or a[i:] == b[i + 1:]


def _entity_set(r: dict, aliases=()) -> frozenset:
    """The segment, region or other company a row names; empty for the company as a whole."""
    company, symbol = r.get("company_name"), r.get("symbol")
    own = set(re.findall(r"[a-z0-9]+", " ".join(str(x or "") for x in (company, symbol, *aliases)).lower()))
    # a name is the company itself only when it opens as the company does: "India" or "Energy" alone is a part
    firsts = {w[0] for x in (company, symbol, *aliases) if (w := re.findall(r"[a-z0-9]+", str(x or "").lower()))}
    initials = "".join(w[0] for w in re.findall(r"[A-Za-z]+", str(company or ""))).lower()
    out = set()
    for field, name in (("entity", r.get("entity")), ("series", r.get("series")), ("scope", r.get("scope_name")),
                        ("part", (r.get("unconfirmed_part") or {}).get("part"))):
        text = _ACROSS_ALL_RE.sub(" ", _no_marks(name)).strip(" ,;")
        if company and (len(initials) >= 3 and text.lower() == initials or _one_letter_off(text, company)):
            continue
        words = [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _NOT_AN_ENTITY
                 and not re.fullmatch(r"\d+|fy\d+|cy\d+", w)]
        if words and set(words) <= {"series": _SERIES_LABEL, "entity": _LINE_LABEL}.get(field, frozenset()):
            continue
        first = re.findall(r"[a-z0-9]+", text.lower())[:1]
        if not words or (words != ["india"] and first and first[0] in firsts
                         and ((company and measures.is_issuer_itself(text, company, symbol, list(aliases)))
                              or set(words) <= own)):
            continue
        out.add(" ".join(words))
    return frozenset(out)


def _printed_date(text: str) -> str:
    """"Mar 31, 2026" or "31 March 2026" as 2026-03-31; "" for anything else."""
    m = re.fullmatch(r"(?i)\s*(?:as\s+(?:on|at|of)\s+)?(?:(\d{1,2})\s+([a-z]{3})[a-z]*|([a-z]{3})[a-z]*\.?\s+(\d{1,2})),?\s+(20\d\d)\s*", text)
    if not m:
        return ""
    try:
        return datetime.strptime(f"{m[1] or m[4]} {m[2] or m[3]} {m[5]}", "%d %b %Y").date().isoformat()
    except ValueError:
        return ""


def _stated_period(r: dict) -> tuple | None:
    """(length, end date) printed or stored for this figure; None when not said (the deck's quarter is not used)."""
    text = str(r.get("period_raw") or r.get("period") or "")
    length = _period_length(r)
    end = str(r.get("period_end") or "")[:10] or _meta_end(_parse_period_label_meta(re.sub(r"(?i)(?<=\d)[efp]\b", "", text)))
    end = end or _printed_date(text)
    if length and end:
        return length, end
    if end:
        return None, end
    said = _label_period(r)
    return (length, str(said)) if said and length else None


# --- guidance against result: answered only on positive proof -------------------------------------------------

_TARGET_SAID_RE = re.compile(
    r"(?i)\b(?:guidance|guided?|guides|target\w*|outlook|plan(?:s|ned)?|expect\w*|estimat\w*|projected|projections?|"
    r"aim\w*|ambition\w*|forecast\w*)\b|\(e\)|(?<![a-z])(?:fy|cy)\s*'?(?:20)?\d\de\b|\b20\d\de\b")
_NOT_A_TARGET_RE = re.compile(
    r"(?i)\b(?:actuals?|achieve(?:d|ments?)|current(?:ly)?(?!\s+(?:financial|fiscal)\b|\s+year\b|\s+fy)|historical|reported|delivered|clocked|stood)\b"
    r"|\bbase\b(?!\s+business)|\b(?:against|versus|vs\.?|per)\s+(?:the\s+)?(?:guidance|target)")


def _cell_fields(r: dict) -> list[str]:
    """What is said about this very figure, one field at a time: its name, column, row and qualifiers, without
    the table's title. Fields are never joined: "Current" and "FY25" in two fields do not say "current FY25"."""
    out = [re.sub(r"(?i)[^,:;'\"]*\btable\b", " ", str(r.get(k) or "")) for k in ("evidence_text", "evidence")]
    out += [str(r.get(k) or "") for k in ("metric", "series", "period_raw", "period")]
    for k in ("qualifiers_text", "qualifiers"):
        out += str(r.get(k) or "").split(";")
    return [x for x in out if x.strip()]


def _heading_fields(r: dict) -> list[str]:
    return [str(r[k]) for k in ("region", "_slide_heading", "_heading") if r.get(k)]


def _says(rx: re.Pattern, fields: list[str]) -> bool:
    return any(rx.search(f) for f in fields)


def _ended(r: dict) -> bool | None:
    """Whether the figure's own period had ended when its presentation was filed; None when not known."""
    stated, filed = _stated_period(r), str(r.get("filed_date") or r.get("known_at") or "")[:10]
    if not stated or not filed or not re.match(r"\d{4}-\d\d-\d\d", stated[1]):
        return None
    return stated[1] <= filed


def _proved_guidance(r: dict) -> bool:
    cell = _cell_fields(r)
    if _says(_NOT_A_TARGET_RE, cell):
        return False
    if _says(_TARGET_SAID_RE, cell):
        return True
    ended = _ended(r)
    if ended is False:
        return True
    heading = _heading_fields(r)
    return ended is None and _says(_TARGET_SAID_RE, heading) and not _says(_NOT_A_TARGET_RE, heading)


_RESULT_SAID_RE = re.compile(r"(?i)\b(?:actuals?|achieve(?:d|ments?)|reported|delivered|clocked|stood|results?)\b")
_TILE_RE = re.compile(r"(?i)\btile\b")
_RESULT_TABLE_RE = re.compile(
    r"(?i)\bp\s*&\s*l\b|\bprofit\s*(?:and|&)\s*loss\b|\bincome statement\b|\bbalance sheet\b|\bcash flows?\b"
    r"|\bfinancials?\b|\bhighlights?\b|\bperformance\b|\bchart\b|\btile\b|\bratio analysis\b|\bsnapshot\b")


_EARLIER = (r"(?:(?:PY|LY|PQ|py|ly)\b|(?i:(?:the\s+)?(?:prior|previous|preceding|last|comparable|corresponding)[\s-]+"
            r"(?:financial\s+|fiscal\s+)?(?:year|period|quarter|half|fiscal)\b(?!\s+(?:of|average))|year[\s-]+ago\b))")
# "growth vs PY", "against the same period in the previous year": the figure is compared WITH the earlier one
_COMPARED_RE = re.compile(
    r"(?i:\bvs\.?\s*\(\s*(?:pq|py|ly)\s*\))|(?:(?i:\b(?:vs\.?|v/s|versus|over|against|than|from|compar\w+|(?:pertain|relat)ing\s+to|variance|change|growth|yoy|up|down|increase|decrease)\b|b/\(w\))|[Δ%])"
    r"[^;()]{0,45}?" + _EARLIER + r"(?:[\s,]+(?:of\s+(?:the\s+)?)?" + _EARLIER + r")*")
_EARLIER_RE = re.compile(r"(?<![\w-])" + _EARLIER)
# a label that is nothing but a start or a comparison figure; "before exceptional items" or "return on equity base" is not one
_START_LABEL_RE = re.compile(
    r"(?i)\s*(?:(?:the|at|as|at the)\s+)*(?:(?:prior|previous|last)[\s-]+year\s+|(?:fy|cy)\s*'?\d\d(?:\d\d)?\s+)?"
    r"(?:opening|starting|initial|beginning|start|base|baseline|comparator|comparative|comparable)"
    r"(?:\s+(?:level|balance|value|point|position|figure|stock|number|year|period|quarter|of\s+the\s+(?:year|period|quarter)))?\s*")
_YEAR_SAID_RE = re.compile(r"(?i)(?:fy|cy)\s*['’]?\s*(?:20)?(\d\d)(?:\s*[-–/]\s*(?:20)?(\d\d)(?!\d))?")
_YEAR_LABEL_RE = re.compile(r"(?i)\s*(?:q[1-4]|h[12]|9m)?[\s'’-]*(?:fy|cy)\s*['’]?\s*(?:20)?(\d\d)(?:\s*[-–/]\s*(?:20)?(\d\d))?\s*")


def _qualified_away(r: dict) -> bool:
    """The figure's own label calls it an opening, earlier or compared figure, or is another year than its own."""
    fields = [x for k in ("qualifiers_text", "qualifiers", "series", "evidence_text", "evidence", "metric", "period_raw", "period")
              for x in str(r.get(k) or "").split(";") if x.strip()]
    if any(_EARLIER_RE.search(_COMPARED_RE.sub(" ", x)) for x in fields):
        return True
    said = [x for k in ("qualifiers_text", "qualifiers", "series") for x in str(r.get(k) or "").split(";") if x.strip()]
    # its own year: the one printed as its period, else the financial and calendar year its period ends in
    own = {y[1] or y[0] for k in ("period_raw", "period") for y in _YEAR_SAID_RE.findall(str(r.get(k) or ""))}
    end = str(r.get("period_end") or "")
    if not own and re.match(r"\d{4}-\d\d", end):
        own = {end[2:4], f"{(int(end[2:4]) + (int(end[5:7]) > 3)) % 100:02d}"}
    for x in said:
        year = _YEAR_LABEL_RE.fullmatch(x)
        if _START_LABEL_RE.fullmatch(x) or (year and own and (year[2] or year[1]) not in own):
            return True
    return False


def _proved_result(r: dict, slide_proven: bool) -> bool:
    """An ended period is not enough: the figure's own words say it is a result, or it stands in a table, chart
    or tile of reported results."""
    cell = _cell_fields(r)
    if _ended(r) is not True or _qualified_away(r):
        return False
    # its own qualifier, column or box calling it a target outweighs a result word found elsewhere
    own_place = [str(r.get("series") or ""), str(r.get("region") or ""),
                 *(x for k in ("qualifiers_text", "qualifiers") for x in str(r.get(k) or "").split(";"))]
    if any(_TARGET_SAID_RE.search(x) and not _RESULT_SAID_RE.search(x) for x in own_place) and not slide_proven:
        return False
    if slide_proven or _says(_RESULT_SAID_RE, cell):
        return True
    if _says(_TARGET_SAID_RE, cell):
        return False
    if any(_TILE_RE.search(str(r.get(k) or "")) for k in ("evidence_text", "evidence")):
        return True  # the figure is itself a tile; a box or qualifier calling it a target refused it above
    return any(_RESULT_SAID_RE.search(h) or (_RESULT_TABLE_RE.search(h) and not _TARGET_SAID_RE.search(h))
               for h in _heading_fields(r))


# --- the starting point of a target is not its result ----------------------------------------------------------

_FIRST_NUMBER_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")
_START_QUALIFIER_RE = re.compile(
    r"(?i)\bstarting\s+(?:level|point|value)\b|\bbase\b(?!\s+business)|\bbaseline\b|^\s*from\s*$|\bcurrent level\b")
_MONEY = r"\s*(?:[₹$~]|rs\.?|inr|c\.)?\s*"


def _number_rx(r: dict) -> tuple[str, str] | None:
    """(the figure's first printed number, a pattern for it standing alone)."""
    m = _FIRST_NUMBER_RE.search(str(r.get("amount") or r.get("value_as_printed") or ""))
    if not m:
        return None
    plain = m[0].replace(",", "")
    whole, dot, rest = plain.partition(".")
    return plain, r"(?<![\d.,])" + ",?".join(whole) + (r"\." + rest if dot else "") + r"(?![\d]|[.,]\d)"


def _said_as_start(target: dict, result: dict) -> bool:
    """The slide puts the second figure in the target's own sentence as the place the target starts from."""
    if any(_START_QUALIFIER_RE.search(f) for f in _cell_fields(result)):
        return True
    a, b = _number_rx(target), _number_rx(result)
    if not a or not b or a[0] == b[0]:
        return False
    t, x = a[1], b[1]
    gap = r"[^\d;]{0,20}?"
    pats = [rf"\bfrom\b{gap}{x}[^;]{{0,60}}?\bto\b{gap}{t}",
            rf"\bto\b{gap}{t}[^;]{{0,40}}?\bfrom\b{gap}{x}",
            rf"{x}\s*(?:%|[a-z]{{1,6}})?\s*(?:\bto\b|→|->){_MONEY}{t}"]
    with_target = [rf"\b(?:base(?:line)? of|currently(?:\s+(?:at|stands at))?|current level of){_MONEY}{x}",
                   rf"\b(?:vs\.?|versus|against|compared (?:to|with)|up from){_MONEY}{x}\s*[^\d;]{{0,8}}?(?:fy|cy)\s*'?\d"]
    texts = [str(r.get(k) or "") for r in (target, result) for k in ("_page_text", "evidence_text", "evidence")]
    for text in texts:
        for sentence in re.split(r"(?<=[.!?;])\s+(?=[A-Z•])|[•▪●◦]|\n\s*\n", text):
            sentence = " ".join(sentence.split())
            if any(re.search(p, sentence, re.I) for p in pats):
                return True
            if re.search(t, sentence) and any(re.search(p, sentence, re.I) for p in with_target):
                return True
    return False


_SHORT_UNITS = {"cr": "crore", "crs": "crore", "crores": "crore", "mn": "million", "bn": "billion",
                "percent": "%", "percentage": "%"}


def _unit_word(r: dict) -> str:
    text = str(r.get("unit") or r.get("unit_raw") or "")
    if "%" in text or "%" in str(r.get("amount") or r.get("value_as_printed") or ""):
        return "%"
    word = re.sub(r"[^a-z]", "", text.lower())
    return _SHORT_UNITS.get(word, word)


def _same_printed(a: str, b: str) -> bool:
    """4,220.8 and 4,221 are one figure printed to two precisions."""
    x, y = Decimal(a), Decimal(b)
    coarse = min((x, y), key=lambda d: -d.as_tuple().exponent)
    return x.quantize(coarse, rounding=ROUND_HALF_UP) == y.quantize(coarse, rounding=ROUND_HALF_UP)


def _other_result_on_slide(con, target: dict, result: dict, aliases) -> int | None:
    """Another figure on the target's slide that says it is the result for the target's period, with another value."""
    mine, period = _number_rx(result), _stated_period(target)
    if con is None or not mine or not period or _says(_RESULT_SAID_RE, _cell_fields(result)):
        return None
    try:
        cur = con.execute(
            "SELECT f.id AS fact_id, f.metric, f.amount, f.unit, f.period, f.entity, f.series, f.region, f.qualifiers, "
            "f.evidence FROM fact f JOIN deck d ON d.id=f.deck_id WHERE LOWER(d.sha256)=? AND f.page=? "
            "AND f.not_a_fact IS NULL", (str(target["deck_sha256"]).lower(), int(target["page"])))
        names = [c[0] for c in cur.description]
        rows = [dict(zip(names, row)) for row in cur.fetchall()]
    except (sqlite3.Error, KeyError, TypeError, ValueError):
        return None
    for o in rows:
        o = {**{k: result.get(k) for k in ("company_name", "symbol", "filed_date", "known_at")}, **o}
        value, when = _number_rx(o), _stated_period(o)
        if (value and _unit_word(o) == _unit_word(result) and not _same_printed(value[0], mine[0]) and when and when[1] == period[1]
                and _measure_words(o) == _measure_words(result)
                and _entity_set(o, aliases) == _entity_set(result, aliases)
                and not _says(_TARGET_SAID_RE, _cell_fields(o))
                and _says(_RESULT_SAID_RE, _cell_fields(o) + _heading_fields(o))):
            return o["fact_id"]
    return None


_MEASURE_NOISE = frozenset(
    "target targets guidance guided actual actuals revised expected estimate estimated projected projection outlook "
    "plan planned aim ambition forecast achieved achievement reported current the of for in by to from on e "
    "total overall consolidated operation operations annual".split())


_COUNTED_RE = re.compile(r"(?i)\b(stores?|doors?|outlets?|beds?|branches|branch|coaches|coach|centres?|centers?|clinics?|rooms?|labs?|hospitals?|offices?)\b")
# words of a metric that do not narrow what is counted; "franchise", "production" or "retail" do
_COUNT_FILLER = frozenset("target targets targeted total count number no of the reached reach crossed milestone network expansion footprint by exit".split())
_ADDED_RE = re.compile(r"(?i)\b(?:new|net|add\w*|open\w*|clos\w*|incremental)\b|\+")


def _same_counted(target: dict, result: dict) -> str | None:
    """The one noun both a target and its result count, when their units are empty or generic.

    The noun is named by either figure's metric or unit and stands in both figures' slide words; neither figure
    is money, one is not an addition against a total, and the two sizes are of one order."""
    stems, values = set(), []
    for r in (target, result):
        own = f"{r.get('metric') or ''} {r.get('unit_raw') or ''}"
        stems |= {(_custom_unit_stem(m.lower()) or (None, None))[1] for m in _COUNTED_RE.findall(own)}
        value = units.parse_decimal(r.get("amount_raw"))
        if str(r.get("currency_raw") or "").strip() or _FINANCIAL_HINTS.search(str(r.get("metric") or "")) or value is None \
                or value != value.to_integral_value() or "%" in str(r.get("amount_raw")) or value <= 0:
            return None
        values.append(value)
    stems.discard(None)
    if len(stems) != 1 or max(values) > 2 * min(values) \
            or bool(_ADDED_RE.search(str(target.get("metric") or ""))) != bool(_ADDED_RE.search(str(result.get("metric") or ""))):
        return None
    stem = next(iter(stems))
    for r in (target, result):
        rest = _COUNTED_RE.sub(" ", str(r.get("metric") or "").lower())
        if set(re.findall(r"[a-z]+", rest)) - _COUNT_FILLER:
            return None
        unit = str(r.get("unit_raw") or "").strip().lower()
        said = " ".join(str(r.get(k) or "") for k in ("metric", "unit_raw", "_slide_heading", "_page_text"))
        if unit not in ("", "count", "nos", "no.", "number") and (_custom_unit_stem(unit) or (None, None))[1] != stem:
            return None
        if not any((_custom_unit_stem(m.lower()) or (None, None))[1] == stem for m in _COUNTED_RE.findall(said)):
            return None
    return stem


def _met_milestone(target: dict, result: dict) -> bool:
    """One slide says a milestone was crossed and gives the count that crossed it."""
    text = " ".join(str(target.get("_page_text") or "").split())
    return (bool(target.get("_count_noun"))
            and (target.get("deck_sha256"), target.get("page")) == (result.get("deck_sha256"), result.get("page"))
            and bool(re.search(r"(?i)milestone|crossed", str(target.get("metric") or "")))
            and bool(re.search(r"(?i)\b(?:met|crossed|crossing|achieved|surpass\w+)\b[^.]{0,120}?\b(?:milestone|guidance|target)\b", text))
            and bool(re.search(r"(?i)\btotal\b", str(result.get("metric") or ""))) and _ended(result) is True)


def _measure_words(r: dict) -> frozenset:
    if r.get("_count_noun"):
        return frozenset({r["_count_noun"]})
    words = re.findall(r"[a-z0-9]+", _no_marks(r.get("metric")).lower())
    own = str(r.get("symbol") or "").lower()
    found = frozenset(w.rstrip("s") if len(w) > 3 else w for w in words
                      if w not in _MEASURE_NOISE and w != own and not re.fullmatch(r"\d+|q[1-4]|h[12]|9m|fy\d*|cy\d*", w))
    return frozenset({"pat"}) if found in ({"net", "profit"}, {"profit", "after", "tax"}) else found


_STOCK_LINE_RE = re.compile(r"(?i)\border\s*(?:book|backlog)\b")


def _guidance_proof(resolved: list[dict], slide_proven: bool, progress: bool, aliases, con=None) -> list[str]:
    target, result = resolved[0], resolved[1]
    out = []
    if con is not None:
        for r in (target, result):
            if "_page_text" not in r:
                _page_meta(con, r)
    if _said_as_start(target, result):
        out.append("second_operand_is_the_starting_value_of_the_target_not_its_result")
    other = _other_result_on_slide(con, target, result, aliases)
    if other is not None:
        out.append(f"slide_gives_another_result_for_the_target_period:fact_id:{other}")
    if not _proved_guidance(target):
        out.append("first_operand_not_proved_to_be_guidance")
    met = _met_milestone(target, result)
    if not met and not _proved_result(result, slide_proven):
        out.append("second_operand_not_proved_to_be_a_result_of_an_ended_period")
    if _measure_words(target) != _measure_words(result):
        out.append("guidance_and_result_not_proved_the_same_measure")
    if _entity_set(target, aliases) != _entity_set(result, aliases):
        out.append("guidance_and_result_name_different_entities")
    a, b = _stated_period(target), _stated_period(result)
    if met:
        pass
    elif not a or not b:
        out.append("guidance_and_result_periods_not_both_said")
    elif (a != b and a[1] == b[1] and None in (a[0], b[0])
          and all(_STOCK_LINE_RE.search(str(r.get("metric") or ""))
                  or _balance_on_date(r.get("metric"), str(r.get("period_type") or "")) for r in (target, result))):
        pass  # a balance targeted "for FY26" is the balance on the last day of FY26
    elif a != b and not (progress and a[1][:4].isdigit() and b[1] < a[1]):
        out.append("guidance_and_result_periods_differ")
    return out


# --- margins: answered only when the two figures are proved to belong together ----------------------------------

def _basis_of(con, r: dict) -> str:
    """The row's consolidated or standalone basis, printed on it or on the same deck's matching statement line."""
    said = str(r.get("basis") or r.get("basis_value") or "").lower()
    if said in ("consolidated", "standalone"):
        return said
    line, amount = _money_line(r.get("metric")), units.parse_decimal(r.get("amount_raw"))
    period = _printed_period(r.get("period_raw") or r.get("period"))
    if not line or amount is None or not period:
        return ""
    try:
        rows = con.execute(
            "SELECT f.metric, f.amount, f.period, f.basis_value FROM fact f JOIN deck d ON d.id=f.deck_id "
            "WHERE LOWER(d.sha256)=? AND f.basis_value IS NOT NULL", (str(r.get("deck_sha256") or "").lower(),)).fetchall()
    except sqlite3.OperationalError:
        return ""
    found = {str(b).lower() for m, a, p, b in rows
             if _money_line(m) == line and units.parse_decimal(a) == amount and _printed_period(p) == period}
    return found.pop() if len(found) == 1 and found <= {"consolidated", "standalone"} else ""


def _margin_printed(con, num: dict, pct: Decimal, aliases) -> bool:
    """The deck stores this very percentage as a margin of the numerator's measure, period and entity."""
    try:
        rows = con.execute(
            "SELECT f.metric, f.amount, f.period, f.entity, f.series FROM fact f JOIN deck d ON d.id=f.deck_id "
            "WHERE LOWER(d.sha256)=? AND instr(f.amount, '%') > 0",
            (str(num.get("deck_sha256") or "").lower(),)).fetchall()
    except sqlite3.OperationalError:
        return False
    words = _measure_words(num)
    for metric, amount, period, entity, series in rows:
        other = {**num, "metric": metric, "entity": entity, "series": series, "scope_name": None, "unconfirmed_part": None}
        value = units.parse_decimal(str(amount).replace("%", ""))
        if (value is not None and round(abs(value), 1) == round(abs(pct), 1) and words <= _measure_words(other)
                and "margin" in str(metric).lower()
                and _printed_period(period) == _printed_period(num.get("period_raw") or num.get("period"))
                and _entity_set(other, aliases) == _entity_set(num, aliases)):
            return True
    return False


def _margin_proof(con, num: dict, den: dict, ratio: Decimal | None, aliases) -> list[str]:
    out = []
    block = _same_block(num, den)
    if _entity_set(num, aliases) != _entity_set(den, aliases):
        out.append("margin_operands_name_different_entities")
    a, b = _stated_period(num), _stated_period(den)
    if a != b or (a is None and not block):
        out.append("margin_operands_not_proved_the_same_period")
    bases = {_basis_of(con, num), _basis_of(con, den)}
    if not block and (len(bases) != 1 or bases == {""}):
        out.append("margin_operands_not_proved_the_same_statement_or_basis")
    elif {"consolidated", "standalone"} <= bases:
        out.append("margin_operands_not_proved_the_same_statement_or_basis")
    if ratio is not None and abs(ratio) > 1 and not _margin_printed(con, num, ratio * 100, aliases):
        out.append(f"margin_above_100_percent_not_printed_for_this_line:{ratio * 100:.1f}")
    return out


_BEFORE_EXCEPTIONAL_RE = re.compile(r"(?i)\b(?:before|excl\w*|pre|ex)\b[\s.-]*(?:the\s+)?except")
_PROFIT_NUMERATOR_RE = re.compile(r"(?i)profit|margin|ebit|ebidta|\bpat\b|\bpbt\b|earnings|\bloss")


def _method_gates(con, op: str, resolved: list[dict], normed: list[dict], *, progress: bool = False,
                  slide_proven: bool = False, aliases=(), unknown_ok: bool = False) -> list[str]:
    """What the pair must prove, or must not be, whatever else matches."""
    out: list[str] = []
    text = [" ".join(str(r.get(k) or "") for k in ("metric", "qualifiers")) for r in resolved]
    if op in ("guidance_vs_actual", "guidance_pct_diff"):
        out.extend(_guidance_proof(resolved, slide_proven, progress, aliases, con))
    if op in ("delta", "pct_change"):
        lengths = [_period_length(r) for r in resolved]
        contrast = op == "delta" and all("margin" in str(r.get("metric") or "").lower()
                                         and "growth" not in str(r.get("metric") or "").lower()
                                         and str(r.get("amount_raw") or "").rstrip(" *").endswith("%") for r in resolved)
        if None not in lengths and len(set(lengths)) > 1 and not contrast \
                and not all(_BALANCE_STOCK_RE.search(str(r.get("metric") or ""))
                            or re.search(r"(?i)balance\s*sheet", str(r.get("region") or "")) for r in resolved):
            out.append(f"different_period_lengths:{lengths}")
        if len({bool(_BEFORE_EXCEPTIONAL_RE.search(t)) for t in text}) > 1 and not (
                op == "delta" and _same_block(resolved[0], resolved[1])
                and _stated_period(resolved[0]) == _stated_period(resolved[1]) is not None):
            out.append("profit_before_exceptional_items_against_after")
        if len({any(re.search(r"(?i)combined|merged|pro[\s-]?forma", str(r.get(k) or ""))
                    for k in ("entity", "series", "scope_name")) for r in resolved}) > 1:
            out.append("component_against_a_combined_entity")
    if op in ("ratio", "days_ratio"):
        n, d = resolved[0], resolved[1]
        bases = [_basis_of(con, x) for x in (n, d)]
        if bases.count("standalone") == 1 and not _same_block(n, d) and not (unknown_ok and "consolidated" not in bases):
            out.append("standalone_figure_against_one_not_stated_standalone")
        rate = [bool(re.search(r"(?i)/|\bper\b", str(x.get("unit_raw") or ""))
                     and re.search(r"(?i)rs|inr|usd|₹|\$", f"{x.get('unit_raw')} {x.get('currency_raw') or ''}"))
                for x in (n, d)]
        other = normed[1 if rate[0] else 0]
        if sum(rate) == 1 and not other.get("currency") and other.get("dimension") != "percent_ratio":
            out.append("price_per_unit_against_a_quantity_only_multiplies")
    if op in ("margin_pct", "margin_delta"):
        for ni, di in ((0, 1), (2, 3))[:len(resolved) // 2]:
            den = normed[di]["value"]
            out.extend(c for c in _margin_proof(con, resolved[ni], resolved[di],
                                                normed[ni]["value"] / den if den else None, aliases) if c not in out)
    return out


def _margin_as_amount(metric, amount, unit, currency) -> str | None:
    """"Gross Margin 5,290" printed with a money unit is the profit amount: the family follows the printed unit."""
    m = _MARGIN_NAME_RE.search(str(metric or ""))
    if not m or _MARGIN_MOVE_RE.search(str(metric)) or "%" in str(amount or "") + str(unit or ""):
        return None
    if not (str(currency or "").strip() or _SCALE_ON_PAGE_RE.search(str(unit or ""))):
        return None
    name = m.group(1)
    new = name if name.lower() in ("ebitda", "ebidta", "ebit", "pat", "pbt", "net profit") else f"{name} profit"
    return str(metric)[:m.start()] + new + str(metric)[m.end():]


def _printed_twice(con, fid: int) -> bool:
    """The same page prints this measure for the same period with another amount: one of the two columns is misread."""
    return bool(con.execute(
        "SELECT 1 FROM fact a JOIN fact b ON b.deck_id=a.deck_id AND b.page=a.page AND b.metric=a.metric "
        "AND b.period IS a.period AND b.unit IS a.unit AND b.currency IS a.currency AND b.entity IS a.entity AND b.series IS a.series AND b.basis_value IS a.basis_value "
        "AND REPLACE(b.amount,',','')<>REPLACE(a.amount,',','') AND b.not_a_fact IS NULL AND b.doubt IS NULL "
        "WHERE a.id=?", (fid,)).fetchone())


def _margin_beside_vs(con, metric, amount, sha, page) -> bool:
    """"14.27% PRS EBIT margin vs 8.27% / 3.02%": the figures after "vs" are margins of earlier periods, not changes."""
    amt = str(amount or "").strip()
    if not _MARGIN_NAME_RE.search(str(metric or "")) or _MARGIN_MOVE_RE.search(str(metric)) or not amt.endswith("%"):
        return False
    row = con.execute("SELECT p.text FROM page p JOIN deck d ON d.id=p.deck_id WHERE LOWER(d.sha256)=? AND p.page=?",
                      (sha, page)).fetchone()
    text = " ".join(str(ask_store.decode(row[0]) if row and row[0] else "").split())
    return bool(re.search(r"(?i)\bmargin\s+vs\.?\s+(?:\d+(?:\.\d+)?\s*%\s*/\s*)*" + re.escape(amt), text))


def _calendar_quarter(con, r: dict, stored: dict) -> tuple[str, str] | None:
    """(start, end) of a column headed "Q2 2026" when the same deck writes "Q2 CY2026" style and never "Q2 FY..".

    The months must also be the store's own hint and have ended before the filing."""
    if (str(r.get("period_status") or "").lower() != "unsettled"
            or str(r.get("period_reason") or "").lower() != "year without fy or cy"
            or str(r.get("period_source") or "").lower() == "deck_default"):
        return None
    m = re.fullmatch(r"(?i)\s*q([1-4])[\s'-]*(20\d\d)\s*", str(r.get("period") or ""))
    if not m:
        return None
    q, year = int(m.group(1)), int(m.group(2))
    start = f"{year}-{3 * q - 2:02d}-01"
    end = f"{year}-{3 * q:02d}-{30 if q in (2, 3) else 31}"
    if (stored.get("hint_period_type") != "quarter" or stored.get("hint_period_start") != start
            or stored.get("hint_period_end") != end or end >= str(r.get("known_at") or "")[:10]):
        return None
    text = " ".join(str(ask_store.decode(t) or "") for t, in con.execute(
        "SELECT p.text FROM page p JOIN deck d ON d.id=p.deck_id WHERE LOWER(d.sha256)=?", (str(r["sha256"]).lower(),)) if t)
    if re.search(r"(?i)\bq[1-4][\s'’-]*f\.?y", text) or not re.search(rf"(?i)\bq{q}[\s'’-]*cy[\s'’-]*(?:20)?{year % 100:02d}\b", text):
        return None
    return start, end


def _largest_of_its_row(con, r: dict) -> bool:
    """No row of this deck with the same measure and end date prints a larger count: it is not one brand's share."""
    mine = units.parse_decimal(r.get("amount_raw"))
    rows = con.execute(
        "SELECT f.amount FROM fact f JOIN deck d ON d.id=f.deck_id WHERE LOWER(d.sha256)=? AND f.metric=? AND f.period_end=?",
        (str(r.get("deck_sha256") or "").lower(), r.get("metric"), r.get("period_end"))).fetchall()
    return mine is not None and all((units.parse_decimal(a) or 0) <= mine for a, in rows)


def _money_line(metric) -> str | None:
    text = str(metric or "")
    if re.search(r"(?i)\b(?:margin|eps|per share|growth|change|ratio)\b|%", text):
        return None
    name = next((n for n, rx in _PROFIT_NAMES if n != "eps" and rx.search(text)), None)
    if name:
        return name
    return "revenue" if re.search(r"(?i)\b(?:revenues?|sales)\b", text) else None


def _unit_from_same_table(con, fid: int) -> tuple[str, str] | None:
    """(unit, currency) for a table printed without a unit, proven by its own figures elsewhere in the deck.

    Two or more different lines of the table (same amount, period and line name) are printed on other pages with one
    and the same money unit, none with another, and the table's own page names no scale."""
    me = con.execute("SELECT deck_id, page, region, metric, unit, currency, scale FROM fact WHERE id=?", (fid,)).fetchone()
    if not me or any(str(x or "").strip() for x in me[4:]) or not str(me[2] or "").strip() or not _money_line(me[3]):
        return None
    deck_id, page, region = me[:3]
    text = con.execute("SELECT text FROM page WHERE deck_id=? AND page=?", (deck_id, page)).fetchone()
    if not text or _SCALE_ON_PAGE_RE.search(str(ask_store.decode(text[0]) or "")):
        return None
    table = con.execute("SELECT metric, amount, period, unit, currency, scale FROM fact WHERE deck_id=? AND page=? AND region=?",
                        (deck_id, page, region)).fetchall()
    table = [row for row in table if _money_line(row[0]) and "%" not in str(row[1] or "")]  # not the growth columns
    if any(str(x or "").strip() for row in table for x in row[3:]):
        return None
    wanted = {(_money_line(m), str(a or "").replace(",", ""), _printed_period(p)) for m, a, p, *_ in table
              if _money_line(m) and _printed_period(p)}
    lines, seen = set(), {}
    for metric, amount, period, unit, currency in con.execute(
            "SELECT metric, amount, period, COALESCE(unit, scale), currency FROM fact WHERE deck_id=? AND page<>? "
            "AND not_a_fact IS NULL AND doubt IS NULL", (deck_id, page)):
        key = (_money_line(metric), str(amount or "").replace(",", ""), _printed_period(period))
        if key not in wanted or not str(unit or "").strip():
            continue
        value = _plain_value("1", unit, currency)
        if not value or value[2] != "money":
            return None
        lines.add(key[0])
        seen[value[0]] = (str(unit), str(currency or ""))
    lines.discard(_money_line(me[3]))  # two OTHER lines must prove it
    return next(iter(seen.values())) if len(lines) >= 2 and len(seen) == 1 else None


def _camel_initials(company) -> str:
    """"GSK" of "GlaxoSmithKline ...": the capitals of a first word of three or more joined words, else ""."""
    words = re.findall(r"[A-Za-z]+", str(company or ""))
    caps = re.findall(r"[A-Z](?=[a-z])", words[0]) if words else []
    return "".join(caps) if len(caps) >= 3 else ""


def _issuer_forms(company, symbol, aliases) -> list[str]:
    """Whole spellings of the issuer, longest first: never its single words ("Chemicals" may be a segment)."""
    forms = {str(x).strip() for x in (company, symbol, *aliases) if x}
    forms |= {measures._entity_stem(x) for x in (company, *aliases) if x}
    initials = "".join(w[0] for w in re.findall(r"[A-Za-z]\w*", str(company or "")))
    if len(initials) >= 3:  # "AEL: Consolidated ..." of Adani Enterprises Limited; two letters may be anything
        forms.add(initials.upper())
    forms.add(_camel_initials(company))
    return sorted((x for x in forms if len(x) > 1), key=len, reverse=True)


def _unknown_heading_words(text, phrases=()) -> list[str]:
    """Words, numbers and letters of a heading that are not known to be neutral."""
    text = str(text or "").replace("\u2019", "'")
    for phrase in phrases:
        text = re.sub(r"(?i)(?<!\w)" + r"\W+".join(map(re.escape, re.findall(r"\w+", phrase))) + r"(?!\w)", " , ", text)
    for rx in (_GROUP_ELIMINATION_RE, _HEADING_PERIOD_RE, _NEUTRAL_PHRASES_RE):
        text = rx.sub(" , ", text)
    return [w for w in re.findall(r"\w+", text.lower()) if w not in _NEUTRAL_HEADING_WORDS]


_EX_OTHER_INCOME_RE = re.compile(r"(?i)\(?\s*\b(?:excluding|excl\.?|ex)\s+other\s+income\b\s*\)?")
_INCLUDING_NAME_RE = re.compile(r"\b(?:[Ii]ncl\.?|[Ii]ncluding)\s+(?!(?i:other|exceptional|one|tax|discontinued|forex|fx)\b)[A-Z][A-Za-z]+")


def _harmless_words(r: dict, text: str) -> tuple[str, list[str]]:
    """`text` without words that keep the row the whole company's, and those words.

    Revenue "excluding other income" is revenue from operations; a consolidated figure "incl. <Name>" is the
    group with that business in it, never a part of it."""
    said: list[str] = []
    rules = []
    if re.search(r"(?i)\b(?:revenue|sales|turnover)\b", str(r.get("metric") or "")):
        rules.append(_EX_OTHER_INCOME_RE)
    if str(r.get("basis") or r.get("basis_value") or "").lower() == "consolidated":
        rules.append(_INCLUDING_NAME_RE)
    for rx in rules:
        said += [m.group(0).strip("() ") for m in rx.finditer(text)]
        text = rx.sub(" , ", text)
    if str(r.get("metric") or "").strip():  # "Revenue card": the box of this figure
        text = re.sub(r"(?i)(?<!\w)" + re.escape(str(r["metric"]).strip()) + r"\s+(?:card|tile)\b", " , ", text)
    return text, said


def _where(r: dict) -> str:
    return f"{r.get('company_name') or r.get('symbol')}, slide {r.get('page')}"


def _period_not_contradicted(resolved: list[dict]) -> list[str] | None:
    """Plain lines when two companies' periods are not proven but nothing says they differ, else None.

    Each figure needs an end date from its own dates, its printed label or the slide-level reading, or both
    need the same printed label; any two ends, starts, lengths or labels that differ are a contradiction."""
    ends, lengths, labels, starts, lines = [], [], [], [], []
    for r in resolved:
        stored = r.get("_stored") or {}
        if len(set(_YEAR_SAID_RE.findall(str(r.get("period_raw") or "")))) > 1:
            return None  # "9M FY25 vs 9M FY24", "FY25 to FY26": two periods on one figure
        label = _label_period(r)
        printed = _meta_end(r.get("_period_meta") or {})
        hint = str(stored.get("hint_period_end") or "")[:10] or None
        own = str(r.get("period_end") or "")[:10] or None
        said = [x for x in (own, printed, hint) if x]
        if len(set(said)) > 1:
            return None
        ends.append(said[0] if said else None)
        labels.append(label)
        kind = {"q1": "quarter", "q2": "quarter", "q3": "quarter", "q4": "quarter", "h1": "half", "h2": "half",
                "9m": "nine_months", "fy": "year"}.get(str((label or ("",))[0]).lower())
        lengths += [x for x in (r.get("period_type"), kind, stored.get("hint_period_type") if not own else None) if x]
        starts.append(str(r.get("period_start") or "")[:10] or None)
        if not _dates_known(r):
            shown = str(r.get("period_raw") or "").strip()
            lines.append(f"{_where(r)}: the period's dates are not confirmed; " + (
                f"it prints '{shown}'" if shown else f"no period is printed on the figure; the slide reading gives the period ending {hint}"))
    if (len(set(lengths)) > 1 or len({x for x in labels if x}) > 1 or len({x for x in starts if x}) > 1
            or len({x for x in ends if x}) > 1 or not (all(ends) or all(labels))):
        return None
    return lines


def _other_amount_in_deck(con, r: dict) -> int | None:
    """Another page of the same deck printing this measure for this period with a clearly different amount or rate.

    For a row that does not say it is the whole company: the other figure may be the company's and this one a
    subsidiary's or segment's table that carries no name (or the reverse). A margin is also doubted through its
    page: when the revenue or profit printed beside it for the same period is not the one other pages print. And any
    row whose page prints a revenue or profit, of any period, that is far below another page's stands on a part's page:
    the largest one is the company's."""
    seen = r.get("_stored") or {}
    mine = _plain_value(str(r.get("amount_raw") or "").rstrip("% "), r.get("unit_raw") or r.get("currency_raw"), r.get("currency_raw"))
    period = _printed_period(seen.get("period"))
    if mine is None or not period or not mine[0]:
        return None
    rate = mine[2] != "money"
    if rate and mine[2] != "percent_ratio":
        return None

    def name(metric) -> str:  # "EBITDA Margin (%)" = "EBITDA margin"
        return re.sub(r"[^a-z]+", "", str(metric or "").lower().replace("percent", ""))

    here, elsewhere = [], []
    for fid, page, metric, amount, unit, scale, currency, when, series in con.execute(
            "SELECT f.id, f.page, f.metric, f.amount, f.unit, f.scale, f.currency, f.period, f.series FROM fact f "
            "JOIN deck d ON d.id=f.deck_id WHERE LOWER(d.sha256)=? AND f.not_a_fact IS NULL AND f.doubt IS NULL",
            (str(r.get("deck_sha256") or "").lower(),)):
        # a bar stacked by segment is a part's figure, not another total
        his_period = _printed_period(when)
        if not his_period or series and store.norm_label(series) != store.norm_label(metric):
            continue
        his = _plain_value(str(amount or "").rstrip("% "), unit or scale, currency or (r.get("currency_raw") if not rate else None))
        if his is not None and his[0]:
            (here if page == r.get("page") else elsewhere).append((int(fid), name(metric), his, his_period))

    def differs(a, b) -> bool:
        return a[2] == b[2] and abs(a[0] - b[0]) > Decimal("0.05") * abs(a[0])

    own = name(r.get("metric"))
    for fid, metric, his, when in elsewhere:
        if metric == own and when == period and differs(mine, his):
            return fid
    for _, metric, beside, when in here:
        if beside[2] != "money" or metric not in _HEADLINE_NAMES:
            continue
        for fid, other, his, his_when in elsewhere:
            if his[2] != "money" or his_when != when:
                continue
            if rate and when == period and other == metric and differs(beside, his):
                return fid
            if _HEADLINE_NAMES.get(other) == _HEADLINE_NAMES[metric] and his[0] > Decimal("1.5") * abs(beside[0]):
                return fid
    return None


_HEADLINE_NAMES = {n: family for family, names in {
    "topline": "revenue revenues totalrevenue totalrevenues revenuefromoperations revenuefromoperation totalincome sales netsales "
               "grosssales netrevenue grossrevenue operatingrevenue operatingrevenues consolidatedrevenue turnover",
    "ebitda": "ebitda operatingebitda", "ebit": "ebit pbit", "pbt": "pbt profitbeforetax",
    "pat": "pat netprofit profitaftertax"}.items() for n in names.split()}


def _whole_or_part(r: dict, aliases=(), qualifiers=True, slide_heading=None) -> tuple[dict[str, str], bool, bool]:
    """(parts, a part without a usable name, the issuer is named) for one row between two companies.

    A part is any name (scope, hint, entity) that is neither the issuer nor a word for the whole company, also when
    the scope is settled as company. A slide title, heading, series or qualifier word that is not known to be neutral, not the
    measure, not the issuer's name and not a part's own name leaves the row unproven.
    """
    seen = dict(r.get("_stored") or r.get("_caller") or {})
    seen["slide_heading"] = " | ".join(str(x) for x in (seen.get("slide_heading"), slide_heading) if x)
    for ref in _ROW_REF_RE.findall(str(r.get("metric") or "")):  # "(5-6)": how the row is added up, not a part
        for field in ("region", "series", "qualifiers"):
            if seen.get(field):
                seen[field] = re.sub(r"(?i)(?:\bbasis\s*)?" + re.escape(ref), " ", str(seen[field]))
    hint = r.get("unconfirmed_part") or {}
    company, symbol = r.get("company_name"), r.get("symbol")
    issuer = {re.sub(r"\W+", "", measures._entity_stem(x)) for x in (company, *aliases) if x}
    issuer |= {re.sub(r"\W+", "", measures._entity_stem(str(x).replace("&", " and "))) for x in (company, *aliases) if x}
    issuer |= {x.removeprefix("the") for x in issuer}
    issuer.add(_camel_initials(company).lower())
    issuer.discard("")
    parts: dict[str, str] = {}
    issuer_named = hint_is_issuer = False
    short_forms = []
    for name in (r.get("scope_name"), hint.get("part"), seen.get("entity")):
        text = str(name or "").strip()
        words = re.findall(r"\w+", _NEUTRAL_PHRASES_RE.sub(" ", text).lower())
        if not re.search(r"\w", text):
            continue
        rest = " ".join(w for w in words if w not in _WHOLE_WORDS)
        if (measures.is_issuer_itself(text, company, symbol, list(aliases))
                or (rest and measures.is_issuer_itself(rest, company, symbol, list(aliases)))
                or re.sub(r"\W+", "", measures._entity_stem(text)).removeprefix("the") in issuer
                or re.sub(r"\W+", "", measures._entity_stem(text.replace("&", " and "))).removeprefix("the") in issuer):
            issuer_named = True
            short_forms.append(rest or text)
            hint_is_issuer |= name == hint.get("part")
        elif rest:
            parts[store.norm_label(text) or text] = text
    phrases = [*_issuer_forms(company, symbol, aliases), *short_forms, *parts.values(), str(r.get("metric") or "")]
    phrases = sorted((x for x in phrases if re.search(r"\w", x)), key=len, reverse=True)
    own_number = re.sub(r"[^\d.]", "", str(r.get("amount_raw") or ""))
    fields = [seen.get(f) for f in ("slide_heading", "region", "series", *(("qualifiers",) if qualifiers else ()))]
    fields = [_harmless_words(r, str(x or ""))[0] for x in fields]
    year = re.sub(r"\D", "", str(r.get("period_raw") or r.get("period") or ""))[-2:]
    unknown = [w for x in fields for w in _unknown_heading_words(x, phrases)
               if not (w == year or w.replace("cr", "") == own_number)]
    nameless = (any(set(k.split()) <= _GENERIC_PART_WORDS | _WHOLE_WORDS for k in parts)
                or (not parts and r.get("scope") != "company"
                    and (hint.get("scope") in _PART_HINT_KINDS and not hint_is_issuer or r.get("scope") not in (None, "", "unknown"))))
    if unknown:
        nameless = True
        parts["?"] = " ".join(dict.fromkeys(unknown))[:60]
    elif nameless and not parts:
        parts["?"] = str(hint.get("scope") or r.get("scope"))
    return parts, nameless, issuer_named


def _printed_period(text) -> tuple | None:
    """("q2", "25") for "Q2 FY25", "Q2-25" and "Q2 FY24-25": one quarter, half or year with one year number, else None."""
    m = re.fullmatch(r"(?i)\s*(?:(q[1-4]|h[12]|9m)[\s'’-]*)?(?:fy|cy)?[\s'’-]*(?:(?:20)?(\d\d)\s*[-–/]\s*)?(?:20)?(\d\d)\s*", str(text or ""))
    if not m or (m.group(2) and (int(m.group(2)) + 1) % 100 != int(m.group(3))):
        return None
    return (m.group(1) or "year").lower(), m.group(3)


def _whole_on_another_page(con, r: dict, aliases=(), qualifiers=True) -> bool:
    """The same deck prints this very figure (measure, amount, basis, period) on a page that is plainly the whole company's.

    For a row whose only doubt is an unknown word of its slide title, as under a slogan."""
    seen = r.get("_stored") or {}
    mine = _plain_value(r.get("amount_raw"), r.get("unit_raw") or r.get("currency_raw"), r.get("currency_raw"))
    period, basis = _printed_period(seen.get("period")), str(r.get("basis") or "").lower()
    if mine is None or mine[2] != "money" or not period or basis not in ("consolidated", "standalone"):
        return False
    cur = con.execute(
        "SELECT f.*, d.sha256 deck_sha256 FROM fact f JOIN deck d ON d.id=f.deck_id WHERE LOWER(d.sha256)=? AND f.page<>? "
        "AND f.basis_value=? AND f.not_a_fact IS NULL AND f.doubt IS NULL",
        (str(r.get("deck_sha256") or "").lower(), r.get("page"), basis))
    names = [c[0] for c in cur.description]
    for row in cur.fetchall():
        o = dict(zip(names, row))
        if store.norm_label(o["metric"]) != store.norm_label(r.get("metric")) or _printed_period(o["period"]) != period:
            continue
        his = _plain_value(o["amount"], o["unit"] or o["scale"], o["currency"])
        if his is None or his != mine or o["scope_value"] not in (None, "company"):
            continue
        other = {**o, "_stored": o, "company_name": r.get("company_name"), "symbol": r.get("symbol"), "scope": o["scope_value"],
                 "unconfirmed_part": {"part": o["hint_scope_name"], "scope": o["hint_scope_value"]} if o["hint_scope_value"] else None}
        parts, nameless, _named = _whole_or_part(other, aliases, qualifiers, _page_meta(con, dict(o))["slide_heading"])
        if not parts and not nameless:
            return True
    return False


_HYPHENS_RE = re.compile(r"\s*[-\u00ad\u2010-\u2015\u2212]\s*")
_NON_CURRENT_RE = re.compile(r"(?i)\bnon[- ]?current\b|\blong[- ]?term\b")
_CURRENT_RE = re.compile(r"(?i)\bshort[- ]?term\b|\(current\)|\bcurrent\s+(?!year|quarter|period|month|tax|fy|price|market|status|position)")


def _maturity(con, r: dict) -> frozenset:
    """{"current", "non-current"} as the slide says for this row: borrowings due now are not long-term borrowings."""
    seen = r.get("_stored") or r.get("_caller") or {}
    texts = [r.get("metric"), *(seen.get(k) for k in ("region", "series", "qualifiers", "other", "evidence"))]
    if r.get("fact_id") is None:  # manual: what the store says about the same printed figure on that page
        rows = con.execute(
            "SELECT f.metric, f.region, f.series, f.qualifiers, f.other, f.evidence FROM fact f JOIN deck d ON d.id=f.deck_id "
            "WHERE LOWER(d.sha256)=? AND f.page=? AND f.period_end=? AND REPLACE(f.amount,',','')=?",
            (str(r.get("deck_sha256") or "").lower(), r.get("page"), r.get("period_end"),
             str(r.get("amount_raw") or "").replace(",", ""))).fetchall()
        texts += [x for row in rows if store.norm_label(row[0]) == store.norm_label(r.get("metric")) for x in row]
    text = " ".join(_HYPHENS_RE.sub("-", " | ".join(str(x) for x in texts if x)).split())
    said = frozenset(name for name, hit in (
        ("non-current", _NON_CURRENT_RE.search(text)),
        ("current", _CURRENT_RE.search(_NON_CURRENT_RE.sub(" ; ", text)))) if hit)
    return said or _slide_section(con, r)


# balance-sheet items that stand under both headings, and the side of the sheet they stand on
_BOTH_SECTIONS = (
    ("assets", re.compile(r"(?i)^(?:other )?(?:financial )?(?:investments?|loans?(?: (?:and|&) advances)?|(?:financial |tax |contract )?assets)$")),
    ("liabilities", re.compile(r"(?i)^(?:other )?(?:financial )?(?:borrowings?|provisions?|lease liabilit(?:y|ies)|(?:financial |tax |contract )?liabilities)$")),
)
_ROW_MARK_RE = re.compile(r"^(?:\(\s*\w{0,4}\s*\)|\w{1,3}[.)])\s*")


def _slide_section(con, r: dict) -> frozenset:
    """Current / non-current from the slide itself: the last such heading above the row's own line.

    {"unclear"} when the slide has both headings and the line cannot be placed; empty when it has none."""
    def label(x) -> str:
        return " ".join(_ROW_MARK_RE.sub("", re.sub(r"\s+[-(\d][\d,.()\s%-]*$", "", str(x or "").strip())).split())
    side = next((s for s, rx in _BOTH_SECTIONS if rx.search(label(r.get("metric")))), None)
    if side is None:
        return frozenset()
    lines = [" ".join(_HYPHENS_RE.sub("-", x).split()) for x in str(_page_meta(con, r).get("page_text") or "").splitlines()]
    lines = [x for x in lines if x]
    head = re.compile(rf"(?i)^\W*(?:\w{{1,3}}[.)]\s*)?(non-?current|current) {side[:5]}\w*\W*$")
    any_head = re.compile(rf"(?i)\b(non-?current|current) {side[:5]}\w*")
    kinds = {"current" if m.group(1).lower() == "current" else "non-current" for x in lines for m in any_head.finditer(x)}
    if not kinds:
        return frozenset()
    amount = str(r.get("amount_raw") or "").strip()
    places, section = [], None
    for i, x in enumerate(lines):
        if any_head.search(x) and not re.match(r"(?i)\W*(?:\w{1,3}[.)]\s*)?other", x):
            m = head.match(x)  # with figures of its own, or beside a second heading, it opens no section
            subtotal = i + 1 < len(lines) and re.search(r"\d", lines[i + 1]) and not re.search(r"[^\W\d_]", lines[i + 1])
            section = None if not m or subtotal else "current" if m.group(1).lower() == "current" else "non-current"
        elif label(x).casefold() == label(r.get("metric")).casefold():
            row = [x, *itertools.takewhile(lambda y: not re.search(r"[^\W\d_]", y), lines[i + 1:i + 16])]  # up to the next label
            near = bool(amount) and any(amount in re.findall(r"[\d.,]*\d", y) for y in row)
            places.append((near, section))
    exact = {s for near, s in places if near}
    if len(exact) == 1 and None not in exact:
        return frozenset(exact)
    return frozenset({"unclear"})


_SPECIAL_ITEMS = r"(?:exceptional|extra[- ]?ordinary|one[- ]?(?:off|time)|non[- ]?recurring|special)\b"
_SLIDE_NOTE_RE = re.compile(  # a sentence or a marked footnote; "Profit before exceptional items and tax" is a label
    r"(?i)(?:\b(?:includes?|including|excludes?|excluding|excl\.?|is|are|shown|stated|reported|computed|calculated)\b|"
    r"^\s*(?:footnotes?\s*)*[*^#$†‡]|\bnotes?\s*:)")
_SPECIAL_OUT_RE = re.compile(
    r"(?i)\b(?:before|prior to|exclud\w*|excl\.?|without|net of|adjusted for|does not include|do not include)\s+(?:[\w,&/']+\s+){0,5}?" + _SPECIAL_ITEMS)
_PROFIT_NAMES = (
    ("ebitda", re.compile(r"(?i)\bebi[td]{2}a\b|\boperating profit\b")),
    ("ebit", re.compile(r"(?i)\bebit\b")),
    ("pbt", re.compile(r"(?i)\bpbt\b|\bprofits?\s*(?:/\s*\(?loss\)?\s*)?before\s+tax")),
    ("pat", re.compile(r"(?i)\bpat\b|\bprofits?\s*(?:/\s*\(?loss\)?\s*)?after\s+tax|\bnet (?:profit|income|earnings)\b|"
                       r"\bprofits? for the (?:year|period|quarter)\b")),
    ("eps", re.compile(r"(?i)\beps\b|\bearnings per share\b")),
)
_ANY_PROFIT_RE = re.compile(r"(?i)\bprofits?\b|\bearnings\b|\bmargins?\b")


def _joined_lines(text: str) -> list[str]:
    """Slide lines with wrapped sentences put together: a line goes on when the next one starts in small letters."""
    out: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if out and line and (line[0].islower() or re.search(r"(?i)(?:\b(?:before|prior to|excluding|excludes|and|of|for)|[,&])$", out[-1])
                              or (re.match(r"(?i)(?:before|prior to|exclud|excl\b|without|net of)", line) and _SLIDE_NOTE_RE.search(out[-1]))) \
                and len(out[-1]) < 600:
            out[-1] += " " + line
        elif line:
            out.append(line)
    return out


def _slide_note(con, r: dict) -> str | None:
    """The row's own slide says this profit figure leaves out exceptional or one-time items, and the row does not."""
    metric = str(r.get("metric") or "")
    mine = {name for name, rx in _PROFIT_NAMES if rx.search(metric)}
    if not mine and not _ANY_PROFIT_RE.search(metric):
        return None
    text = str(_page_meta(con, r).get("page_text") or "")
    clauses = []  # (words before the phrase, words after it), every phrase of every note
    for line in _joined_lines(text):
        line = _HYPHENS_RE.sub("-", line)
        hits = list(_SPECIAL_OUT_RE.finditer(line)) if _SLIDE_NOTE_RE.search(line) else []
        ends = [0, *(h.end() for h in hits)]
        clauses += [(line[ends[i]:h.start()], line[h.end():]) for i, h in enumerate(hits)]
    clauses = [(parts[-1] if any(rx.search(parts[-1]) for _, rx in _PROFIT_NAMES) else before, after)
               for before, after in clauses for parts in [re.split(r"(?i);|\.\s|,?\s\b(?:while|whereas|but)\b|,\s*and\b", before)]]
    for before, after in clauses:
        named = {name for name, rx in _PROFIT_NAMES if rx.search(before)}
        if _ADJUSTED_HINTS.search(before) or (not named and _ADJUSTED_HINTS.search(after)):
            continue  # the note explains a figure the slide itself prints as adjusted
        named = named or {name for name, rx in _PROFIT_NAMES if rx.search(after)}
        if named:
            if named & mine or not mine:
                return "slide_note_leaves_out_exceptional_items"
            continue
        mark = re.search(r"[*^#$†‡]+", before)
        marked = re.findall(r"([^\n|]*?\w[^\n|]*?)[ \t]?" + re.escape(mark.group(0)) + r"(?![\w*^#$†‡])", text) if mark else []
        owners = {name for label in marked for name, rx in _PROFIT_NAMES if rx.search(label)}
        if marked and all(_ADJUSTED_HINTS.search(label) for label in marked):
            continue
        if owners and mine and not owners & mine:
            continue
        return "slide_note_leaves_out_exceptional_items"
    return None


def _plain_value(amount, unit, currency=None) -> tuple[Decimal, Decimal, str] | None:
    """(value, one last printed digit, dimension) in base units, or None."""
    text = str(amount or "").strip()
    m = re.fullmatch(r"(\(|-)?\s*(\d[\d,]*(?:\.\d+)?)\s*\)?", text)
    if not m:
        return None
    dec = Decimal(m.group(2).replace(",", ""))
    try:
        one = units.normalize_value(Decimal(1), str(unit or ""), currency_hint=currency or None)
    except units.UnitError:
        return None
    factor = Decimal(str(one["value"]))
    return (-dec if m.group(1) else dec) * factor, Decimal(1).scaleb(dec.as_tuple().exponent) * factor, str(one.get("dimension"))


_PLAIN_PROFIT_WORDS = set(
    "pat pbt ebitda ebit eps profit profits loss net income before after tax for the period year quarter attributable to of "
    "company owners parent consolidated standalone reported total".split())
_TOPLINE_WORDS = set("revenue revenues total income sales turnover net from operations operating consolidated standalone reported".split())


def _metric_kind(metric) -> str:
    metric = re.sub(r"\(\s*(?:[ivxl]+|\d{1,2}|[a-z])(?:\s*[-+=]\s*(?:[ivxl]+|\d{1,2}|[a-z]))*\s*\)", " ", str(metric or ""), flags=re.I)
    label = store.norm_label(_ROW_MARK_RE.sub("", metric.strip()))  # "Profit for the period (V)", "(d) Tax"
    if not set(label.split()) <= _PLAIN_PROFIT_WORDS:
        return label
    return next((name for name, rx in _PROFIT_NAMES if rx.search(str(metric or ""))), label)


def _printed_otherwise(con, r: dict, owners_throughout: bool = False, operands: frozenset = frozenset()) -> str | None:
    """Between two companies: the same deck prints this figure with another value, or under the other basis.
    For one company (`operands` non-empty): only the cross-basis check refuses; same-basis doubts use `_twin`."""
    mine = _plain_value(r.get("amount_raw"), r.get("unit_raw") or r.get("currency_raw"), r.get("currency_raw"))
    basis = str(r.get("basis") or "").lower()
    if mine is None or mine[2] != "money" or basis not in ("consolidated", "standalone"):
        return None
    if not r.get("period_end") or not (r.get("period_start") or r.get("period_type") == "point"):
        return None
    own = _metric_kind(r.get("metric"))

    def topline(label: str) -> bool:
        words = set(label.split())
        return words <= _TOPLINE_WORDS and bool(words & {"revenue", "revenues", "sales", "turnover"} or {"total", "income"} <= words)
    cur = con.execute(
        "SELECT f.id, f.page, f.metric, f.amount, COALESCE(f.unit, f.scale) unit, f.currency, f.other, f.evidence, f.basis_value, f.scope_value, f.scope_name, f.entity, "
        "f.region, f.series, f.qualifiers, f.nature, f.period_start, f.period_end, d.sha256 deck_sha256 FROM fact f JOIN deck d ON d.id=f.deck_id "
        "WHERE LOWER(d.sha256)=? AND f.period_end IS NOT NULL AND f.basis_value IN ('consolidated','standalone') AND f.id<>?",
        (str(r.get("deck_sha256") or "").lower(), r.get("fact_id") or -1))
    names = [c[0] for c in cur.description]
    rows = [dict(zip(names, row)) for row in cur.fetchall()]
    period = (r.get("period_start"), r.get("period_end"))
    # another figure of the comparison is a witness only when it says the same period and nature from another page
    rows = [o for o in rows if o["id"] not in operands
            or o["page"] != r.get("page") and (o["period_start"], o["period_end"]) == period and o["nature"] in (None, "actual")]
    owners = _is_owners_profit(r)
    bridged: list[tuple] = []  # the other of the two figures, where the deck shows owners' share and total are two
    if basis == "consolidated" and own in dict(_PROFIT_NAMES) and (owners_throughout or not owners):
        for o in rows:
            his = _plain_value(o["amount"], o["unit"], o["currency"])
            if (his and his[2] == mine[2] and o["basis_value"] == basis and (o["period_start"], o["period_end"]) == period
                    and _metric_kind(o["metric"]) == own and _is_owners_profit(o) != owners
                    and (o["page"] == r.get("page") and _minority_bridge(con, o, mine, his, owners)
                         or operands and owners and o["page"] != r.get("page") and any(
                             m["page"] == o["page"] and m["basis_value"] == basis and m["period_start"] in (period[0], None) and m["period_end"] == period[1]
                             and _is_owners_profit(m) and (v := _plain_value(m["amount"], m["unit"], m["currency"]))
                             and v[2] == mine[2] and abs(v[0] - mine[0]) <= max(v[1], mine[1]) for m in rows))):
                bridged.append(his)
    lines: dict[tuple, dict] = {(r.get("page"), basis, own): {period: (mine, None)}}  # one printed line: (page, basis, label)
    for o in rows:
        label = _metric_kind(o["metric"])
        if bridged and label == own and o["basis_value"] == basis:
            said = _plain_value(o["amount"], o["unit"], o["currency"])  # the other figure under the plain name, as on a chart
            if (said and (o["period_start"], o["period_end"]) == period
                    and any(said[2] == x[2] and abs(said[0] - x[0]) <= max(said[1], x[1]) for x in bridged)):
                continue
        if o["nature"] not in (None, "actual") or o["scope_value"] not in (None, "company"):
            continue
        if label != own and not (topline(label) and topline(own)):
            continue
        his = _plain_value(o["amount"], o["unit"], o["currency"])
        if his is None or his[2] != mine[2]:
            continue
        if _ADJUSTED_HINTS.search(" ".join(str(o[k] or "") for k in ("metric", "region", "series", "qualifiers"))):
            continue
        other = {**o, "_stored": o, "company_name": r.get("company_name"), "symbol": r.get("symbol"), "scope": o["scope_value"]}
        heading = _page_meta(con, dict(o))["slide_heading"]
        parts = _whole_or_part(other, qualifiers=False, slide_heading=heading)[0]
        # a statement headed "Consolidated ..." whose rows carry a stray name is still a witness for its basis
        if parts and ("?" in parts or o["scope_value"] or not all(o["basis_value"] in str(x or "").lower() for x in (heading, o["region"]))):
            continue
        if _maturity(con, {**dict(o), "_stored": o, "fact_id": o["id"], "amount_raw": o["amount"]}) != _maturity(con, r):
            continue  # current and non-current borrowings are two figures
        when = (o["period_start"], o["period_end"])
        if not operands and not parts and label == own and o["basis_value"] == basis and when == period and abs(his[0] - mine[0]) > max(his[1], mine[1]):
            return f"other_value_in_fact_{o['id']}"
        lines.setdefault((o["page"], o["basis_value"], label), {}).setdefault(when, (his, o["id"]))

    def compare(a: tuple, b: tuple) -> tuple[int, int]:
        """(periods with the same amount, periods with another amount) of two printed lines."""
        same = other = 0
        for when in lines[a].keys() & lines[b].keys():
            x, y = lines[a][when][0], lines[b][when][0]
            apart = abs(x[0] - y[0])
            if apart < max(x[1], y[1]):
                same += 1
            elif a[2] == b[2] or apart > abs(x[0]) * Decimal("0.03"):  # revenue and total income lie close together
                other += 1
        return same, other

    def elsewhere(line: tuple, which: str) -> list[tuple[tuple, int, int]]:
        found = [(k, *compare(line, k)) for k in lines if k[1] == which and k[0] != line[0]]
        return [x for x in found if x[1] or x[2]]
    me = (r.get("page"), basis, own)
    own_lines = elsewhere(me, basis)

    def agrees(line: tuple) -> bool:
        his = lines[line].get(period)
        return his is not None and abs(his[0][0] - mine[0]) < max(his[0][1], mine[1])
    if any(agrees(k) or (same >= 2 and not other) for k, same, other in own_lines):
        return None  # another page of the same basis bears the line out
    for line, same, other in elsewhere(me, "standalone" if basis == "consolidated" else "consolidated"):
        if other or not (agrees(line) or (same >= 2 and any(n for _, _, n in own_lines))):
            continue  # neighbouring periods alone count only when the own basis is printed too, with other amounts
        his_own = elsewhere(line, line[1])
        if his_own and not any(a and not b for _, a, b in his_own):
            continue  # that line is itself the odd one of its basis
        hit = lines[line].get(period) or next(iter(lines[line].values()))
        return f"also_printed_as_{line[1]}_in_fact_{hit[1]}"
    return None


_EBITDA_RE = re.compile(r"(?i)\bebi[td]{2}a\b")
_OTHER_INCOME_SAID_RE = re.compile(
    r"(?i)\b(not\s+incl\w*|excl\w*|before|without|net of|incl\w*|with)\b\.?[^.;]{0,25}?\bother (?:non[- ]operating )?income\b")
_INCOME_ROWS = (  # the lines a statement needs to show whether its EBITDA holds other income
    ("other", re.compile(r"(?i)^other (?:non[- ]operating )?income$")),
    ("all", re.compile(r"(?i)^total (?:income|revenues?)$")),
    ("spent", re.compile(r"(?i)^total (?:operating )?(?:expenses?|expenditure|costs?)$")),
    ("interest", re.compile(r"(?i)^(?:finance|interest) (?:costs?|expenses?|charges?)$")),
    ("wear", re.compile(r"(?i)^depreciation(?: (?:and|&)? ?amorti[sz]ation)?(?: expenses?)?$")),
    ("before_tax", re.compile(r"(?i)^(?:pbt|profit before tax)$")),
    ("shared", re.compile(r"(?i)^share (?:in|of) (?:the )?(?:net )?profit\b.*\b(?:jvs?|joint ventures?|associates?)\b")),
    ("sales", re.compile(r"(?i)^(?:(?:net )?(?:revenues?|sales)(?: from operations?)?|net turnover)$")),
)
_SUM_ROW_RE = re.compile(r"(?i)^(?:sub ?)?total\b|\bgross (?:profit|margin)\b|\bmargins?\b|\bgrowth\b")


def _other_income_in_ebitda(con, r: dict) -> str | None:
    """"in" / "out" when the deck shows that this EBITDA includes / leaves out other income, None when it does not say.

    First the row's own words, then the slide's words after "EBITDA" (a footnote or definition), then the deck's own
    statements, which must all say the same. Total income less total expenses, or less the costs listed between the two
    lines, is the EBITDA (in), or is it only once other income is taken off (out). EBITDA less interest and depreciation is the profit before tax (in), or is it only
    once other income is added (out)."""
    def said(text) -> set[str]:
        text = " ".join(str(text or "").split())
        out = set()
        for m in _OTHER_INCOME_SAID_RE.finditer(text):
            before = text[max(0, m.start() - 300):m.start()]
            if _EBITDA_RE.search(before) or _EBITDA_RE.search(text[m.end():m.end() + 12]):
                out.add("in" if re.match(r"(?i)incl|with\b", m.group(1)) else "out")
        return out
    seen = r.get("_stored") or r.get("_caller") or {}
    own = said(" ".join(str(x) for x in (r.get("metric"), seen.get("qualifiers")) if x))
    if len(own) == 1:
        return own.pop()
    page = said(_page_meta(con, dict(r)).get("page_text"))
    if page:
        return page.pop() if len(page) == 1 else None
    label = store.norm_label(r.get("metric"))
    tables: dict[tuple, dict[str, set]] = {}
    lines: dict[tuple, list[tuple]] = {}  # the same tables line by line, for the costs between income and EBITDA
    for pg, metric, printed, basis, cell, unit, currency in con.execute(
            "SELECT f.page, f.metric, f.period, f.basis_value, f.amount, COALESCE(f.unit, f.scale), f.currency FROM fact f "
            "JOIN deck d ON d.id=f.deck_id WHERE LOWER(d.sha256)=? AND f.not_a_fact IS NULL AND COALESCE(f.scope_value,'company')='company' ORDER BY f.id",
            (str(r.get("deck_sha256") or "").lower(),)):
        name = store.norm_label(metric)
        kind = "ebitda" if name == label else next((k for k, rx in _INCOME_ROWS if rx.search(name)), None)
        value = _plain_value(cell, unit, currency) if _printed_period(printed) else None
        if value and value[2] == "money":
            table = (pg, basis, _printed_period(printed))
            if kind:
                tables.setdefault(table, {}).setdefault(kind, set()).add(value[:2])
            if kind or not _SUM_ROW_RE.search(name):
                lines.setdefault(table, []).append((kind, value[0]))
    shown = set()
    for table, rows in tables.items():
        one = {k: next(iter(v)) for k, v in rows.items() if len(v) == 1}
        if not {"ebitda", "other"} <= one.keys():
            continue
        slack = 2 * max(x[1] for x in one.values())
        value = {k: x[0] for k, x in one.items()}
        if value["other"] <= 2 * slack:
            continue
        gaps = []  # nothing left over: other income is in; exactly other income left over: it is out
        if {"all", "spent"} <= value.keys():
            gaps.append(value["all"] - abs(value["spent"]) - value["ebitda"])
        if {"interest", "wear", "before_tax"} <= value.keys():
            gaps.append(value["before_tax"] - value.get("shared", 0) - value["ebitda"] + abs(value["interest"]) + abs(value["wear"]))
        order = [k for k, _ in lines[table]]
        end = order.index("ebitda")
        top = next((k for k in ("all", "sales") if k in order[:end]), None)
        if top in value:
            costs = [v for k, v in lines[table][order.index(top) + 1:end] if k is None]
            if len(costs) > 1:
                spent = sum(costs) if sum(v > 0 for v in costs) * 2 >= len(costs) else -sum(costs)
                gaps.append(value[top] + (value["other"] if top == "sales" else 0) - spent - value["ebitda"])
        shown |= {"in" for g in gaps if abs(g) <= slack} | {"out" for g in gaps if abs(g - value["other"]) <= slack}
    return shown.pop() if len(shown) == 1 else None


def _lost_note(con, r: dict, as_of) -> str | None:
    """Between two companies: a note that changes the figure and that this row lost.

    Either the reader kept only the mark of a footnote, or the same issuer's same amount for the same period is
    stored elsewhere (known by `as_of`) with an adjusted / before-exceptional note.
    """
    seen = r.get("_stored") or r.get("_caller") or {}
    if r.get("is_adjusted"):
        return None

    def mark_only(other, qualifiers) -> bool:
        mark = re.search(r"(?i)footnote\s*=\s*([*#^$†‡]+)", str(other or ""))
        return bool(mark and mark.group(1) not in str(qualifiers or ""))

    if mark_only(seen.get("other"), seen.get("qualifiers")):
        return "footnote_text_missing"
    if note := _slide_note(con, r):
        return note
    rows = con.execute(
        "SELECT f.id, f.metric, f.other, f.qualifiers, f.evidence, f.nature FROM fact f JOIN deck d ON d.id=f.deck_id "
        "WHERE d.isin=? AND f.period_end=? AND f.period_start IS ? AND REPLACE(f.amount,',','')=? AND f.id<>? "
        "AND (? IS NULL OR substr(d.known_at,1,10)<=?)",
        (r.get("isin"), r.get("period_end"), r.get("period_start"),
         str(r.get("amount_raw") or "").replace(",", ""), r.get("fact_id") or -1,
         as_of, str(as_of or "")[:10])).fetchall()
    for fid, metric, other, *notes, nature in rows:
        if store.norm_label(metric) != store.norm_label(r.get("metric")):
            continue
        if nature == "adjusted" or _ADJUSTED_HINTS.search(" ".join(str(x or "") for x in (metric, *notes))):
            return f"adjusted_in_fact_{fid}"
        if mark_only(other, notes[0]):
            return f"footnote_text_missing_in_fact_{fid}"
    return None


def _named_part(con, r: dict, aliases, part_scopes: set) -> frozenset:
    parts = _whole_or_part(r, aliases, qualifiers=False, slide_heading=_page_meta(con, r)["slide_heading"])[0]
    names = {k for k in parts if k != "?"}
    if r.get("scope") in part_scopes:
        names.add(store.norm_label(r.get("scope_name")) or str(r["scope"]))
    return frozenset(names)


_HEADING_ENTITY_RE = re.compile(r"(?i)^\s*([A-Za-z][\w&.' -]{1,60}?)\s*\(\s*(?:consolidated|standalone)\s*\)")
_CASH_FLOW_RE = re.compile(r"(?i)\bcash\s+flow")
_IMPACT_RE = re.compile(r"(?i)\bimpact\b")
_INCL_EXCL_RE = re.compile(r"(?i)\b(incl(?:uding|\.)?|excl(?:uding|\.)?|ex\.)\s+([a-z][a-z0-9&'-]{2,})")
_EPS_CI_RE = re.compile(r"(?i)\b(?:eps|earnings?\s+per\s+share|comprehensive\s+income|tci)\b")
_TWO_AMOUNTS_MSG = "the deck prints two amounts for this line; it does not say which one this is"


def _incl_excl(text: str) -> tuple[set[str], set[str]]:
    inc, exc = set(), set()
    for verb, word in _INCL_EXCL_RE.findall(text):
        (exc if verb.lower().startswith("ex") else inc).add(word.lower())
    return inc, exc


def _twin(con, r: dict, part: frozenset, one_part: bool, one_basis: bool, aliases, part_scopes: set,
          operands: frozenset = frozenset()) -> dict | None:
    """Another row of the same deck for the same measure, period and nature with a different amount."""
    def val(a, u, c):
        return _plain_value(str(a or "").rstrip("% "), u or c, c)
    mine = val(r.get("amount_raw"), r.get("unit_raw"), r.get("currency_raw"))
    if mine is None or not r.get("period_end"):
        return None
    fid, sha = r.get("fact_id"), str(r.get("deck_sha256") or "").lower()
    shown = ask_store.conflicts_for_fact(ask_store.same_deck_conflicts(con, sha)) if fid is not None else {}
    cur = con.execute(
        "SELECT f.*, d.sha256 deck_sha256 FROM fact f JOIN deck d ON d.id=f.deck_id WHERE LOWER(d.sha256)=? "
        "AND f.period_end=? AND f.period_start IS ? AND f.id<>? AND f.not_a_fact IS NULL AND f.doubt IS NULL",
        (sha, r.get("period_end"), r.get("period_start"), fid or -1))
    names = [c[0] for c in cur.description]
    my_kind = _metric_kind(r.get("metric"))
    seen = r.get("_stored") or r.get("_caller") or {}
    my_reg, my_qual = str(r.get("region") or seen.get("region") or ""), str(seen.get("qualifiers") or r.get("qualifiers_text") or "")
    my_head = str(_page_meta(con, r).get("slide_heading") or "")
    my_cf = bool(_CASH_FLOW_RE.search(f"{my_head} {my_reg}"))
    my_inc, my_exc = _incl_excl(f"{my_head} {my_reg} {my_qual} {r.get('metric') or ''}")
    my_imp = bool(_IMPACT_RE.search(f"{seen.get('period') or r.get('period') or ''} {my_qual}"))
    my_stack_total = "stacked bar" in my_qual.lower() and "total" in my_qual.lower()
    basis = str(r.get("basis") or "").lower()
    for row in cur.fetchall():
        o = dict(zip(names, row))
        if (fid is not None and o["page"] == r.get("page") and shown.get(o["id"]) is not None and shown.get(o["id"]) is shown.get(int(fid))
                or o["id"] in operands and o["page"] == r.get("page")
                or _metric_kind(o["metric"]) != my_kind or _eff_nature(o["nature"]) != _eff_nature(r.get("nature"))
                or o["period_type"] and r.get("period_type")
                and o["period_type"].removesuffix("_label") != r["period_type"].removesuffix("_label")
                or o["series"] and store.norm_label(o["series"]) != store.norm_label(o["metric"])
                or _VARIANCE_RE.search(f'{o["period"]} {o["qualifiers"]}')
                or bool(_IMPACT_RE.search(f'{o["period"]} {o["qualifiers"]}')) != my_imp
                or my_stack_total and o["page"] == r.get("page") and (o["region"] or "") == my_reg and "total" not in str(o["qualifiers"] or "").lower()
                or o["currency"] and r.get("currency_raw") and o["currency"] != r.get("currency_raw")
                or basis in ("consolidated", "standalone") and o["basis_value"] != basis
                and not (o["basis_value"] is None and (o["page"] == r.get("page") or not one_basis))):
            continue
        his = val(o["amount"], o["unit"] or o["scale"], o["currency"])
        if his is None or his[2] != mine[2] or abs(his[0] - mine[0]) <= max(Decimal("0.05") * abs(mine[0]), his[1], mine[1]):
            continue
        other = {**o, "_stored": o, "company_name": r.get("company_name"), "symbol": r.get("symbol"),
                 "scope": o["scope_value"], "scope_name": o["scope_name"], "fact_id": o["id"], "amount_raw": o["amount"]}
        head = str(_page_meta(con, other).get("slide_heading") or "")
        t_inc, t_exc = _incl_excl(f"{head} {o['region'] or ''} {o['qualifiers'] or ''} {o['metric'] or ''}")
        if (bool(_CASH_FLOW_RE.search(f"{head} {o['region'] or ''}")) != my_cf or (my_inc & t_exc) or (my_exc & t_inc)
                or (theirs := _named_part(con, other, aliases, part_scopes)) != part and (theirs or one_part)
                or _is_owners_profit(other) != _is_owners_profit(r) or _maturity(con, other) != _maturity(con, r)):
            continue
        label = next((str(x).strip() for x in (o["entity"], o["region"], head, o["metric"]) if x and str(x).strip()), str(o["metric"] or ""))
        return {"id": int(o["id"]), "page": o["page"], "amount": o["amount"], "unit": o["unit"] or o["scale"] or "",
                "currency": o["currency"] or "", "period": o["period"] or "", "label": label, "heading": head}
    return None


def _single_company_guards(con, op: str, resolved: list[dict], as_of, part_scopes: set,
                           short_names: dict) -> tuple[list[str], list[str], list[dict]]:
    """(refusals, doubts, alternatives) between two figures of one company."""
    out, notes, alts = [], [], []
    nums = list(enumerate(resolved, 1))
    aliases = short_names.get(str(resolved[0].get("isin") or "").upper()) or []
    said = lambda pairs: "; ".join(f"operand {i} = {x}" for i, x in pairs)
    line = lambda r: store.norm_label(_NON_CURRENT_RE.sub(" ", _CURRENT_RE.sub(" ", re.sub(r"\([^)]*\)", " ", str(r.get("metric") or "")))))

    if op not in ("margin_pct", "margin_delta") and (op not in ("ratio", "days_ratio", "spread_bps") or len({line(r) for r in resolved}) == 1):
        due = [_maturity(con, r) for r in resolved]
        if len(set(due)) > 1 or any("unclear" in x for x in due):
            out.append("maturity_mismatch:" + said((i, " and ".join(sorted(x)) or "not stated") for i, x in enumerate(due, 1)))

    after_tax = dict(_PROFIT_NAMES)["pat"]
    eps_ci_owners = any(_EPS_CI_RE.search(str(x.get("metric") or "")) and (_OWNERS_SAID_RE.search(str(x.get("metric") or "")) or _MINORITY_RE.search(str(x.get("metric") or ""))) for x in resolved)
    profits = [(i, _is_owners_profit(r)) for i, r in nums if after_tax.search(m := str(r.get("metric") or ""))
               or ("profit" in m.lower() and (_OWNERS_SAID_RE.search(m) or _MINORITY_RE.search(m))) or (eps_ci_owners and _EPS_CI_RE.search(m))]
    minority = {i for i, x in profits if not x and _MINORITY_RE.search(str(resolved[i - 1].get("metric") or ""))
                and not re.search(r"(?i)\b(?:before|prior to|incl\w*)\b", str(resolved[i - 1].get("metric") or ""))}
    if len({(x, i in minority) for i, x in profits}) > 1:
        out.append("owners_share_vs_total_profit_mismatch:" + said(
            (i, "owners' share" if x else "minority's share" if i in minority else "not said to be the owners' share") for i, x in profits))

    seen_rows = [_whole_or_part(r, aliases, qualifiers=False, slide_heading=_page_meta(con, r)["slide_heading"]) for r in resolved]
    signs = [(tuple(sorted((k, v) for k, v in x[0].items() if k != "?")),
              store.norm_label(r.get("scope_name")) if r.get("scope") in part_scopes else "") for r, x in zip(resolved, seen_rows)]
    operands = frozenset(r.get("fact_id") for r in resolved)
    if not (len(set(signs)) == 1 and signs[0] != ((), "")):
        twice = [(i, x) for i, r in nums if r.get("scope") not in part_scopes
                 and (x := _printed_otherwise(con, r, bool(profits) and all(x for _, x in profits), operands))]
        if twice:
            out.append("deck_contradicts_itself:" + said(twice))

    for i, r in nums:  # "TEIPL (Consolidated) - Key Matrices": a subsidiary's slide
        m = _HEADING_ENTITY_RE.match(str(_page_meta(con, r).get("slide_heading") or ""))
        if not m:
            continue
        name = m.group(1).strip()
        words = set(store.norm_label(re.sub(r"(?i)\bp\s*&\s*l\b", " ", name)).split())
        if (words <= _WHOLE_WORDS | _GENERIC_PART_WORDS | _NEUTRAL_HEADING_WORDS or words & _TOPLINE_WORDS
                or any(rx.search(name) for _, rx in _PROFIT_NAMES) or measures.is_issuer_itself(name, r.get("company_name"), r.get("symbol"), list(aliases))):
            continue
        key = store.norm_label(name)
        if any(key not in store.norm_label(" ".join(str(y or "") for y in (
                _page_meta(con, x).get("slide_heading"), x.get("scope_name"), (x.get("_stored") or {}).get("entity"), x.get("metric"))))
               for x in resolved if x is not r):
            out.append(f"subsidiary_heading_mismatch:operand {i} = {name}")

    parts = [_named_part(con, r, aliases, part_scopes) for r in resolved]
    bases = [b if (b := str(r.get("basis") or "").lower()) in ("consolidated", "standalone") else "" for r in resolved]
    one_part, one_basis = len(set(parts)) == 1 and bool(parts[0]), len(set(bases)) == 1 and len(set(parts)) == 1
    metrics = [str(x.get("metric") or "") for x in resolved]
    for i, r in nums:
        if not (r.get("scope") == "company" and parts[i - 1]) and (t := _twin(con, r, parts[i - 1], one_part, one_basis, aliases, part_scopes, operands)):
            amt = f"{t['amount']} {t['unit']}".strip()
            alts.append({"operand": i, "fact_id": t["id"], "slide": t["page"], "page": t["page"], "amount": t["amount"],
                         "unit": t["unit"], "currency": t["currency"], "label": t["label"], "heading": t["heading"],
                         "period": t["period"], "reason": _TWO_AMOUNTS_MSG,
                         "alternative_say": f"operand {i} other amount: {amt} (page {t['page']}, {t['label']}) - {_TWO_AMOUNTS_MSG}"})
            notes.append(f"{_where(r)}: {_TWO_AMOUNTS_MSG} (also {amt} on page {t['page']}, {t['label']})")
        for cond, msg in ((not bases[i - 1] and any(bases), "consolidated or standalone"),
                          (not parts[i - 1] and any(parts), "the whole company's or " + " / ".join(sorted(set().union(*parts))) + "'s"),
                          (not _OWNERS_SAID_RE.search(metrics[i - 1]) and any(map(_OWNERS_SAID_RE.search, metrics)), "the owners' share")):
            if cond:
                notes.append(f"{_where(r)}: the deck does not print whether this is {msg}")

    earned = [(i, _other_income_in_ebitda(con, r)) for i, r in nums if _EBITDA_RE.search(str(r.get("metric") or ""))]
    if len({x for _, x in earned}) > 1:
        out.append("ebitda_with_and_without_other_income:" + said(
            (i, {"in": "includes other income", "out": "leaves other income out"}.get(x, "not stated")) for i, x in earned))
    if any(any(rx.search(m := str(r.get("metric") or "")) for _, rx in _PROFIT_NAMES) or _ANY_PROFIT_RE.search(m) for r in resolved):
        lost = [_lost_note(con, r, as_of) if any(rx.search(m := str(r.get("metric") or "")) for _, rx in _PROFIT_NAMES) or _ANY_PROFIT_RE.search(m) else None for r in resolved]
        if len({re.sub(r"_in_fact_\d+", "", x or "") for x in lost}) > 1:
            notes.append("note_lost:" + said((i, x) for i, x in enumerate(lost, 1) if x))
    return out, notes, alts


_RESTATED_HINT_RE = re.compile(r"(?i)\b(?:restat\w*|reclassif\w*|regroup\w*|recast|revised|revision)\b")
_EXCEPTIONAL_ITEM_RE = re.compile(r"(?i)\b(?:exceptional|extra[- ]?ordinary)\b")
_OLD_REPORTED_RE = re.compile(
    r"(?i)\b(?:previously\s+reported|as\s+reported|as\s+previously\s+reported|unrestated|earlier\s+reported|"
    r"prior\s+to\s+restatement|pre[- ]restatement)\b"
)
_RECON_BRIDGE_RE = re.compile(r"(?i)\b(?:bridge|reconcil\w*|walk)\b")


def _scalar_money_or_num(amount, unit, scale, currency) -> tuple[Decimal, Decimal, str, str | None] | None:
    """(base_value, rounding_tol, dimension, norm_currency) for a scalar printed value, else None."""
    if amount is None or units.parse_range_bound(amount) is not None:
        return None
    text = str(amount).strip()
    is_pct = text.rstrip(" *").endswith("%")
    raw_amt = text.rstrip(" %*") if is_pct else text
    raw_unit = "%" if is_pct and not str(unit or scale or "").strip() else (unit or scale or currency)
    parsed = _plain_value(raw_amt, raw_unit, currency)
    if parsed is None:
        return None
    val, step, dim = parsed
    cur = units.normalize_currency(currency) if str(currency or "").strip() else None
    if dim == "money" and not cur and str(raw_unit or "").strip():
        try:
            info = units.parse_unit(str(raw_unit).strip(), strict_currency_hint=False)
            cur = units.normalize_currency(info.get("currency")) if info.get("currency") else None
        except units.UnitError:
            cur = None
    return val, Decimal("0.5") * step, dim, (cur.upper() if cur else None)


def _basis_markers(text: str) -> frozenset[str]:
    low = str(text or "").lower()
    return frozenset(m for m in ("consolidated", "standalone") if re.search(rf"\b{m}\b", low))


def _heading_sub_entity(con, r: dict, aliases) -> str | None:
    m = _HEADING_ENTITY_RE.match(str(_page_meta(con, r).get("slide_heading") or ""))
    if not m:
        return None
    name = m.group(1).strip()
    words = set(store.norm_label(re.sub(r"(?i)\bp\s*&\s*l\b", " ", name)).split())
    if (words <= _WHOLE_WORDS | _GENERIC_PART_WORDS | _NEUTRAL_HEADING_WORDS or words & _TOPLINE_WORDS
            or any(rx.search(name) for _, rx in _PROFIT_NAMES)
            or measures.is_issuer_itself(name, r.get("company_name"), r.get("symbol"), list(aliases))):
        return None
    return store.norm_label(name) or None


def _heading_topic_words(heading: str, company, symbol, aliases) -> frozenset[str]:
    """Non-neutral, non-issuer, non-digit heading words (catches US vs Europe, Cenexi, Base Business)."""
    phrases = _issuer_forms(company, symbol, aliases)
    return frozenset(w for w in _unknown_heading_words(heading, phrases) if not w.isdigit())


_SUBSET_WORDS = re.compile(
    r"(?i)\b(?:base[- ]+business|segments?|divisions?|verticals?|subsidiar(?:y|ies)|"
    r"without|only|business unit|business line|discontinued operations)\b|"
    r"\bex(?:cl(?:uding|uded|usion)?)?(?=[\s.:(–—-]|$)")
# Layout and table descriptors do not identify a specific business.
_PANEL_DESCRIPTION = re.compile(
    r"(?i)^\s*(?:(?:key\s+)?product\s+verticals?|(?:strategic\s+)?growth\s+trajectory|"
    r"(?:(?:left|right|top|bottom|middle|horizontal|vertical|colou?red|stacked)\s+)*\s*(?:bars?|tiles?)(?:\s+\d+)?)"
    r"(?:\s+(?:chart|table|panel))?\s*$")
_SCOPE_BASIS = re.compile(r"(?i)\b(?:consolidated|stand[- ]?alone)\b")


_SCOPE_LAYOUT = re.compile(
    r"(?i)\b(?:guidance|outlook|targets?|(?:ytd)?(?:fy|cy)(?:20)?\d\d[eap]?|"
    r"(?:bullet|tile|bar)\s*#?\d+|(?:first|second|third|fourth|(?:gross|net)\s+margin|revenue|kpi)\s+card)\b")
_SCOPE_COMMENTARY = frozenset(
    "a its their our continued continues delivering disciplined execution strengthen improving strong "
    "momentum robust performance growth outlook highlights future remains positive".split())


def _scope_words(text, phrases) -> str:
    """Strip reporting periods, guidance roles and layout, preserving names and numbered parts."""
    text = _SCOPE_LAYOUT.sub(" ", str(text or ""))
    words = _unknown_heading_words(text, phrases)
    return "" if set(words) <= _SCOPE_COMMENTARY else " ".join(dict.fromkeys(words))


def _scope_evidence(row: dict, aliases) -> dict[str, frozenset[str]]:
    """Compare each kind of evidence separately. A company label cannot erase a narrower slide title."""
    page = {"slide_heading": row.get("_slide_heading"), "heading": row.get("_heading")}
    stored = row.get("_stored") or {}
    hint = row.get("unconfirmed_part") or {}
    kind = row.get("_effective_scope")
    # A reader's segment guess cannot certify the other operand's stated segment.
    guess = hint.get("scope")
    if not kind and guess and guess not in ("unknown", "unstated"):
        kind = f"unconfirmed {guess}"
    names = _whole_or_part(row, aliases, qualifiers=False, slide_heading=page["slide_heading"])[0]
    parts = set(names) - {"?"}
    if kind and kind != "company" and row.get("scope_name"):
        parts.add(store.norm_label(row["scope_name"]))

    titles = (page["slide_heading"], page["heading"], stored.get("slide_heading"))
    phrases = _issuer_forms(row.get("company_name"), row.get("symbol"), aliases)
    topics = set()
    for title in titles:
        if topic := _scope_words(title, phrases):
            topics.add(topic)

    # A panel or series can name a business on a slide shared by several businesses.
    panels = set()
    for key in ("region", "series"):
        text = _harmless_words(row, str(stored.get(key) or ""))[0]
        if _PANEL_DESCRIPTION.fullmatch(text):
            continue
        if panel := _scope_words(text, [*phrases, str(row.get("metric") or "")]):
            panels.add(panel)

    # Keep all words in a qualified field: "ex overseas sales" and "ex overseas services" differ.
    fields = [*titles, row.get("metric"), row.get("scope_name"), hint.get("part"), row.get("basis")]
    fields.extend(stored.get(k) for k in ("entity", "region", "series", "qualifiers", "other"))
    evidence = str(stored.get("evidence") or "")
    # Reader descriptions repeat the bar value. Keep numbers that identify a segment or exclusion.
    if number := _number_rx({"amount": row.get("amount_raw")}):
        evidence = re.sub(r"(?i)(\blabel(?:led|ed)?\s+|[:=]\s*|(?:rs\.?|₹)\s*)" + number[1],
                          r"\1", evidence)
    fields.append(evidence)
    bases = set()
    subsets = set()
    for field in fields:
        text = _HYPHENS_RE.sub("-", str(field or ""))
        bases.update(re.sub("[- ]", "", b.lower()) for b in _SCOPE_BASIS.findall(text))
        text = re.sub(r"(?i)\bwithout (?:thousands separator|its own label)\b", "", text)
        if _SUBSET_WORDS.search(text) and not _PANEL_DESCRIPTION.fullmatch(text):
            subsets.add(store.norm_label(_HEADING_PERIOD_RE.sub(" ", text)))
    return {
        "scope_kind": frozenset([kind] if kind else []),
        "named_part": frozenset(parts),
        "heading_scope": frozenset(topics),
        "panel_scope": frozenset(panels),
        "qualified_scope": frozenset(subsets),
        "printed_basis": frozenset(bases),
    }


def _scope_conflicts(resolved: list[dict], short_names: dict) -> list[str]:
    evidence = [_scope_evidence(r, short_names.get(str(r.get("isin") or "").upper()) or [])
                for r in resolved]
    if page_scope.proves_issuer_pair(resolved):
        for item in evidence:
            item["scope_kind"] = frozenset({"company"})
    failures = []
    for key in evidence[0]:
        values = [item[key] for item in evidence]
        if len(set(values)) > 1 or (key == "printed_basis" and len(values[0]) > 1):
            detail = "; ".join(f"operand {i} = {', '.join(sorted(v)) or 'not stated'}"
                               for i, v in enumerate(values, 1))
            failures.append(f"{key}_mismatch:{detail}")
    return failures


def _is_other_income(rows: list[dict], diff: Decimal, dim: str, tol: Decimal) -> bool:
    """Whether one of these lines is other income of this amount (within 2%: small regroupings; the answer stays doubtful)."""
    for o in rows:
        if re.fullmatch(r"(?i)\s*(?:\W*add\W*|\W*less\W*)?other\s+income\s*", str(o.get("metric") or "")):
            v = _scalar_money_or_num(o.get("amount"), o.get("unit"), o.get("scale"), o.get("currency"))
            if v and v[2] == dim and abs(v[0] - diff) <= max(tol + v[1], Decimal("0.02") * abs(v[0])):
                return True
    return False


def _same_line(con, item: dict, o: dict, aliases) -> bool:
    """Whether a stored row is the operand's own line: same measure, period, company or part, owners' share and
    topic of the slide. A basis that is not given fits either; two given ones must agree."""
    metric = o.get("metric")
    group = _measure_group(item.get("metric"), None)
    if group != _measure_group(metric, None) or _metric_kind(metric) != _metric_kind(item.get("metric")):
        return False
    if group is None and _norm_measure_key(metric, None) != _norm_measure_key(item.get("metric"), None):
        return False
    money = lambda c: {"₹": "inr", "rs": "inr", "rs.": "inr", "$": "usd"}.get(str(c or "").strip().lower(), c)
    pairs = ((o.get("period_start"), item.get("period_start")), (money(o.get("currency")), money(item.get("currency_raw"))),
             (o.get("basis_value"), item.get("basis")))
    if any(a and b and str(a).lower() != str(b).lower() for a, b in pairs):
        return False
    if (o.get("check_result") != "passed" or _eff_nature(o.get("nature")) != _eff_nature(item.get("nature"))
            or (o.get("scope_value") or "company") != (item.get("scope") or "company")
            or store.norm_label(o.get("scope_name")) != store.norm_label(item.get("scope_name"))):
        return False
    other = {**o, "_stored": o, "company_name": o.get("deck_company_name") or item.get("company_name"),
             "symbol": o.get("deck_symbol") or item.get("symbol"), "scope": o.get("scope_value"), "fact_id": o.get("id"),
             "amount_raw": o.get("amount"), "deck_sha256": o.get("deck_sha256") or item.get("deck_sha256")}
    topics = [_heading_topic_words(str(_page_meta(con, x).get("slide_heading") or ""), x.get("company_name"), x.get("symbol"), aliases)
              for x in (item, other)]
    return (topics[0] == topics[1] and _is_owners_profit(other) == _is_owners_profit(item)
            and _entity_set(other, aliases) == _entity_set(item, aliases)
            and (_heading_sub_entity(con, other, aliases) or "") == (_heading_sub_entity(con, item, aliases) or ""))


def _own_deck_prints(con, item: dict, value: Decimal, dim: str, aliases) -> tuple[dict | None, bool]:
    """The row of the operand's own deck that already prints the later amount for this measure and period, and whether
    it is the operand's own line. Such an amount is not new, so the later deck restates nothing."""
    group, loose = _measure_group(item.get("metric"), None), None
    cur = con.execute(
        "SELECT f.* FROM fact f JOIN deck d ON d.id=f.deck_id WHERE LOWER(d.sha256)=? AND f.period_end=? "
        "AND f.period_type=? AND f.id<>? AND f.not_a_fact IS NULL AND f.doubt IS NULL ORDER BY f.id",
        (str(item.get("deck_sha256") or "").lower(), item.get("period_end"), item.get("period_type"), item.get("fact_id") or -1))
    names = [c[0] for c in cur.description]
    for row in cur.fetchall():
        o = dict(zip(names, row))
        v = _scalar_money_or_num(o.get("amount"), o.get("unit"), o.get("scale"), o.get("currency"))
        if v and v[2] == dim and abs(v[0] - value) <= max(Decimal("0.0005") * abs(value), v[1]):
            if _same_line(con, item, o, aliases):
                return o, True
            if loose is None and group is not None and _measure_group(o.get("metric"), None) == group:
                loose = o
    return loose, False


def _restated_in_later_deck(con, item: dict, as_of, basis_overlay: dict,
                            has_figure_seen: bool, aliases, part_scopes: set,
                            operand_ids: frozenset = frozenset(),
                            superseded: dict | None = None) -> tuple[str, dict] | None:
    """Detect whether a strictly newer PIT-visible deck restates `item`'s comparative.

    Returns ("clear", info) to refuse (stated fact) or ("probable", info) to answer with
    an alternative and "not sure" (when measure, scope, basis, or bridge precedence is only
    probable), or None.
    """
    pend = item.get("period_end")
    ptype = item.get("period_type")
    isin = str(item.get("isin") or "").strip().upper()
    stored_item = item.get("_stored") or {}
    item_known = stored_item.get("known_at") or item.get("filed_date")
    if not (pend and ptype and isin and item_known):
        return None
    if item.get("_range_parsed") is not None or units.parse_range_bound(item.get("amount_raw")) is not None:
        return None
    if _eff_nature(item.get("nature")) != "actual" or item.get("is_adjusted"):
        return None
    if item.get("fact_id") is not None and (stored_item.get("check_result") or "") != "passed":
        return None
    mine = _scalar_money_or_num(item.get("amount_raw"), item.get("unit_raw"),
                                stored_item.get("scale"), item.get("currency_raw"))
    if mine is None:
        return None
    item_val, tol_a, item_dim, item_cur = mine
    item_dt = store.exam_eval.parse_pit_timestamp(item_known, role="filed_date")
    if item_dt is None:
        return None
    old_sha = str(item.get("deck_sha256") or "").strip().lower()
    sup = superseded if superseded is not None else _superseded_shas(con, as_of)
    try:
        decks = con.execute(
            "SELECT id, sha256, known_at, company_name, symbol, fact_lo, fact_hi FROM deck "
            "WHERE UPPER(isin)=? AND COALESCE(duplicate,'no')='no' AND LOWER(sha256)<>?",
            (isin, old_sha),
        ).fetchall()
    except sqlite3.Error:
        try:
            decks = [(*r, None, None) for r in con.execute(
                "SELECT id, sha256, known_at, company_name, symbol FROM deck "
                "WHERE UPPER(isin)=? AND COALESCE(duplicate,'no')='no' AND LOWER(sha256)<>?",
                (isin, old_sha),
            ).fetchall()]
        except sqlite3.Error:
            return None
    later_decks = []
    for did, dsha, dknown, dcomp, dsym, flo, fhi in decks:
        sha_l = str(dsha or "").strip().lower()
        if not sha_l or sha_l in sup or not _live_cutoff_predicate(dknown, as_of):
            continue
        ddt = store.exam_eval.parse_pit_timestamp(dknown, role="filed_date")
        if ddt is None or ddt <= item_dt:
            continue
        later_decks.append((ddt, int(did), sha_l, str(dknown), dcomp, dsym, flo, fhi))
    if not later_decks:
        return None
    later_decks.sort(key=lambda x: (x[0], x[1]), reverse=True)
    extra_seen = " AND COALESCE(f.figure_seen,'text')='text'" if has_figure_seen else ""
    by_deck: dict[int, list[dict]] = {}
    try:
        for _ddt, did, _dsha, _dknown, _dcomp, _dsym, flo, fhi in later_decks:
            if flo is not None and fhi is not None:
                cur = con.execute(
                    f"SELECT f.*, d.sha256 AS deck_sha256, d.known_at AS deck_known_at, "
                    f"d.company_name AS deck_company_name, d.symbol AS deck_symbol "
                    f"FROM fact f JOIN deck d ON d.id=f.deck_id "
                    f"WHERE f.id BETWEEN ? AND ? AND f.deck_id=? AND f.period_end=? AND f.period_type=? "
                    f"AND f.not_a_fact IS NULL AND f.doubt IS NULL AND COALESCE(f.check_result,'')='passed'"
                    f"{extra_seen}",
                    (int(flo), int(fhi), did, pend, ptype),
                )
            else:
                cur = con.execute(
                    f"SELECT f.*, d.sha256 AS deck_sha256, d.known_at AS deck_known_at, "
                    f"d.company_name AS deck_company_name, d.symbol AS deck_symbol "
                    f"FROM fact f JOIN deck d ON d.id=f.deck_id "
                    f"WHERE f.deck_id=? AND f.period_end=? AND f.period_type=? "
                    f"AND f.not_a_fact IS NULL AND f.doubt IS NULL AND COALESCE(f.check_result,'')='passed'"
                    f"{extra_seen}",
                    (did, pend, ptype),
                )
            cols = [c[0] for c in cur.description]
            rows_d = [dict(zip(cols, row)) for row in cur.fetchall()]
            if rows_d:
                by_deck[did] = rows_d
    except sqlite3.Error:
        return None
    if not by_deck:
        return None

    item_pstart = item.get("period_start")
    item_mkind = item.get("measure_kind") or "unknown"
    item_mg = _measure_group(item.get("metric"), item.get("measure_id"))
    item_mk = _metric_kind(item.get("metric"))
    item_nkey = _norm_measure_key(item.get("metric"), None)  # words, as for the later deck's line below
    item_entities = _entity_set(item, aliases)
    item_owners = _is_owners_profit(item)
    item_minority = bool(_MINORITY_RE.search(str(item.get("metric") or "")))
    item_basis = (item.get("basis") or "").strip().lower() or None
    if item_basis not in ("consolidated", "standalone"):
        item_basis = None
    item_scope = item.get("scope") or (item.get("_effective_scope") if item.get("_effective_scope") == "company" else None)
    item_scope = (str(item_scope).strip().lower() or None) if item_scope else None
    item_qual = str(stored_item.get("qualifiers") or item.get("qualifiers_text") or "")
    item_reg = str(stored_item.get("region") or item.get("region") or "")
    item_head = str(_page_meta(con, item).get("slide_heading") or "")
    item_text = f"{item.get('metric') or ''} {item_qual} {item_reg} {item_head}"
    item_sig = _signals(item_text)
    item_bmarks = _basis_markers(item_text)
    item_cf = bool(_CASH_FLOW_RE.search(f"{item_head} {item_reg}"))
    item_imp = bool(_IMPACT_RE.search(f"{stored_item.get('period') or item.get('period_raw') or ''} {item_qual}"))
    item_inc, item_exc = _incl_excl(item_text)
    item_before_exc = bool(_BEFORE_EXCEPTIONAL_RE.search(f"{item.get('metric') or ''} {item_qual}"))
    item_exc_line = bool(_EXCEPTIONAL_ITEM_RE.search(str(item.get("metric") or "")))
    item_topic = _heading_topic_words(item_head, item.get("company_name"), item.get("symbol"), aliases)
    item_mat = None
    item_sub = None
    probable_best: dict | None = None

    for _ddt, did, dsha, dknown, _dcomp, _dsym, _flo, _fhi in later_decks:
        rows = by_deck.get(did) or []
        if not rows:
            continue
        changed_cands: list[tuple[tuple, str, dict]] = []
        has_unchanged_match = False
        unchanged_marked_old = False
        for o in rows:
            oid = int(o["id"])
            if oid == item.get("fact_id") or oid in operand_ids:
                continue
            if item_pstart and o.get("period_start") and str(o["period_start"]) != str(item_pstart):
                continue
            if _eff_nature(o.get("nature")) != "actual":
                continue
            o_qual = str(o.get("qualifiers") or "")
            o_ev = str(o.get("evidence") or "")
            o_metric = str(o.get("metric") or "")
            if _ADJUSTED_HINTS.search(f"{o_metric} {o_qual} {o_ev}"):
                continue
            if bool(_BEFORE_EXCEPTIONAL_RE.search(f"{o_metric} {o_qual}")) != item_before_exc:
                continue
            if bool(_EXCEPTIONAL_ITEM_RE.search(o_metric)) != item_exc_line:
                continue
            o_period = str(o.get("period") or "")
            if _VARIANCE_RE.search(f"{o_period} {o_qual}"):
                continue
            if bool(_IMPACT_RE.search(f"{o_period} {o_qual}")) != item_imp:
                continue
            cand_val = _scalar_money_or_num(o.get("amount"), o.get("unit"), o.get("scale"), o.get("currency"))
            if cand_val is None:
                continue
            c_val, tol_b, c_dim, c_cur = cand_val
            if c_dim != item_dim:
                continue
            if c_dim == "money" and (bool(c_cur) != bool(item_cur) or (c_cur and item_cur and c_cur != item_cur)):
                continue
            o_mkind = measures.classify_measure_kind(
                o_metric, unit_raw=str(o.get("unit") or o.get("scale") or ""),
                currency_raw=str(o.get("currency") or ""), figure_kind=str(o.get("figure_kind") or ""),
                amount_raw=str(o.get("amount") or ""),
            )
            if o_mkind != item_mkind:
                continue
            cand_mg = _measure_group(o_metric, None)
            cand_mk = _metric_kind(o_metric)
            cand_nkey = _norm_measure_key(o_metric, None)
            prob: list[str] = []
            if cand_mg != item_mg:
                if cand_mg in _OPERATING_REVENUE_GROUPS and item_mg in _OPERATING_REVENUE_GROUPS:
                    prob.append("measure")
                else:
                    continue
            elif item_mg is None:
                if cand_nkey != item_nkey:
                    continue
                if cand_mk != item_mk:
                    prob.append("measure")
            elif cand_mk != item_mk:
                prob.append("measure")
            o_reg = str(o.get("region") or "")
            o_early_sig = _signals(f"{o_metric} {o_qual} {o_reg}")
            if any(k in item_sig and k in o_early_sig and item_sig[k] != o_early_sig[k]
                   for k in ("gross_net", "currency_basis", "continuation", "geo", "plant")):
                continue
            if _is_owners_profit({**o, "_stored": o}) != item_owners:
                continue
            if bool(_MINORITY_RE.search(o_metric)) != item_minority:
                continue
            ov = _overlay_for_fact(basis_overlay, oid, dsha, int(o["page"]))
            o_basis = ((ov["basis_value"] if ov else o.get("basis_value")) or "").strip().lower() or None
            if o_basis not in ("consolidated", "standalone"):
                o_basis = None
            if item_basis and o_basis and item_basis != o_basis:
                continue
            o_scope = (str(o.get("scope_value") or "").strip().lower() or None)
            o_hint = (str(o.get("hint_scope_value") or "").strip().lower() or None)
            if item_scope in part_scopes and o_scope in part_scopes:
                if store.norm_label(o.get("scope_name")) != store.norm_label(item.get("scope_name")):
                    continue
            elif item_scope in part_scopes or o_scope in part_scopes:
                continue
            elif o_hint in part_scopes and not measures.is_issuer_itself(
                    o.get("hint_scope_name"), o.get("deck_company_name") or item.get("company_name"),
                    o.get("deck_symbol") or item.get("symbol"), list(aliases)):
                if item_scope == "company" or not item_entities:
                    continue
            elif item_scope != o_scope:
                prob.append("scope")
            other = {
                **o, "_stored": o,
                "company_name": o.get("deck_company_name") or item.get("company_name"),
                "symbol": o.get("deck_symbol") or item.get("symbol"),
                "scope": o_scope, "scope_name": o.get("scope_name"),
                "fact_id": oid, "amount_raw": o.get("amount"),
                "basis": o_basis, "qualifiers_text": o_qual, "evidence_text": o_ev,
                "unit_raw": o.get("unit") or o.get("scale") or "",
                "currency_raw": o.get("currency") or "",
            }
            o_head = str(_page_meta(con, other).get("slide_heading") or "")
            o_text = f"{o_metric} {o_qual} {o_reg} {o_head}"
            if bool(_CASH_FLOW_RE.search(f"{o_head} {o_reg}")) != item_cf:
                continue
            o_inc, o_exc = _incl_excl(o_text)
            if (item_inc & o_exc) or (item_exc & o_inc):
                continue
            o_bmarks = _basis_markers(o_text)
            if item_basis and not o_basis:
                if o_bmarks == {"standalone" if item_basis == "consolidated" else "consolidated"}:
                    continue
                prob.append("basis")
            elif o_basis and not item_basis:
                if item_bmarks == {"standalone" if o_basis == "consolidated" else "consolidated"}:
                    continue
                prob.append("basis")
            elif not item_basis and not o_basis:
                if len(item_bmarks) == 1 and len(o_bmarks) == 1 and item_bmarks != o_bmarks:
                    continue
                if bool(item_bmarks) != bool(o_bmarks):
                    prob.append("basis")
            if _entity_set(other, aliases) != item_entities:
                continue
            if item_sub is None:
                item_sub = _heading_sub_entity(con, item, aliases) or ""
            o_sub = _heading_sub_entity(con, other, aliases) or ""
            if o_sub != item_sub:
                continue
            o_topic = _heading_topic_words(o_head, other.get("company_name"), other.get("symbol"), aliases)
            if o_topic != item_topic:
                continue
            if item_mat is None:
                item_mat = _maturity(con, item)
            o_mat = _maturity(con, other)
            if o_mat != item_mat or "unclear" in o_mat or "unclear" in item_mat:
                continue
            diff = abs(c_val - item_val)
            tol = max(Decimal("0.005") * abs(item_val), tol_a + tol_b)
            if diff <= tol:
                has_unchanged_match = True
                if _OLD_REPORTED_RE.search(f"{o_metric} {o_qual} {o_reg} {o_ev}") or _RECON_BRIDGE_RE.search(f"{o_head} {o_reg}"):
                    unchanged_marked_old = True
                continue
            if _printed_otherwise(con, other):
                continue
            has_restated_mark = bool(_RESTATED_HINT_RE.search(f"{o_metric} {o_qual} {o_ev}"))
            is_primary = bool(_RESULT_TABLE_RE.search(f"{o_head} {o_reg}")) and not bool(_RECON_BRIDGE_RE.search(f"{o_head} {o_reg}"))
            score = (1 if has_restated_mark else 0, 1 if is_primary else 0, 0 if prob else 1, -int(o["page"]), -oid)
            new_unit = str(o.get("unit") or o.get("scale") or "").strip()
            new_disp = f"{o.get('amount')} {new_unit}".strip()
            old_unit = str(item.get("unit_raw") or stored_item.get("scale") or "").strip()
            old_disp = f"{item.get('amount_raw')} {old_unit}".strip()
            label = next((str(x).strip() for x in (o.get("entity"), o.get("region"), o_head, o_metric) if x and str(x).strip()), o_metric)
            info = {
                "old_id": item.get("fact_id"),
                "old_disp": old_disp,
                "old_sha": old_sha,
                "new_id": oid,
                "new_disp": new_disp,
                "new_sha": dsha,
                "new_page": int(o["page"]),
                "new_date": str(dknown)[:10],
                "value": c_val,
                "amount": str(o.get("amount") or ""),
                "unit": new_unit,
                "currency": str(o.get("currency") or ""),
                "period": o_period,
                "label": label,
                "heading": o_head,
                "has_restated_mark": has_restated_mark,
                "is_primary": is_primary,
                "probable_reasons": list(dict.fromkeys(prob)),
            }
            changed_cands.append((score, "probable" if prob else "clear", info))
        if not changed_cands:
            continue
        changed_cands.sort(key=lambda x: x[0], reverse=True)
        _score, kind, best = changed_cands[0]
        if kind == "clear" and has_unchanged_match and not best["has_restated_mark"] and not unchanged_marked_old:
            kind = "probable"
            best["probable_reasons"].append("later deck prints both old and new amounts")
        if kind == "clear" and _EBITDA_RE.search(str(item.get("metric") or "")) and _is_other_income(
                rows, abs(best["value"] - item_val), item_dim, tol_a):
            kind = "probable"  # a change of definition, not of the figure
            best["probable_reasons"].append("the difference equals the later deck's other income: one EBITDA may include it")
        # a doubtful match is noise when the later deck still prints the old amount for the same line
        if kind == "probable" and _score[2] == 0 and any(
                (v := _scalar_money_or_num(o.get("amount"), o.get("unit"), o.get("scale"), o.get("currency")))
                and v[2] == item_dim and abs(v[0] - item_val) <= max(Decimal("0.005") * abs(item_val), tol_a + v[1])
                and _same_line(con, item, o, aliases) for o in rows):
            continue
        if kind == "clear":
            best["own"], same = _own_deck_prints(con, item, best["value"], item_dim, aliases)
            if best["own"] is None or same:
                return "clear", best
            best["probable_reasons"].append(
                f"this deck itself prints that amount on p{best['own']['page']}, perhaps for another part or basis")
        if probable_best is None:
            probable_best = best
    if probable_best is not None:
        return "probable", probable_best
    return None


def _registered_name_key(name: Any) -> str:
    """Whole registered name for equality only. Neutral: letter case, spacing, "&" = "and", and the
    spelling of a legal word (Ltd. = Limited, with or without a comma before it). Everything else counts:
    all other punctuation, words, scripts, places, numbers and legal forms (LLC)."""
    out: list[str] = []
    for word in unicodedata.normalize("NFC", str(name or "")).lower().replace("&", " and ").split():
        bare = word.rstrip(".,")
        if bare in _LEGAL_WORDS:
            if out and len(out[-1]) > 1:
                out[-1] = out[-1].removesuffix(",")
            word = _LEGAL_SPELLINGS.get(bare, bare)
        out.append(word)
    return " ".join(out)


_PER_DE_NOM_RE = re.compile(
    r"(?i)(?:^|\s+)per\s+([A-Za-z][A-Za-z0-9'\- ]+(?:/[A-Za-z][A-Za-z0-9'\- ]*)*)\s*$"
)
_PERIOD_TYPE_REFUSE_OPS = {"sum", "delta", "pct_change", "margin_pct", "spread_bps", "rank",
                           "guidance_vs_actual", "guidance_pct_diff"}
_PERIOD_END_REFUSE_OPS = {"margin_pct", "spread_bps", "guidance_vs_actual", "guidance_pct_diff", "rank"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _table_columns(con: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {str(r[1]) for r in con.execute(f"PRAGMA table_info({table})").fetchall()}
    except sqlite3.OperationalError:
        return set()


def _dict_row(con: sqlite3.Connection, sql: str, params: tuple = ()) -> dict:
    """Fetch one row with every column the store currently holds (including new columns)."""
    try:
        cur = con.execute(sql, params)
    except sqlite3.Error:
        return {}
    row = cur.fetchone()
    if row is None:
        return {}
    if isinstance(row, sqlite3.Row):
        return {str(k): row[k] for k in row.keys()}
    cols = [str(d[0]) for d in (cur.description or [])]
    return {cols[i]: row[i] for i in range(min(len(cols), len(row)))}


def _stored_fields_for_fact(con: sqlite3.Connection, fid: int, fallback: dict | None = None) -> dict:
    """All raw stored columns for one fact: fact row, presentation view, deck and read row.

    `SELECT *` is deliberate: a column added to the store later is compared without editing
    the calculator.  Exemptions live in `DIFFERENCE_EXEMPTIONS` with their reasons.
    """
    stored = _dict_row(con, "SELECT * FROM fact WHERE id=?", (fid,))
    if not stored and fallback:
        stored = {**fallback}
    view = _dict_row(con, "SELECT * FROM presentation_fact_all WHERE fact_id=?", (fid,))
    for k, v in view.items():
        stored.setdefault(k, v)
    deck_id = stored.get("deck_id")
    if deck_id is not None:
        deck = _dict_row(con, "SELECT * FROM deck WHERE id=?", (deck_id,))
    else:
        deck_sha = stored.get("sha256") or (fallback or {}).get("sha256")
        deck = _dict_row(con, "SELECT * FROM deck WHERE sha256=?", (deck_sha,))
    for k, v in deck.items():
        stored.setdefault(k, v)
    read_id = stored.get("read_id")
    if read_id is not None:
        read = _dict_row(con, "SELECT * FROM read WHERE id=?", (read_id,))
        for k, v in read.items():
            stored.setdefault(k, v)
    return stored


def _live_cutoff_predicate(known_at: str | None, as_of: str | None) -> bool:
    if not as_of:
        return True
    if not known_at:
        return False
    return store.deck_known_by(known_at, as_of)


def _superseded_shas(con: sqlite3.Connection, as_of: str | None) -> dict[str, tuple[str, str]]:
    """Return {old_sha: (new_sha, from_known_at)} for replacements live on or before as_of."""
    if "replaced_by" not in {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}:
        return {}
    out: dict[str, tuple[str, str]] = {}
    for old_sha, new_sha, from_ka in con.execute("SELECT sha256, new_sha256, from_known_at FROM replaced_by"):
        if not old_sha or not new_sha:
            continue
        if as_of is None or _live_cutoff_predicate(from_ka, as_of):
            out[str(old_sha).lower()] = (str(new_sha).lower(), str(from_ka or ""))
    return out


def _validate_sha_filter(sha: str | None) -> str | None:
    if sha is None:
        return None
    s = str(sha).strip().lower()
    if not s or len(s) > 64 or not _HEX_RE.fullmatch(s):
        raise ValueError(f"invalid sha256 or prefix (hex only, no wildcards): {sha!r}")
    return s


def _load_basis_overlay(basis_db: Path | str | None, as_of: str | None) -> dict[int, dict]:
    """Read PIT-eligible matched-to-filing fact overlays from basis_match.db with (sha256, page) identity."""
    if not basis_db or not Path(basis_db).is_file():
        return {}
    bcon = connect_ro(basis_db)
    try:
        tbls = {r[0] for r in bcon.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "basis_match_fact" not in tbls:
            return {}
        cols = _table_columns(bcon, "basis_match_fact")
        fdate_col = "filing_date" if "filing_date" in cols else ("basis_filing_date" if "basis_filing_date" in cols else None)
        basis_col = "basis_value" if "basis_value" in cols else ("basis" if "basis" in cols else None)
        sha_col = "deck_sha256" if "deck_sha256" in cols else ("sha256" if "sha256" in cols else None)
        page_col = "page" if "page" in cols else None
        if not basis_col or "fact_id" not in cols or not sha_col or not page_col:
            return {}
        sel = (
            f"SELECT fact_id, {basis_col}, {fdate_col if fdate_col else 'NULL'}, "
            f"{sha_col}, {page_col} FROM basis_match_fact"
        )
        out: dict[int, dict] = {}
        for fid, bval, fdate, dsha, pg in bcon.execute(sel):
            if not bval or not dsha or pg is None or fid is None:
                continue
            if as_of and not store.basis_known_by(fdate, as_of):
                continue
            out[int(fid)] = {
                "basis_value": str(bval).strip().lower(),
                "basis_source": "matched to filing",
                "basis_filing_date": str(fdate) if fdate else None,
                "deck_sha256": str(dsha).strip().lower(),
                "page": int(pg),
            }
        return out
    finally:
        bcon.close()


def _overlay_for_fact(basis_overlay: dict[int, dict], fid: int, deck_sha: str, page: int) -> dict | None:
    ov = basis_overlay.get(fid)
    if not ov:
        return None
    ov_sha = str(ov.get("deck_sha256") or "").strip().lower()
    ov_page = ov.get("page")
    if not ov_sha or ov_page is None:
        return None
    if ov_sha != str(deck_sha).strip().lower():
        return None
    if int(ov_page) != int(page):
        return None
    return ov


def _is_unconfirmed_source(value) -> bool:
    s = str(value or "").strip().lower()
    return s == "deck_default" or s.startswith("hint_") or s.startswith("unsettled:") or "labels3" in s


_CUSTOM_UNIT_OK_RE = re.compile(r"^[A-Za-z][A-Za-z0-9\s\-]{0,30}$")
_CUSTOM_UNIT_FORBIDDEN_RE = re.compile(
    r"(?i)(?:₹|\$|€|£|%|/|\\|\b(?:rs|rupees?|dollars?|euros?|pounds?|yen|yuan|won|dirhams?|riyals?|"
    r"francs?|pesos?|reais|rand|ringgit|baht|dong|rupiah|shillings?|naira|taka|kron[ae]r?|zloty|lira|shekels?|dinars?|"
    r"crore|crores|cr|crs|lakh|lakhs|lac|lacs|million|millions|mn|mns|mln|"
    r"billion|billions|bn|bln|thousand|k|bps|bp|per|percent|percentage)\b)"
)


def _custom_unit_stem(unit_raw: str) -> tuple[str, str] | None:
    """Return (display_lower, canonical_stem) for a clean domain count noun (e.g. coaches/labs/beds), else None.

    General morphological normalization (no hardcoded nouns): possessive/plural abbreviation
    forms ("PSC's"/"PSCs" -> "psc", "ATM's"/"ATMs" -> "atm", "SKU's"/"SKUs" -> "sku"),
    parenthesised abbreviation units ("Patient Service Centers (PSCs)"), generic English
    plurals, and centre/center equivalence. ISO currency codes -- including possessive and
    plural spellings ("USD's", "XCG's", "USDs", "INR's") -- are never count units.
    """
    s = " ".join(str(unit_raw or "").strip().replace("\u2019", "'").split())
    if not s:
        return None
    paren = re.fullmatch(r".+?\s*\(([^)]+)\)", s)
    candidate = paren.group(1).strip() if paren else s
    if any(tok.upper() in units._ALL_ISO_4217 for tok in re.findall(r"[A-Za-z]+", candidate)):
        return None
    if _CUSTOM_UNIT_FORBIDDEN_RE.search(candidate):
        return None
    norm_tokens: list[str] = []
    for tok in candidate.split():
        t = tok[:-2] if tok.lower().endswith("'s") else tok[:-1] if tok.endswith("'") else tok
        norm_tokens.append(t)
    norm = " ".join(norm_tokens)
    if not norm or not _CUSTOM_UNIT_OK_RE.fullmatch(norm):
        return None
    if len(norm_tokens) >= 2 and any(re.fullmatch(r"[A-Z]{3}", p) for p in norm_tokens):
        return None
    low = norm.lower()
    if low.endswith("ies") and len(low) > 4:
        stem = low[:-3] + "y"
    elif low.endswith(("ches", "shes", "xes", "zes", "sses")) and len(low) > 4:
        stem = low[:-2]
    elif low.endswith("s") and not low.endswith("ss") and len(low) > 3:
        stem = low[:-1]
    else:
        stem = low
    if stem.endswith("center"):
        stem = stem[:-6] + "centre"
    last = stem.split()[-1] if stem.split() else ""
    if stem.upper() in units._ALL_ISO_4217 or last.upper() in units._ALL_ISO_4217:
        return None
    return low, stem


def _normalize_custom_unit(dec: Decimal, unit_raw: str, currency_raw: str) -> dict | None:
    if str(currency_raw or "").strip():
        return None
    parsed = _custom_unit_stem(unit_raw)
    if not parsed:
        return None
    low, stem = parsed
    return {
        "value": dec,
        "unit": low,
        "factor": Decimal(1),
        "currency": None,
        "unit_family": f"custom:{stem}",
        "dimension": f"custom:{stem}",
    }


_COUNT_NOUN_RE = re.compile(
    r"(?i)\b(labs?|stores?|beds?|coaches?|centres?|centers?|outlets?|branches?|clinics?|"
    r"hospitals?|offices?|counters?|rooms?|keys?|units?|wagons?|vehicles?|customers?|subscribers?)\b"
)


def _count_noun_from_metric(metric) -> tuple[str, str] | None:
    """Return (display_noun_lower, stem) when a metric clearly names one operational count noun."""
    text = str(metric or "")
    if _FINANCIAL_HINTS.search(text):
        return None
    m = _COUNT_NOUN_RE.search(text)
    if m:
        parsed = _custom_unit_stem(m.group(1))
        if parsed:
            low, stem = parsed
            return low, stem
    # Abbreviation count nouns in the metric itself ("No. of PSCs", "(PSC's)", "ATMs").
    for cand in re.findall(r"\b([A-Z]{2,}(?:'s|s)?)\b", text):
        parsed = _custom_unit_stem(cand)
        if parsed:
            low, stem = parsed
            return low, stem
    return None


def _out_num(d: Decimal, places: int = 4) -> float:
    """Output float at `places` dp, but never round a non-zero result to 0.0 (full precision kept).

    Values below 0.01 keep full precision so distinct interval endpoints (e.g. 0.000051 vs
    0.000149) never collapse to one rounded number.
    """
    if d == 0:
        return 0.0
    if abs(d) < Decimal("0.01"):
        return float(d)
    rp = round(d, places)
    return float(rp) if rp != 0 else float(d)


def _round_interval(lo: Decimal, hi: Decimal, base_decimals: int = 4,
                      max_decimals: int = 12) -> tuple[Decimal, Decimal, int]:
    """Smallest precision >= base_decimals keeping non-zero/distinct endpoints distinct.

    Shared by numeric interval outputs and display strings so neither ever collapses
    distinct endpoints or turns a tiny non-zero endpoint into 0/-0. When even max_decimals
    would still collapse (endpoints below 1e-max_decimals), returns the exact unrounded
    endpoints with d=-1 -- NEVER [0.0, 0.0] or equal endpoints for distinct inputs.
    """
    for d in range(base_decimals, max_decimals + 1):
        rl, rh = round(lo, d), round(hi, d)
        if lo != 0 and rl == 0:
            continue
        if hi != 0 and rh == 0:
            continue
        if lo != hi and rl == rh:
            continue
        return (Decimal(0) if rl == 0 else rl), (Decimal(0) if rh == 0 else rh), d
    return lo, hi, -1


def _interval_pair(lo: Decimal, hi: Decimal) -> tuple[float, float, str, str]:
    """(lo_float, hi_float, 'lo to hi', '[lo, hi]') with one shared precision decision.

    Exact-fallback endpoints (sub-1e-12) display via repr (significant/scientific digits,
    distinct and non-zero strings); normally-rounded endpoints display trimmed decimals.
    """
    rl, rh, d = _round_interval(lo, hi)
    if d < 0:
        flo, fhi = float(lo), float(hi)
        return flo, fhi, f"{flo!r} to {fhi!r}", f"[{flo!r}, {fhi!r}]"
    flo = float(rl) if rl != 0 else 0.0
    fhi = float(rh) if rh != 0 else 0.0
    slo, shi = _fmt_interval_endpoint(rl), _fmt_interval_endpoint(rh)
    return flo, fhi, f"{slo} to {shi}", f"[{slo}, {shi}]"


def _fmt_interval_endpoint(x: Decimal) -> str:
    if x == 0:
        return "0"
    return format(x.normalize(), "f")


def _fmt_val(d: Decimal, places: int = 4) -> str:
    """Precision-preserving formula formatting: never `0.0000`/`-0.0000` for a non-zero value."""
    if d == 0:
        return "0"
    rp = round(d, places)
    if rp != 0:
        return format(rp, "f")
    return format(d.normalize(), "f")


def _meta_end(meta: dict) -> str | None:
    part, cal, yr = meta.get("part"), meta.get("cal"), meta.get("year")
    if not part or yr is None:
        return None
    yr = int(yr)
    if cal == "cy":
        table = {"q1": (yr, 3, 31), "q2": (yr, 6, 30), "q3": (yr, 9, 30), "q4": (yr, 12, 31),
                 "h1": (yr, 6, 30), "9m": (yr, 9, 30), "fy": (yr, 12, 31)}
    else:  # Indian fiscal year ending 31 Mar of `yr`
        table = {"q1": (yr - 1, 6, 30), "q2": (yr - 1, 9, 30), "q3": (yr - 1, 12, 31), "q4": (yr, 3, 31),
                 "h1": (yr - 1, 9, 30), "9m": (yr - 1, 12, 31), "fy": (yr, 3, 31)}
    got = table.get(part)
    return f"{got[0]:04d}-{got[1]:02d}-{got[2]:02d}" if got else None


# "Profit for the period (V) = (III - IV)": the row's number and how the statement adds it up
_ROW_FORMULA_RE = re.compile(r"(?i)\s*\((?:[ivxl]+|\d{1,2}|[a-z])\)\s*=\s*\(?\s*(?:[ivxl]+|\d{1,2}|[a-z])(?:\s*[-–+]\s*(?:[ivxl]+|\d{1,2}|[a-z]))*\s*\)?\s*$")


def _metric_mods(item: dict) -> tuple:
    m = _ROW_FORMULA_RE.sub(" ", str(item.get("metric") or "").lower()).strip()
    parts = re.split(r"\s[-–—]\s", m)
    suffix = " ".join(re.findall(r"[a-z0-9]+", parts[-1])) if len(parts) > 1 else ""
    geo = tuple(sorted(set(re.findall(
        r"\b(?:india|domestic|export|exports|overseas|international|usa|america|americas|apac|emea|europe|china)\b", m))))
    return (bool(re.search(r"\bgross\b", m)), bool(re.search(r"\bnet\b(?! (?:sales|turnover)\b)", m)),
            bool(re.search(r"\b(?:excluding|excl)\b|\bex\s*-", m)), geo, suffix)


_GEOS = {
    "usa": "usa", "america": "usa", "americas": "usa", "united states": "usa", "india": "india", "indian": "india",
    "domestic": "india", "bharat": "india", "china": "china", "chinese": "china", "japan": "japan", "japanese": "japan",
    "europe": "europe", "european": "europe", "eu": "europe", "uk": "europe", "britain": "europe", "asia": "apac",
    "apac": "apac", "emea": "emea", "africa": "africa", "middle east": "middle east", "uae": "middle east",
    "australia": "australia", "canada": "canada", "singapore": "singapore", "malaysia": "malaysia",
    "indonesia": "indonesia", "export": "international", "exports": "international", "overseas": "international",
    "international": "international", "global": "international", "worldwide": "international"}
_GEO_RE = re.compile(r"\b(?:" + "|".join(re.escape(k) for k in sorted(_GEOS, key=len, reverse=True)) + r")\b")
_CURRENCIES = {
    "₹": "inr", "`": "inr", "rs": "inr", "inr": "inr", "rupee": "inr", "rupees": "inr", "$": "usd", "usd": "usd",
    "dollar": "usd", "dollars": "usd", "€": "eur", "eur": "eur", "euro": "eur", "euros": "eur", "£": "gbp",
    "gbp": "gbp", "pound": "gbp", "pounds": "gbp", "jpy": "jpy", "yen": "jpy", "aed": "aed", "sgd": "sgd",
    "aud": "aud", "cad": "cad", "chf": "chf", "rmb": "rmb", "cny": "cny"}
_CURRENCY_RE = re.compile(
    r"₹|`|\$|€|£|\b(?:rupees?|inr|rs|dollars?|usd|euros?|eur|pounds?|gbp|jpy|yen|aed|sgd|aud|cad|chf|rmb|cny)\b")
_PERIOD_RE = re.compile(r"\b(?:q[1-4]|h[12])\s*(?:fy|cy)?\s*['\-]?\s*(?:\d{2,4})?\b|\b(?:fy|cy)\s*['\-]?\s*\d{2,4}\b")
_DATE_RE = re.compile(r"\b(?:\d{1,2}(?:st|nd|rd|th)?\s+)?(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{4}\b")
_BASIS_RE = re.compile(r"\b(standalone|consolidated)\b")
_CONT_RE = re.compile(r"\b(continuing|discontinued?)\b")
_PLANT_RE = re.compile(r"\b(?:plant|factory|unit|line|facility|site|depot)\s*(?:no\.?\s*|number\s*|#\s*|-\s*)?([a-z0-9]+)\b")
_INC_RE = re.compile(r"\b(?:including|includes?|included|incl\.?)\b")
_EXC_RE = re.compile(r"\b(?:excluding|excludes?|excluded|excl\.?)\b|\bex-[a-z0-9]")
_EXCL_TARGET_RE = re.compile(r"\b(?:excluding|excludes?|excluded|excl\.?)\s+([a-z0-9][a-z0-9\-&/ ]*)")
_EX_TARGET_RE = re.compile(r"\bex-([a-z0-9]+)")
_EX_STOP = frozenset("the of in and or a an to for on items item".split())


def _signals(text) -> dict:
    low = " ".join(str(text or "").lower().split())
    sig = {
        "plant": {m.group(1) for m in _PLANT_RE.finditer(low)
                  if m.group(1).isdigit() or len(m.group(1)) == 1},
        "geo": {_GEOS[m.group(0)] for m in _GEO_RE.finditer(low)},
        "currency": {_CURRENCIES[m.group(0)] for m in _CURRENCY_RE.finditer(low)},
        "period": {re.sub(r"\W", "", m.group(0)) for m in _PERIOD_RE.finditer(low)},
        "date": {re.sub(r"\W", "", m.group(0)) for m in _DATE_RE.finditer(low)},
        "basis": {m.group(1) for m in _BASIS_RE.finditer(low)},
        "continuation": {"discontinued" if m.group(1).startswith("discontinue") else m.group(1)
                         for m in _CONT_RE.finditer(low)},
        "gross_net": {k for k in ("gross", "net") if re.search(rf"\b{k}\b", low)},
        "currency_basis": ({"constant"} if re.search(r"\bconstant\s+currency\b", low) else set())
        | ({"reported"} if re.search(r"\b(?:reported|as\s+reported)\b", low) else set()),
        "polarity": ({"including"} if _INC_RE.search(low) else set())
        | ({"excluding"} if _EXC_RE.search(low) else set()),
        "exclusions": {t for m in _EXCL_TARGET_RE.finditer(low)
                       for t in re.findall(r"[a-z0-9]+", m.group(1)) if t not in _EX_STOP}
        | {m.group(1) for m in _EX_TARGET_RE.finditer(low)},
    }
    return {k: frozenset(v) for k, v in sig.items() if v}


def _pair_conflicts(a: dict, b: dict) -> set[str]:
    return {k for k in a.keys() & b.keys() if a[k] != b[k]}


_UNIT_HINT_RE = re.compile(r"(?i)(?:[₹$€£`]|\b(?:rs\.?|inr|usd|eur|gbp|jpy|aed|sgd|aud|cad|chf|rmb|cny|crores?|crs?|lakhs?|lacs?|millions?|mns?|mn|billions?|bn|bln|thousands?|kg|mt|kt|mmt|mtpa|ktpa|mmtpa|mw|gw|mwh|gwh|kwh|sq\.?\s*ft|sqft|msf|percent|pct|bps)\b)")
_SCALE_TOKEN_RE = re.compile(r"(?i)\b(?:crores?|crs?|lakhs?|lacs?|millions?|mns?|mn|billions?|bn|bln|thousands?|k)\b")


def _note_unit_conflict(item: dict) -> bool:
    """Explicit note/heading unit, scale or currency contradiction against the operand fields."""
    note = str(item.get("qualifiers_text") or "").strip()
    if not note: return False
    cur = str(item.get("currency_raw") or "").strip()
    try:
        field = units.parse_unit(str(item.get("unit_raw") or "").strip(), family=item.get("unit_family") or None,
                                 currency_hint=cur or None, strict_currency_hint=True)
    except units.UnitError: field = None
    if str(item.get("amount_raw") or "").rstrip(" *").endswith("%") and (field or {}).get("dimension") == "percent_ratio":
        return False  # a table's "INR crore" heading does not rule over a figure that itself prints %
    fcur = (units.normalize_currency(cur) or (field or {}).get("currency") or "").lower() or None
    if fcur and any(c != fcur for c in _signals(note).get("currency", ())): return True
    cands = [m.group(1) for rx in (r"\(([^()]*)\)", r":\s*([^;]+)", r"(?i)\bin\s+([^;,]+)") for m in re.finditer(rx, note)]
    for cand in dict.fromkeys(s.strip() for s in cands + note.split("|")[1:] + [note] if s.strip()):
        if not _UNIT_HINT_RE.search(cand): continue
        if fcur and any(c != fcur for c in _signals(cand).get("currency", ())): return True
        try:
            info = units.parse_unit(cand, currency_hint=cur or None, strict_currency_hint=True)
        except units.UnitError as exc:
            if exc.code == "currency_conflict": return True
            continue
        if info.get("currency") and fcur and info["currency"].lower() != fcur: return True
        if not field or not info.get("dimension") or not field.get("dimension"): continue
        same = info.get("factor") == field.get("factor")
        if info["dimension"] != field["dimension"]: return True
        if not same and ((info["dimension"] == "money" and _SCALE_TOKEN_RE.search(cand))
                         or info["dimension"] not in ("money", "count", "percent_ratio", "ratio", "time")): return True
    return False


def _qualifier_gate(op: str, resolved: list[dict]) -> list[str]:
    """Single pre-branch contradiction gate for every op and each margin leg."""
    refused = [f"unit_heading_contradiction_input_{i}" for i, item in enumerate(resolved) if _note_unit_conflict(item)]
    sigs = [_signals(" ".join(str(item.get(k) or "") for k in ("qualifiers_text", "metric"))) for item in resolved]
    mods = [_metric_mods(item) for item in resolved]
    if op in ("margin_pct", "margin_delta"):
        for ni, di in ((0, 1), (2, 3))[:len(resolved) // 2]:
            names = [str(resolved[i].get("entity") or "") for i in (ni, di)]
            # A card deck stores the line's own name as the entity; a company or segment name is never stripped.
            series = {store.norm_label(resolved[i].get("series")) or "" for i in (ni, di)}
            if len(series) == 1 and (store.norm_label(names[0]) == store.norm_label(names[1])
                                     or all(_LINE_NAME_RE.fullmatch(n) for n in names)):
                for i in (ni, di):
                    mods[i] = _metric_mods({"metric": re.sub(r"(?i)\bgross\s+(profit|margin)\b", r"\1",
                                                             str(resolved[i].get("metric") or ""))})
    if len({bool(re.search(r"(?i)\bcagr\b", str(item.get("metric") or ""))) for item in resolved}) > 1 \
            and op not in ("margin_pct", "margin_delta") \
            and any(_NEW_RANGE_RE.search(str(item.get("amount_raw") or "")) for item in resolved):
        refused.append("compound_growth_rate_against_another_measure")
    if op == "margin_pct":
        if _pair_conflicts(sigs[0], sigs[1]) or mods[0] != mods[1]: refused.append("intra_leg_qualifier_mismatch")
    elif op == "margin_delta":
        for ni, di in ((0, 1), (2, 3)):
            if _pair_conflicts(sigs[ni], sigs[di]) or mods[ni] != mods[di]: refused.append("intra_leg_qualifier_mismatch")
        for kind, ia, ib in (("denominator", 1, 3), ("numerator", 0, 2)):
            cats = _pair_conflicts(sigs[ia], sigs[ib])
            if cats & {"polarity", "exclusions"}: refused.append(f"margin_delta_{kind}_exclusion_mismatch")
            if cats - {"polarity", "exclusions"}: refused.append(f"margin_delta_{kind}_qualifier_mismatch")
            if mods[ia] != mods[ib]: refused.append(f"margin_delta_{kind}_modifier_mismatch")
    else:
        cats = set().union(*(_pair_conflicts(sigs[i], sigs[j]) for i in range(len(sigs)) for j in range(i + 1, len(sigs))))
        if cats: refused.append(f"qualifier_mismatch:{sorted(cats)}")
    return refused


_MEASURE_EVENTS = {"volume.production": "production", "volume.sales": "sales_offtake", "order.intake": "orders_received",
                   "order.book": "order_book", "capacity.total": "installed_capacity", "capacity.utilisation": "utilisation"}
# Specific compound labels before generic words (longest matched label wins below), with common variants.
_EVENT_RES = tuple((name, re.compile(rx, re.I)) for name, rx in (
    ("installed_capacity", r"\b(?:installed|total|production|manufacturing)(?:\s+(?:production|manufacturing))?\s+capacity\b"
                           r"|\bcapacity\s+(?:installed|total)\b"),
    ("utilisation", r"\b(?:capacity\s+)?utili[sz]ation(?:\s+level)?\b"),
    ("orders_received", r"\b(?:orders?\s+received|order\s+intake|order\s+inflow|orders?\s+booked|new\s+orders?|orders?\s+won)\b"),
    ("order_book", r"\b(?:order\s+book|order\s+backlog|backlog|unexecuted\s+orders?)\b"),
    ("dispatch_deliveries", r"\b(?:dispatch(?:es|ed|ing)?|despatch(?:es|ed|ing)?|deliver(?:y|ies|ed|ing)?|shipments?|shipped)\b"),
    ("sales_offtake", r"\b(?:off[\s-]?take|sales?\s+volume|volume\s+sold|units?\s+sold|units?\s+(?:sold|booked)|sold|sales)\b"),
    ("production", r"\b(?:production|produced|producing|produce|manufactured|manufactures|manufacturing|manufacture)\b"),
))
_EVENT_LT_BRACKET_RE = re.compile(r"[\(\[\{]\s*LT\s*[\)\]\}]", re.I)


def _event_category(item: dict) -> str | None:
    """Best event label for one operand, or None when unsure (longest specific label wins)."""
    metric = str(item.get("metric") or "")
    probe = _EVENT_LT_BRACKET_RE.sub(" ", metric)
    matches: list[tuple[int, int, str]] = []
    for order, (name, rx) in enumerate(_EVENT_RES):
        m = rx.search(probe)
        if m:
            matches.append((len(m.group(0)), order, name))
    text_cat = None
    if matches:
        longest = max(m[0] for m in matches)
        winners = {name for length, _order, name in matches if length == longest}
        if len(winners) == 1:
            text_cat = winners.pop()
        else:
            return None
    mid = str(item.get("measure_id") or "").strip().lower()
    if not mid and metric:
        mid = str((measures.map_measure(metric) or {}).get("measure_id") or "").strip().lower()
    mid_cat = _MEASURE_EVENTS.get(mid)
    if mid_cat and text_cat and mid_cat != text_cat:
        return None  # two readings disagree: unsure, so calculate with both labels shown
    return mid_cat or text_cat


def _event_label_conflicts(resolved: list[dict]) -> list[str]:
    cats: set[str] = set()
    for item in resolved:
        cat = _event_category(item)
        if cat:
            cats.add(cat)
    return [f"measure_mismatch:different_events:{sorted(cats)}"] if len(cats) > 1 else []


# Every stored field is compared by default, including columns added to the store later.
# Only this written allowlist is exempt, with its reason; update the list and docs when adding bookkeeping.
DIFFERENCE_EXEMPTIONS: dict[str, str] = {
    # row/group ids
    "id": "row id", "fact_id": "row id", "deck_id": "row link id", "read_id": "row link id",
    "record_id": "reader record id", "group_id": "grouping id",
    # deck file identity and catalogue metadata
    "sha256": "deck file identity", "deck_sha256": "deck file identity",
    "title": "deck file title", "deck_header": "deck file title", "read_source": "source file label",
    "source": "source file label", "signature": "deck file signature", "context": "deck catalogue context",
    "replaced_by": "replacement file link", "live_until": "replacement file time", "added_at": "file ingestion time",
    # page and range coordinates
    "page": "page coordinate", "pages": "page count", "first_page": "page coordinate", "last_page": "page coordinate",
    "fact_lo": "row range coordinate", "fact_hi": "row range coordinate",
    "page_lo": "page range coordinate", "page_hi": "page range coordinate",
    # reader bookkeeping
    "reader": "reader implementation", "read_model": "reader model", "read_gateway": "reader gateway",
    "read_harness": "reader harness", "prompt_fp": "reader prompt fingerprint", "read_at": "reader run time",
    "doubt": "row usability flag", "not_a_fact": "row usability flag",
}


_DIFFERENCES_FIRST = (
    "metric", "entity", "series", "region", "qualifiers",
    "scope", "scope_value", "scope_name", "part", "basis", "basis_value", "nature", "check_result",
    "unit", "currency", "scale", "period", "period_start", "period_end",
)


def _diff_text(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError:
            value = value.decode("utf-8", "replace")
    text = str(value).strip()
    return text or None


def _diff_show(value: str | None) -> str:
    return "not stored" if value is None else f"'{value}'"


def _differences(resolved: list[dict], first_line: str | None = None) -> list[str]:
    """List every stored field whose raw value differs (exemptions in DIFFERENCE_EXEMPTIONS)."""
    fields: list[str] = []
    seen: set[str] = set()
    for item in resolved:
        stored = item.get("_stored") or {}
        for field in stored:
            if field not in seen:
                seen.add(field)
                fields.append(field)
    # What the figure means comes first, how it was derived last; no field is left out.
    first = [f for f in _DIFFERENCES_FIRST if f in seen]
    out: list[str] = [first_line] if first_line else []
    for field in first + [f for f in fields if f not in first]:
        if field in DIFFERENCE_EXEMPTIONS:
            continue
        vals = [_diff_text((item.get("_stored") or {}).get(field)) for item in resolved]
        if len(set(vals)) <= 1:
            continue
        parts = [f"operand {i} = {_diff_show(v)}" for i, v in enumerate(vals, 1)]
        out.append(f"{field}: " + "; ".join(parts))
    return out


def _attach_stored(item: dict, stored: dict) -> dict:
    """Expose raw fields on the item and keep the full raw row for differences."""
    for k, v in stored.items():
        if k not in item and k not in DIFFERENCE_EXEMPTIONS:
            item[k] = v
    item["_stored"] = stored
    return item


def _fmt_exact(d: Decimal) -> str:
    """Unrounded fixed-point text for a formula operand (never scientific notation)."""
    if d == 0:
        return "0"
    return format(d.normalize(), "f")


def _fmt_result(d: Decimal, places: int = 4) -> str:
    """Formula result text matching `_out_num` (rounded output; tiny values keep full precision)."""
    if d == 0:
        return "0"
    if abs(d) < Decimal("0.01"):
        return format(d.normalize(), "f")
    rp = round(d, places)
    if rp == 0:
        return format(d.normalize(), "f")
    return format(rp, "f")


def _formula_term(d: Decimal, unit: str) -> str:
    """A formula operand shown with its unit, in the unit of the result when scaled."""
    text = _fmt_exact(d)
    u = str(unit or "").strip()
    if not u:
        return text
    if d < 0:
        return f"({text}{u})" if u == "%" else f"({text} {u})"
    return f"{text}{u}" if u == "%" else f"{text} {u}"


def _formula_result(text: str, unit: str) -> str:
    u = str(unit or "").strip()
    if not u:
        return text
    return f"{text}{u}" if u == "%" else f"{text} {u}"


def _readable_scale(val: Decimal, unit: str) -> tuple[Decimal, str]:
    """Scale factor and readable unit for tiny money-per-unit values (Cr/mn -> plain currency)."""
    m = re.match(r"^(.+?) per (.+)$", str(unit or ""))
    if m and 0 < abs(val) < Decimal("0.01"):
        prefix, den = m.group(1), m.group(2)
        if prefix.endswith(" Cr"):
            return Decimal(10000000), f"{prefix[:-3]} per {den}"
        if prefix.endswith(" mn"):
            return Decimal(1000000), f"{prefix[:-3]} per {den}"
    return Decimal(1), unit


def _readable_value_unit(val: Decimal, unit: str) -> tuple[Decimal, str]:
    """Rescale a tiny money-per-unit value to the plain currency unit (INR Cr/mn -> INR/USD...)."""
    factor, out_unit = _readable_scale(val, unit)
    return val * factor, out_unit


_SLIDE_ACTUAL_RE = re.compile(r"(?i)\b(?:actual|achieved|reported)\b")
_SLIDE_BANNED_RE = re.compile(
    r"(?i)\b(?:revised\s+target|estimates?|estimated|provisional|projected|expected|plans?|targets?|"
    r"guidance|budget|forecast|outlook)\b"
)
_SLIDE_COMPLETION_RE = re.compile(r"(?i)\b(?:added|opened|expanded|delivered|completed)\b")
_TARGET_WORD_RE = re.compile(r"(?i)\b(?:targets?|guidance|plans?|budget|forecast)\b")
_SLIDE_STEM_RE = re.compile(
    r"(?i)\b(?:forecast\w*|plan\w*|project\w*|estimat\w*|provision\w*|revis\w*|target\w*|guid\w*|budget\w*|outlook\w*|expect\w*)\b"
)
_SLIDE_STRONG_STEM_RE = re.compile(
    r"(?i)\b(?:forecast\w*|plan\w*|project\w*|estimat\w*|provision\w*|revis\w*|guid\w*|budget\w*|outlook\w*|expect\w*)\b"
)
_TWO_TARGET_RE = re.compile(
    r"(?i)\b(?:initial|revised|original|updated)\s+(?:target|guidance)\b"
)
_METRIC_CORE_DROP = {
    "target", "targets", "actual", "actuals", "guidance", "plan", "plans", "expected", "estimate",
    "estimates", "estimated", "projected", "forecast", "budget", "outlook", "revised", "provisional", "t",
}


def _metric_core(metric) -> set[str]:
    words = re.findall(r"[a-z0-9]+", str(metric or "").lower())
    return {w for w in words if len(w) >= 2 and w not in _METRIC_CORE_DROP}


def _derived_period_end(item: dict) -> str | None:
    """End date (YYYY-MM-DD) from the stored period_end, else the period label, else deck quarter."""
    pe = str(item.get("period_end") or "").strip()
    if pe and len(pe) >= 10 and pe[4] == "-":
        return pe[:10]
    meta = item.get("_period_meta") or {}
    if not (meta.get("part") and meta.get("year")):
        meta = _parse_period_label_meta(item.get("deck_quarter"))
    return _meta_end(meta)


def _page_meta(con, item: dict) -> dict:
    """Slide heading/heading + deck quarter for an input; stashed on the item for output."""
    out = {"slide_heading": None, "heading": None, "deck_quarter": item.get("deck_quarter")}
    try:
        row = con.execute(
            "SELECT d.quarter, p.heading, p.slide_heading, p.text FROM deck d LEFT JOIN page p "
            "ON p.deck_id=d.id AND p.page=? WHERE LOWER(d.sha256)=?",
            (int(item["page"]), str(item["deck_sha256"]).lower()),
        ).fetchone()
    except (sqlite3.OperationalError, TypeError, ValueError):
        row = None
    if row:
        out["deck_quarter"], out["heading"], out["slide_heading"] = row[0], row[1], row[2]
        out["page_text"] = ask_store.decode(row[3]) if len(row) > 3 and row[3] else ""
    item["_page_text"] = out.get("page_text", "")
    item["_slide_heading"] = out["slide_heading"]
    item["_heading"] = out["heading"]
    if out["deck_quarter"]:
        item["deck_quarter"] = out["deck_quarter"]
    return out


def _slide_proven_actual(con, item: dict) -> tuple[str, dict] | None:
    """(reason, page_meta) when the slide itself proves a guidance-tagged input is an actual.

    Routes: (i) own label says actual/achieved/reported with no banned forward-looking word;
    (i-bis) completion-evidence wording in an already-ended period; (ii) period ended before
    filing AND a sibling target row for the same base metric sits on the same slide.
    A banned word in the own label blocks every route.
    """
    label_core = " ".join(str(item.get(k) or "") for k in ("metric", "qualifiers_text"))
    evidence = str(item.get("evidence_text") or "")
    label = str(item.get("label_text") or item.get("metric") or "")
    meta = _page_meta(con, item)
    known_date = str(item.get("filed_date") or "")[:10]
    derived_end = _derived_period_end(item)
    # Strict ended-before-filing on EVERY route (same-day or future periods never prove actuals).
    if derived_end and known_date and not derived_end < known_date:
        return None
    period_ended = bool(derived_end and known_date and derived_end < known_date)
    cand_all = label_core + " " + evidence
    page_text = " ".join(str(meta.get("page_text") or "").split())
    if period_ended and not _SLIDE_STRONG_STEM_RE.search(cand_all):
        # the figure's own column is headed "Actual FY26", on the slide too: other columns do not matter
        head = re.search(r"(?i)(?:^|column\s+')(?:actuals?|achieved)\s*((?:(?:q[1-4]|h[12]|9m)\s*)?fy\s*'?(?:20)?\d\d)(?:'|$)",
                         str(item.get("period_raw") or "") if re.match(r"(?i)actual|achieved", str(item.get("period_raw") or ""))
                         else evidence)
        if head and re.search(r"(?i)\b(?:actuals?|achieved)\s*" + r"\s*".join(map(re.escape, head.group(1).split())) + r"(?![\w])",
                              page_text):
            return "own_column_headed_actual", meta
        # "guidance ... growth over FY25 Sales of INR 4,870 crores": the base of a growth is the year's result
        year = re.fullmatch(r"(?i)\s*fy\s*'?(?:20)?(\d\d)\s*", str(item.get("period_raw") or ""))
        amount = str(item.get("amount_raw") or "").strip()
        if (year and amount and re.search(r"(?i)\b(?:sales|revenues?)\b", str(item.get("metric") or ""))
                and re.search(rf"(?i)\bover\s+(?:the\s+)?fy\s*'?(?:20)?{year.group(1)}\s+(?:sales|revenues?)\s+of\s+"
                              rf"(?:inr|rs\.?|₹)?\s*{re.escape(amount)}(?![\d,.])", page_text)):
            return "base_of_printed_growth", meta
    # Global denials run BEFORE every route: two-target slides manufacture no actual, and
    # strong guidance/forecast stems in the candidate's OWN fields block all routes. (The
    # sibling target row saying "target" is not the candidate's own field and never blocks.)
    slide_all_early = " ".join(str(meta.get(k) or "") for k in ("heading", "slide_heading", "page_text"))
    if _TWO_TARGET_RE.search(slide_all_early):
        return None
    if _SLIDE_STRONG_STEM_RE.search(cand_all):
        return None
    if _SLIDE_ACTUAL_RE.search(cand_all) and _SLIDE_STEM_RE.search(cand_all):
        return None
    # Route (i): actual/achieved/reported wording, with STEM denials ("actual forecasted",
    # "actual planned", "actual projection", ...) always overriding the word "actual".
    if _SLIDE_ACTUAL_RE.search(label) and not _SLIDE_STEM_RE.search(label_core + " " + evidence):
        return "label_actual", meta
    if period_ended and _SLIDE_COMPLETION_RE.search(label) \
            and not _SLIDE_STRONG_STEM_RE.search(label_core + " " + evidence) \
            and not _SLIDE_BANNED_RE.search(label_core):
        return "completion_evidence_period_ended", meta
    if period_ended and not _SLIDE_BANNED_RE.search(label_core) \
            and not _SLIDE_STRONG_STEM_RE.search(label_core):
        slide_all = " ".join(str(meta.get(k) or "") for k in ("heading", "slide_heading", "page_text"))
        # Two-target slides manufacture no actual; route (ii) also needs positive realised evidence.
        if _TWO_TARGET_RE.search(slide_all):
            return None
        if not (_SLIDE_ACTUAL_RE.search(slide_all) or _SLIDE_ACTUAL_RE.search(label_core)):
            return None
        own_core = _metric_core(item.get("metric"))
        if own_core:
            try:
                rows = con.execute(
                    "SELECT f.id, f.metric, f.qualifiers, f.evidence FROM fact f JOIN deck d ON d.id=f.deck_id "
                    "WHERE LOWER(d.sha256)=? AND f.page=?",
                    (str(item["deck_sha256"]).lower(), int(item["page"])),
                ).fetchall()
            except (sqlite3.OperationalError, TypeError, ValueError):
                rows = []
            for fid, smetric, squal, sevid in rows:
                if item.get("fact_id") is not None and fid == item["fact_id"]:
                    continue
                slabel = " ".join(str(x or "") for x in (smetric, squal, sevid))
                if _metric_core(smetric) == own_core and _TARGET_WORD_RE.search(slabel):
                    return "period_ended_with_target_sibling", meta
    return None


def _fmt_decimal(d: Decimal) -> str:
    q = d.quantize(Decimal("0.0001")) if d == d else d
    s = format(q.normalize() if q == q.to_integral_value() or q != q else q, "f")
    return s


def _norm_key_of(info: dict) -> tuple:
    return (info.get("dimension"), info.get("unit"), info.get("currency"), info.get("factor"))


_BALANCE_STOCK_RE = re.compile(
    r"(?i)\b(?:assets?|liabilities|equity|cash|debt|borrowings?|net\s*worth|receivables?|payables?|"
    r"inventory|inventories|reserves?|balances?|"
    r"(?:share|paid[- ]?up|working|invested|tier[- ]?[12]|total)\s+capital|capital\s+employed)\b"
)
_BALANCE_FLOW_EXCLUDE_RE = re.compile(
    r"(?i)(?:/|%|\b(?:expenditures?|capex|outlays?|flows?|inflows?|outflows?|burns?|generations?|generated|"
    r"repayments?|repaid|payments?|receipts?|disbursements?|collections?|proceeds|issuances?|issued|"
    r"infusions?|raised|raising|additions?|changes?|movements?|increases?|decreases?|reductions?|"
    r"drawdowns?|deployments?|allocations?|spends?|spending|investments?|conversions?|yields?|"
    r"returns?|turnovers?|expenses?|costs?|days|ratios?|to|per)\b)"
)


def _balance_on_date(metric: str | None, ptype: str | None) -> bool:
    if ptype != "point":
        return False
    m = str(metric or "")
    return bool(_BALANCE_STOCK_RE.search(m)) and not bool(_BALANCE_FLOW_EXCLUDE_RE.search(m))


# a column headed by a year alone over a balance: the balance on the last day of that year
_BARE_YEAR_LABEL_RE = re.compile(r"(?i)\s*(?:fy|cy)\s*'?\s*(?:(?:20)?\d\d\s*[-/]\s*)?(?:20)?\d\d\s*\*?\s*")
_NOT_A_CLOSING_BALANCE_RE = re.compile(r"(?i):|\bgearing\b|\b(?:average|avg|opening|from|used|activit\w*|profits?|loss(?:es)?|income|revenues?|earnings|gains?|accru\w*)\b")


def _balance_column_year(metric, ptype, meta: dict, period_raw, period_end, filed) -> bool:
    """"FY26" over inventories or net worth is 31 March 2026, not a contradiction with a balance on a date.

    Only a balance-sheet item, a label that is the year and nothing else, ending on that year's last day, already over
    when the deck was filed."""
    end = periods.parse_iso_date(period_end)
    if not (end and meta.get("period_type") == "year" and meta.get("year") and _BARE_YEAR_LABEL_RE.fullmatch(str(period_raw or ""))):
        return False
    last = {"fy": (3, 31), "cy": (12, 31)}.get(meta.get("cal"))
    return (_balance_on_date(metric, ptype) and not _NOT_A_CLOSING_BALANCE_RE.search(str(metric or ""))
            and (end.year, end.month, end.day) == (int(meta["year"]), *(last or (0, 0)))
            and bool(filed) and str(period_end)[:10] <= str(filed)[:10])


def _same_chart_series(resolved: list[dict]) -> bool:
    """Two periods of one series on one chart without a unit: whatever the unit is, it cancels in a percentage change."""
    if len(resolved) != 2 or any(r.get("fact_id") is None for r in resolved):
        return False
    a, b = resolved
    seen = [r.get("_stored") or {} for r in resolved]
    if any(str(r.get("unit_raw") or r.get("currency_raw") or "").strip() for r in resolved):
        return False
    if any(not re.fullmatch(r"\s*\d[\d,]*(?:\.\d+)?\s*", str(r.get("amount_raw") or "")) for r in resolved):
        return False
    if any(r.get("measure_kind") in ("percent", "margin", "growth") for r in resolved):
        return False
    if (a.get("deck_sha256"), a.get("page")) != (b.get("deck_sha256"), b.get("page")) or not str(seen[0].get("region") or "").strip():
        return False
    if any(store.norm_label(seen[0].get(k)) != store.norm_label(seen[1].get(k)) for k in ("region", "series", "entity", "qualifiers")):
        return False
    metas = [r.get("_period_meta") or {} for r in resolved]
    return (store.norm_label(a.get("metric")) == store.norm_label(b.get("metric"))
            and bool(metas[0].get("period_type")) and metas[0].get("period_type") == metas[1].get("period_type")
            and (metas[0].get("part"), metas[0].get("year")) != (metas[1].get("part"), metas[1].get("year")))


_OWNERS_RE = re.compile(r"(?i)\b(?:attributable|owners|parent)\b")
_MINORITY_RE = re.compile(r"(?i)\bnon[- ]?controlling\b|\bminority\b|\bNCI\b")


_OWNERS_SAID_RE = re.compile(r"(?i)\battributable\b|\bowner(?:s\b|['’]s?)|\bparent\b(?!\s*=)")
_AFTER_MINORITY_RE = re.compile(r"(?i)\bafter\s+(?:non[- ]?controlling|minority|NCI)\b")


def _is_owners_profit(r: dict) -> bool:
    """The row itself (name, qualifiers, series) says it is the owners' share; the minority's share is not."""
    seen = r.get("_stored") or r.get("_caller") or {}
    text = " | ".join(str(x) for x in (r.get("metric"), r.get("qualifiers_text"), r.get("qualifiers"),
                                       seen.get("qualifiers"), r.get("series"), seen.get("series")) if x)
    if _AFTER_MINORITY_RE.search(text):
        return True
    return bool(_OWNERS_SAID_RE.search(text)) and not _MINORITY_RE.search(text)


def _minority_bridge(con, o: dict, mine: tuple, his: tuple, mine_is_owners: bool) -> bool:
    """The other row's page prints the minority's share, and total less the owners' share is exactly that figure."""
    owners, total = (mine, his) if mine_is_owners else (his, mine)
    for metric, amount, unit, currency in con.execute(
            "SELECT f.metric, f.amount, COALESCE(f.unit, f.scale), f.currency FROM fact f JOIN deck d ON d.id=f.deck_id "
            "WHERE LOWER(d.sha256)=? AND f.page=? AND f.basis_value=? AND f.period_start IS ? AND f.period_end=?",
            (str(o["deck_sha256"]).lower(), o["page"], o["basis_value"], o["period_start"], o["period_end"])):
        share = _plain_value(amount, unit, currency) if _MINORITY_RE.search(str(metric or "")) else None
        if share and share[2] == total[2] and abs(total[0] - owners[0] - share[0]) <= max(total[1], owners[1], share[1]) / 2:
            return True
    return False


# one number with its sign, never a range: "(1,036)", "-50", "$ (5) mn"
_ONE_AMOUNT_RE = re.compile(r"^[^\d(\-−–]{0,6}(?P<minus>[(\-−–])?[^\d()\-−–]{0,6}\d[\d,.]*[^\d]{0,12}$")
_DEDUCTION_SAID_RE = re.compile(r"(?i)\bless\b(?!\s+than)|\bdeduct\w*|\bsubtract\w*|\bnet(?:ted)?\s+o(?:f|ff)\b")
# items that can truly be above or below zero; every other minus beside a plus needs one table to prove it
_CAN_CHANGE_SIGN_RE = re.compile(
    r"\b(?:profits?|loss(?:es)?|pat|pbt|ebit|ebitda|ebidta|earnings|eps|exceptional|other (?:comprehensive )?income|gains?|"
    r"net debt|net cash|net worth|networth|other equity|reserves|working capital|tax(?:es)?|margins?|growth|spreads?|"
    r"changes? in|net (?:change|increase|decrease)|price lag|share of associates|income expenses?|expenses? income)\b")
_CASH_FLOW_TOTAL_RE = re.compile(
    r"\bfree cash\b|\b(?:operating|investing|financing) (?:cash flows?|activit(?:y|ies))\b|\b[of]cf\b|\bcfo\b|"
    r"\bcash (?:flows? )?(?:generated |used )?(?:from|in|used in) (?:the )?(?:operat|invest|financ)\w*|^(?:net )?cash flows?$")
# one named payment or receipt inside a cash flow statement: its sign is the statement's, not the item's
_ONE_FLOW_LINE_RE = re.compile(r"\b(?:paid|payments?|repayments?|purchases?|proceeds|expenditures?|capex|outflows?)\b")
_VARIANCE_RE = re.compile(r"(?i)\bvs\b|\bv/s\b|\bvar\b|\bvariance\b|\bgrowth\b|\by-?o-?y\b")


def _item_words(metric) -> str:
    text = str(metric or "").lower().replace("&", " and ").replace("cashflow", "cash flow")
    return " ".join(re.findall(r"[a-z0-9]+", text))


def _can_change_sign(r: dict) -> bool:
    """A profit or loss, net debt or cash, net worth, a cash flow total, tax, a margin, growth, spread or variance."""
    seen = r.get("_stored") or r.get("_caller") or {}
    if str(r.get("amount_raw") or "").strip().endswith("%") or r.get("measure_kind") in ("margin", "growth"):
        return True
    if _VARIANCE_RE.search(" | ".join(str(x) for x in (r.get("metric"), r.get("period_raw"), r.get("qualifiers_text"), seen.get("series")) if x)):
        return True
    item = _item_words(r.get("metric"))
    if re.search(r"\bfree cash\b|\bcash flows?\b.*\bbefore\b", item):  # "free cash flow before capex" is a total
        return True
    return not _ONE_FLOW_LINE_RE.search(item) and bool(_CAN_CHANGE_SIGN_RE.search(item) or _CASH_FLOW_TOTAL_RE.search(item))


def _sign_convention_conflicts(resolved: list[dict]) -> list[str]:
    """A plus beside a minus is refused unless the minus is proven to be real.

    Proof: the item below zero can truly change sign, and it is not said to be a deduction beside a line that is not.
    One table is no proof: a bridge step or an outflow stands beside levels in the same chart."""
    def said(r) -> bool:
        seen = r.get("_stored") or r.get("_caller") or {}
        return bool(_DEDUCTION_SAID_RE.search(" | ".join(str(x) for x in (
            r.get("metric"), r.get("qualifiers_text"), seen.get("region"), seen.get("series")) if x)))

    amounts = [(i, r, _ONE_AMOUNT_RE.match(str(r.get("amount_raw") or "").strip())) for i, r in enumerate(resolved, 1)]
    signed = [(i, r, bool(m.group("minus"))) for i, r, m in amounts if m]
    for (i, a, minus_a), (j, b, minus_b) in itertools.combinations(signed, 2):
        if minus_a == minus_b:
            continue
        (low, neg), (high, pos) = ((i, a), (j, b)) if minus_a else ((j, b), (i, a))
        if not (said(neg) and not said(pos)) and _can_change_sign(neg):
            continue
        return [f"signs_follow_different_conventions:operand {low} is below zero and operand {high} is not, "
                "and nothing proves the minus is real"]
    return []


_BRIDGE_WORD_RE = re.compile(r"(?i)\bbridge\b|\bwalk\b|water[- ]?fall")
_STEP_SAID_RE = re.compile(
    r"(?i)\b(?:bridge|waterfall|walk)\s*(?:step|component|item|box|segment|contribution)s?\b|\bbridge bar \((?:in|de)crease\)")
_STEP_SERIES_RE = re.compile(r"(?i)\s*(?:increases?|decreases?|increase\s*/\s*decrease)\s*")  # a waterfall's legend
_LEVEL_SAID_RE = re.compile(r"(?i)\b(?:opening|starting|ending|closing|start|end|first|last|sub-?total|total)\b")
_SPAN_RE = re.compile(r"(?i)\bto\b|\bvs\b|\bv/s\b|\u2192|->")


def _one_period(text) -> str | None:
    """The label of one period; None for no period, a span ("A to B", "A vs B") or no digits."""
    text = str(text or "").strip()
    if not text or _SPAN_RE.search(text) or not re.search(r"\d", text):
        return None
    return " ".join(text.lower().split())


def _step_signs(mags: list[Decimal], fixed: Decimal, target: Decimal, slack: Decimal) -> list[tuple[int, ...]]:
    """Up to two sign sets (+1 or -1) for the unsigned steps whose sum with `fixed` meets `target` within `slack`."""
    order = sorted(range(len(mags)), key=lambda k: -mags[k])
    signs = [1] * len(mags)
    found: list[tuple[int, ...]] = []

    def walk(pos: int, total: Decimal, left: Decimal) -> None:
        if len(found) >= 2 or abs(target - total) > slack + left:
            return
        if pos == len(order):
            if abs(target - total) <= slack:
                found.append(tuple(signs))
            return
        k = order[pos]
        for sign in (1, -1):
            signs[k] = sign
            walk(pos + 1, total + sign * mags[k], left - mags[k])
            if len(found) >= 2:
                return

    walk(0, fixed, sum(mags, Decimal(0)))
    return found


def _bridge_fits(rows: list[dict]) -> tuple[set[int], dict[int, int]]:
    """Steps between an opening and a closing figure of one item that reconcile: opening + steps = closing.

    Returns the IDs of the steps and, where the arithmetic allows exactly one set of signs, each step's proven sign.
    Rows are one page's figures in reading order. A step carries no period of its own; or all steps carry
    the closing period, stand in one named chart with both ends and add up within rounding ("Build-up FY26")."""
    read = []
    for row in rows:
        amount = str(row.get("amount") or "").strip()
        m = _ONE_AMOUNT_RE.match(amount)
        digits = re.search(r"\d[\d,]*(?:\.\d+)?", amount)
        if not m or not digits or "%" in amount:
            read.append(None)
            continue
        text = digits.group().replace(",", "")
        minus = bool(m.group("minus"))
        read.append((Decimal(text) * (-1 if minus else 1), len(text.partition(".")[2]),
                     str(row.get("unit") or "").lower(), _one_period(row.get("period")), _item_words(row.get("metric")),
                     not minus))
    steps: set[int] = set()
    proven: dict[int, int] = {}
    unsure: set[int] = set()
    for i, first in enumerate(read):
        if first is None or first[3] is None:
            continue
        for j in range(i + 3, min(i + 16, len(read))):
            last = read[j]
            between = read[i + 1:j]
            chart = {" ".join(str(rows[k].get("region") or "").lower().split()) for k in range(i, j + 1)}
            dated = (last is not None and len(chart) == 1 and chart != {""}
                     and all(x is not None and x[3] == last[3] for x in between))
            if (last is None or last[3] in (None, first[3]) or last[2::2] != first[2::2]
                    or any(x is None or x[2] != first[2] or (x[3] is not None and not dated)
                           or re.search(r"(?i)\bsub-?total\b", str(rows[k].get("qualifiers") or ""))
                           for k, x in zip(range(i + 1, j), between))):
                continue
            slack = Decimal(1).scaleb(-max(first[1], last[1])) / 2 * (len(between) + 2)
            if max(abs(x[0]) for x in between) <= slack:
                continue
            if (dated and not (_BRIDGE_WORD_RE.search(*chart) or re.search(r"\bbuild[- ]?up\b", *chart))
                    and abs(first[0] + sum((x[0] for x in between), Decimal(0)) - last[0]) > slack):
                continue
            unsigned = [k for k, x in zip(range(i + 1, j), between) if x[5]]
            fixed = first[0] + sum((x[0] for x in between if not x[5]), Decimal(0))
            signs = _step_signs([abs(read[k][0]) for k in unsigned], fixed, last[0], slack)
            if not signs:
                continue
            ids = [rows[k]["id"] for k in range(i + 1, j)]
            steps.update(ids)
            if len(signs) == 1:
                chosen = dict(zip(unsigned, signs[0]))
                for k in range(i + 1, j):
                    fid = rows[k]["id"]
                    sign = chosen.get(k, -1)
                    if fid in proven and proven[fid] != sign:
                        proven.pop(fid, None)
                        unsure.add(fid)
                    if fid not in unsure:
                        proven[fid] = sign
            else:
                for fid in ids:
                    proven.pop(fid, None)
                    unsure.add(fid)
    return steps, proven


def _adds_up(rows: list[dict]) -> set[int]:
    """Ids between an opening and a closing figure of one item that they reconcile: opening + steps = closing.

    Rows are one page's figures in reading order; see _bridge_fits for the periods a step may carry."""
    return _bridge_fits(rows)[0]


_STOCK_ITEM_RE = re.compile(r"(?i)\b(?:capacity|capacities|beds|stores|branches|outlets|showrooms|fleet)\b")
_ADDITION_SAID_RE = re.compile(
    r"(?i)^\W*(?:added|additions?|further plan|(?:de-?)?bottlenecking|expansion(?! to\b)|greenfield|brownfield)\b")
_ADDITION_ITEM_RE = re.compile(r"(?i)\b(?:additions?|added|incremental)\b")


def _capacity_additions(rows: list[dict]) -> set[int]:
    """Ids of the additions in a chart or table that builds up a capacity: opening + additions = total.

    The figures stand one after another under one item name and unit, no series tells them apart (a stack of named
    products is no build-up) and they add up as printed; three or more additions may miss the total by one unit of the
    last printed digit, for each was rounded. Dates, if any, may name the year of the addition."""
    found: set[int] = set()
    read = []
    for row in rows:
        m = re.fullmatch(r"\s*(\d[\d,]*(?:\.\d+)?)\s*[*#^+]?\s*", str(row.get("amount") or ""))
        known = m and row.get("unit") and _STOCK_ITEM_RE.search(str(row.get("metric") or ""))
        read.append((Decimal(m.group(1).replace(",", "")), " ".join(str(row["metric"]).lower().split()),
                     str(row["unit"]).lower(), str(row.get("series") or "").strip().lower()) if known else None)
    for i, first in enumerate(read):
        if first is None or not first[0]:
            continue
        total = first[0]
        for j in range(i + 1, min(i + 12, len(read))):
            x = read[j]
            if x is None or x[1:] != first[1:]:
                break
            last_digit = Decimal(1).scaleb(min(v[0].as_tuple().exponent for v in read[i:j + 1]))
            if j >= i + 2 and abs(x[0] - total) <= (last_digit if j >= i + 4 else 0):
                found.update(rows[k]["id"] for k in range(i + 1, j))
                break
            total += x[0]
    return found


def _proven_bridge_signs(rows: list[dict]) -> dict[int, int]:
    """Step id -> sign (+1 or -1) proved by opening + steps = closing with exactly one set of signs, for one page."""
    return _bridge_fits(rows)[1]


def _is_bridge_step(con: sqlite3.Connection, r: dict) -> bool:
    """True when the figure is a step of a bridge or waterfall chart."""
    seen = {**(r.get("_caller") or {}), **{k: v for k, v in (r.get("_stored") or {}).items() if v}}
    if (str(r.get("amount_raw") or "").strip().endswith("%") or str(r.get("unit_raw") or "").strip() in ("%", "percent", "bps")
            or r.get("measure_kind") in ("margin", "growth")):
        return False
    own = " | ".join(str(x) for x in (r.get("metric"), r.get("qualifiers_text"), seen.get("qualifiers"),
                                      seen.get("region"), seen.get("series"), seen.get("evidence"),
                                      r.get("evidence_text")) if x)
    rows: list[dict] = []
    if r.get("fact_id") is not None:
        columns = _table_columns(con, "fact")
        wanted = [c for c in ("id", "metric", "amount", "unit", "period", "region", "series", "qualifiers",
                              "evidence", "other") if c in columns]
        cur = con.execute(
            f"SELECT {', '.join(wanted)} FROM fact WHERE (deck_id, page) IN "
            "(SELECT deck_id, page FROM fact WHERE id=?) ORDER BY id", (r["fact_id"],))
        rows = [dict(zip(wanted, x)) for x in cur.fetchall()]
    if r.get("fact_id") in _adds_up(rows) or r.get("fact_id") in _capacity_additions(rows):
        return True
    if _STOCK_ITEM_RE.search(str(r.get("metric") or "")) and _ADDITION_SAID_RE.search(str(seen.get("qualifiers") or "")):
        return True
    period = str(r.get("period_raw") or "")
    qualifiers = str(seen.get("qualifiers") or r.get("qualifiers_text") or "")
    level = _LEVEL_SAID_RE.search(qualifiers)
    if (_STEP_SAID_RE.search(own) or _STEP_SERIES_RE.fullmatch(str(seen.get("series") or ""))) and not level:
        return True
    # a change over a span (or a driver with no period) on a page that shows a bridge
    if period and not _SPAN_RE.search(period):
        return False
    bridge = _BRIDGE_WORD_RE.search
    if period:
        if level:
            return False
        shown = bridge(own) or any(bridge(" | ".join(str(v) for k, v in row.items() if k != "id" and v)) for row in rows)
    else:
        shown = bridge(own) and not _LEVEL_SAID_RE.search(own)
    return bool(shown)


def _bridge_step_conflicts(con: sqlite3.Connection, resolved: list[dict], op: str) -> list[str]:
    """A step of a bridge chart takes part in no calculation: its direction may be shown only by colour.
    A capacity that was added is never compared with one that stands (its share of it, a ratio, is fine)."""
    if op != "ratio":
        added = [bool(_ADDITION_ITEM_RE.search(f"{r.get('metric') or ''} | {(r.get('_stored') or {}).get('series') or ''}"))
                 for r in resolved if _STOCK_ITEM_RE.search(str(r.get("metric") or ""))]
        if len(added) == len(resolved) and len(set(added)) == 2:
            return ["bridge_step_is_not_a_level:one operand is an addition to a capacity and another is a standing capacity"]
    for n, r in enumerate(resolved, 1):
        if _is_bridge_step(con, r):
            said = ("an addition to a capacity, not a standing capacity" if _STOCK_ITEM_RE.search(str(r.get("metric") or ""))
                    else "a step of a bridge chart; its direction may be shown only by colour")
            return [f"bridge_step_is_not_a_level:operand {n} is {said}"]
    return []


_OPERATING_REVENUE_GROUPS = {"revenue", "revenue_ops"}

_OPERATING_REVENUE_RE = re.compile(
    r"(?i)^\s*(?:total\s+|net\s+|operating\s+|consolidated\s+|standalone\s+|reported\s+)*"
    r"(?:revenue(?:\s+from\s+(?:operations|contracts\s+with\s+customers))?|revenues|sales|turnover|"
    r"income\s+from\s+operations)\s*(?:\([^)]*\))?\s*$"
)


def _is_operating_revenue_text(text) -> bool:
    """True for an operating top-line label (never gross, total income, other/segment/export revenue)."""
    t = " ".join(str(text or "").replace("_", " ").split())
    if not t:
        return False
    if _measure_group(t, None) in _OPERATING_REVENUE_GROUPS:
        return True
    return bool(_OPERATING_REVENUE_RE.match(t))


_TARGET_WORDS_RE = re.compile(r"(?i)\b(?:targets?|targeted|annual|guidance)\b")


def _measure_group(metric: str | None, measure_id: str | None) -> str | None:
    mid = str(measure_id or "").strip().replace("_", " ")
    met = str(metric or "").strip().replace("_", " ")
    for text in (met, mid):
        if not text:
            continue
        for name, pat in _MEASURE_CONFLICT_GROUPS:
            if pat.search(text):
                return name
    return None


def _norm_measure_key(metric: str | None, measure_id: str | None) -> str:
    if measure_id and str(measure_id).strip():
        return "mid:" + store.norm_label(measure_id)
    toks = [t for t in re.findall(r"[a-z0-9]+", str(metric or "").lower()) if t not in answers.STOP and len(t) >= 2]
    return "tok:" + " ".join(sorted(set(toks))) if toks else ""


def _period_span_contradicts(period_type: str | None, period_start: str | None, period_end: str | None) -> bool:
    if not (period_type and period_start and period_end):
        return False
    bounds = _PERIOD_DURATION_DAYS.get(period_type)
    if not bounds:
        return False
    sd = periods.parse_iso_date(period_start)
    ed = periods.parse_iso_date(period_end)
    if sd is None or ed is None:
        return True
    days = (ed - sd).days + 1
    return not (bounds[0] <= days <= bounds[1])


def _is_financial_metric(metric: str | None) -> bool:
    m = str(metric or "")
    if _FINANCIAL_HINTS.search(m):
        return True
    return not _OPERATIONAL_HINTS.search(m)


def _eff_nature(val) -> str:
    s = str(val or "").strip().lower()
    if s in ("", "none", "null", "unstated", "reported", "actual"):
        return "actual"
    return s


def _expand_short_year(tok: str | None) -> int | None:
    if not tok:
        return None
    y = int(tok)
    return 2000 + y if y < 100 else y


def _resolve_label_year(y1_tok: str | None, y2_tok: str | None) -> tuple[int | None, bool]:
    """Return (resolved_year, ok). Consecutive fiscal range like 2025-26 resolves to 2026; non-consecutive is a span."""
    if not y1_tok:
        return None, True
    y1 = _expand_short_year(y1_tok)
    if not y2_tok:
        return y1, True
    y2 = _expand_short_year(y2_tok)
    if y1 is not None and y2 == y1 + 1:
        return y2, True
    return None, False


def _parse_period_label_meta(period_raw: str | None) -> dict:
    """Derive period_type, calendar, year and sub-period part from a printed period label."""
    s = str(period_raw or "").strip().translate(_DASH_TRANS)
    if not s:
        return {"period_type": None, "part": None, "cal": None, "year": None, "invalid": False}
    if _BAD_QUARTER_RE.search(s) or _BAD_HALF_RE.search(s):
        return {"period_type": None, "part": None, "cal": None, "year": None, "invalid": True}
    if _POINT_LABEL_RE.search(s):
        return {"period_type": "point", "part": "point", "cal": None, "year": None, "invalid": False}
    m = _Q_LABEL_RE.search(s)
    if m:
        cal = m.group(2).lower() if m.group(2) else None
        yr, ok = _resolve_label_year(m.group(3), m.group(4))
        if not ok:
            return {"period_type": None, "part": None, "cal": cal, "year": None, "invalid": True}
        return {"period_type": "quarter", "part": f"q{m.group(1)}", "cal": cal, "year": yr, "invalid": False}
    if re.search(r"(?i)\b(?:3\s*m\s*(?:fy|cy)?\s*'?\d{2,4}|(?:first|second|third|fourth|1st|2nd|3rd|4th)\s+quarter)\b", s):
        return {"period_type": "quarter", "part": None, "cal": None, "year": None, "invalid": False}
    m = _H_LABEL_RE.search(s)
    if m:
        cal = m.group(2).lower() if m.group(2) else None
        yr, ok = _resolve_label_year(m.group(3), m.group(4))
        if not ok:
            return {"period_type": None, "part": None, "cal": cal, "year": None, "invalid": True}
        return {"period_type": "half", "part": f"h{m.group(1)}", "cal": cal, "year": yr, "invalid": False}
    if re.search(r"(?i)\b(?:6\s*m\s*(?:fy|cy)?\s*'?\d{2,4}|(?:first|second)\s+half)\b", s):
        return {"period_type": "half", "part": None, "cal": None, "year": None, "invalid": False}
    m = _9M_LABEL_RE.search(s)
    if m:
        cal = m.group(1).lower() if m.group(1) else None
        yr, ok = _resolve_label_year(m.group(2), m.group(3))
        if not ok:
            return {"period_type": None, "part": None, "cal": cal, "year": None, "invalid": True}
        return {"period_type": "nine_months", "part": "9m", "cal": cal, "year": yr, "invalid": False}
    if re.search(r"(?i)\bnine\s+months?\b", s):
        return {"period_type": "nine_months", "part": "9m", "cal": None, "year": None, "invalid": False}
    m = _FY_CY_LABEL_RE.search(s)
    if m:
        cal = m.group(1).lower()
        yr, ok = _resolve_label_year(m.group(2), m.group(3))
        if not ok:
            return {"period_type": None, "part": None, "cal": cal, "year": None, "invalid": True}
        return {"period_type": "year", "part": "fy", "cal": cal, "year": yr, "invalid": False}
    return {"period_type": None, "part": None, "cal": None, "year": None, "invalid": False}


def _fy_label(period_raw) -> int | None:
    meta = _parse_period_label_meta(period_raw)
    if meta.get("cal") == "fy" and meta.get("year") is not None:
        return int(meta["year"])
    return None


def _period_end_contradicts_label(lbl_meta: dict, period_end: str | None) -> bool:
    """Detect definite date/label contradictions (exact CY end month/year, out-of-range FY year)."""
    end = periods.parse_iso_date(period_end)
    if end is None or not lbl_meta:
        return False
    cal = lbl_meta.get("cal")
    yr = lbl_meta.get("year")
    part = lbl_meta.get("part")
    if cal == "cy" and yr is not None:
        if end.year != int(yr):
            return True
        want_m = _CY_PART_END_MONTH.get(part or "")
        if want_m is not None and end.month != want_m:
            return True
    elif cal == "fy" and yr is not None:
        if end.year not in (int(yr) - 1, int(yr)):
            return True
    return False


def _quarter_ordinal(item: dict) -> int | None:
    if item.get("period_type") != "quarter":
        return None
    raw = str(item.get("period_raw") or "")
    meta = item.get("_period_meta") or _parse_period_label_meta(raw)
    if meta.get("invalid"):
        return None
    if _period_end_contradicts_label(meta, item.get("period_end")):
        return None
    end = periods.parse_iso_date(item.get("period_end"))
    if end is not None:
        return end.year * 4 + (end.month - 1) // 3
    part = meta.get("part") or ""
    yr = meta.get("year")
    cal = meta.get("cal")
    if part in ("q1", "q2", "q3", "q4") and yr is not None:
        q = int(part[1])
        if cal == "cy":
            # Calendar year: Q1 ends Mar -> year*4 + 0, matching end.year*4 + (end.month-1)//3.
            return int(yr) * 4 + (q - 1)
        if cal == "fy":
            # Indian fiscal year ending Mar: Q1 ends Jun (year-1)*4 + 1, Q4 ends Mar year*4 + 0.
            return (int(yr) - 1) * 4 + q
    return None


def _resolve_single_deck(con: sqlite3.Connection, sha: str, as_of: str | None) -> tuple[dict | None, str | None]:
    """Resolve one live deck by full hex sha256; fail closed on invalid/unknown input."""
    try:
        clean_sha = _validate_sha_filter(sha)
    except ValueError:
        return None, f"invalid_sha256:{sha!r}"
    if not clean_sha or len(clean_sha) != 64:
        return None, f"invalid_sha256:{sha!r}"
    cols = _table_columns(con, "deck")
    sel_cols = [c for c in ("id", "sha256", "isin", "company_name", "symbol", "known_at", "quarter",
                            "quarter_certain", "title") if c in cols]
    row = con.execute(
        f"SELECT {', '.join(sel_cols)} FROM deck WHERE LOWER(sha256)=?", (clean_sha,)
    ).fetchone()
    if not row:
        return None, "deck_not_found_or_after_as_of"
    d = dict(zip(sel_cols, row))
    if not _live_cutoff_predicate(d.get("known_at"), as_of):
        return None, "deck_not_found_or_after_as_of"
    if str(d["sha256"]).lower() in _superseded_shas(con, as_of):
        return None, f"deck_superseded_as_of:{str(d['sha256'])[:12]}"
    return d, None


def _resolve_calc_input(con: sqlite3.Connection, spec: dict, as_of: str | None,
                        basis_overlay: dict[int, dict], has_figure_seen: bool,
                        money_margin: bool = False) -> tuple[dict | None, list[str]]:
    """Resolve one input spec from decks.db (`presentation_fact_all` or verified slide prose) and run PIT check."""
    errors: list[str] = []
    avail_objs = {str(r[0]) for r in con.execute("SELECT name FROM sqlite_master WHERE type IN ('view','table')")}
    use_view = "presentation_fact_all" in avail_objs

    if spec.get("fact_id") is not None:
        fid = int(spec["fact_id"])
        fcols_tbl = _table_columns(con, "fact")
        if use_view:
            vcols = _table_columns(con, "presentation_fact_all")
            sel = [
                "pf.fact_id AS id", "pf.deck_sha256 AS sha256", "pf.isin", "pf.company_name", "dk.symbol",
                "pf.filed_date AS known_at", "pf.live_until", "pf.replaced_by", "pf.page",
                "pf.metric", "pf.amount", "pf.unit", "pf.currency", "pf.period",
                "pf.period_type", "pf.period_start", "pf.period_end",
                "pf.basis_value", "pf.basis_source", "pf.scope_value", "pf.scope_name",
                "pf.nature", "pf.figure_kind", "pf.measure_id", "pf.unit_family",
                "pf.figure_seen" if "figure_seen" in vcols else "f.figure_seen",
                "pf.reader_status" if "reader_status" in vcols else "f.reader_status",
                "pf.uncertainty" if "uncertainty" in vcols else "f.uncertainty",
                "pf.period_source" if "period_source" in vcols else "f.period_source",
                "f.qualifiers", "f.evidence",
            ]
            for opt in ("period_reason", "period_status", "basis_status", "scope_status",
                        "hint_scope_value", "hint_scope_name", "hint_basis", "hint_period_end"):
                if opt in fcols_tbl:
                    sel.append(f"f.{opt}")
            col_names = [c.split(" AS ")[-1].split(".")[-1] for c in sel]
            row = con.execute(
                f"SELECT {', '.join(sel)} FROM presentation_fact_all pf "
                f"LEFT JOIN fact f ON f.id = pf.fact_id "
                f"LEFT JOIN deck dk ON dk.sha256 = pf.deck_sha256 WHERE pf.fact_id=?",
                (fid,)).fetchone()
            if not row:
                exists = con.execute("SELECT not_a_fact, doubt FROM fact WHERE id=?", (fid,)).fetchone()
                if exists:
                    return None, [f"fact_unusable_or_doubtful:{fid}"]
                return None, [f"fact_id_not_found:{fid}"]
            r = dict(zip(col_names, row))
            stored = _stored_fields_for_fact(con, fid, r)
        else:
            sel = [
                "f.id", "d.sha256", "d.isin", "d.company_name", "d.symbol", "d.known_at", "f.page",
                "f.metric", "f.amount", "f.unit", "f.currency", "f.period",
                "f.period_type", "f.period_start", "f.period_end", "f.basis_value", "f.basis_source",
                "f.scope_value", "f.scope_name", "f.nature", "f.qualifiers", "f.evidence",
                "f.not_a_fact", "f.doubt", "f.figure_kind", "m.measure_id", "m.unit_family",
            ]
            for opt in ("reader_status", "uncertainty", "figure_seen", "period_source",
                        "period_reason", "period_status", "basis_status", "scope_status",
                        "hint_scope_value", "hint_scope_name", "hint_basis", "hint_period_end"):
                if opt in fcols_tbl:
                    sel.append(f"f.{opt}")
            col_names = [c.split(".")[-1] for c in sel]
            row = con.execute(
                f"SELECT {', '.join(sel)} FROM fact f JOIN deck d ON d.id=f.deck_id "
                f"LEFT JOIN measure_name m ON m.metric=f.metric WHERE f.id=?",
                (fid,)).fetchone()
            if not row:
                return None, [f"fact_id_not_found:{fid}"]
            r = dict(zip(col_names, row))
            if r.get("not_a_fact") or r.get("doubt"):
                return None, [f"fact_unusable_or_doubtful:{fid}"]
            r["live_until"] = None
            stored = _stored_fields_for_fact(con, fid, r)

        if not _live_cutoff_predicate(r.get("known_at"), as_of):
            return None, [f"pit_deck_after_as_of:{str(r['sha256'])[:12]}:{r.get('known_at')}"]
        live_until = r.get("live_until")
        sup = _superseded_shas(con, as_of)
        dsha_l = str(r["sha256"]).lower()
        # with the view, live_until speaks for this very figure: one that no later deck prints again stays live
        if (live_until and (as_of is None or _live_cutoff_predicate(live_until, as_of))) or (not use_view and dsha_l in sup):
            errors.append(f"deck_superseded_as_of:{dsha_l[:12]}")
        rs_info = store.classify_reader_status(
            r.get("reader_status"), r.get("uncertainty"), r.get("amount"),
            figure_seen=r.get("figure_seen") if has_figure_seen else None,
        )
        fixes: list[str] = []
        calendar = _calendar_quarter(con, r, stored)
        if calendar:
            r.update(period_status="settled", period_reason="", period_type="quarter",
                     period_start=calendar[0], period_end=calendar[1])
            fixes.append("calendar_quarter_as_the_deck_names_its_quarters")
        renamed = money_margin and _margin_as_amount(r.get("metric"), r.get("amount"), r.get("unit"), r.get("currency"))
        if renamed and not _printed_twice(con, fid):
            r.update(metric=renamed, measure_id=None, unit_family=None, figure_kind=None)
            fixes.append("margin_row_printed_as_money_read_as_the_amount")
        if r.get("figure_kind") == "growth" and _margin_beside_vs(
                con, r.get("metric"), r.get("amount"), str(r["sha256"]).lower(), r.get("page")):
            r.update(figure_kind="percent", measure_id=None, unit_family="percent")
            fixes.append("margin_compared_with_earlier_margins_on_the_slide")
        if not str(r.get("unit") or "").strip() and not str(r.get("currency") or "").strip():
            proven = _unit_from_same_table(con, fid)
            if proven:
                r.update(unit=proven[0], currency=proven[1])
                fixes.append("unit_taken_from_the_same_figures_elsewhere_in_the_deck")
        pstatus = str(r.get("period_status") or "").strip().lower()
        preason = str(r.get("period_reason") or "").strip().lower()
        bstatus = str(r.get("basis_status") or "").strip().lower()
        sstatus = str(r.get("scope_status") or "").strip().lower()
        bval = r.get("basis_value")
        bsrc = r.get("basis_source")
        bfd = None
        hint_unconfirmed = any(_is_unconfirmed_source(r.get(k)) for k in
                               ("basis_source", "period_source", "scope_value"))
        if pstatus == "unsettled" or bstatus == "unsettled" or sstatus == "unsettled":
            hint_unconfirmed = True
        if bstatus == "unsettled" or bsrc == "deck_default" or (bsrc and (bsrc.startswith("hint_") or bsrc.startswith("unsettled:"))):
            bval, bsrc = None, None
        if not bval:
            ov = _overlay_for_fact(basis_overlay, fid, dsha_l, int(r["page"]))
            if ov:
                bval, bsrc, bfd = ov["basis_value"], ov["basis_source"], ov["basis_filing_date"]
        sval_raw = str(r.get("scope_value") or "").strip() or None
        sval = sval_raw.lower() if sval_raw else None
        sname_raw = str(r.get("scope_name") or "").strip() or None
        sname = r.get("scope_name")
        if sstatus == "unsettled":
            sval, sname, sval_raw, sname_raw = None, None, None, None
        h_sval = (r.get("hint_scope_value") or "").strip().lower() or None
        h_sname = (r.get("hint_scope_name") or "").strip() or None
        unconfirmed_part = None
        if not sval and (h_sval or h_sname):
            unconfirmed_part = {"scope": h_sval, "part": h_sname}
            hint_unconfirmed = True
        nature = str(r.get("nature") or "").strip().lower() or None
        hay = " ".join(str(r.get(k) or "") for k in ("metric", "qualifiers", "evidence"))
        is_adjusted = bool(nature == "adjusted" or _ADJUSTED_HINTS.search(_harmless_words({"metric": r.get("metric")}, hay)[0]))
        if is_adjusted and nature not in ("guidance", "projection"):
            nature = "adjusted"
        ptype = periods.normalize_period_type((r.get("period_type") or "").strip().lower() or None)
        pstart = (r.get("period_start") or "").strip() or None
        pend = (r.get("period_end") or "").strip() or None
        period_length_not_proven = False
        if pstatus == "unsettled" or str(r.get("period_source") or "").strip().lower() == "deck_default":
            ptype, pstart, pend = None, None, None
        elif preason and (ptype is None or preason in ("point or unknown", NOT_PROVEN_REASON)) and not _balance_on_date(
                r.get("metric"), ptype):
            # labels3 round 6: end-only date does not prove period length; never infer a full quarter or year.
            ptype, pstart = None, None
            period_length_not_proven = True
        lbl_meta = _parse_period_label_meta(r.get("period"))
        if lbl_meta.get("invalid"):
            errors.append(f"invalid_period_label:{r.get('period')!r}")
        elif not period_length_not_proven and pstatus != "unsettled":
            if (ptype and lbl_meta.get("period_type") and ptype != lbl_meta["period_type"]
                    and not _balance_column_year(r.get("metric"), ptype, lbl_meta, r.get("period"), pend, r.get("known_at"))):
                errors.append(f"period_type_contradicts_label:{ptype}:{r.get('period')!r}")
            elif ptype is None and lbl_meta.get("period_type"):
                ptype = lbl_meta["period_type"]
        if _period_end_contradicts_label(lbl_meta, pend):
            errors.append(f"period_end_contradicts_label:{r.get('period')!r}:{pend!r}")
        if bfd is not None:
            stored["basis_filing_date"] = bfd
        item = {
            "label": spec.get("label") or r.get("company_name") or r.get("metric"),
            "fact_id": fid,
            "deck_sha256": dsha_l,
            "page": int(r["page"]),
            "filed_date": r.get("known_at"),
            "isin": r.get("isin"),
            "company_name": r.get("company_name"),
            "symbol": r.get("symbol"),
            "metric": r.get("metric"),
            "label_text": hay,
            "qualifiers_text": str(r.get("qualifiers") or ""),
            "evidence_text": str(r.get("evidence") or ""),
            "measure_id": r.get("measure_id"),
            "unit_family": r.get("unit_family"),
            "amount_raw": r.get("amount"),
            "unit_raw": r.get("unit") or "",
            "currency_raw": r.get("currency") or "",
            "period_raw": r.get("period") or "",
            "period_type": ptype,
            "period_start": pstart,
            "period_end": pend,
            "_period_meta": lbl_meta,
            "basis": (bval or "").strip().lower() or None,
            "basis_raw": str(bval).strip() or None if bval is not None else None,
            "basis_source": bsrc,
            "basis_filing_date": bfd,
            "scope": sval,
            "scope_value_raw": sval_raw,
            "scope_name": sname,
            "scope_name_raw": sname_raw,
            "unconfirmed_part": unconfirmed_part,
            "nature": nature,
            "is_adjusted": is_adjusted,
            "figure_kind": r.get("figure_kind"),
            "measure_kind": measures.classify_measure_kind(
                r.get("metric"),
                unit_raw=r.get("unit") or "",
                currency_raw=r.get("currency") or "",
                figure_kind=r.get("figure_kind") or "",
                unit_family=r.get("unit_family") or "",
                amount_raw=r.get("amount") or "",
                measure_id=r.get("measure_id") or "",
            ),
            "figure_seen": rs_info["figure_seen"],
            "reader_status": rs_info["status"],
            "uncertainty": rs_info["uncertainty"],
            "figure_note": rs_info["figure_note"],
            "reader_blocks_calc": rs_info["blocks_calc"],
            "reader_note": rs_info["note"],
            "hint_unconfirmed": hint_unconfirmed,
            "period_length_not_proven": period_length_not_proven,
            "_fixes": fixes,
        }
        return _attach_stored(item, stored), errors

    # Explicit prose/manual input — MUST verify deck PIT, page text grounding, and basis filing PIT!
    sha = str(spec.get("deck_sha256") or "").strip().lower()
    pg = spec.get("page")
    if len(sha) != 64 or not _HEX_RE.fullmatch(sha) or pg is None:
        return None, ["missing_or_invalid_deck_sha256_or_page"]
    d, err = _resolve_single_deck(con, sha, as_of)
    if err or d is None:
        return None, [err or f"pit_deck_not_found_or_after_as_of:{sha[:12]}"]
    prow = con.execute("SELECT text FROM page WHERE deck_id=? AND page=?", (d["id"], int(pg))).fetchone()
    if not prow:
        return None, [f"page_not_found:{sha[:12]}:p{pg}"]
    slide_txt = ask_store.decode(prow[0])

    amt_str = "" if spec.get("amount") is None else str(spec.get("amount"))
    computed_fseen = reader_check.figure_seen(amt_str, reader_check.slide_numbers(slide_txt))
    caller_fseen = str(spec.get("figure_seen") or "").strip().lower() or None
    if computed_fseen == "picture" or caller_fseen == "picture":
        eff_fseen = "picture"
    elif computed_fseen == "no_text" or caller_fseen == "no_text":
        eff_fseen = "no_text"
    else:
        eff_fseen = computed_fseen or caller_fseen

    basis_raw = str(spec.get("basis") or "").strip() or None
    if (basis_raw or "").lower() in ("none", "null", "unstated", "unknown"): basis_raw = None
    basis = (basis_raw or "").lower() or None
    bsrc = str(spec.get("basis_source") or "").strip().lower() or None
    bfd = spec.get("basis_filing_date")
    hint_unconfirmed = _is_unconfirmed_source(bsrc)
    if bsrc == "deck_default" or (bsrc and bsrc.startswith("hint_")):
        basis, bsrc, bfd = None, None, None
    if isinstance(bfd, str) and bfd.strip() == "":
        bfd = None
    if bfd is not None or bsrc == "matched to filing":
        if not bfd:
            errors.append("basis_filing_date_missing_for_matched_to_filing")
            basis = None
        elif as_of and not store.basis_known_by(bfd, as_of):
            errors.append(f"pit_basis_after_as_of:{bfd}")
            basis = None

    scope_raw = str(spec.get("scope") or "").strip() or None
    if (scope_raw or "").lower() in ("none", "null", "unstated", "unknown"): scope_raw = None
    scope = (scope_raw or "").lower() or None
    scope_name_raw = str(spec.get("scope_name") or "").strip() or None
    nature = str(spec.get("nature") or "").strip().lower() or None
    hay = str(spec.get("metric") or "") + " " + str(spec.get("qualifiers") or "") + " " + str(spec.get("evidence") or "")
    is_adjusted = bool(nature == "adjusted" or _ADJUSTED_HINTS.search(hay))
    if is_adjusted and nature not in ("guidance", "projection"):
        nature = "adjusted"
    rs_info = store.classify_reader_status(
        spec.get("reader_status"), spec.get("uncertainty"), amt_str,
        figure_seen=eff_fseen,
    )
    manual_unverified = (computed_fseen != "text")
    ptype = periods.normalize_period_type(str(spec.get("period_type") or "").strip().lower() or None)
    if _is_unconfirmed_source(spec.get("period_source")):
        hint_unconfirmed = True
    if str(spec.get("period_source") or "").strip().lower() == "deck_default":
        ptype = None
    lbl_meta = _parse_period_label_meta(spec.get("period"))
    if lbl_meta.get("invalid"):
        errors.append(f"invalid_period_label:{spec.get('period')!r}")
    elif (ptype and lbl_meta.get("period_type") and ptype != lbl_meta["period_type"]
          and not _balance_column_year(spec.get("metric"), ptype, lbl_meta, spec.get("period"), spec.get("period_end"), d.get("known_at"))):
        errors.append(f"period_type_contradicts_label:{ptype}:{spec.get('period')!r}")
    elif ptype is None and lbl_meta.get("period_type"):
        ptype = lbl_meta["period_type"]
    if _period_end_contradicts_label(lbl_meta, spec.get("period_end")):
        errors.append(f"period_end_contradicts_label:{spec.get('period')!r}:{spec.get('period_end')!r}")
    stored = dict(spec)
    item = {
        "label": spec.get("label") or d.get("company_name") or spec.get("metric"),
        "fact_id": None,
        "deck_sha256": d["sha256"].lower(),
        "page": int(pg),
        "filed_date": d.get("known_at"),
        "isin": d.get("isin"),
        "company_name": d.get("company_name"),
        "symbol": d.get("symbol"),
        "metric": spec.get("metric") or "",
        "label_text": hay,
        "qualifiers_text": str(spec.get("qualifiers") or ""),
        "evidence_text": str(spec.get("evidence") or ""),
        "deck_quarter": d.get("quarter"),
        "measure_id": spec.get("measure_id"),
        "unit_family": spec.get("unit_family"),
        "amount_raw": spec.get("amount"),
        "unit_raw": spec.get("unit") or "",
        "currency_raw": spec.get("currency") or "",
        "period_raw": spec.get("period") or "",
        "period_type": ptype,
        "period_start": (str(spec.get("period_start") or "").strip() or None),
        "period_end": (str(spec.get("period_end") or "").strip() or None),
        "_period_meta": lbl_meta,
        "basis": basis,
        "basis_raw": basis_raw,
        "basis_source": bsrc,
        "basis_filing_date": bfd,
        "scope": scope,
        "scope_value_raw": scope_raw,
        "scope_name": spec.get("scope_name"),
        "_caller": {k: spec.get(k) for k in ("entity", "region", "series", "qualifiers", "slide_heading", "other", "evidence")},
        "scope_name_raw": scope_name_raw,
        "nature": nature,
        "is_adjusted": is_adjusted,
        "figure_kind": spec.get("figure_kind"),
        "measure_kind": measures.classify_measure_kind(
            spec.get("metric") or "",
            unit_raw=spec.get("unit") or "",
            currency_raw=spec.get("currency") or "",
            figure_kind=spec.get("figure_kind") or "",
            unit_family=spec.get("unit_family") or "",
            amount_raw=amt_str,
            measure_id=spec.get("measure_id") or "",
        ),
        "figure_seen": rs_info["figure_seen"],
        "reader_status": rs_info["status"],
        "uncertainty": rs_info["uncertainty"],
        "figure_note": rs_info["figure_note"] or ("manual amount not verified in slide text" if manual_unverified else None),
        "reader_blocks_calc": rs_info["blocks_calc"],
        "reader_note": rs_info["note"],
        "hint_unconfirmed": hint_unconfirmed,
    }
    return _attach_stored(item, stored), errors


def _open_db(db):
    if isinstance(db, sqlite3.Connection):
        return db, False
    return connect_ro(db), True


def _printed_metric(item: dict) -> str:
    text = str(item.get("metric") or "").strip()
    return text or str(item.get("measure_id") or "").strip()


def _loose_topline_pair(g1: str | None, g2: str | None) -> int | None:
    """Which side (0/1) is Total Income in an allowed top-line pair, else None."""
    if g1 == "total_income" and g2 in _OPERATING_REVENUE_GROUPS:
        return 0
    if g2 == "total_income" and g1 in _OPERATING_REVENUE_GROUPS:
        return 1
    return None


def _topline_plausible_indices(op: str, resolved: list[dict]) -> tuple[int, int] | None:
    if op == "margin_delta" and len(resolved) == 4:
        return 1, 3  # denominator of each margin leg
    if op in ("delta", "ratio", "rank", "sum") and len(resolved) == 2:
        return 0, 1
    return None


def _resolved_period_key(item: dict) -> tuple[str | None, str | None, str | None]:
    start = str(item.get("period_start") or "").strip()[:10] or None
    end = str(item.get("period_end") or "").strip()[:10] or None
    return start, end, item.get("period_type")


_NEW_RANGE_RE = re.compile(r"^\s*\+\s*\d[\d,.]*\s*%?\s*(?:-|–|—|to)\s*\+?\d|%\s*(?:-|–|—|to)\s*[+-]?\d")  # "+12-15", "8.8% - 9.0%"


def _label_period(item: dict) -> tuple | None:
    """("fy", 2026) from the printed period label; None when the label does not name its own period."""
    label = str(item.get("period_raw") or "")
    if re.search(r"(?i)\b(?:qoq|cagr)\b|\bto\b|\bfy\s*'?\d+\s*[-–]\s*fy", label):
        return None
    meta = _parse_period_label_meta(re.sub(r"(?i)(?<=\d)[efp]\b", "", label))  # "FY26E" is the year FY26
    return (meta["part"], meta["year"]) if meta.get("part") and meta.get("year") else None


def _dates_known_or_end(item: dict) -> bool:
    return bool(periods.parse_iso_date(_resolved_period_key(item)[1]))


def _dates_known(item: dict) -> bool:
    start, end, _ptype = _resolved_period_key(item)
    return bool(start and end and periods.parse_iso_date(start) and periods.parse_iso_date(end))


def _issuer_company_scope_ok(r: dict) -> bool:
    """A top-line pair needs verified company scope (never a part/project scope name)."""
    if r.get("_effective_scope") != "company":
        return False
    scope_name = str(r.get("scope_name") or "").strip()
    if not scope_name:
        return True
    canon = align.canonical_company_scope_name({
        "scope_kind": "company", "scope_name": scope_name,
        "company_name": r.get("company_name"), "symbol": r.get("symbol"),
    })
    return not canon


def _topline_mode(op: str, resolved: list[dict]) -> str | None:
    """Return cross | same_over_time | same_period when a Total Income/operating-revenue pair applies."""
    pair = _topline_plausible_indices(op, resolved)
    if not pair:
        return None
    if not all(_issuer_company_scope_ok(r) for r in resolved):
        return None
    i1, i2 = pair
    g1 = _measure_group(resolved[i1].get("metric"), resolved[i1].get("measure_id"))
    g2 = _measure_group(resolved[i2].get("metric"), resolved[i2].get("measure_id"))
    if _loose_topline_pair(g1, g2) is None:
        return None
    if op == "margin_delta":
        isins_a = {str(resolved[i].get("isin") or "").strip().upper() for i in (0, 1)}
        isins_b = {str(resolved[i].get("isin") or "").strip().upper() for i in (2, 3)}
        if (len(isins_a) != 1 or len(isins_b) != 1
                or not next(iter(isins_a)) or not next(iter(isins_b))):
            return None
        ia, ib = next(iter(isins_a)), next(iter(isins_b))
        if ia != ib:
            mode = "cross"
        elif any(not _dates_known(r) for r in resolved):
            mode = "same_over_time"
        else:
            sig_a = {_resolved_period_key(resolved[i]) for i in (0, 1)}
            sig_b = {_resolved_period_key(resolved[i]) for i in (2, 3)}
            mode = "same_over_time" if (sig_a != sig_b or len(sig_a) > 1 or len(sig_b) > 1) else "same_period"
    else:
        isins = [str(r.get("isin") or "").strip().upper() for r in resolved]
        if not all(isins):
            return None
        if isins[0] != isins[1]:
            mode = "cross"
        elif any(not _dates_known(r) for r in resolved):
            mode = "same_over_time"
        elif _resolved_period_key(resolved[0]) != _resolved_period_key(resolved[1]):
            mode = "same_over_time"
        else:
            mode = "same_period"
    if mode == "cross":
        # Two companies: period checks stay exactly as strict (no date-hint relaxation).
        if any(not _dates_known(r) for r in resolved):
            return None
        if len({_resolved_period_key(r) for r in resolved}) != 1:
            return None
    return mode


def _topline_allowed(op: str, resolved: list[dict]) -> bool:
    return _topline_mode(op, resolved) in ("cross", "same_over_time")


def _topline_statement(op: str, resolved: list[dict]) -> str | None:
    """Plain first line when one side uses Total Income and the other operating revenue."""
    mode = _topline_mode(op, resolved)
    if mode not in ("cross", "same_over_time"):
        return None
    pair = _topline_plausible_indices(op, resolved)
    if not pair:
        return None
    i1, i2 = pair
    g1 = _measure_group(resolved[i1].get("metric"), resolved[i1].get("measure_id"))
    g2 = _measure_group(resolved[i2].get("metric"), resolved[i2].get("measure_id"))
    total_side = _loose_topline_pair(g1, g2)
    if total_side is None:
        return None
    total = "Total Income (includes other income)"
    other_i, other_g = (i2, g2) if total_side == 0 else (i1, g1)
    other = _printed_metric(resolved[other_i]) or (
        "Revenue from operations" if other_g == "revenue_ops" else "revenue")
    if mode == "same_over_time":
        return f"the same company uses {total} in one period and {other} in the other"
    if total_side == 0:
        return f"company 1 uses {total}, company 2 {other}"
    return f"company 1 uses {other}, company 2 {total}"


def _f_margin_delta_ok(resolved: list[dict]) -> bool:
    """F: one verified issuer, same scope and explicit basis, margin against margin, quarter vs year."""
    if len(resolved) != 4:
        return False
    isins = [str(r.get("isin") or "").strip().upper() for r in resolved]
    if not all(isins) or len(set(isins)) != 1:
        return False
    if any(not _dates_known(r) for r in resolved):
        return False

    def _leg_type(idxs) -> str | None:
        ts = {resolved[i].get("period_type") for i in idxs if resolved[i].get("period_type")}
        return next(iter(ts)) if len(ts) == 1 else None

    if {_leg_type((0, 1)), _leg_type((2, 3))} != {"quarter", "year"}:
        return False
    scopes = [r.get("_effective_scope") for r in resolved]
    if not all(scopes) or len(set(scopes)) != 1:
        return False
    bases = [str(r.get("basis") or "").strip().lower() for r in resolved]
    if not all(b in ("consolidated", "standalone") for b in bases) or len(set(bases)) != 1:
        return False
    groups = [_measure_group(r.get("metric"), r.get("measure_id")) for r in resolved]
    if any(g is None for g in groups):
        return False
    for ni, di in ((0, 1), (2, 3)):
        if groups[ni] not in _MARGIN_NUMERATOR_GROUPS or groups[di] not in _MARGIN_DENOMINATOR_GROUPS:
            return False
    return groups[0] == groups[2]


def _plain_statement_line(op: str, resolved: list[dict]) -> str | None:
    parts: list[str] = []
    top = _topline_statement(op, resolved)
    if top:
        parts.append(top)
    if op == "margin_delta" and _f_margin_delta_ok(resolved):
        parts.append("a quarter against a full year")
    return "; ".join(parts) if parts else None


def _unit_per_denominator_label(unit_raw) -> str | None:
    s = str(unit_raw or "").strip()
    m = _PER_DE_NOM_RE.search(s)
    if not m:
        return None
    words = " ".join(m.group(1).split())
    return words or None


def _matching_topline_fact_ids(con: sqlite3.Connection, op: str, resolved: list[dict]) -> list[int]:
    """Facts of the same issuer in an involved period holding the matching top-line measure."""
    if _topline_mode(op, resolved) != "same_over_time":
        return []
    pair = _topline_plausible_indices(op, resolved)
    if not pair:
        return []
    i1, i2 = pair
    g1 = _measure_group(resolved[i1].get("metric"), resolved[i1].get("measure_id"))
    g2 = _measure_group(resolved[i2].get("metric"), resolved[i2].get("measure_id"))
    if op == "margin_delta":
        searches = [(resolved[1], g2), (resolved[3], g1)]
    else:
        searches = [(resolved[i1], g2), (resolved[i2], g1)]
    resolved_ids = {int(r["fact_id"]) for r in resolved if r.get("fact_id") is not None}
    fcols = _table_columns(con, "fact")
    dcols = _table_columns(con, "deck")
    if not {"id", "deck_id", "metric"} <= fcols or not {"id", "sha256", "isin"} <= dcols:
        return []
    mcols = _table_columns(con, "measure_name")
    has_measure = {"metric", "measure_id"} <= mcols
    sel = [
        "f.id", "f.metric", "m.measure_id" if has_measure else "NULL AS measure_id",
        "f.period_start", "f.period_end",
    ]
    for opt, alias in (("period_type", "period_type"), ("period_status", "period_status"),
                       ("period_source", "period_source")):
        sel.append(f"f.{opt}" if opt in fcols else f"NULL AS {alias}")
    join_m = " LEFT JOIN measure_name m ON m.metric = f.metric" if has_measure else ""
    filters = []
    if "not_a_fact" in fcols:
        filters.append("(f.not_a_fact IS NULL OR f.not_a_fact = '')")
    if "doubt" in fcols:
        filters.append("(f.doubt IS NULL OR f.doubt = '')")
    found: set[int] = set()
    for item, target_group in searches:
        issuer = str(item.get("isin") or "").strip().upper()
        if not issuer:
            continue
        start, end, ptype = _resolved_period_key(item)
        if not start and not end:
            continue
        sql = (
            "SELECT " + ", ".join(sel) + " FROM fact f JOIN deck d ON d.id = f.deck_id" + join_m +
            " WHERE UPPER(COALESCE(d.isin,'')) = ?"
        )
        if filters:
            sql += " AND " + " AND ".join(filters)
        try:
            rows = con.execute(sql, (issuer,)).fetchall()
        except sqlite3.Error:
            continue
        for fid, metric, measure_id, cstart, cend, cptype, cpstatus, cpsource in rows:
            try:
                fid_i = int(fid)
            except (TypeError, ValueError):
                continue
            if fid_i in resolved_ids:
                continue
            if str(cpstatus or "").strip().lower() == "unsettled":
                continue
            if str(cpsource or "").strip().lower() == "deck_default":
                continue
            cs = str(cstart or "").strip()[:10] or None
            ce = str(cend or "").strip()[:10] or None
            if end and ce != end:
                continue
            if start and cs != start:
                continue
            if not cs and not ce:
                continue
            if ptype and cptype and str(cptype).strip().lower() != str(ptype).strip().lower():
                continue
            cg = _measure_group(metric, measure_id)
            if target_group in _OPERATING_REVENUE_GROUPS:
                if cg not in _OPERATING_REVENUE_GROUPS:
                    continue
            elif cg != target_group:
                continue
            found.add(fid_i)
    return sorted(found)


def _comparison_plain(op: str, resolved: list[dict], first_line: str | None = None) -> str:
    """Plain words: what this calculation is meant to compare (including its periods)."""
    periods = [(str(r.get("period_raw") or "").strip() or "not stored") for r in resolved]
    p1 = periods[0] if len(periods) > 0 else "not stored"
    p2 = periods[1] if len(periods) > 1 else "not stored"
    if op == "pct_change":
        lead = (f"Meant to compare a growth from period {p1} (operand 1) to period {p2} (operand 2), "
                "as a percentage of operand 1")
    elif op == "guidance_vs_actual":
        lead = (f"Meant to compare guidance for period {p1} (operand 1) with actual for period {p2} "
                "(operand 2), as a difference")
    elif op == "guidance_pct_diff":
        lead = (f"Meant to compare actual for period {p2} (operand 2) against guidance for period {p1} "
                "(operand 1), as a percentage of guidance")
    elif op == "subtract_subperiod":
        lead = (f"Meant to compare the longer period {p1} (operand 1) with its sub-period {p2} "
                "(operand 2), subtracting the sub-period")
    elif op == "quarter_shift":
        lead = f"Meant to compare the quarter {p1} (operand 1) with the quarter {p2} (operand 2), counting quarters"
    elif op == "margin_pct":
        lead = (f"Meant to compare numerator operand 1 with denominator operand 2 for period {p1}, "
                "as a percentage margin")
    elif op == "margin_delta":
        lead = (f"Meant to compare margin of operands 1 and 2 for period {p1} with margin of operands 3 and 4 "
                f"for period {p2}, in percentage points")
    elif op == "ratio":
        lead = f"Meant to compare operand 1 divided by operand 2 for period {p1}, over the same basis and scope"
    elif op == "days_ratio":
        lead = f"Meant to compare operand 1 over operand 2 for period {p1}, converted to days (times 365)"
    elif op == "spread_bps":
        lead = f"Meant to compare operand 1 minus operand 2 for period {p1}, in basis points"
    elif op == "rank":
        lead = f"Meant to rank the operands by value (periods: operand 1 {p1}, operand 2 {p2})"
    elif resolved and resolved[0].get("_across"):  # delta of two companies, as asked
        lead = (f"Meant to compare {resolved[0].get('company_name')} (operand 1, period {p1}) with "
                f"{resolved[1].get('company_name')} (operand 2, period {p2}); the result is operand 2 minus operand 1: "
                f"{resolved[1].get('company_name')} minus {resolved[0].get('company_name')}")
    else:  # delta
        lead = (f"Meant to compare operand 1 (period {p1}) with operand 2 (period {p2}) for the same measure, "
                "as a difference")
    text = lead + "; every stored field that differs is listed in differences."
    first = first_line if first_line is not None else _plain_statement_line(op, resolved)
    return f"{first}\n{text}" if first else text


def _inputs_trust(resolved: list[dict]) -> list[dict]:
    """How far each operand can be trusted; the same record on answers and refusals."""
    return [
        {
            "fact_id": r.get("fact_id"), "deck_sha256": r["deck_sha256"], "page": r["page"],
            "filed_date": r["filed_date"], "figure_seen": r.get("figure_seen"),
            "reader_status": r.get("reader_status"), "uncertainty": r.get("uncertainty"),
            "figure_note": r.get("figure_note"),
            "check_result": _diff_text((r.get("_stored") or {}).get("check_result")) or "not stored",
        }
        for r in resolved
    ]


def _operands_plain(resolved: list[dict]) -> list[dict]:
    """Exact operands and their printed names for refusals (quote both figures, no difference)."""
    out: list[dict] = []
    for i, r in enumerate(resolved, 1):
        stored = r.get("_stored") or {}
        out.append({
            "operand": i,
            "fact_id": r.get("fact_id"),
            "printed_name": _printed_metric(r),
            "printed_amount": r.get("amount_raw"),
            "printed_unit": (str(r.get("unit_raw")).strip() or None) if r.get("unit_raw") is not None else None,
            "printed_period": (str(r.get("period_raw") or "").strip() or None),
            "metric": _printed_metric(r),
            "amount_raw": r.get("amount_raw"),
            "unit_raw": r.get("unit_raw"),
            "period_raw": r.get("period_raw"),
            "nature": r.get("nature"),
            "entity": stored.get("entity") or r.get("scope_name"),
            "deck_sha256": r.get("deck_sha256"),
            "page": r.get("page"),
        })
    return out


def _refusal(op: str, reasons: list[str], resolved: list[dict], not_proven: list[str], **extra) -> dict:
    citations = []
    seen_c = set()
    for r in resolved:
        c = {
            "deck_sha256": r["deck_sha256"], "page": r["page"], "filed_date": r["filed_date"],
            "figure_seen": r.get("figure_seen"), "reader_status": r.get("reader_status"),
            "uncertainty": r.get("uncertainty"),
            **({"figure_note": r["figure_note"]} if r.get("figure_note") else {}),
            **({"fact_id": r["fact_id"]} if r.get("fact_id") is not None else {}),
        }
        k = (c["deck_sha256"], c["page"], c["fact_id"] if "fact_id" in c else None, c["figure_seen"])
        if k not in seen_c:
            seen_c.add(k)
            citations.append(c)
    first_line = _plain_statement_line(op, resolved)
    out = {
        "tool": "calculate", "op": op, "comparable": False, "refused": True,
        "max_confidence": "refused", "status": "not_comparable",
        "checks_failed": reasons, "reason": "; ".join(reasons),
        "comparison": _comparison_plain(op, resolved, first_line),
        "differences": _differences(resolved, first_line),
        "operands": _operands_plain(resolved),
        "not_proven": not_proven, "inputs_trust": _inputs_trust(resolved), "citations": citations,
        "inputs": [{k: v for k, v in r.items() if not k.startswith("_")} for r in resolved],
    }
    out.update(extra)
    return out


def _options(op, refused, resolved, inputs_spec, across_companies, progress, revised_filing) -> list[str]:
    """One line for each option of this tool that the refused question may have meant."""
    out = []
    codes = " ".join(refused)
    if op == "ratio" and not across_companies and "company_mismatch:" in codes and len(resolved) == 2:
        out.append("two companies: if the question itself asks for the ratio between them, repeat with \"across_companies\": true")
    if not revised_filing and op == "delta" and "deck_superseded_as_of" in codes and len({r.get("isin") for r in resolved}) == 1:
        out.append("a filing against its revision: if the question asks for that, give the original first and set \"revised_filing\": true")
    if not progress and len(resolved) == 2:
        said = {_eff_nature(r.get("nature")) in ("guidance", "projection"): _stated_period(r) for r in resolved}
        target, result = said.get(True), said.get(False)
        if target and result and target[1][:4].isdigit() and result[1] < target[1]:
            out.append("the target's period ends after the result's: to compare the latest result with it, use "
                       "guidance_vs_actual with [target, result] and \"progress\": true")
    if "rank_overlapping_ranges" in codes or "margin_delta_range_input_unsupported" in codes:
        out.append("a printed range: if the question names one end or the middle, set \"range_point\": \"low\", \"high\" or \"midpoint\" on that input")
    for fid in dict.fromkeys(re.findall(r"comparative_restated_in_later_deck:.*?\bfact_id=(\d+),\s*filed ", codes)):
        out.append(f"later deck restates a comparative: rerun using the restated comparative fact_id={fid} from the later deck")
    for fid in dict.fromkeys(re.findall(r"own_deck_prints_another_amount:.*?\bthe same deck prints .*?\(fact_id=(\d+)", codes)):
        out.append(f"the same deck prints two amounts for this line: read both pages; fact_id={fid} is the one the later deck repeats")
    return out


def calculate(db, op: str, inputs_spec: list[dict], as_of: str | None = None, *,
              basis_db: Path | str | None = None, fx_rates=None,
              issuer_short_names: dict | None = None, across_companies: bool = False,
              revised_filing: bool = False, progress: bool = False, _no_guard: bool = False,
              _unknown_ok: bool = False) -> dict:
    """Scope and comparability gates + exact Decimal calculation (see module docstring).

    `across_companies=True` (only `delta`, exactly 2 inputs): the caller states that the question itself asks
    for one company's figure minus another's (second input minus first). Every delta check and every rank check must then pass.
    """
    if not isinstance(across_companies, bool):
        raise ValueError("across_companies must be true or false")
    if across_companies and (op not in ("delta", "ratio", "sum") or not isinstance(inputs_spec, list) or len(inputs_spec) != 2):
        raise ValueError("across_companies is only for delta, ratio or sum with exactly 2 inputs")
    if not isinstance(revised_filing, bool):
        raise ValueError("revised_filing must be true or false")
    if revised_filing and (op != "delta" or across_companies or not isinstance(inputs_spec, list) or len(inputs_spec) != 2):
        raise ValueError("revised_filing is only for delta with exactly 2 inputs of one company")
    if op not in OPS and op != "sum":
        raise ValueError(f"unsupported op {op!r}; choose from {sorted(OPS)}, or sum across two companies")
    if op == "sum" and not across_companies:
        raise ValueError("sum is only for two companies, with across_companies true")
    unknown_ok = across_companies or _unknown_ok
    if not isinstance(inputs_spec, list) or len(inputs_spec) < 2:
        raise ValueError("calculate requires at least 2 inputs")
    if op in ("quarter_shift", "subtract_subperiod") and len(inputs_spec) != 2:
        raise ValueError(f"{op} requires exactly 2 inputs")
    if op == "margin_delta" and len(inputs_spec) != 4:
        raise ValueError("margin_delta requires exactly 4 inputs [a_num, a_den, b_num, b_den]")

    con, owned = _open_db(db)
    try:
        basis_overlay = _load_basis_overlay(basis_db, as_of)
        has_figure_seen = "figure_seen" in _table_columns(con, "fact")
        resolved: list[dict] = []
        refused: list[str] = []
        not_proven: list[str] = []
        open_points: list[str] = []  # what a slide does not say, one plain line each
        doubt_alts: list[dict] = []  # suspected second amounts in the same deck

        def flag(code: str) -> None:
            if code not in not_proven:
                not_proven.append(code)

        for spec in inputs_spec:
            if not isinstance(spec, dict):
                return _refusal(op, [f"invalid_input_spec:{spec!r}"], resolved, not_proven)
            item, errs = _resolve_calc_input(con, spec, as_of, basis_overlay, has_figure_seen,
                                             money_margin=op in ("margin_pct", "margin_delta"))
            if item is None:
                return _refusal(op, errs or ["input_unresolvable"], resolved, not_proven)
            refused.extend(errs)
            resolved.append(item)
            for code in item.get("_fixes") or ():
                flag(code)

        if revised_filing:  # the question itself compares a filing with its revision: earlier first
            old, new = resolved
            pair = _superseded_shas(con, as_of).get(old["deck_sha256"])
            if (pair and pair[0] == new["deck_sha256"] and old.get("isin") and old.get("isin") == new.get("isin")
                    and store.norm_label(old.get("metric")) == store.norm_label(new.get("metric"))
                    and _dates_known_or_end(old) and _resolved_period_key(old) == _resolved_period_key(new)
                    # "Q4 FY22" and "FY22" end on one day: the printed labels must name the same length too
                    and _printed_period(old.get("period_raw"))
                    and _printed_period(old.get("period_raw")) == _printed_period(new.get("period_raw"))):
                refused = [x for x in refused if x != f"deck_superseded_as_of:{old['deck_sha256'][:12]}"]
                flag(f"original_filed_{str(old.get('filed_date'))[:10]}_against_its_revision_filed_{str(new.get('filed_date'))[:10]}")
            else:
                refused.append("revised_filing_needs_the_original_figure_then_the_same_figure_in_its_revision")

        # A question may ask for one end or the midpoint of a printed range: only when the input says so.
        for idx, (spec, r) in enumerate(zip(inputs_spec, resolved)):
            point = spec.get("range_point")
            if point is None:
                continue
            rb = units.parse_range_bound(r.get("amount_raw"))
            if point not in ("low", "high", "midpoint") or not rb or rb["kind"] != "range" or rb.get("inverted") \
                    or op not in ("delta", "guidance_vs_actual", "guidance_pct_diff"):
                refused.append(f"range_point_not_usable_input_{idx}:{point!r}")
                continue
            value = rb["low"] if point == "low" else rb["high"] if point == "high" else (rb["low"] + rb["high"]) / 2
            r["_printed_range"] = r["amount_raw"]
            r["amount_raw"] = _fmt_exact(value) + (rb.get("unit_suffix") or ("%" if "%" in str(r["amount_raw"]) else ""))
            flag(f"operand_{idx + 1}_is_the_{point}_of_the_printed_range_{r['_printed_range']}_as_asked")

        # 0. E: an issuer registered name plus one trailing basis word ("X Ltd (consolidated)")
        # is the whole company with that basis, never an unsettled part.
        for r in resolved:
            candidates: list[tuple[str, str]] = []
            u = r.get("unconfirmed_part")
            if u and u.get("part"):
                candidates.append(("unconfirmed_part", str(u["part"])))
            if r.get("scope") == "company" and r.get("scope_name"):
                candidates.append(("scope_name", str(r["scope_name"])))
            for kind, raw_name in candidates:
                m = _ENTITY_BASIS_SUFFIX_RE.search(raw_name)
                if not m:
                    continue
                base_name = raw_name[:m.start()].strip()
                suffix_basis = m.group(1).lower()
                if not base_name:
                    continue
                issuer_key = _registered_name_key(r.get("company_name"))
                if not issuer_key or _registered_name_key(base_name) != issuer_key:
                    continue
                row_basis = str(r.get("basis") or "").strip().lower() or None
                if row_basis in ("consolidated", "standalone") and row_basis != suffix_basis:
                    refused.append(f"{kind}_basis_mismatch:{suffix_basis}/{row_basis}")
                    break
                if row_basis not in ("consolidated", "standalone"):
                    r["basis"] = suffix_basis
                    r["basis_from_entity_name_hint"] = True
                    flag("hint_basis_from_entity_name")
                if kind == "unconfirmed_part":
                    r["scope"] = "company"
                    r["scope_name"] = None
                    r["scope_name_raw"] = None
                    r["unconfirmed_part"] = None
                    flag("unconfirmed_part_matched_issuer")
                else:
                    r["scope_name"] = r.get("company_name")
                break

        # Printed ranges stay ranges (exact interval arithmetic, never a midpoint); bounds keep bound semantics.
        for idx, r in enumerate(resolved):
            rb = units.parse_range_bound(r.get("amount_raw"))
            r["range_info"] = (
                {"kind": rb["kind"], "low": str(rb["low"]), "high": str(rb["high"])}
                if rb and rb["kind"] == "range" else
                {"kind": rb["kind"], "op": rb["op"], "value": str(rb["value"])} if rb else None
            )
            r["_range_parsed"] = rb
            if units.is_approximate_amount(r.get("amount_raw")):
                flag("approximate_input")
            if rb is not None:
                flag("range_or_bound_input")
                if rb["kind"] == "range":
                    flag("range_input")
                    if rb.get("inverted"):
                        refused.append(f"range_inverted_input_{idx}:{r.get('amount_raw')!r}")

        # The range spellings newly read ("+12-15", "8.8% - 9.0%") and a range end asked for are answered only when
        # the printed periods say what is compared: the same period for guidance against result.
        if any(_NEW_RANGE_RE.search(str(r.get("amount_raw") or "")) for r in resolved) or \
                any(r.get("_printed_range") for r in resolved):
            said = [_label_period(r) for r in resolved]
            if None in said or (op in ("guidance_vs_actual", "guidance_pct_diff") and len(set(said)) > 1):
                refused.append(f"range_period_not_proven_the_same:{said}")

        # A margin amount or gross line is newly paired here: every operand's line must be printed only once, or a
        # misread column (a grey-circle store count stored as revenue) becomes a margin.
        if op in ("margin_pct", "margin_delta") and any(
                "margin_row_printed_as_money_read_as_the_amount" in (r.get("_fixes") or ())
                or re.search(r"(?i)\bgross\b", str(r.get("metric") or "")) for r in resolved):
            twice = [r["fact_id"] for r in resolved if r.get("fact_id") and _printed_twice(con, r["fact_id"])]
            if twice:
                refused.append(f"margin_line_printed_twice_on_the_slide:{twice}")

        # 1. Non-printed / estimated reading: NEVER calculate.
        unprinted = [
            f"{r.get('fact_id') or r['deck_sha256'][:10]}:{r.get('reader_status') or 'estimate'}"
            for r in resolved if r.get("reader_blocks_calc")
        ]
        if unprinted:
            refused.append(f"unprinted_or_estimated_reading:{unprinted}")

        # Unconfirmed conditions (calculate cautiously anyway).
        if any(r.get("fact_id") is None for r in resolved):
            flag("manual_labels_unverified")
        if any(str(r.get("figure_seen") or "").strip().lower() != "text" for r in resolved):
            flag("figure_not_seen_in_text")
        if any(r.get("hint_unconfirmed") for r in resolved):
            flag("hint_label_unconfirmed")
        if any(r.get("period_length_not_proven") for r in resolved):
            flag("period_length_not_proven")
        if any(r.get("unconfirmed_part") for r in resolved):
            flag("part_unconfirmed")

        # 2. Period span vs type, and unstated periods.
        for idx, r in enumerate(resolved):
            if _period_span_contradicts(r.get("period_type"), r.get("period_start"), r.get("period_end")):
                refused.append(
                    f"period_span_contradicts_type_input_{idx}:{r.get('period_type')}:"
                    f"{r.get('period_start')}..{r.get('period_end')}"
                )
        ptypes = [r.get("period_type") for r in resolved]
        known_ptypes = {p for p in ptypes if p}
        if any(p is None for p in ptypes) or any(not r.get("period_end") for r in resolved):
            flag("period_not_stated")

        replaced = _superseded_shas(con, as_of)
        if any(str(r.get("deck_sha256") or "").lower() in replaced for r in resolved):
            flag("figure_only_in_the_older_version_of_a_revised_filing")

        for r in resolved:
            _page_meta(con, r)
        refused.extend(page_scope.check(resolved, op in _PERIOD_TYPE_REFUSE_OPS,
                                        op=op, same_block=len(resolved) == 2 and _same_block(*resolved),
                                        revised_filing=revised_filing))

        # 3. Basis: an unstated basis is comparable only to another unstated basis.
        bases = [r.get("basis") for r in resolved]
        explicit_bases = {b for b in bases if b in ("consolidated", "standalone")}
        if len(explicit_bases) > 1:
            refused.append(f"basis_mismatch:{sorted(explicit_bases)}")
        elif any(b not in ("consolidated", "standalone") for b in bases):
            if explicit_bases:
                refused.append("basis_not_stated_against_explicit_basis")
            else:
                flag("basis_not_stated")

        # 4. Scope: check effective issuer matches and printed subsets before every operation.
        scopes = [r.get("scope") for r in resolved]
        known_scopes = {s for s in scopes if s}
        if len(known_scopes) > 1:
            refused.append(f"scope_mismatch:{sorted(known_scopes)}")
        elif known_scopes and any(s is None for s in scopes):
            flag("scope_not_stated_against_explicit_scope")
        elif not known_scopes:
            flag("scope_not_stated")
        part_scopes = {"segment", "product", "geography", "subsidiary", "channel", "plant"}
        # labels3 round 6: unconfirmed part hints must never mix with company total or differing parts (hinted or settled).
        # Exception: a hint that provably IS the issuer itself (its own name/symbol/verified alias/acronym)
        # is the whole company -- still cautious (`unconfirmed_part_matched_issuer`). A hint
        # merely sharing an issuer word (subsidiary/JV/geography/brand/segment with extra tokens) refuses.
        unc_pairs = [(r, r.get("unconfirmed_part")) for r in resolved if r.get("unconfirmed_part")]
        issuer_matched_ids: set[int] = set()
        for r, u in unc_pairs:
            part_name = u.get("part")
            aliases = ((issuer_short_names or {}).get(str(r.get("isin") or "").upper()) or [])
            if part_name and measures.is_issuer_itself(part_name, r.get("company_name"), r.get("symbol"), aliases):
                issuer_matched_ids.add(id(r))
                flag("unconfirmed_part_matched_issuer")
            elif not part_name and u.get("scope") == "company":
                issuer_matched_ids.add(id(r))
                flag("unconfirmed_part_matched_issuer")
        for r in resolved:
            if r.get("scope"):
                r["_effective_scope"] = r.get("scope")
            elif id(r) in issuer_matched_ids:
                r["_effective_scope"] = "company"
            else:
                r["_effective_scope"] = None
        # Two company hints can agree even if only one spells out the issuer.
        # A nameless hint alone, however, cannot match a settled company scope.
        if "company" in known_scopes and any(id(r) in issuer_matched_ids and not u.get("part") for r, u in unc_pairs):
            refused.append("scope_not_stated_against_explicit_scope")
        refused.extend(_scope_conflicts(resolved, issuer_short_names or {}))
        if issuer_matched_ids and any(r.get("scope") in part_scopes for r in resolved):
            refused.append("unconfirmed_part_vs_company_scope")
        if len({str(r.get("isin") or "").upper() for r in resolved}) > 1:
            # margin_delta: an unknown qualifier stays cautious there, not refused (approved earlier rule).
            seen_rows = [_whole_or_part(r, (issuer_short_names or {}).get(str(r.get("isin") or "").upper()) or [],
                                        qualifiers=op != "margin_delta",
                                        slide_heading=_page_meta(con, r)["slide_heading"]) for r in resolved]
            seen_rows = [({}, False, x[2]) if set(x[0]) == {"?"} and x[2] and _whole_on_another_page(
                con, r, (issuer_short_names or {}).get(str(r.get("isin") or "").upper()) or [], op != "margin_delta") else x
                for r, x in zip(resolved, seen_rows)]
            lost = [f"operand {i} = {x}" for i, x in enumerate((_lost_note(con, r, as_of) for r in resolved), 1) if x]
            due = [_maturity(con, r) for r in resolved] if op != "margin_delta" else []
            if len(set(due)) > 1 or any("unclear" in x for x in due):
                refused.append("maturity_mismatch_across_companies:" + "; ".join(
                    f"operand {i} = {' and '.join(sorted(x)) or 'not stated'}" for i, x in enumerate(due, 1)))
            profits = {bool(_OWNERS_RE.search(str(r.get("metric") or ""))) for r in resolved
                       if any(rx.search(str(r.get("metric") or "")) for _, rx in _PROFIT_NAMES)}
            if len(profits) > 1:
                flag("one_profit_is_the_owners_share_and_the_other_is_not_said_to_be")
            twice = [f"operand {i} = {x}" for i, x in enumerate((_printed_otherwise(con, r, profits == {True}) for r in resolved), 1) if x]
            if twice:
                refused.append("deck_contradicts_itself_across_companies:" + "; ".join(twice))
            earned = [(i, _other_income_in_ebitda(con, r)) for i, r in enumerate(resolved, 1) if _EBITDA_RE.search(str(r.get("metric") or ""))]
            if len({x for _, x in earned}) > 1:
                refused.append("ebitda_with_and_without_other_income_across_companies:" + "; ".join(
                    f"operand {i} = {({'in': 'includes other income', 'out': 'leaves other income out'}).get(x, 'not stated')}" for i, x in earned))
            if lost:
                refused.append("note_lost_across_companies:" + "; ".join(lost))
            if any(x[1] for x in seen_rows) or len({frozenset(x[0]) for x in seen_rows}) > 1:
                refused.append("part_against_whole_or_other_part_across_companies:" + "; ".join(
                    f"operand {i} = {' / '.join(x[0].values())}" for i, x in enumerate(seen_rows, 1) if x[0]))
            elif not any(x[0] for x in seen_rows):
                # Positive evidence of the whole company: settled scope; for money a basis (consolidated /
                # standalone) printed on the row or matched to a filing; for a count, which has no basis, the
                # issuer's own name on the row or a hint for the company.
                def whole(r, issuer_named):
                    if r.get("scope") == "company":
                        return True
                    if r.get("currency_raw") or _is_financial_metric(r.get("metric")):
                        return str(r.get("basis") or "").lower() in ("consolidated", "standalone")
                    return issuer_named or (r.get("unconfirmed_part") or {}).get("scope") == "company"

                open_ = [i for i, (r, x) in enumerate(zip(resolved, seen_rows), 1) if not whole(r, x[2])]
                if open_ and not unknown_ok:
                    refused.append("whole_company_not_proven_across_companies:" + "; ".join(
                        f"operand {i}" for i in open_))
                # also when the reader names the issuer: it writes the deck's company on a subsidiary's slide too
                for i, r in enumerate(resolved, 1) if unknown_ok else ():
                    other = None if str(r.get("basis") or "").lower() in ("consolidated", "standalone") else _other_amount_in_deck(con, r)
                    if other is not None:
                        refused.append(f"whole_company_not_proven_across_companies:operand {i} = the deck prints another amount for it in fact_{other}")
                for i in open_ if unknown_ok else ():
                    r = resolved[i - 1]
                    money = r.get("currency_raw") or _is_financial_metric(r.get("metric"))
                    others = {str(x.get("basis") or "").lower() for x in resolved if x is not r} & {"consolidated", "standalone"}
                    open_points.append(f"{_where(r)}: " + (
                        f"'{r.get('metric')}' is not said to be consolidated or standalone" if money
                        else f"'{r.get('metric')}' is not said to be the whole company's")
                        + (f"; the other figure is {min(others)}" if money and others else ""))
            for r in resolved if unknown_ok else ():
                stored = r.get("_stored") or {}
                for x in dict.fromkeys(w for f in ("slide_heading", "region", "qualifiers")
                                       for w in _harmless_words(r, str(stored.get(f) or ""))[1]):
                    open_points.append(f"{_where(r)}: the slide says '{x}'")
        elif op != "quarter_shift":
            found, unsaid, doubt_alts = _single_company_guards(con, op, resolved, as_of, part_scopes, issuer_short_names or {})
            refused.extend(found)
            open_points.extend(unsaid)
            if not across_companies and not revised_filing and len({str(r.get("isin") or "").upper() for r in resolved if r.get("isin")}) == 1:
                operand_ids = frozenset(r.get("fact_id") for r in resolved if r.get("fact_id") is not None)
                aliases = (issuer_short_names or {}).get(str(resolved[0].get("isin") or "").upper()) or []
                for i, r in enumerate(resolved, 1):
                    hit = _restated_in_later_deck(
                        con, r, as_of, basis_overlay, has_figure_seen, aliases, part_scopes,
                        operand_ids=operand_ids, superseded=replaced,
                    )
                    if not hit:
                        continue
                    kind, info = hit
                    if kind == "clear" and info["own"]:  # no restatement: this deck itself prints two amounts
                        own = info["own"]
                        refused.append(
                            f"own_deck_prints_another_amount:operand {i} "
                            f"(fact_id={info['old_id']}, {info['old_disp']}) but p{own['page']} of the same deck prints "
                            f"{own['amount']} {own['unit'] or own['scale'] or ''} (fact_id={own['id']}, "
                            f"basis {own['basis_value'] or 'not given'}), as does the later deck {info['new_sha'][:8]}"
                        )
                    elif kind == "clear":
                        refused.append(
                            f"comparative_restated_in_later_deck:operand {i} "
                            f"(fact_id={info['old_id']}, {info['old_disp']} in {info['old_sha'][:8]}) "
                            f"restated to {info['new_disp']} in later deck {info['new_sha'][:8]} "
                            f"p{info['new_page']} (fact_id={info['new_id']}, filed {info['new_date']})"
                        )
                    else:
                        why = "/".join(info["probable_reasons"])
                        msg = f"later deck may restate this comparative (probable match on {why})"
                        doubt_alts.append({
                            "operand": i, "fact_id": info["new_id"], "slide": info["new_page"],
                            "page": info["new_page"], "deck_sha256": info["new_sha"],
                            "filed_date": info["new_date"], "amount": info["amount"],
                            "unit": info["unit"], "currency": info["currency"],
                            "label": info["label"], "heading": info["heading"],
                            "period": info["period"], "reason": msg,
                            "alternative_say": (
                                f"operand {i} possible later restatement: {info['new_disp']} in later deck "
                                f"{info['new_sha'][:8]} p{info['new_page']} (fact_id={info['new_id']}, "
                                f"filed {info['new_date']}) - {msg}"
                            ),
                        })
                        open_points.append(
                            f"{_where(r)}: {msg} ({info['new_disp']} in later deck "
                            f"{info['new_sha'][:8]} p{info['new_page']}, fact_id={info['new_id']}, "
                            f"filed {info['new_date']})"
                        )
        unc_unmatched = [u for r, u in unc_pairs if id(r) not in issuer_matched_ids]
        if unc_unmatched:
            if "company" in known_scopes:
                refused.append("unconfirmed_part_vs_company_scope")
            all_part_names = {store.norm_label(u.get("part")) for u in unc_unmatched if u.get("part")}
            for r in resolved:
                if r.get("scope") in part_scopes and r.get("scope_name"):
                    all_part_names.add(store.norm_label(r.get("scope_name")))
            all_part_names.discard("")
            if len(all_part_names) > 1:
                refused.append(f"unconfirmed_part_mismatch:{sorted(all_part_names)}")
        if known_scopes and known_scopes.issubset(part_scopes):
            snames = [store.norm_label(r.get("scope_name")) for r in resolved]
            if any(not s for s in snames):
                flag("scope_not_stated")
            elif len(set(snames)) > 1:
                refused.append(f"scope_name_mismatch:{sorted(set(snames))}")
        canon_names: list[str] = []
        if known_scopes == {"company"}:
            for r in resolved:
                canon = align.canonical_company_scope_name({
                    "scope_kind": "company", "scope_name": r.get("scope_name"),
                    "company_name": r.get("company_name"), "symbol": r.get("symbol"),
                })
                if canon:
                    shorts = (issuer_short_names or {}).get(str(r.get("isin") or "").upper()) or []
                    sn_stems = {measures._entity_stem(x) for x in shorts}
                    if measures._entity_stem(r.get("scope_name")) in sn_stems:
                        canon = ""
                        flag("short_company_name_matched")
                if (
                    r.get("scope_name")
                    and measures.is_company_entity_name(r.get("scope_name"), r.get("company_name"), r.get("symbol"))
                    and measures._entity_stem(r.get("scope_name")) != measures._entity_stem(r.get("company_name"))
                ):
                    flag("short_company_name_matched")
                canon_names.append(canon)
            if len(set(canon_names)) > 1:
                refused.append(f"company_scope_name_mismatch:{sorted(set(canon_names))}")
            elif op == "rank" and len({r.get("isin") for r in resolved if r.get("isin")}) > 1 and any(canon_names):
                refused.append(f"company_scope_non_issuer_in_peer_rank:{sorted(set(canon_names))}")

        # 5. Company (ISIN) contradiction on single-company ops.
        if op in _SINGLE_COMPANY_OPS:
            isins = {str(r.get("isin")).upper() for r in resolved if r.get("isin")}
            if across_companies:
                if len(isins) != 2 or not all(r.get("isin") for r in resolved):
                    refused.append("across_companies_needs_two_known_companies")
                elif (periods_open := [] if all(_dates_known(r) for r in resolved)
                      and len({_resolved_period_key(r) for r in resolved}) == 1
                      else _period_not_contradicted(resolved)) is None:
                    refused.append("across_companies_needs_the_same_known_period")
                else:
                    open_points.extend(periods_open)
                    flag("two_companies_as_asked")
                    resolved[0]["_across"] = True
                    ranked = calculate(con, "rank", inputs_spec, as_of, basis_db=basis_db, fx_rates=fx_rates,
                                       issuer_short_names=issuer_short_names, _unknown_ok=True)
                    refused.extend(ranked.get("checks_failed") or [])
            elif len(isins) > 1 and not (op in ("delta", "ratio")
                                         and _topline_mode(op, resolved) == "cross"):
                refused.append(f"company_mismatch:{sorted(isins)}")

        # 6. Period-length contradiction, with the allowed ratio/subperiod exceptions.
        # a result against a target whose year is later, asked as progress
        ahead = (progress and op in ("guidance_vs_actual", "guidance_pct_diff")
                 and all(_stated_period(r) for r in resolved[:2])
                 and _stated_period(resolved[1])[1][:4].isdigit() and _stated_period(resolved[1])[1] < _stated_period(resolved[0])[1])
        if op in _PERIOD_TYPE_REFUSE_OPS and len(known_ptypes) > 1 and not ahead:
            refused.append(f"period_type_mismatch:{sorted(known_ptypes)}")
        if op in ("ratio", "days_ratio"):
            ends = {r["period_end"] for r in resolved if r.get("period_end")}
            if len(known_ptypes) > 1:
                if "point" in known_ptypes:
                    flag("point_against_period")
                elif len(ends) == 1:
                    pass  # e.g. year vs quarter ending on the same date: allowed
                else:
                    refused.append(f"period_type_mismatch:{sorted(known_ptypes)}")
            elif len(known_ptypes) == 1 and len(ends) > 1:
                refused.append(f"period_end_mismatch:{sorted(ends)}")
        if op in _PERIOD_END_REFUSE_OPS and not ahead:
            ends = {r["period_end"] for r in resolved if r.get("period_end")}
            if len(ends) > 1:
                refused.append(f"period_end_mismatch:{sorted(ends)}")
        if op == "quarter_shift":
            if any(p != "quarter" for p in ptypes):
                refused.append(f"quarter_shift_requires_quarter_period:{ptypes}")
        if op == "subtract_subperiod":
            flag("subperiod_difference")
            if not all(is_summable(r.get("metric"), r.get("amount_raw")) for r in resolved):
                refused.append("subtract_subperiod_requires_summable_amounts")
            elif any(p not in _FLOW_SUBPERIOD_ORDER for p in ptypes):
                refused.append(f"subtract_subperiod_requires_known_flow_period_types:{ptypes}")
            elif ptypes[0] == ptypes[1]:
                refused.append("subtract_subperiod_requires_different_period_types")
            elif _FLOW_SUBPERIOD_ORDER[ptypes[0]] <= _FLOW_SUBPERIOD_ORDER[ptypes[1]]:
                refused.append("subtract_subperiod_first_input_must_be_the_longer_period")
            else:
                a, b = resolved[0], resolved[1]
                sd_a, ed_a = periods.parse_iso_date(a.get("period_start")), periods.parse_iso_date(a.get("period_end"))
                sd_b, ed_b = periods.parse_iso_date(b.get("period_start")), periods.parse_iso_date(b.get("period_end"))
                if sd_a and ed_a and sd_b and ed_b:
                    # Full dates known: require strict containment with a shared boundary (never overridden by FY text).
                    if not (sd_a <= sd_b and ed_b <= ed_a and (sd_a == sd_b or ed_a == ed_b)):
                        refused.append("subtract_subperiod_periods_unrelated")
                else:
                    # Partial or missing dates: enforce boundary consistency for shared-start vs shared-end pairs,
                    # fail closed on any date contradiction, and require an exact valid FY/CY sub-period pair.
                    ma = a.get("_period_meta") or _parse_period_label_meta(a.get("period_raw"))
                    mb = b.get("_period_meta") or _parse_period_label_meta(b.get("period_raw"))
                    pair = (ma.get("part"), mb.get("part"))
                    same_year = (
                        ma.get("year") is not None
                        and mb.get("year") is not None
                        and ma.get("year") == mb.get("year")
                        and (not ma.get("cal") or not mb.get("cal") or ma.get("cal") == mb.get("cal"))
                    )
                    date_bad = bool(
                        (ed_a and ed_b and ed_b > ed_a)
                        or (sd_a and sd_b and sd_b < sd_a)
                        or (ed_a and sd_b and sd_b > ed_a)
                        or (sd_a and ed_b and ed_b < sd_a)
                    )
                    if pair in _SHARED_END_PAIRS:
                        (gap_lo, gap_hi), (sub_lo, sub_hi) = _SHARED_END_PAIRS[pair]
                        if ed_a and ed_b and ed_b != ed_a:
                            date_bad = True
                        if sd_a and sd_b and not (gap_lo <= (sd_b - sd_a).days <= gap_hi):
                            date_bad = True
                        if ed_a and sd_b and not (sub_lo <= (ed_a - sd_b).days + 1 <= sub_hi):
                            date_bad = True
                    elif pair in _SHARED_START_PAIRS:
                        (gap_lo, gap_hi), (sub_lo, sub_hi) = _SHARED_START_PAIRS[pair]
                        if sd_a and sd_b and sd_b != sd_a:
                            date_bad = True
                        if ed_a and ed_b and not (gap_lo <= (ed_a - ed_b).days <= gap_hi):
                            date_bad = True
                        if sd_a and ed_b and not (sub_lo <= (ed_b - sd_a).days + 1 <= sub_hi):
                            date_bad = True
                    if date_bad or not (same_year and pair in _VALID_SUBPERIOD_PAIRS):
                        refused.append("subtract_subperiod_periods_unrelated")

        # 7a. Single pre-branch qualifier/heading contradiction gate for EVERY op and each margin leg.
        refused.extend(_qualifier_gate(op, resolved))
        refused.extend(_event_label_conflicts(resolved))
        if op != "quarter_shift":
            refused.extend(_sign_convention_conflicts(resolved))
        refused.extend(_bridge_step_conflicts(con, resolved, op))

        if op in ("guidance_vs_actual", "guidance_pct_diff") and len(resolved) == 2:
            for r in resolved:
                _page_meta(con, r)
            noun = _same_counted(*resolved)
            if noun:
                flag(f"both figures are read as a count of '{noun}' from the slides' words: "
                     + " / ".join(f"'{r.get('metric')}'" for r in resolved))
                for r in resolved:
                    unit = noun + ("es" if noun.endswith(("ch", "x", "s")) else "s")
                    r.update(_count_noun=noun, unit_raw=unit, unit_family=None, measure_kind="count", measure_id=None)

        # 7. Measure kind + known measure families (strict 6-way separation).
        mkinds = [r.get("measure_kind") or "unknown" for r in resolved]
        if op in _SAME_MEASURE_OPS:
            if len(set(mkinds)) > 1:
                refused.append(f"measure_kind_mismatch:{sorted(set(mkinds))}")
            if op == "spread_bps" and any(mk not in ("margin", "percent", "growth") for mk in mkinds):
                refused.append(f"spread_bps_requires_rate_or_margin:{sorted(set(mkinds))}")
            raw_groups = [_measure_group(_TARGET_WORDS_RE.sub(" ", str(r.get("metric") or "")).strip()
                                         if op in ("guidance_vs_actual", "guidance_pct_diff") else r.get("metric"),
                                         r.get("measure_id")) for r in resolved]
            if (op in ("guidance_vs_actual", "guidance_pct_diff") and raw_groups == ["revenue_growth", "revenue_ops"]
                    and mkinds == ["growth", "growth"]):
                raw_groups = ["revenue_growth", "revenue_growth"]
                flag("guided_revenue_growth_against_growth_of_revenue_from_operations")
            known_groups = {g for g in raw_groups if g is not None}
            # Operating top-line family: revenue / revenue_ops (incl. "Revenue from contracts
            # with customers", "Net Sales", "Total operating revenue") may compare cautiously
            # when the printed labels differ unproven. Total income, gross revenue, other/
            # interest income, segments and every other measure still hard-refuse.
            def _operating_side(r) -> bool:
                if _measure_group(r.get("metric"), r.get("measure_id")) in _OPERATING_REVENUE_GROUPS:
                    return True
                return _is_operating_revenue_text(r.get("metric")) or _is_operating_revenue_text(r.get("measure_id"))

            def _flag_operating_labels_differ() -> None:
                labels = [(str(r.get("metric") or "").strip() or str(r.get("measure_id") or "").strip())
                          for r in resolved]
                distinct: list[str] = []
                for lab in labels:
                    if lab and lab not in distinct:
                        distinct.append(lab)
                shown = distinct if len(distinct) > 1 else [
                    str(r.get("measure_id") or "").strip() for r in resolved
                    if str(r.get("measure_id") or "").strip()
                ]
                uniq: list[str] = []
                for lab in shown:
                    if lab and lab not in uniq:
                        uniq.append(lab)
                if len(uniq) > 1:
                    flag("measure_labels_differ_unproven: " + " vs ".join(f"'{x}'" for x in uniq[:2]))

            all_operating = all(_operating_side(r) for r in resolved)
            if len(known_groups) > 1:
                if known_groups.issubset(_OPERATING_REVENUE_GROUPS):
                    _flag_operating_labels_differ()
                elif _topline_mode(op, resolved) in ("cross", "same_over_time"):
                    _flag_operating_labels_differ()
                else:
                    refused.append(f"measure_mismatch:{sorted(known_groups)}")
            elif len(known_groups) == 1 and any(g is None for g in raw_groups):
                if all_operating:
                    _flag_operating_labels_differ()
                else:
                    unknown_side = [r for r, g in zip(resolved, raw_groups) if g is None]
                    if any(_is_financial_metric(r.get("metric")) for r in unknown_side):
                        refused.append(f"measure_mismatch_known_vs_unknown:{sorted(known_groups)}")
                    else:
                        flag("measure_labels_differ_unmapped")
            elif not known_groups:
                if all_operating:
                    _flag_operating_labels_differ()
                else:
                    mkeys = [_norm_measure_key(r.get("metric"), r.get("measure_id")) for r in resolved]
                    if len(set(mkeys)) > 1:
                        flag("measure_labels_differ_unmapped")
            elif all_operating:
                # Same group (e.g. Revenue vs Net Sales) but different printed labels/mids: cautious.
                _flag_operating_labels_differ()
        elif op == "margin_pct":
            if mkinds[0] != "amount" or mkinds[1] != "amount":
                refused.append(f"margin_pct_requires_amounts:{mkinds[0]}/{mkinds[1]}")
            num_g = _measure_group(resolved[0].get("metric"), resolved[0].get("measure_id"))
            den_g = _measure_group(resolved[1].get("metric"), resolved[1].get("measure_id"))
            if num_g is None or den_g is None:
                refused.append(f"margin_measure_unrecognized:{num_g}/{den_g}")
            elif num_g == den_g or num_g not in _MARGIN_NUMERATOR_GROUPS or den_g not in _MARGIN_DENOMINATOR_GROUPS:
                refused.append(f"invalid_margin_measures:{num_g}/{den_g}")
        elif op == "margin_delta":
            # Two legs [a_num, a_den, b_num, b_den]: each leg must be a valid margin; cross-leg
            # numerator/denominator/basis/period contradictions refuse (see DECK_SECOND_ORDER.md).
            mgroups = [_measure_group(r.get("metric"), r.get("measure_id")) for r in resolved]
            for ni, di in ((0, 1), (2, 3)):
                if mkinds[ni] != "amount" or mkinds[di] != "amount":
                    refused.append(f"margin_delta_requires_amounts:{mkinds[ni]}/{mkinds[di]}")
                if mgroups[ni] is None or mgroups[di] is None:
                    refused.append(f"margin_delta_measure_unrecognized:{mgroups[ni]}/{mgroups[di]}")
                elif (mgroups[ni] == mgroups[di] or mgroups[ni] not in _MARGIN_NUMERATOR_GROUPS
                        or mgroups[di] not in _MARGIN_DENOMINATOR_GROUPS):
                    refused.append(f"invalid_margin_measures:{mgroups[ni]}/{mgroups[di]}")
                leg_ends = {resolved[i].get("period_end") for i in (ni, di) if resolved[i].get("period_end")}
                if len(leg_ends) > 1:
                    refused.append("margin_delta_intra_leg_period_end_mismatch")
                leg_types = {resolved[i].get("period_type") for i in (ni, di) if resolved[i].get("period_type")}
                if len(leg_types) > 1:
                    refused.append("margin_delta_intra_leg_period_type_mismatch")
            if mgroups[0] is not None and mgroups[0] in _MARGIN_NUMERATOR_GROUPS \
                    and mgroups[2] is not None and mgroups[2] in _MARGIN_NUMERATOR_GROUPS:
                if mgroups[0] != mgroups[2]:
                    refused.append(f"margin_delta_numerator_mismatch:{sorted({mgroups[0], mgroups[2]})}")
            den_a, den_b = mgroups[1], mgroups[3]
            if den_a is not None and den_b is not None and den_a != den_b:
                if {den_a, den_b}.issubset(_OPERATING_REVENUE_GROUPS):
                    la = str(resolved[1].get("metric") or resolved[1].get("measure_id") or den_a).strip()
                    lb = str(resolved[3].get("metric") or resolved[3].get("measure_id") or den_b).strip()
                    flag(f"measure_labels_differ_unproven: '{la}' vs '{lb}'")
                elif _loose_topline_pair(den_a, den_b) is not None and _topline_mode(op, resolved) in ("cross", "same_over_time"):
                    la = str(resolved[1].get("metric") or resolved[1].get("measure_id") or den_a).strip()
                    lb = str(resolved[3].get("metric") or resolved[3].get("measure_id") or den_b).strip()
                    flag(f"measure_labels_differ_unproven: '{la}' vs '{lb}'")
                else:
                    refused.append(f"margin_delta_denominator_mismatch:{sorted({den_a, den_b})}")
            def _leg_basis(idxs) -> str | None:
                vals = [resolved[i].get("basis") for i in idxs]
                expl = {v for v in vals if v in ("consolidated", "standalone")}
                return next(iter(expl)) if len(expl) == 1 and len(vals) == len(expl) * 0 + sum(1 for v in vals if v in expl) and all(v in expl for v in vals) else None
            ea, eb = _leg_basis((0, 1)), _leg_basis((2, 3))
            if ea != eb and (ea is not None or eb is not None):
                refused.append(f"margin_delta_basis_mismatch:{ea}/{eb}")
            def _leg_type(idxs):
                ts = {resolved[i].get("period_type") for i in idxs if resolved[i].get("period_type")}
                return next(iter(ts)) if len(ts) == 1 else None
            ta, tb = _leg_type((0, 1)), _leg_type((2, 3))
            if ta and tb and ta != tb:
                # F: one issuer, same scope and explicit basis, quarter vs full-year margins.
                if not _f_margin_delta_ok(resolved):
                    refused.append(f"margin_delta_period_type_mismatch:{sorted({ta, tb})}")
            isin_a = {str(resolved[i].get("isin")).upper() for i in (0, 1) if resolved[i].get("isin")}
            isin_b = {str(resolved[i].get("isin")).upper() for i in (2, 3) if resolved[i].get("isin")}
            if isin_a and isin_b and isin_a != isin_b:
                ends_a = {resolved[i].get("period_end") for i in (0, 1) if resolved[i].get("period_end")}
                ends_b = {resolved[i].get("period_end") for i in (2, 3) if resolved[i].get("period_end")}
                if not ends_a or not ends_b or ends_a != ends_b:
                    refused.append("margin_delta_period_mismatch")
            if any((r.get("_range_parsed") or {}).get("kind") == "range" for r in resolved):
                refused.append("margin_delta_range_input_unsupported")
            if any((r.get("_range_parsed") or {}).get("kind") == "bound" for r in resolved):
                refused.append("margin_delta_bound_input_unsupported")
            # Each leg must be ONE verified issuer: numerator and denominator from different
            # companies (or an unverified/missing issuer on either side) hard-refuses.
            for leg_no, pair in enumerate(((0, 1), (2, 3))):
                leg_isins = [str(resolved[i].get("isin") or "").strip().upper() for i in pair]
                if not all(leg_isins) or len(set(leg_isins)) != 1:
                    refused.append(f"company_mismatch_within_leg:leg_{leg_no}")
                leg_starts = {str(resolved[i].get("period_start") or "")[:10] for i in pair
                              if resolved[i].get("period_start")}
                if len(leg_starts) > 1:
                    refused.append("margin_delta_intra_leg_period_start_mismatch")
                leg_parts = {(resolved[i].get("_period_meta") or {}).get("part") for i in pair
                             if (resolved[i].get("_period_meta") or {}).get("part")}
                if len(leg_parts) > 1:
                    refused.append("margin_delta_intra_leg_period_label_mismatch")
            # Period labels must agree with their end dates (e.g. "Q2 FY26" cannot end 2025-06-30).
            for r in resolved:
                exp_end = _meta_end(r.get("_period_meta") or {})
                pend = str(r.get("period_end") or "")[:10]
                if exp_end and pend and exp_end != pend:
                    refused.append(f"margin_delta_period_label_contradicts_end:{r.get('period_raw')!r}:{pend}")
            # Cross-company legs must be the exact same period: start (when present), end, and label part.
            _isin_a = {str(resolved[i].get("isin") or "").upper() for i in (0, 1) if resolved[i].get("isin")}
            _isin_b = {str(resolved[i].get("isin") or "").upper() for i in (2, 3) if resolved[i].get("isin")}
            if _isin_a and _isin_b and _isin_a != _isin_b:
                starts_a = {str(resolved[i].get("period_start") or "")[:10] for i in (0, 1) if resolved[i].get("period_start")}
                starts_b = {str(resolved[i].get("period_start") or "")[:10] for i in (2, 3) if resolved[i].get("period_start")}
                if starts_a and starts_b and starts_a != starts_b:
                    refused.append("margin_delta_period_mismatch:period_start")
                parts_a = {(resolved[i].get("_period_meta") or {}).get("part") for i in (0, 1)
                           if (resolved[i].get("_period_meta") or {}).get("part")}
                parts_b = {(resolved[i].get("_period_meta") or {}).get("part") for i in (2, 3)
                           if (resolved[i].get("_period_meta") or {}).get("part")}
                if parts_a and parts_b and parts_a != parts_b:
                    refused.append("margin_delta_period_mismatch:period_label")
            den_text_a = " ".join(str(resolved[1].get("metric") or "").lower().split())
            den_text_b = " ".join(str(resolved[3].get("metric") or "").lower().split())
            if den_a == den_b and den_text_a and den_text_b and den_text_a != den_text_b:
                la = str(resolved[1].get("metric") or den_a).strip()
                lb = str(resolved[3].get("metric") or den_b).strip()
                flag(f"measure_labels_differ_unproven: '{la}' vs '{lb}'")
        elif op in ("ratio", "days_ratio"):
            if any(mk == "growth" for mk in mkinds):
                refused.append(f"growth_not_allowed_in_ratio:{mkinds}")

        # 8. Nature: adjusted vs actual (tracked independently of guidance), guidance vs actual polarity.
        natures = [_eff_nature(r.get("nature")) for r in resolved]
        adj_flags = [bool(r.get("is_adjusted")) for r in resolved]
        slide_proven_out: dict = {}
        if op in ("guidance_vs_actual", "guidance_pct_diff"):
            if natures[0] not in ("guidance", "projection"):
                refused.append(f"guidance_vs_actual_nature_mismatch:{natures}")
            elif natures[1] == "guidance":
                proven = _slide_proven_actual(con, resolved[1])
                if proven is None:
                    refused.append(f"guidance_vs_actual_nature_mismatch:{natures}")
                else:
                    reason, _meta = proven
                    flag("actual_tagged_guidance_slide_proven")
                    first = _slide_proven_actual(con, dict(resolved[0]))
                    if first and first[0] in ("own_column_headed_actual", "base_of_printed_growth"):
                        refused.append("guidance_input_is_itself_a_printed_actual")
                    _page_meta(con, resolved[0])

                    def _cell(rr) -> dict:
                        return {
                            "fact_id": rr.get("fact_id"), "deck_sha256": rr["deck_sha256"],
                            "page": rr["page"], "metric": rr.get("metric"),
                            "amount_raw": rr.get("amount_raw"), "unit_raw": rr.get("unit_raw"),
                            "nature": rr.get("nature"), "slide_heading": rr.get("_slide_heading"),
                            "heading": rr.get("_heading"),
                        }

                    slide_proven_out = {
                        "guidance_cell": _cell(resolved[0]),
                        "actual_cell": _cell(resolved[1]),
                        "slide_proven_actual": {
                            "reason": reason,
                            "label_text": str(resolved[1].get("label_text") or "")[:300],
                            "slide_heading": resolved[1].get("_slide_heading"),
                            "heading": resolved[1].get("_heading"),
                            "period_end_derived": _derived_period_end(resolved[1]),
                            "deck_filed_date": str(resolved[1].get("filed_date") or "")[:10],
                        },
                    }
            elif natures[1] not in ("actual", "adjusted"):
                refused.append(f"guidance_vs_actual_nature_mismatch:{natures}")
        elif op != "quarter_shift":
            distinct_n = set(natures)
            if ("guidance" in distinct_n or "projection" in distinct_n) and (
                "actual" in distinct_n or "adjusted" in distinct_n
            ):
                refused.append("nature_mismatch:guidance_vs_actual")
        if op != "quarter_shift" and any(adj_flags) and not all(adj_flags):
            refused.append("nature_mismatch:adjusted_vs_actual")

        # 9. Exact Decimal parsing & unit normalisation. Ranges keep [low, high] intervals
        # (never a midpoint); compact amount+unit strings ("22MnT") parse their embedded unit;
        # a blank unit on an operational count metric may be inferred only when BOTH metrics
        # prove the exact same count noun (never currency, never across differing nouns).
        inferred_count: tuple[str, str] | None = None
        nouns = [_count_noun_from_metric(r.get("metric")) for r in resolved]
        if nouns and all(nouns) and len({n[1] for n in nouns}) == 1:
            stem = nouns[0][1]
            # Blank-unit sides infer the shared noun; an explicit side must state that very
            # count unit (never a conflicting currency/financial unit).
            ok = True
            for r in resolved:
                unit_raw = str(r.get("unit_raw") or "").strip()
                if not unit_raw:
                    continue
                cu = _custom_unit_stem(unit_raw) if not str(r.get("currency_raw") or "").strip() else None
                if cu is None or cu[1] != stem:
                    ok = False
                    break
            if ok:
                inferred_count = nouns[0]

        def _column_info(r) -> dict | None:
            try:
                return units.normalize_value(
                    Decimal(1), r.get("unit_raw") or "", family=r.get("unit_family"),
                    amount_raw="", currency_hint=r.get("currency_raw") or None,
                    strict_currency_hint=True,
                )
            except units.UnitError:
                return None

        def _embedded_for(r, dec: Decimal, suffix: str) -> dict | None:
            """Normalise `dec` by its embedded suffix; refuse when the unit column contradicts it."""
            try:
                nv = units.normalize_embedded(dec, suffix, currency_hint=r.get("currency_raw") or None)
            except units.UnitError as exc:
                refused.append(f"unit_error_input_{resolved.index(r)}:{exc.code}")
                return None
            if str(r.get("unit_raw") or "").strip():
                col = _column_info(r)
                if col is None or _norm_key_of(col) != _norm_key_of(nv):
                    refused.append(f"unit_contradiction_input_{resolved.index(r)}:{suffix}!={r.get('unit_raw')!r}")
                    return None
            return nv

        one_chart = op == "pct_change" and _same_chart_series(resolved)
        normed: list[dict] = []
        for idx, r in enumerate(resolved):
            rb = r.get("_range_parsed")
            suffix = rb.get("unit_suffix") if rb and rb.get("kind") == "range" else None
            split = None if (rb is not None or suffix) else units.split_amount_unit(r.get("amount_raw"))
            if rb is not None:
                dec = units.range_bound_value(rb)
            elif split is not None and split.get("suffix"):
                dec = split["value"]
            elif split is not None:
                dec = split["value"]
            else:
                dec = units.parse_decimal(r.get("amount_raw"))
            if dec is None:
                refused.append(f"amount_unparseable_input_{idx}:{r.get('amount_raw')!r}")
                continue
            nv = None
            if suffix:
                nv = _embedded_for(r, dec, suffix)
                if nv is None:
                    continue
            elif split is not None and split.get("suffix"):
                nv = _embedded_for(r, dec, split["suffix"])
                if nv is None:
                    continue
            else:
                try:
                    nv = units.normalize_value(
                        dec, r.get("unit_raw") or "", family=r.get("unit_family"),
                        amount_raw=str(r.get("amount_raw") or ""),
                        currency_hint=r.get("currency_raw") or None, strict_currency_hint=True,
                    )
                except units.UnitError as exc:
                    custom_nv = (
                        _normalize_custom_unit(dec, r.get("unit_raw") or "", r.get("currency_raw") or "")
                        if exc.code == "unit_unrecognized" else None
                    )
                    other_inr = any(x is not r and re.search(r"(?i)^(?:inr|rs\.?|₹)$", str(x.get("currency_raw") or "").strip())
                                    for x in resolved)
                    if (unknown_ok and exc.code == "currency_missing" and other_inr
                            and re.fullmatch(r"(?i)\s*(?:cr|crores?|lakhs?|lacs?)\.?\s*", str(r.get("unit_raw") or ""))
                            and not re.search(r"(?i)\$|\busd\b|\beur\b|\bgbp\b|€|£", str(r.get("_page_text") or "$"))):
                        nv = units.normalize_value(dec, r.get("unit_raw"), family=r.get("unit_family"),
                                                   amount_raw=str(r.get("amount_raw") or ""), currency_hint="INR",
                                                   strict_currency_hint=True)
                        open_points.append(f"{_where(r)}: no currency is printed; '{r.get('unit_raw')}' is read as rupees")
                    elif custom_nv is not None:
                        nv = custom_nv
                    elif exc.code == "unit_missing" and inferred_count is not None:
                        display_noun, stem = inferred_count
                        nv = {"value": dec, "unit": display_noun, "factor": Decimal(1),
                              "currency": None, "unit_family": "count",
                              "dimension": f"custom:{stem}"}
                        flag("unit_inferred_from_metric")
                    elif exc.code == "unit_missing" and one_chart:
                        nv = {"value": dec, "unit": "", "factor": Decimal(1), "currency": None,
                              "unit_family": None, "dimension": "one_chart_without_unit"}
                        flag("unit_not_stated_same_chart")
                    else:
                        refused.append(f"unit_error_input_{idx}:{exc.code}")
                        denom = _unit_per_denominator_label(r.get("unit_raw"))
                        if denom:
                            refused.append(f"unit_per_denominator_missing_input_{idx}: 'per {denom}'")
                        continue
            # Exact interval for this input (points are degenerate intervals).
            if rb is not None and rb["kind"] == "range":
                factor = nv["factor"]
                with localcontext() as ctx:
                    ctx.prec = _PREC
                    lo_i, hi_i = rb["low"] * factor, rb["high"] * factor
                r["_interval"] = (lo_i, hi_i)
            elif rb is not None:
                r["_interval"] = (nv["value"], nv["value"])
                r["_is_bound"] = True
            else:
                r["_interval"] = (nv["value"], nv["value"])
            normed.append(nv)

        fx_note = None
        if len(normed) == len(resolved) and op != "quarter_shift":
            curs = {n["currency"] for n in normed if n.get("currency")}
            if len(curs) > 1 and op != "margin_delta":  # margins are dimensionless per leg; intra-leg mismatch refuses in the op
                target = next((n["currency"] for n in normed if n.get("currency")), None)
                converted = True
                for i, nv in enumerate(normed):
                    if nv.get("currency") and nv["currency"] != target:
                        new_val = units.convert_money(nv["value"], nv["currency"], target, fx_rates)
                        if new_val is None:
                            converted = False
                            break
                        normed[i] = {**nv, "value": new_val, "currency": target,
                                     "unit": units.canonical_money_unit(target)}
                        _iv = resolved[i].get("_interval")
                        if _iv is not None:
                            _lo = units.convert_money(_iv[0], nv["currency"], target, fx_rates)
                            _hi = units.convert_money(_iv[1], nv["currency"], target, fx_rates)
                            if _lo is not None and _hi is not None:
                                resolved[i]["_interval"] = (_lo, _hi)
                if converted:
                    fx_note = f"converted to {target} with explicit fx_rates"
                else:
                    refused.append(f"currency_mismatch:{sorted(curs)}")
            dims = {n["dimension"] for n in normed}
            stems = {d[7:] for d in dims if d.startswith("custom:")}
            if len(stems) == 1 and dims == {"count", f"custom:{next(iter(stems))}"} and all(
                    (_custom_unit_stem(str(r.get("unit_raw") or "")) or (None, None))[1] in stems for r in resolved) \
                    and len({r.get("period_end") for r in resolved}) == 1 and resolved[0].get("period_end") \
                    and _largest_of_its_row(con, resolved[-1]):
                noun = next(n for n in normed if n["dimension"] != "count")  # "stores" and "stores"
                normed = [{**n, "unit": noun["unit"], "dimension": noun["dimension"]} for n in normed]
                dims = {noun["dimension"]}
            if len(dims) == 1 and next(iter(dims)).startswith("custom:"):
                # Align singular/plural forms of identical custom domain count units (e.g. coach vs coaches).
                display_u = max((n["unit"] for n in normed if n.get("unit")), key=len, default="")
                normed = [{**n, "unit": display_u} for n in normed]
            nunits = {n["unit"] for n in normed if n.get("unit")}
            if op in _SAME_MEASURE_OPS:
                if len(dims) > 1:
                    refused.append(f"unit_dimension_mismatch:{sorted(dims)}")
                if len(nunits) > 1:
                    refused.append(f"unit_mismatch:{sorted(nunits)}")
            if "mass_annual" in dims:
                raw_units_l = [str(r.get("unit_raw") or "").lower() for r in resolved]
                has_mtpa = any(re.search(r"\bmtpa\b", u) for u in raw_units_l)
                has_other_annual = any(re.search(r"\b(?:ktpa|mmtpa|tpa)\b", u) for u in raw_units_l)
                if has_mtpa and has_other_annual:
                    flag("mtpa_metric_vs_million_ambiguous")

        # 10. A same-company over-time top-line pair: look for the matching measure in every
        # period involved by resolved dates (same issuer/deck, never by printed label); unsettled dates refuse.
        if op in _TOPLINE_OPS and not refused and _topline_mode(op, resolved) == "same_over_time":
            unresolved_dates = any(not _dates_known(r) for r in resolved)
            matching_ids = _matching_topline_fact_ids(con, op, resolved)
            if matching_ids:
                refused.extend(f"topline_matching_measure_fact:{fid}" for fid in matching_ids)
            if unresolved_dates:
                refused.append("topline_matching_measure_date_unsettled")

        if len(normed) == len(resolved):
            isin = str(resolved[0].get("isin") or "").upper()
            gates = _method_gates(con, op, resolved, normed, progress=progress, slide_proven=bool(slide_proven_out),
                                  unknown_ok=unknown_ok,
                                  aliases=(issuer_short_names or {}).get(isin) or [])
            if progress and not gates and _stated_period(resolved[0]) != _stated_period(resolved[1]):
                flag("progress_toward_the_target_not_the_result_for_its_period")
            if op == "delta" and not gates and len({bool(_BEFORE_EXCEPTIONAL_RE.search(str(r.get("metric") or "")))
                                                    for r in resolved}) > 1:
                flag("difference_is_the_effect_of_the_exceptional_items")
            refused.extend(c for c in gates if c not in refused)
        if unknown_ok and len({r.get("isin") for r in resolved}) > 1 and op != "margin_delta":
            # "other measure" is a contradiction: a rate needs one name, an amount one name or one known family
            words = {_measure_words(r) for r in resolved}
            rates = any((r.get("measure_kind") in ("margin", "percent", "growth")) for r in resolved)
            families = {_measure_group(r.get("metric"), r.get("measure_id")) for r in resolved}
            operating = all(_measure_group(r.get("metric"), r.get("measure_id")) in _OPERATING_REVENUE_GROUPS
                            or _is_operating_revenue_text(r.get("metric")) for r in resolved)
            if len(words) > 1 and (rates or not (operating or (len(families) == 1 and None not in families))):
                refused.append("other_measure_across_companies:" + " / ".join(str(r.get("metric")) for r in resolved))
            elif rates:
                open_points.append("what each rate is divided by is not proven to be the same: " + " / ".join(
                    f"{_where(r)}: '{r.get('metric')}'" for r in resolved))
        if refused:
            if across_companies:  # the rank checks repeat some of the delta checks
                refused = list(dict.fromkeys(refused))
            how = {"how": "two companies: if the question itself asks for the difference between them, repeat "
                          "with \"across_companies\": true; the result is the second input minus the first"} if (
                op == "delta" and len(resolved) == 2 and any(c.startswith("company_mismatch:") for c in refused)
            ) else {}
            options = _options(op, refused, resolved, inputs_spec, across_companies, progress, revised_filing)
            if options:
                how = {"how": " | ".join(([how["how"]] if how else []) + options)}
            return _refusal(op, refused, resolved, not_proven, **how)

        if unknown_ok:
            for r in resolved:  # "1.715" crore is often "1,715" with the comma misprinted
                if re.fullmatch(r"\s*\d{1,2}\.\d{3}\s*", str(r.get("amount_raw") or "")) and r.get("currency_raw"):
                    open_points.append(f"{_where(r)}: the slide prints '{r.get('amount_raw')}', which may be a misprint for thousands")
            labels = {" ".join(str(r.get("metric") or "").lower().split()) for r in resolved}
            if len(labels) > 1 and len({bool(r.get("isin")) and r["isin"] for r in resolved}) > 1:
                open_points.append("the slides use different names, not proven to mean one measure: " + " / ".join(
                    f"{_where(r)}: '{r.get('metric')}'" for r in resolved))
            not_proven[:0] = [x for x in dict.fromkeys(open_points)]

        inputs_trust = _inputs_trust(resolved)
        base_citations = _refusal(op, [], resolved, not_proven)["citations"]
        first_line = _plain_statement_line(op, resolved)
        differences = _differences(resolved, first_line)
        comparison = _comparison_plain(op, resolved, first_line)

        def answered(**kw) -> dict:
            out = {
                "tool": "calculate", "op": op, "comparable": True, "refused": False,
                "max_confidence": "cautious",
                "status": "answered", "not_proven": not_proven,
                "comparison": comparison, "differences": differences,
                "inputs": [{k: v for k, v in r.items() if not k.startswith("_")} for r in resolved],
                "inputs_trust": inputs_trust, "citations": base_citations,
            }
            if fx_note:
                out["fx"] = fx_note
            if slide_proven_out:
                out.update(slide_proven_out)
            out.update(kw)
            if across_companies:  # what is not proven is read first
                out = {"not_proven": out.pop("not_proven"), **out}
            if not _no_guard:
                out = ask_store.calc_guard_output(
                    con, op, inputs_spec, resolved, out, as_of=as_of, basis_db=basis_db,
                    fx_rates=fx_rates, issuer_short_names=issuer_short_names, across_companies=across_companies,
                    revised_filing=revised_filing, progress=progress,
                )
            if doubt_alts:
                existing = list(out.get("alternatives") or [])
                seen_ids = {a.get("fact_id") for a in existing}
                existing.extend(a for a in doubt_alts if a.get("fact_id") not in seen_ids)
                out["alternatives"] = existing
                out["cautious"] = True
                out["max_confidence"] = "cautious"
            if open_points:
                if not across_companies:
                    out["not_proven"] = list(dict.fromkeys([*(out.get("not_proven") or []), *open_points]))
                    out["cautious"] = True
                    out["max_confidence"] = "cautious"
                tag = "NOT PROVEN: " if across_companies else "NOT PROVEN (not sure): "
                out["say"] = tag + "; ".join(dict.fromkeys(open_points)) + ". " + str(out.get("say") or out.get("formula") or "")
            return out

        ivs = [r.get("_interval", (nv["value"], nv["value"])) for r, nv in zip(resolved, normed)]
        has_range = any((r.get("_range_parsed") or {}).get("kind") == "range" for r in resolved)

        def range_answered(lo, hi, unit, formula, **kw) -> dict:
            _flo, _fhi, fmt, _brack = _interval_pair(lo, hi)
            out_formula = formula if "=" in formula else f"{formula} = {_formula_result(fmt, unit)}"
            return answered(value=None, result=None,
                            result_range=[_flo, _fhi],
                            is_range_result=True, range_result=fmt, formatted_result=fmt,
                            result_range_str=fmt, unit=unit, formula=out_formula, **kw)

        range_extra: dict = {}
        g_info = resolved[0].get("_range_parsed") if len(resolved) > 1 else None
        if g_info is not None and op in ("guidance_vs_actual", "guidance_pct_diff"):
            act = normed[1]["value"]
            raw_g = units.range_bound_value(g_info)
            with localcontext() as ctx:
                ctx.prec = _PREC
                scale = (normed[0]["value"] / raw_g) if raw_g else Decimal(1)
            if g_info["kind"] == "range":
                lo_n, hi_n = ivs[0]
                act_lo, act_hi = ivs[1]
                if act_hi < lo_n:
                    rel, thr = "below_range", False
                elif act_lo > hi_n:
                    rel, thr = "above_range", False
                elif act_lo >= lo_n and act_hi <= hi_n:
                    rel, thr = "within_range", True
                else:
                    rel, thr = "straddles_range", None
                range_extra = {"range_relation": rel, "threshold_met": thr,
                               "guidance_range": {"low": str(lo_n), "high": str(hi_n)}}
            else:
                bound_n = g_info["value"] * scale
                act_lo, act_hi = ivs[1]
                bop = g_info["op"]
                if bop == ">=":
                    met = True if act_lo >= bound_n else False if act_hi < bound_n else None
                elif bop == ">":
                    met = True if act_lo > bound_n else False if act_hi <= bound_n else None
                elif bop == "<=":
                    met = True if act_hi <= bound_n else False if act_lo > bound_n else None
                else:  # "<"
                    met = True if act_hi < bound_n else False if act_lo >= bound_n else None
                rel = ("meets_threshold" if met is True else
                       "straddles_threshold" if met is None else
                       "below_threshold" if bop in (">=", ">") else "above_threshold")
                range_extra = {"range_relation": rel, "threshold_met": met,
                               "guidance_bound": {"op": bop, "value": str(bound_n)}}

        with localcontext() as ctx:
            ctx.prec = _PREC
            if op == "margin_delta":
                leg_margins: list[Decimal] = []
                for ni, di in ((0, 1), (2, 3)):
                    if normed[ni]["unit"] != normed[di]["unit"]:
                        return _refusal(op, [f"margin_delta_intra_leg_currency_or_unit_mismatch_leg_{ni // 2}"],
                                        resolved, not_proven)
                    if normed[di]["value"] <= 0:
                        return _refusal(op, ["invalid_margin_inputs"], resolved, not_proven)
                    leg_margins.append(normed[ni]["value"] / normed[di]["value"] * Decimal(100))

                def _leg_obj(pair, margin) -> dict:
                    def _side(i) -> dict:
                        rr = resolved[i]
                        return {"fact_id": rr.get("fact_id"), "deck_sha256": rr["deck_sha256"],
                                "page": rr["page"], "metric": rr.get("metric"),
                                "amount_raw": rr.get("amount_raw"), "unit_raw": rr.get("unit_raw"),
                                "value": _out_num(normed[i]["value"]), "unit": normed[i]["unit"]}
                    return {"margin_pct": _out_num(margin), "numerator": _side(pair[0]),
                            "denominator": _side(pair[1])}
                delta_pp = leg_margins[0] - leg_margins[1]

                def _margin_term(ni: int, di: int) -> str:
                    return (f"(({_formula_term(normed[ni]['value'], normed[ni]['unit'])} / "
                            f"{_formula_term(normed[di]['value'], normed[di]['unit'])}) * 100)")
                return answered(value=_out_num(delta_pp), unit="percentage points",
                                leg_a=_leg_obj((0, 1), leg_margins[0]),
                                leg_b=_leg_obj((2, 3), leg_margins[1]),
                                formula=f"{_margin_term(0, 1)} - {_margin_term(2, 3)} = "
                                        f"{_formula_result(_fmt_result(delta_pp), 'percentage points')}")
            if op == "quarter_shift":
                qa, qb = _quarter_ordinal(resolved[0]), _quarter_ordinal(resolved[1])
                if qa is None or qb is None:
                    return _refusal(op, ["quarter_shift_period_unparseable"], resolved, not_proven)
                val = Decimal(qb - qa)
                return answered(value=float(val), unit="quarters",
                                formula=f"{qb} quarters - {qa} quarters = "
                                        f"{_formula_result(_fmt_result(val), 'quarters')}")
            if op == "delta":
                if has_range:
                    (a_lo, a_hi), (b_lo, b_hi) = ivs[0], ivs[1]
                    u = normed[0]["unit"]
                    return range_answered(b_lo - a_hi, b_hi - a_lo, u,
                                          f"[{_fmt_exact(b_lo)}, {_fmt_exact(b_hi)}] {u} - "
                                          f"[{_fmt_exact(a_lo)}, {_fmt_exact(a_hi)}] {u}")
                a, b = normed[0]["value"], normed[1]["value"]
                val = b - a
                factor, dunit = _readable_scale(val, normed[0]["unit"])
                dval = val * factor
                return answered(value=_out_num(dval), unit=dunit,
                                formula=f"{_formula_term(b * factor, dunit)} - "
                                        f"{_formula_term(a * factor, dunit)} = "
                                        f"{_formula_result(_fmt_result(dval), dunit)}")
            if op == "sum":
                (a_lo, a_hi), (b_lo, b_hi) = ivs[0], ivs[1]
                u = normed[0]["unit"]
                if has_range:
                    return range_answered(a_lo + b_lo, a_hi + b_hi, u,
                                          f"[{_fmt_exact(a_lo)}, {_fmt_exact(a_hi)}] {u} + "
                                          f"[{_fmt_exact(b_lo)}, {_fmt_exact(b_hi)}] {u}")
                a, b = normed[0]["value"], normed[1]["value"]
                factor, dunit = _readable_scale(a + b, u)
                dval = (a + b) * factor
                return answered(value=_out_num(dval), unit=dunit,
                                formula=f"{_formula_term(a * factor, dunit)} + {_formula_term(b * factor, dunit)} = "
                                        f"{_formula_result(_fmt_result(dval), dunit)}")
            if op == "subtract_subperiod":
                if has_range:
                    (a_lo, a_hi), (b_lo, b_hi) = ivs[0], ivs[1]
                    u = normed[0]["unit"]
                    return range_answered(a_lo - b_hi, a_hi - b_lo, u,
                                          f"[{_fmt_exact(a_lo)}, {_fmt_exact(a_hi)}] {u} - "
                                          f"[{_fmt_exact(b_lo)}, {_fmt_exact(b_hi)}] {u}")
                a, b = normed[0]["value"], normed[1]["value"]
                val = a - b
                factor, dunit = _readable_scale(val, normed[0]["unit"])
                dval = val * factor
                return answered(value=_out_num(dval), unit=dunit,
                                formula=f"{_formula_term(a * factor, dunit)} - "
                                        f"{_formula_term(b * factor, dunit)} = "
                                        f"{_formula_result(_fmt_result(dval), dunit)}")
            if op == "guidance_vs_actual":
                if has_range:
                    (g_lo, g_hi), (act_lo, act_hi) = ivs[0], ivs[1]
                    u = normed[0]["unit"]
                    return range_answered(act_lo - g_hi, act_hi - g_lo, u,
                                          f"actual [{_fmt_exact(act_lo)}, {_fmt_exact(act_hi)}] {u} - "
                                          f"guidance [{_fmt_exact(g_lo)}, {_fmt_exact(g_hi)}] {u}",
                                          **range_extra)
                g, act = normed[0]["value"], normed[1]["value"]
                val = act - g
                factor, dunit = _readable_scale(val, normed[0]["unit"])
                dval = val * factor
                return answered(value=_out_num(dval), unit=dunit,
                                formula=f"actual {_formula_term(act * factor, dunit)} - "
                                        f"guidance {_formula_term(g * factor, dunit)} = "
                                        f"{_formula_result(_fmt_result(dval), dunit)}",
                                **range_extra)
            if op == "guidance_pct_diff":
                if has_range:
                    (g_lo, g_hi), (act_lo, act_hi) = ivs[0], ivs[1]
                    if g_lo <= 0:
                        _a_lo, _a_hi = ivs[1]
                        _dflo, _dfhi, _dfmt, _dbrack = _interval_pair(_a_lo - g_hi, _a_hi - g_lo)
                        return _refusal(op, ["non_positive_base_pct"], resolved, not_proven,
                                        absolute_delta=None,
                                        absolute_delta_range=[_dflo, _dfhi],
                                        reason_hint="guidance base range includes values <= 0")
                    _vals = [(act - g) / g * Decimal(100) for act in (act_lo, act_hi) for g in (g_lo, g_hi)]
                    u = normed[0]["unit"]
                    return range_answered(min(_vals), max(_vals), "%",
                                          f"((actual [{_fmt_exact(act_lo)}, {_fmt_exact(act_hi)}] {u} - "
                                          f"guidance [{_fmt_exact(g_lo)}, {_fmt_exact(g_hi)}] {u}) / "
                                          f"guidance [{_fmt_exact(g_lo)}, {_fmt_exact(g_hi)}] {u}) * 100",
                                          **range_extra)
                g, act = normed[0]["value"], normed[1]["value"]
                if g <= 0:
                    return _refusal(op, ["non_positive_base_pct"], resolved, not_proven,
                                    absolute_delta=float(round(act - g, 4)),
                                    reason_hint="guidance base <= 0")
                val = (act - g) / g * Decimal(100)
                u = normed[0]["unit"]
                return answered(value=_out_num(val), unit="%",
                                formula=f"(({_formula_term(act, u)} - {_formula_term(g, u)}) / "
                                        f"{_formula_term(g, u)}) * 100 = "
                                        f"{_formula_result(_fmt_result(val), '%')}", **range_extra)
            if op == "pct_change":
                if has_range:
                    (a_lo, a_hi), (b_lo, b_hi) = ivs[0], ivs[1]
                    if a_lo <= 0:
                        _dflo, _dfhi, _dfmt, _dbrack = _interval_pair(b_lo - a_hi, b_hi - a_lo)
                        return _refusal(op, ["non_positive_base_pct"], resolved, not_proven,
                                        absolute_delta=None,
                                        absolute_delta_range=[_dflo, _dfhi])
                    _vals = [(b - a) / a * Decimal(100) for b in (b_lo, b_hi) for a in (a_lo, a_hi)]
                    u = normed[0]["unit"]
                    return range_answered(min(_vals), max(_vals), "%",
                                          f"([{_fmt_exact(b_lo)}, {_fmt_exact(b_hi)}] {u} - "
                                          f"[{_fmt_exact(a_lo)}, {_fmt_exact(a_hi)}] {u}) / "
                                          f"[{_fmt_exact(a_lo)}, {_fmt_exact(a_hi)}] {u} * 100")
                a, b = normed[0]["value"], normed[1]["value"]
                if a <= 0:
                    return _refusal(op, ["non_positive_base_pct"], resolved, not_proven,
                                    absolute_delta=float(round(b - a, 4)))
                val = (b - a) / a * Decimal(100)
                u = normed[0]["unit"]
                return answered(value=_out_num(val), unit="%",
                                formula=f"(({_formula_term(b, u)} - {_formula_term(a, u)}) / "
                                        f"{_formula_term(a, u)}) * 100 = "
                                        f"{_formula_result(_fmt_result(val), '%')}")
            if op == "ratio":
                if has_range:
                    (a_lo, a_hi), (b_lo, b_hi) = ivs[0], ivs[1]
                    if b_lo <= 0 <= b_hi:
                        return _refusal(op, ["division_by_zero"], resolved, not_proven)
                    _vals = [a / b for a in (a_lo, a_hi) for b in (b_lo, b_hi)]
                    _u = "x" if normed[0]["unit"] == normed[1]["unit"] else f"{normed[0]['unit']} / {normed[1]['unit']}"
                    return range_answered(min(_vals), max(_vals), _u,
                                          f"[{_fmt_exact(a_lo)}, {_fmt_exact(a_hi)}] {normed[0]['unit']} / "
                                          f"[{_fmt_exact(b_lo)}, {_fmt_exact(b_hi)}] {normed[1]['unit']}")
                a, b = normed[0]["value"], normed[1]["value"]
                if b == 0:
                    return _refusal(op, ["division_by_zero"], resolved, not_proven)
                val = a / b
                unit_out = "x" if normed[0]["unit"] == normed[1]["unit"] else f"{normed[0]['unit']} / {normed[1]['unit']}"
                return answered(value=_out_num(val), unit=unit_out,
                                formula=f"{_formula_term(a, normed[0]['unit'])} / "
                                        f"{_formula_term(b, normed[1]['unit'])} = "
                                        f"{_formula_result(_fmt_result(val), unit_out)}")
            if op == "days_ratio":
                if has_range:
                    (a_lo, a_hi), (b_lo, b_hi) = ivs[0], ivs[1]
                    if b_lo <= 0 <= b_hi:
                        return _refusal(op, ["division_by_zero"], resolved, not_proven)
                    _vals = [a / b * Decimal(365) for a in (a_lo, a_hi) for b in (b_lo, b_hi)]
                    return range_answered(min(_vals), max(_vals), "days",
                                          f"([{_fmt_exact(a_lo)}, {_fmt_exact(a_hi)}] {normed[0]['unit']} / "
                                          f"[{_fmt_exact(b_lo)}, {_fmt_exact(b_hi)}] {normed[1]['unit']}) * 365 days")
                a, b = normed[0]["value"], normed[1]["value"]
                if b == 0:
                    return _refusal(op, ["division_by_zero"], resolved, not_proven)
                val = a / b * Decimal(365)
                return answered(value=_out_num(val), unit="days",
                                formula=f"({_formula_term(a, normed[0]['unit'])} / "
                                        f"{_formula_term(b, normed[1]['unit'])}) * 365 days = "
                                        f"{_formula_result(_fmt_result(val), 'days')}")
            if op == "margin_pct":
                if has_range:
                    (a_lo, a_hi), (b_lo, b_hi) = ivs[0], ivs[1]
                    if b_lo <= 0 or normed[0]["unit"] != normed[1]["unit"]:
                        return _refusal(op, ["invalid_margin_inputs"], resolved, not_proven)
                    _vals = [a / b * Decimal(100) for a in (a_lo, a_hi) for b in (b_lo, b_hi)]
                    u = normed[0]["unit"]
                    return range_answered(min(_vals), max(_vals), "%",
                                          f"([{_fmt_exact(a_lo)}, {_fmt_exact(a_hi)}] {u} / "
                                          f"[{_fmt_exact(b_lo)}, {_fmt_exact(b_hi)}] {u}) * 100")
                a, b = normed[0]["value"], normed[1]["value"]
                if b <= 0 or normed[0]["unit"] != normed[1]["unit"]:
                    return _refusal(op, ["invalid_margin_inputs"], resolved, not_proven)
                val = a / b * Decimal(100)
                u = normed[0]["unit"]
                return answered(value=_out_num(val), unit="%",
                                formula=f"({_formula_term(a, u)} / {_formula_term(b, u)}) * 100 = "
                                        f"{_formula_result(_fmt_result(val), '%')}")
            if op == "spread_bps":
                if has_range:
                    (a_lo, a_hi), (b_lo, b_hi) = ivs[0], ivs[1]
                    if normed[0]["unit"] == "%" and normed[1]["unit"] == "%":
                        return range_answered((a_lo - b_hi) * Decimal(100), (a_hi - b_lo) * Decimal(100),
                                              "bps",
                                              f"([{_fmt_exact(a_lo)}%, {_fmt_exact(a_hi)}%] - "
                                              f"[{_fmt_exact(b_lo)}%, {_fmt_exact(b_hi)}%]) * 100")
                    if normed[0]["unit"] == "bps" and normed[1]["unit"] == "bps":
                        return range_answered(a_lo - b_hi, a_hi - b_lo, "bps",
                                              f"[{_fmt_exact(a_lo)}, {_fmt_exact(a_hi)}] bps - "
                                              f"[{_fmt_exact(b_lo)}, {_fmt_exact(b_hi)}] bps")
                    return _refusal(op, ["spread_bps_requires_percent"], resolved, not_proven)
                a, b = normed[0]["value"], normed[1]["value"]
                if normed[0]["unit"] == "%" and normed[1]["unit"] == "%":
                    val = (a - b) * Decimal(100)
                    return answered(value=_out_num(val, 2), unit="bps",
                                    formula=f"({_formula_term(a, '%')} - {_formula_term(b, '%')}) * 100 = "
                                            f"{_formula_result(_fmt_result(val, 2), 'bps')}")
                if normed[0]["unit"] == "bps" and normed[1]["unit"] == "bps":
                    val = a - b
                    return answered(value=_out_num(val, 2), unit="bps",
                                    formula=f"{_formula_term(a, 'bps')} - {_formula_term(b, 'bps')} = "
                                            f"{_formula_result(_fmt_result(val, 2), 'bps')}")
                return _refusal(op, ["spread_bps_requires_percent"], resolved, not_proven)
            if op == "rank":
                if has_range:
                    for i1 in range(len(ivs)):
                        for i2 in range(i1 + 1, len(ivs)):
                            if ivs[i1][0] <= ivs[i2][1] and ivs[i2][0] <= ivs[i1][1]:
                                return _refusal(op, ["rank_overlapping_ranges"], resolved, not_proven)
                paired = []
                for r, nv, iv in zip(resolved, normed, ivs):
                    is_range = (r.get("_range_parsed") or {}).get("kind") == "range"
                    entry = {
                        "rank": 0, "label": r["label"], "isin": r.get("isin"),
                        "value": None if is_range else _out_num(nv["value"]), "unit": nv["unit"],
                        "deck_sha256": r["deck_sha256"], "page": r["page"],
                        "filed_date": r["filed_date"],
                        **({"fact_id": r["fact_id"]} if r.get("fact_id") is not None else {})}
                    if is_range:
                        # Exact interval preserved -- never a fabricated midpoint in value or formula.
                        _flo, _fhi, _fmt, _brack = _interval_pair(iv[0], iv[1])
                        entry["value_range"] = [_flo, _fhi]
                        entry["is_range_result"] = True
                        entry["_sort"] = iv[0]
                        entry["_display"] = f"{_brack} {nv['unit']}"
                    else:
                        entry["_sort"] = nv["value"]
                        exact = _fmt_exact(nv["value"])
                        entry["_display"] = f"{exact} {nv['unit']}"
                        if Decimal(str(entry["value"])) != nv["value"]:
                            entry["value_exact"] = exact
                    paired.append(entry)
                paired.sort(key=lambda x: (-x["_sort"], str(x["label"])))
                # Equal values share a rank and are joined by "=", never by ">".
                formula = ""
                for idx, row in enumerate(paired):
                    tied = idx > 0 and row["_sort"] == paired[idx - 1]["_sort"]
                    row["rank"] = paired[idx - 1]["rank"] if tied else idx + 1
                    sep = "" if idx == 0 else (" = " if tied else " > ")
                    formula += f"{sep}{row['label']} ({row['_display']})"
                for row in paired:
                    del row["_sort"], row["_display"]
                return answered(ranking=paired, unit=normed[0]["unit"], formula=formula)
        return _refusal(op, [f"unhandled_op:{op}"], resolved, not_proven)
    finally:
        if owned:
            con.close()
