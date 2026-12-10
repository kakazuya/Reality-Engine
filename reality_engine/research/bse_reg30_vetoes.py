"""T-260 v3-a: deterministic BSE Reg-30 event vetoes ($0 LLM tokens).

Reads ``bse_ann`` (BSE corporate announcements, 2019-12-31 onward) from the read-only
``truth_2026-12-11.duckdb`` snapshot and flags, for every ``forward_panel`` row
``(entity_id, isin, date)``, whether a *strictly causal* high-precision Reg-30 event
occurred in ``[date - 180d, date]``:

``veto_default_distress``  loan/NCD default disclosures, CIRP / IBC / NCLT insolvency, winding-up,
                           OTS, lender recovery action, ROC strike-off of the company itself.
``veto_demerger_break``    composite scheme / demerger / slump sale / amalgamation / merger announcements
                           (entity-continuity breaks: trailing financials stop being comparable).
``veto_regulatory_tax``    adverse GST / Income-Tax demand and penalty orders, CCI penalties, SAED / RIC /
                           windfall levies, anti-dumping / safeguard duties, licence / trading suspensions,
                           USFDA warning letters, SEBI orders.
``veto_any_reg30``         OR of the three.

Timestamps: ``bse_ann.known_at_utc`` (dissemination time). The panel as-of cutoff is the 15:30 IST
close of the panel date (same convention as ``forward_miss_audit.as_of_cutoff_utc``): an announcement
disseminated at or before 15:30:00 IST on date ``D`` is active on ``D``; one disseminated after the
close only becomes active at the next session (``effective_session_date``).

Precision guard: routine noise subcategories (trading window, newspaper clippings, analyst meets,
Reg-39/74/40 certificates, SAST/PIT disclosures, board-meeting intimations, results, ...) are dropped in
SQL before any rule runs; nil/"no default" disclosures, scheme withdrawals/clarifications,
favourable tax outcomes and immaterial (< Rs 1 crore) tax amounts are filtered by explicit rules.

Never writes to live SQLite/DuckDB stores (read-only snapshot, parquet/json outputs only).

Usage::

    python -m reality_engine.research.bse_reg30_vetoes --out D:/RealityEngine/rebuild_2026-12/panel_2026-12-11
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

import numpy as np
import pandas as pd

from reality_engine.research.forward_miss_audit import (
    DEFAULT_KILO_MODEL,
    KILO_BASE,
    validate_free_kilo_model,
)

IST = timezone(timedelta(hours=5, minutes=30))
CLOSE_IST_HOUR = 15
CLOSE_IST_MINUTE = 30
LOOKBACK_DAYS = 180

DEFAULT_PANEL = Path("D:/RealityEngine/rebuild_2026-12/panel_2026-12-11/forward_panel.parquet")
DEFAULT_OUT_DIR = Path("D:/RealityEngine/rebuild_2026-12/panel_2026-12-11")
DEFAULT_CASES_CSVS = (
    Path("D:/RealityEngine/t260/miss_audit_cases.csv"),
    Path("D:/RealityEngine/t260_v2/miss_audit_cases.csv"),
)
PARQUET_NAME = "bse_reg30_vetoes.parquet"
SUMMARY_NAME = "bse_veto_summary.json"

#: ``bse_ann`` begins on this date, so panel months before 2020-06 have a truncated 180d window.
BSE_ANN_START = date(2019, 12, 31)

CATEGORIES: tuple[str, ...] = ("default_distress", "demerger_break", "regulatory_tax")
VETO_COLS: dict[str, str] = {
    "default_distress": "veto_default_distress",
    "demerger_break": "veto_demerger_break",
    "regulatory_tax": "veto_regulatory_tax",
}
OUTPUT_COLUMNS: tuple[str, ...] = (
    "entity_id",
    "isin",
    "date",
    "veto_default_distress",
    "veto_demerger_break",
    "veto_regulatory_tax",
    "veto_any_reg30",
    "reg30_reason",
)

#: Rupee floor under which an explicitly stated tax / penalty amount is treated as immaterial.
MIN_TAX_AMOUNT_CR = 1.0

# The 12 named shock cases in the T-260 v1/v2 miss/trap audits.
NAMED_SHOCK_SYMBOLS: tuple[str, ...] = (
    "PCJEWELLER", "GAYAPROJ", "SADBHAV", "EMBDL", "JUBLPHARMA", "VIPULLTD",
    "GLENMARK", "NUVOCO", "DCMSRIND", "BHARTIARTL", "MRPL", "NDL",
)

# --------------------------------------------------------------------------- #
# Timestamp semantics (strict 15:30 IST session cutoff)
# --------------------------------------------------------------------------- #
def session_cutoff_utc(d: date | str | pd.Timestamp) -> datetime:
    """UTC instant of the 15:30 IST close of calendar date ``d``."""
    ts = pd.Timestamp(d)
    return datetime(ts.year, ts.month, ts.day, CLOSE_IST_HOUR, CLOSE_IST_MINUTE, 0, tzinfo=IST).astimezone(timezone.utc)


def effective_session_date(known_at_utc: datetime | pd.Timestamp) -> date:
    """First session date on which an announcement is usable.

    Disseminated at or before 15:30:00 IST -> same IST date; after the close -> next
    weekday (exchange holidays are not modelled; the causal gate is :func:`is_active`).
    """
    ts = pd.Timestamp(known_at_utc)
    if ts.tzinfo is None:
        ts = ts.tz_localize("UTC")
    ist = ts.tz_convert(IST)
    d = ist.date()
    if (ist.hour, ist.minute, ist.second, ist.microsecond) > (CLOSE_IST_HOUR, CLOSE_IST_MINUTE, 0, 0):
        d = d + timedelta(days=1)
    while d.weekday() >= 5:
        d = d + timedelta(days=1)
    return d


def is_active(
    known_at_utc: datetime | pd.Timestamp,
    as_of_date: date | str | pd.Timestamp,
    lookback_days: int = LOOKBACK_DAYS,
) -> bool:
    """True iff ``cutoff - lookback <= known_at <= cutoff`` where cutoff = 15:30 IST of ``as_of_date``."""
    ts = pd.Timestamp(known_at_utc)
    if ts.tzinfo is None:
        ts = ts.tz_localize("UTC")
    cut = pd.Timestamp(session_cutoff_utc(as_of_date))
    return bool(cut - pd.Timedelta(days=lookback_days) <= ts <= cut)


# --------------------------------------------------------------------------- #
# Rules
# --------------------------------------------------------------------------- #
_F = re.IGNORECASE


@dataclass(frozen=True)
class Rule:
    """One deterministic rule. A row matches when (``sub`` OR ``text``) AND ``require`` AND NOT ``exclude``."""

    category: str
    tag: str
    severity: int
    sub: re.Pattern[str] | None = None      # regex on normalised SUBCATNAME
    text: re.Pattern[str] | None = None     # regex on cleaned NEWSSUB | HEADLINE
    require: re.Pattern[str] | None = None  # must ALSO match the text
    exclude: re.Pattern[str] | None = None  # must NOT match the text
    sub_gate: re.Pattern[str] | None = None  # text rule only applies inside matching subcategories
    text_exclude: re.Pattern[str] | None = None  # extra exclusion applied only to rows matched via ``text`` (not ``sub``)


def _rx(p: str) -> re.Pattern[str]:
    return re.compile(p, _F)


# Negations that mean "nothing happened" for a distress disclosure.
_NEG_DEFAULT = _rx(
    r"\b(?:no|nil|not|without|zero|neither)\s+(?:any\s+)?(?:instance\w*\s+of\s+|case\w*\s+of\s+|event\w*\s+of\s+|material\s+)?default"
    r"|\bnot\s+(?:been\s+)?(?:in|under)\s+default"
    r"|\bnil\s+(?:disclosure|default|report|statement)"
    r"|default\w*\s*[:\-]\s*(?:nil|none|nill|n\.?a\.?|not applicable)"
    r"|confirm\w*.{0,90}\bno\s+default"
    r"|\bhas\s+not\s+defaulted|\bnot\s+defaulted|\bnever\s+defaulted"
    r"|default\s+(?:loss\s+guarantee|rate|risk|probability|option|clause|judge?ment)|\bDLG\b|defaults?\s+in\s+compliance"
    r"|clearance\s+of\s+defaults?|made\s+good|defaults?\s+(?:has|have|was|were)\s+(?:been\s+)?(?:cleared|rectified|regulari[sz]ed|cured)"
    r"|disclosures?\s+of\s+details\s+on\s+payment\s+of\s+interest"
    r"|discharge\s+and\s+closure|settled\s+and\s+paid|repaid\s+in\s+full|fully\s+repaid|closure\s+of\s+(?:bank\s+)?loan"
)

# Distress-subcategory (structured) rules. SUBCATNAME is normalised lower-case.
_CIRP_ADMIT_SUB = (
    r"initiation of corporate insolvency|admission of application by tribunal|appointment of interim resolution"
    r"|replacement of interim resolution|liquidation - corporate insolvency"
)
_CIRP_ONGOING_SUB = (
    r"updates - corporate insolvency|committee of creditors|^list of creditors|invitation of resolution plan"
    r"|resolution plans? received|filing of resolution plan|rejection of resolution"
)

_DEBT_WORDS = (
    r"(?:loan|bank|ncds?|debentures?|interest|principal|repayment|instal+ments?|ecb|borrowings?|lenders?|facility|facilities"
    r"|bonds?|redemption|debt|dues|payment|obligations?|commercial paper|financial institutions?)"
)

# A scheme / demerger announcement only counts once it is a definitive corporate step.
_STAGE = _rx(
    r"approv|sanction|\bfile[ds]?\b|filing|\bapplication|petition|no[- ]objection|observation\s+letter|\bNOC\b|swap|share[- ]entitlement"
    r"|effective\s+date|appointed\s+date|record\s+date|\bNCLT\b|tribunal|completes?|completion|implement|executed|entered\s+into"
)
# Definitive stage only for the broad amalgamation / merger tag (hearings, meeting notices and filings are skipped).
_STAGE_STRONG = _rx(
    r"approv|sanction|effective\s+date|appointed\s+date|record\s+date|swap|exchange\s+ratio|entitlement|observation\s+letter"
    r"|no[- ]objection|\bNOC\b|complet|(?:nclt|tribunal|court).{0,40}\border\b|\border\b.{0,40}(?:nclt|tribunal|court)"
)
# Noise: withdrawals, clarifications, registrar/RTA/auditor mergers, wholly-owned-subsidiary housekeeping, etc.
_DEMERGER_EXCL = _rx(
    r"withdraw|withdrawn|\blapse[sd]?\b|terminat|not\s+to\s+proceed|not\s+proceed|abandon|called\s+off|cancel+ed|clarification|rumou?rs?"
    r"|price\s+movement|volume\s+movement|scrutini[sz]er|e-?voting|trading\s+window|mutual\s+fund|master\s+circular|esop|employee\s+stock|stock\s+option"
    r"|registrar|\bRTA\b|share\s+transfer\s+agent|transfer\s+agent|rating\s+agency|auditors?\b|chartered\s+accountants?|\bLLP\b"
    r"|wholly[- ]owned\s+subsidiar|\bWOS\b|step[- ]down\s+subsidiar|warrants?|preferential|allotment|rights\s+issue|\bQIP\b|\bscheme\s+of\s+(?:buy[- ]?back|capital\s+reduction)"
    r"|composite\s+scheme\s+of\s+arrangement\s+.{0,40}(?:modif|amend)"
    r"|private\s+limited|\bpvt\b|\(p\)\s*ltd|partnership|proprietor|(?:capital|share)\s+reduction|reduction\s+(?:of|and)\s+(?:share\s+)?(?:capital|consolidation)|consolidation\s+of\s+(?:equity\s+)?shares"
)

RULES: tuple[Rule, ...] = (
    # ------------------------------- default / distress ------------------------------- #
    Rule("default_distress", "liquidation_winding_up", 100,
         sub=_rx(r"^winding-up|liquidation - corporate insolvency"),
         text=_rx(r"(?:order|petition|application|proceedings?|notice)\s+(?:for|of|under)?\s*(?:the\s+)?(?:winding[- ]?up|liquidation)\b"
                  r"|(?:winding[- ]?up|liquidation)\s+(?:order|petition|proceedings?)"),
         exclude=_rx(r"voluntary|solvent|subsidiar|step[- ]down|associate|\bWOS\b|\bLLP\b|completion of liquidation of|closure\s+of\s+(?:operations?|unit|plant|business|branch|factory)")),
    Rule("default_distress", "cirp_admitted", 95,
         sub=_rx(_CIRP_ADMIT_SUB),
         text=_rx(r"(?:admit(?:ted|ting|s)?|admission\s+of|initiat\w+|commenc\w+)\b.{0,70}\b(?:insolvency|CIRP|corporate\s+debtor)"
                  r"|\b(?:insolvency|CIRP)\b.{0,50}\b(?:admitted|initiated|commenced)"
                  r"|(?:interim|resolution)\s+professional\s+(?:has\s+been\s+)?(?:appointed|replaced)"),
         exclude=_rx(r"\bscheme\b|no\s+(?:insolvency|CIRP)|withdraw|dismiss|rejected the\s+(?:petition|application)|\bnot\s+admit"),
         text_exclude=_rx(r"to\s+acquire|for\s+acquisition|acquisition\s+of|acquir\w+|successful\s+resolution\s+applicant|against\s+m/?s\b|against\s+(?:our\s+)?(?:customer|debtor)")),
    Rule("default_distress", "loan_default_disclosure", 92,
         sub=_rx(r"defaults on payment of interest"),
         text=None,
         exclude=_NEG_DEFAULT),
    Rule("default_distress", "insolvency_petition", 90,
         text=_rx(r"insolvency\s+(?:and\s+bankruptcy\s+)?(?:code|petition|proceedings?|application)|\bIBC\b"),
         require=_rx(r"(?:petition|application|demand\s+notice|moratorium|initiated|commenced|admitted|section\s*(?:7|9|10)\b)"),
         exclude=_rx(r"\bscheme\b|no\s+(?:insolvency|CIRP)|withdraw|dismiss|\bsettle|\bresolution\s+plan\b.{0,40}\bapprov|vendor|supplier|customer|operational creditor.{0,30}(?:against|of)\s+(?:our|the)\s+customer|commodity|disclosure under reg\w*\s*29|sast|against\s+m/?s\b|(?:filing|filed)\s+(?:of\s+)?(?:an\s+)?(?:application|petition)\s+(?:under|before)\s+.{0,60}against\s+(?:m/?s|[A-Z])")),
    Rule("default_distress", "cirp_ongoing", 85,
         sub=_rx(_CIRP_ONGOING_SUB),
         text=_rx(r"\bCIRP\b|corporate\s+insolvency\s+resolution\s+process|committee\s+of\s+creditors|resolution\s+professional"),
         exclude=_rx(r"\bscheme\b|no\s+(?:insolvency|CIRP)|vendor|supplier|customer|(?:completion|conclusion)\s+of\s+(?:the\s+)?CIRP"),
         text_exclude=_rx(r"to\s+acquire|for\s+acquisition|acquisition\s+of|acquir\w+|successful\s+resolution\s+applicant|participat\w+|resolution\s+applicant|bidder|eligib\w+"
                          r"|(?:settlement|resolution)\s+(?:proposal|plan)\s+for\s+\w|company\s+s\s+(?:settlement|resolution)\s+(?:proposal|plan)")),
    Rule("default_distress", "debt_default_text", 85,
         text=_rx(r"\bdefault(?:ed|s|ing)?\b.{0,80}\b" + _DEBT_WORDS + r"|\b" + _DEBT_WORDS + r"\b.{0,80}\bdefault(?:ed|s|ing)?\b"),
         exclude=_NEG_DEFAULT),
    Rule("default_distress", "ibc_moratorium", 85,
         text=_rx(r"\bmoratorium\b"),
         require=_rx(r"insolvency|\bIBC\b|CIRP|section\s*14|NCLT|national company law tribunal"),
         exclude=_rx(r"covid|rbi.{0,40}moratorium|loan moratorium (?:granted|availed|extended)|\bscheme\b|no\s+(?:insolvency|CIRP)")),
    Rule("default_distress", "cirp_plan_approved", 80,
         sub=_rx(r"approval of resolution plan by tribunal"),
         text=None),
    Rule("default_distress", "lender_recovery_action", 80,
         text=_rx(r"\bsarfaesi\b|section\s*13\s*\(\s*[24]\s*\)|symbolic\s+possession\s+of\s+(?:the\s+)?(?:mortgaged|secured|property|properties|assets?)"
                  r"|recall\s+notice|\brecall(?:ed|s)?\s+(?:of\s+)?(?:the\s+)?(?:loan|facilit\w+|credit|advance)"
                  r"|debts?\s+recovery\s+tribunal|\bDRT\b|wil+ful\s+defaulter"
                  r"|classif\w+\s+(?:as\s+)?(?:a\s+)?(?:fraud|non[- ]performing\s+asset|NPA)\b|declared\s+(?:as\s+)?(?:a\s+)?(?:NPA|non[- ]performing)"
                  r"|(?:account|loan)s?.{0,40}\b(?:NPA|non[- ]performing)\b"),
         exclude=_rx(r"\bscheme\b|no\s+(?:default|npa)|\bnil\b|auction.{0,30}(?:of\s+)?(?:our|their)\s+(?:borrower|debtor)|reg(?:ulation)?\s*29\b|sast|sale\s+of\s+(?:NPA|stressed|non[- ]performing)|written[- ]?off\s+loans|(?:NPA|stressed\s+assets?)\s+(?:to|with)\s+(?:ARC|asset\s+reconstruction)|assignment\s+of|freehold|greenfield|handover")),
    Rule("default_distress", "ots_settlement", 75,
         text=_rx(r"\bone[- ]?time[- ]?settlement\b|\bOTS\b"),
         require=_rx(r"bank|lender|loan|financial\s+institution|asset\s+reconstruction|\bARC\b|credit|NBFC|debt|dues|borrow"),
         exclude=_rx(r"\bnil\b|no\s+(?:OTS|one[- ]?time)|\bscheme\s+of\s+(?:arrangement|amalgamation)|employee|voluntary retirement|\bVRS\b")),
    Rule("default_distress", "delayed_debt_payment", 70,
         text=_rx(r"(?:delay(?:ed|s)?|failure|failed|unable|inability|non[- ]payment|irregular(?:ity)?)\s+(?:in\s+|to\s+|of\s+)?(?:repay\w*|pay\w*|servic\w*|redemption|meeting)\b.{0,60}\b(?:interest|principal|instal+ments?|\bEMI\b|ncds?|debentures?|loans?|borrowings?|lenders?|bank|redemption|bonds?|commercial paper)"),
         exclude=_rx(r"\bno\s+delay|\bnil\b|not\s+(?:delay|fail)|\bscheme\b|regulat\w+\s+filing|statutory dues|dividend|call\s+money|\bfines?\b|\bSOP\b|sale\s+deed|compensation|waiv\w+\s+of\s+interest|penal\s+interest\s+on\s+delayed")),
    Rule("default_distress", "pledge_invocation", 70,
         text=_rx(r"invocation\s+of\s+(?:the\s+)?(?:pledge|pledged\s+shares|corporate\s+guarantee|personal\s+guarantee)"
                  r"|(?:pledge|pledged\s+shares)\s+(?:has|have|was|were)\s+(?:been\s+)?invoked|lenders?\s+(?:has|have)\s+invoked"
                  r"|invok\w+\s+(?:of\s+)?(?:the\s+)?pledge|pledge\s+invok\w+"),
         exclude=_rx(r"\bnil\b|no\s+(?:pledge|invocation)|reg(?:ulation)?\s*29\b|release\s+of\s+pledge|revok")),
    Rule("default_distress", "roc_strike_off", 70,
         text=_rx(r"strik\w*[- ]?off|struck[- ]?off"),
         require=_rx(r"name\s+of\s+(?:the\s+)?company|company'?s?\s+name|registrar\s+of\s+compan|\bROC\b|section\s*248|register\s+of\s+compan|ministry\s+of\s+corporate\s+affairs|\bMCA\b"),
         exclude=_rx(r"subsidiar|step[- ]down|\bWOS\b|associate|joint\s+venture|\bLLP\b|group\s+compan|promoter|vendor|customer|(?:application|intend|propos\w+|decid\w+|resolv\w+|consider\w+).{0,40}strik")),
    Rule("default_distress", "rating_default", 65,
         sub_gate=_rx(r"^credit rating"),
         text=_rx(r"(?:downgrad\w*|revis\w*|migrat\w*|moved?|reaffirm\w*|assign\w*)\b.{0,50}\b(?:to|as|at)\s*['\"]?\[?(?:ICRA|CARE|CRISIL|IND|ACUITE|BWR|BRICKWORK|INFOMERICS|SMERA)?\]?\s*['\"]?D(?:\)|\]|\b)(?!\w)"
                  r"|\b(?:in\s+default|default\s+(?:grade|category)|rating\s+watch\s+with\s+default)\b"),
         exclude=_rx(r"issuer\s+default|\bIDR\b|upgrad|outlook|\bnot\s+in\s+default|no\s+default|\bnil\b|\bA\+|AA|\bBBB|\bBB\b|\bB\b\+|\bA1")),
    # ------------------------------- demerger / continuity break ------------------------------- #
    Rule("demerger_break", "demerger", 80,
         text=_rx(r"\bde-?merg(?:er|e|ed|ing)\b|\bspin[- ]?off\b|\bhive[- ]?(?:off|down)\b|\bhiving[- ]?(?:off|down)\b|\bslump\s+(?:sale|exchange)\b"
                  r"|\bbusiness\s+transfer\s+agreement\b|\bsale\s+of\s+(?:the\s+)?(?:whole|entire)\s+.{0,30}undertaking"),
         require=_STAGE,
         exclude=_DEMERGER_EXCL),
    Rule("demerger_break", "composite_scheme", 75,
         text=_rx(r"\bcomposite\s+scheme\b"),
         require=_STAGE,
         exclude=_DEMERGER_EXCL),
    Rule("demerger_break", "scheme_amalgamation", 65,
         text=_rx(r"scheme\s+of\s+(?:arrangement|amalgamation|merger|reconstruction)\b|\bamalgamat\w+|\bmerger\b|\bmerge(?:d|s)?\s+(?:with|into)\b|\bmerging\b"),
         require=_STAGE_STRONG,
         exclude=_DEMERGER_EXCL,
         text_exclude=_rx(r"between\s+(?:the\s+)?(?:two\s+|its\s+|our\s+)?subsidiar|(?:two|its|our|the\s+company'?s?)\s+(?:material\s+)?subsidiar\w+.{0,40}(?:merge|amalgamat)")),
    # ------------------------------- regulatory / tax ------------------------------- #
    Rule("regulatory_tax", "regulator_suspension", 70,
         text=_rx(r"(?:suspen(?:d|ded|sion)|cancel+(?:ed|ation)|revo[ck]\w*)\s+(?:of\s+)?(?:the\s+)?(?:its\s+|our\s+)?(?:licen[cs]e|registration|certificate\s+of\s+registration|authori[sz]ation|permit|recognition|certificate\s+of\s+authority)"
                  r"|licen[cs]e\s+(?:has\s+been\s+|was\s+)?(?:cancel+ed|suspended|revoked)"
                  r"|(?:suspension\s+of\s+trading|trading\s+(?:in|of)\s+.{0,40}\s+(?:has\s+been\s+)?suspended)"
                  r"|\bdebarred\b|\bbarred\s+from\s+(?:accessing|dealing|the\s+securities|capital|participating)"
                  r"|(?:factory|plant|unit|mine|mining|operations?|production|stop[- ]work|prohibitory)\s+closure\s+(?:order|notice|direction)s?|(?:closure|stop[- ]work|prohibitory)\s+(?:order|direction)s?\s+(?:from|issued|passed|by|received)"
                  r"|(?:pollution\s+control\s+board|PCB)\b.{0,60}\b(?:closure|shut\s*down|direction)"),
         exclude=_rx(r"revocation\s+of\s+suspension|suspension\s+(?:has\s+been\s+)?(?:revoked|lifted|withdrawn|revoca)|\brevoc\w+\s+of\s+(?:the\s+)?(?:order|suspension)"
                     r"|voluntary|surrender|resum|restart|re-?open|covid|lockdown|pandemic|temporary\s+suspension\s+of\s+(?:operations|production|work)"
                     r"|suspension\s+of\s+(?:operations|production|work|plant)|(?:ex-?)?(?:cfo|director|employee|officer|auditor|manager|member)\b.{0,30}suspen|suspended\s+(?:board|directors?)"
                     r"|in\s+lieu\s+of\s+suspended|\bscheme\b|mutual\s+fund|nil|no\s+(?:suspension|licen)|book\s+closure|register\s+of\s+members|affirm|not\s+debarred|declar|revocation\s+of|cancellation\s+of\s+suspension|unwanted\s+suspension|wholly[- ]owned|subsidiary")),
    Rule("regulatory_tax", "cci_penalty", 65,
         text=_rx(r"competition\s+commission|\bCCI\b|competition\s+act"),
         require=_rx(r"penalt|\bfine[sd]?\b|order\s+(?:under|u/s)\s+section\s*27|section\s*27\s+of|cease\s+and\s+desist|cartel|abuse\s+of\s+(?:a\s+)?dominan|DG\s+report|investigation\s+(?:report|ordered|initiated)|section\s*(?:3|4)\s+of"),
         exclude=_rx(r"approv|clearance|green\s+channel|combination|grant(?:ed|s)?\b|no[- ]objection|\bnoc\b|cleared|recogni[sz]e|scheme\b")),
    Rule("regulatory_tax", "sebi_order", 65,
         text=_rx(r"\bSEBI\b.{0,60}\b(?:interim|ex[- ]parte|confirmatory|adjudicat\w+|final)\s+order|\border\b.{0,40}\bSEBI\b.{0,60}(?:impound|disgorg|prohibit|barr|restrain|debar|penalt)"
                  r"|SEBI.{0,50}(?:impound|disgorg|debar)"),
         exclude=_rx(r"nil|no\s+order|scheme\b|favou?r|set\s+aside|quash|revoc|settlement\s+order\s+under|sat\s+(?:has\s+)?(?:set|quash)|compliance\s+report|affirm|declar|not\s+debarred")),
    Rule("regulatory_tax", "forensic_audit", 55,
         text=_rx(r"forensic\s+audit"),
         exclude=_rx(r"nil|no\s+forensic|appointment\s+of\s+(?:a\s+)?forensic\s+auditor\s+for\s+(?:the\s+)?(?:subsidiar|routine)|\bscheme\b|completed\s+without|no\s+adverse")),
    Rule("regulatory_tax", "usfda_action", 60,
         text=_rx(r"warning\s+letter|import\s+alert|\bOAI\b|official\s+action\s+indicated|consent\s+decree|\bform[- ]?483\b|complete\s+response\s+letter"),
         require=_rx(r"\bUS\s*FDA\b|\bUSFDA\b|\bFDA\b|food\s+and\s+drug|facility|plant|\bunit\b|inspection|\bMHRA\b|\bEMA\b|\bANVISA\b|\bTGA\b"),
         exclude=_rx(r"administrative\s+warning|advisory\s+cum|\bSEBI\b|\bBSE\b|\bNSE\b|stock\s+exchange|exchange\s+of\s+india|regulation\s*31a|aadhar|\bPAN\b|change\s+of\s+name|reclassification|promoter|disclosure\s+of\s+the\s+aadhar|\bno\s+observations?\b|zero\s+(?:form\s*)?(?:483|observations?)|nil\s+observations?|\bEIR\b|closure\s+of\s+inspection|closed\s+out|\bVAI\b|lifted|resolved|removal\s+of")),
    Rule("regulatory_tax", "govt_duty_shock", 55,
         text=_rx(r"special\s+additional\s+excise\s+dut\w+|\bSAED\b|road\s+and\s+infrastructure\s+cess|windfall\s+(?:profit\s+)?tax"
                  r"|\bexport\s+(?:duty|levy|ban|restriction|curbs?)\b.{0,50}\b(?:impos\w+|levi\w+|introduc\w+|hike\w*|increas\w+|prohibit\w*|ban\w*|impact)"
                  r"|(?:impos\w+|levi\w+|introduc\w+|hike\w*|increas\w+|prohibit\w*|ban\w*)\b.{0,50}\bexport\s+(?:duty|levy|ban|restriction)"),
         exclude=_rx(r"withdraw\w*\s+(?:of\s+)?(?:the\s+)?(?:export|SAED|windfall)|rollback|roll[- ]back|removal|abolish|nil\s+(?:duty|rate)|scrapp?ed|\bscheme\b|\bMEIS\b|\bRoDTEP\b")),
    Rule("regulatory_tax", "antidumping", 50,
         text=_rx(r"anti[- ]?dumping|countervailing\s+dut\w+|safeguard\s+dut\w+"),
         require=_rx(r"impos\w+|levy|levied|provisional|final\s+findings?|preliminary|initiat\w+|investigation|recommend\w+|duty\s+of|\d+(?:\.\d+)?\s*%"),
         exclude=_rx(r"revoc|terminat\w+\s+(?:of\s+)?(?:the\s+)?investigation|no\s+(?:anti|duty)|\bscheme\b|\bpress\s+release\s+on\s+launch")),
    Rule("regulatory_tax", "gst_order", 45,
         text=_rx(r"\b(?:c|s|i|u|ut)?gst\b\s*(?:authorit\w+|department|dept\.?)?[^.]{0,60}\b(?:demand|penalt\w+|assessment|order[s]?\s+(?:from|passed|under|by|of|received)|notice\s+of\s+demand|raid|search\s+and\s+seizure|search\s+operation|seizure)"
                  r"|(?:demand|penalt\w+|order[s]?|assessment\s+order)\s+(?:under|u/s|pursuant\s+to|from|passed\s+by|issued\s+by|received\s+from)\s+(?:the\s+)?(?:section\s*\d+\w*\s+(?:of\s+)?)?(?:the\s+)?(?:(?:c|s|i|u|ut|state|central)\s*)?(?:gst|goods\s+and\s+services?\s+tax|(?:deputy|assistant|joint|additional|principal|superintendent|state\s+tax|commissioner)[^.]{0,60}(?:gst|goods\s+and\s+services?\s+tax|central\s+excise))"
                  r"|(?:c|s|i|u|ut)?gst\s+(?:demand|order|penalty|notice)|goods\s+and\s+services?\s+tax\s+(?:demand|order|penalty)"
                  r"|(?:DGGI|directorate\s+general\s+of\s+(?:gst|goods))\b.{0,60}(?:demand|penalt|search|raid|order|notice)"),
         exclude=_rx(r"(?:incl(?:uding|usive|\.)?|plus|excl(?:uding|usive)?|\+|extra|add(?:itional)?|net\s+of)\s*(?:of\s*)?(?:applicable\s*)?(?:gst|taxes)"
                     r"|gst\s*(?:registration|number|no\.?|rates?|council|refunds?|credit|invoices?|tax\s+invoice|rationali[sz]ation|cut|reduction|reform)"
                     r"|favou?r(?:able)?|set\s+aside|quash|dismiss|waiv|relief|refund|appreciation|stay(?:ed)?\s+(?:on|of)|appeal\S*\s+(?:has\s+been\s+)?allowed"
                     r"|no\s+(?:demand|penalty|liability|adverse)|input\s+tax\s+credit|\bnil\b|reversal|\bscheme\b|dropped|deleted|\bdrops?\b|closed\b|cancell?ed\s+the\s+(?:demand|order)|lump\s?sum|(?:order|contract|tender|LOI|LoA)\s+(?:worth|value|of|for)\s+rs|\bbid\b|quarterly\s+gst|gst\s+return|gst\s+compliance")),
    Rule("regulatory_tax", "income_tax_order", 45,
         text=_rx(r"income[- ]?tax\s*(?:department|dept\.?|authorit\w+|officer|act)?[^.]{0,70}\b(?:assessment\s+order|demand|penalt\w+|search\s+and\s+seizure|search\s+operation|survey|raid|order[s]?\s+(?:from|passed|under|by|received)|addition|disallow\w*|block\s+assessment)"
                  r"|(?:assessment\s+order|demand\s+(?:notice|order)|penalty\s+order|order[s]?)\s+(?:under|u/s|from|passed\s+by|issued\s+by|received\s+from)\s+(?:the\s+)?(?:section\s*\d+\w*\s+(?:of\s+)?)?(?:the\s+)?(?:income[- ]?tax|deputy\s+commissioner\s+of\s+income|assistant\s+commissioner\s+of\s+income|commissioner\s+of\s+income|joint\s+commissioner\s+of\s+income|principal\s+commissioner\s+of\s+income|assessing\s+officer|ITO\b|DCIT|ACIT|PCIT|CIT\b)"
                  r"|income[- ]?tax\s+(?:demand|assessment|order|search|survey|raid|matter)"),
         exclude=_rx(r"refund|favou?r(?:able)?|set\s+aside|quash|dismiss|appeal\S*\s+(?:has\s+been\s+)?allowed|waiv|relief|deduction\s+of\s+income\s+tax|\btds\b|withholding|tax\s+deducted|dividend|section\s*115\w*|new\s+tax\s+regime|lower\s+rate|tax\s+(?:holiday|exemption)|income\s+tax\s+return|\bITR\b|e-?filing|advance\s+tax|rectif\w+|certificate|\bnil\b|no\s+(?:demand|penalty|liability)|\bscheme\b|resident|non-?resident|updat\w+\s+return|143\s*\(\s*1\s*\)|processing\s+of\s+return|drop|closed\b|stay(?:ed)?\s+(?:on|of)")),
)

# Subcategories dropped in SQL before any rule runs (routine / non-event filings).
NOISE_SUBCATS: tuple[str, ...] = (
    "closure of trading window", "newspaper publication", "agm", "egm", "postal ballot", "shareholding",
    "analyst / investor meet", "investor presentation", "earnings call transcript", "book closure", "book closure / agm",
    "reg. 13(3) - statement of investor complaints", "reg. 34 (1) annual report", "reg.24(a)-annual secretarial compliance",
    "declaration of nav", "business responsibility and sustainability reporting (brsr)",
    "allotment of esop / esps", "appointment of company secretary / compliance officer",
    "resignation of company secretary / compliance officer", "change in directorate", "resignation of director",
    "appointment of statutory auditor/s", "financial results", "board meeting", "board meeting rescheduled",
    "dividend", "dividend updates", "daily buy back of equity shares", "meeting updates", "change in registered office address",
    "amendments to memorandum & articles of association", "monitoring agency report", "integrated filing (financial)",
    "outcome without intimation", "resignation of chief financial officer (cfo)", "code of conduct under sebi (pit) regulations, 2015",
    "trading plan under sebi (pit) regulations, 2015", "allotment of equity shares", "reg. 32 (1), (3) - statement of deviation & variation",
    "change in management", "appointment of director", "cessation",
)
NOISE_SUBCAT_PREFIXES: tuple[str, ...] = (
    "reg. 39", "reg. 74", "certificate under reg", "reg. 40", "reg. 7(3)", "reg.24", "reg. 24", "reg. 90", "reg 90",
    "disclosures under reg", "disclosure under reg", "format of the", "regulation 61", "reg. 50 (1)", "reg. 57", "reg. 13",
    "reg. 10", "disclosures by", "quarterly disclosures by", "reg.13",
)
# Prefixed noise exceptions that are real distress disclosures (kept).
NOISE_PREFIX_KEEP: tuple[str, ...] = (
    "disclosures by listed entities of defaults", "quarterly disclosures by listed entities of defaults",
)
NOISE_CATEGORIES: tuple[str, ...] = ("Mutual Fund", "New Listing", "Insider Trading / SAST")


# --------------------------------------------------------------------------- #
# Text normalisation + classification
# --------------------------------------------------------------------------- #
_ESC_RX = re.compile(r"\\x[0-9A-Fa-f]{2}|<\s*br\s*/?>|&nbsp;", re.I)
_WS_RX = re.compile(r"\s+")


def clean_text(newssub: Any, headline: Any) -> str:
    """Collapse escapes/whitespace; ``NEWSSUB | HEADLINE``."""
    parts = []
    for v in (newssub, headline):
        s = "" if v is None or (isinstance(v, float) and np.isnan(v)) else str(v)
        s = _ESC_RX.sub(" ", s)
        parts.append(_WS_RX.sub(" ", s).strip())
    return " | ".join(p for p in parts if p)


def normalise_subcat(sub: Any) -> str:
    s = "" if sub is None or (isinstance(sub, float) and np.isnan(sub)) else str(sub)
    return _WS_RX.sub(" ", s).strip().lower()


def is_noise_subcat(sub_norm: str) -> bool:
    """True for routine subcategories that never carry a veto event."""
    if any(sub_norm.startswith(k) for k in NOISE_PREFIX_KEEP):
        return False
    if sub_norm in NOISE_SUBCATS:
        return True
    return any(sub_norm.startswith(p) for p in NOISE_SUBCAT_PREFIXES)


_AMOUNT_RX = re.compile(
    r"(?:rs\.?|inr|₹|rupees)\s*([\d][\d,]*(?:\.\d+)?)\s*(crores?|cr\b|lakhs?|lacs?|million|mn\b|billion|bn\b|thousand)?",
    re.I,
)
_UNIT_TO_RUPEE = {
    "crore": 1e7, "crores": 1e7, "cr": 1e7, "lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "lacs": 1e5,
    "million": 1e6, "mn": 1e6, "billion": 1e9, "bn": 1e9, "thousand": 1e3,
}


def max_amount_crore(text: str) -> float | None:
    """Largest explicit rupee amount in ``text`` in Rs crore, or ``None`` when no amount is stated."""
    best: float | None = None
    for num, unit in _AMOUNT_RX.findall(text or ""):
        try:
            val = float(num.replace(",", ""))
        except ValueError:
            continue
        mult = _UNIT_TO_RUPEE.get((unit or "").lower().rstrip("."), 1.0)
        cr = val * mult / 1e7
        best = cr if best is None else max(best, cr)
    return best


_AMOUNT_GATED_TAGS = frozenset({"gst_order", "income_tax_order", "cci_penalty"})


def _rule_mask(rule: Rule, sub: pd.Series, text: pd.Series) -> pd.Series:
    m = pd.Series(False, index=text.index)
    if rule.sub is not None:
        m |= sub.str.contains(rule.sub, regex=True)
    if rule.text is not None:
        t = text.str.contains(rule.text, regex=True)
        if rule.sub_gate is not None:
            t &= sub.str.contains(rule.sub_gate, regex=True)
        if rule.text_exclude is not None and t.any():
            t &= ~text.str.contains(rule.text_exclude, regex=True)
        if rule.require is not None:
            t &= text.str.contains(rule.require, regex=True)
        m |= t
    if rule.exclude is not None and m.any():
        m &= ~text.str.contains(rule.exclude, regex=True)
    return m


def classify_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Classify rows with columns ``sub`` (raw SUBCATNAME), ``ns`` (NEWSSUB), ``hl`` (HEADLINE).

    Returns a copy with ``text``, ``sub_norm``, and per category ``<cat>_tag`` / ``<cat>_sev``
    (empty string / 0 when no rule fired). Highest-severity rule wins per category.
    """
    out = df.copy()
    out["sub_norm"] = out["sub"].map(normalise_subcat)
    out["text"] = [clean_text(a, b) for a, b in zip(out["ns"].tolist(), out["hl"].tolist())]
    if "cat" in out.columns:
        keep = ~out["cat"].fillna("").isin(NOISE_CATEGORIES)
    else:
        keep = pd.Series(True, index=out.index)
    keep &= ~out["sub_norm"].map(is_noise_subcat)
    for cat in CATEGORIES:
        out[f"{cat}_tag"] = ""
        out[f"{cat}_sev"] = 0
    live = out.index[keep.to_numpy()]
    if len(live) == 0:
        return out
    sub = out.loc[live, "sub_norm"]
    txt = out.loc[live, "text"]
    for rule in sorted(RULES, key=lambda r: -r.severity):
        m = _rule_mask(rule, sub, txt)
        if rule.tag in _AMOUNT_GATED_TAGS and m.any():
            idx = m[m].index
            small = [i for i in idx if (a := max_amount_crore(txt.at[i])) is not None and a < MIN_TAX_AMOUNT_CR]
            m.loc[small] = False
        cur = out.loc[live, f"{rule.category}_sev"]
        hit = m & (cur < rule.severity)
        if hit.any():
            out.loc[hit[hit].index, f"{rule.category}_tag"] = rule.tag
            out.loc[hit[hit].index, f"{rule.category}_sev"] = rule.severity
    return out


def classify_event(subcat: str | None, newssub: str | None, headline: str | None, category: str | None = None) -> dict[str, tuple[str, int]]:
    """Scalar wrapper over :func:`classify_frame`. Returns ``{category: (tag, severity)}`` for fired rules only."""
    row = pd.DataFrame([{"sub": subcat, "ns": newssub, "hl": headline, "cat": category}])
    res = classify_frame(row).iloc[0]
    return {c: (str(res[f"{c}_tag"]), int(res[f"{c}_sev"])) for c in CATEGORIES if res[f"{c}_sev"] > 0}


# --------------------------------------------------------------------------- #
# Snapshot loading (read-only)
# --------------------------------------------------------------------------- #
def _sql_noise_clause() -> str:
    exact = ",".join("'" + s.replace("'", "''") + "'" for s in NOISE_SUBCATS)
    prefixes = " OR ".join(f"s LIKE '{p}%'" for p in NOISE_SUBCAT_PREFIXES)
    keeps = " OR ".join(f"s LIKE '{p}%'" for p in NOISE_PREFIX_KEEP)
    cats = ",".join("'" + c + "'" for c in NOISE_CATEGORIES)
    return (
        f"NOT (s IN ({exact}) OR (({prefixes}) AND NOT ({keeps}))) "
        f"AND COALESCE(CATEGORYNAME,'') NOT IN ({cats})"
    )


def load_bse_ann(con: Any) -> pd.DataFrame:
    """Non-noise ``bse_ann`` rows: ``sc, symbol, cat, sub, ns, hl, known_at_utc`` (UTC-naive timestamps)."""
    sql = f"""
        SELECT sc, symbol, CATEGORYNAME AS cat, SUBCATNAME AS sub, NEWSSUB AS ns, HEADLINE AS hl, known_at_utc
        FROM (
            SELECT CAST(SCRIP_CD AS VARCHAR) AS sc, symbol, CATEGORYNAME, SUBCATNAME, NEWSSUB, HEADLINE, known_at_utc,
                   LOWER(TRIM(REGEXP_REPLACE(COALESCE(SUBCATNAME,''), '[ \t\r\n]+', ' ', 'g'))) AS s
            FROM bse_ann WHERE known_at_utc IS NOT NULL
        ) WHERE {_sql_noise_clause()}
    """
    return con.execute(sql).fetchdf()


def build_scrip_entity_map(con: Any, entities: set[str]) -> dict[str, set[str]]:
    """BSE ``SCRIP_CD`` -> issuer entity ids (first 7 chars of ISIN) restricted to ``entities``.

    Primary: ``bse_code_isin`` + ``security_master.bse_code``. Fallback for scrips with no mapping:
    ``bse_ann.symbol`` -> ``security_master.nse_symbol/bse_symbol``.
    """
    pairs = con.execute(
        "SELECT sc_code AS sc, isin FROM bse_code_isin WHERE isin IS NOT NULL "
        "UNION SELECT bse_code, isin FROM security_master WHERE bse_code IS NOT NULL AND isin IS NOT NULL"
    ).fetchall()
    mp: dict[str, set[str]] = {}
    for sc, isin in pairs:
        ent = str(isin)[:7]
        if ent in entities:
            mp.setdefault(str(sc).strip(), set()).add(ent)
    ann = con.execute("SELECT DISTINCT CAST(SCRIP_CD AS VARCHAR), symbol FROM bse_ann").fetchall()
    sym_rows = con.execute(
        "SELECT isin, nse_symbol, bse_symbol FROM security_master WHERE isin IS NOT NULL"
    ).fetchall()
    sym_to_ent: dict[str, set[str]] = {}
    for isin, nse, bse in sym_rows:
        ent = str(isin)[:7]
        if ent not in entities:
            continue
        for s in (nse, bse):
            if s:
                sym_to_ent.setdefault(str(s).strip().upper(), set()).add(ent)
    for sc, sym in ann:
        sc = str(sc).strip()
        if sc in mp or not sym:
            continue
        ents = sym_to_ent.get(str(sym).strip().upper())
        if ents:
            mp[sc] = set(ents)
    return mp


# --------------------------------------------------------------------------- #
# W1 F16 (T-271): NSE-only listings need an NSE announcement path
# --------------------------------------------------------------------------- #
#: Free official NSE source for the entities with no BSE scrip (155 panel entities in the
#: 2026-12-08 audit, incl. BSE Ltd / CDSL; 151 recomputed on t260_v5). R6 (T-271 round 3):
#: the fetched per-symbol JSON files under ``raw/raw_market/nse_announcements`` (from
#: ``https://www.nseindia.com/api/corporate-announcements?index=equities``, symbol-keyed) are
#: now a first-class feed: ``load_nse_announcements(con, nse_dir)`` loads them, maps
#: symbol->entity (coverage ISIN / file sm_isin / security_master), and ``classified_events``
#: classifies them with the same RULES via classify_frame on (sub=desc, ns=text, hl='').
NSE_ANNOUNCEMENT_SOURCE = "nseindia.com/api/corporate-announcements?index=equities"
NSE_ANNOUNCEMENT_FILE_PATTERN = "nse_announcements_YYYYMMDD.json"
DEFAULT_NSE_ANNOUNCEMENTS_DIR = Path("D:/RealityEngine/raw/raw_market/nse_announcements")


def _nse_entities_from_dir(con: Any, nse_dir: Path) -> set[str]:
    """Entity ids covered by the fetched NSE files: coverage ISINs + file sm_isin + security_master."""
    from reality_engine.research import silo_holdings as _silo
    ents = {str(v)[:7] for v in _silo.nse_coverage_isin_map(nse_dir).values()}
    frame = _silo.load_nse_announcement_files(nse_dir)
    if not frame.empty:
        if "sm_isin" in frame.columns:
            ents |= {str(v)[:7] for v in frame["sm_isin"].dropna().unique() if str(v).strip()}
        sym_ent: dict[str, str] = {}
        try:
            for isin, sym in con.execute(
                    "SELECT isin, nse_symbol FROM security_master WHERE nse_symbol IS NOT NULL").fetchall():
                sym_ent.setdefault(str(sym).upper(), str(isin)[:7])
        except Exception:
            pass
        ents |= {sym_ent[s] for s in frame["symbol"].astype(str).unique() if s in sym_ent}
    return ents


def build_entity_announcement_map(con: Any, entities: set[str], nse_dir: Path | None = None) -> pd.DataFrame:
    """Per-entity Reg30 coverage: BSE scrip where held, else the NSE feed or ``nse_missing`` (F16).

    Columns: entity_id, isin(s), nse_symbol, bse_scrip_cd, announcement_source
    ('bse_ann' | 'nse_announcements' | 'nse_missing'). Mirrors silo_holdings.reg30_entity_map so
    the parquet veto build and the DuckDB silo agree. With the default ``nse_dir=None`` the
    fetched-files directory is used when present (R6); pass an explicit path/False-ish empty
    Path to disable. Behaviour with no NSE files on disk is unchanged (nse_missing).
    """
    if nse_dir is None and DEFAULT_NSE_ANNOUNCEMENTS_DIR.is_dir():
        nse_dir = DEFAULT_NSE_ANNOUNCEMENTS_DIR
    nse_entities = _nse_entities_from_dir(con, Path(nse_dir)) if nse_dir and Path(nse_dir).is_dir() else set()
    scrip_map = build_scrip_entity_map(con, set(entities))
    inv: dict[str, set[str]] = {}
    for sc, ents_ in scrip_map.items():
        for e in ents_:
            inv.setdefault(e, set()).add(str(sc))
    tables = {r[0] for r in con.execute("SELECT table_name FROM information_schema.tables").fetchall()}
    sym_by_ent: dict[str, str] = {}
    if "security_master" in tables:
        for isin, sym in con.execute(
                "SELECT isin, nse_symbol FROM security_master WHERE nse_symbol IS NOT NULL").fetchall():
            sym_by_ent.setdefault(str(isin)[:7], str(sym))
    rows = []
    for e in sorted(entities):
        scs = sorted(inv.get(e, ()))
        rows.append({"entity_id": e, "bse_scrip_cd": "+".join(scs) if scs else "",
                     "nse_symbol": sym_by_ent.get(e, ""),
                     "announcement_source": ("bse_ann" if scs else
                                             "nse_announcements" if e in nse_entities else "nse_missing")})
    return pd.DataFrame(rows, columns=["entity_id", "bse_scrip_cd", "nse_symbol", "announcement_source"])


def load_nse_announcements(con: Any, nse_dir: Path | None = None) -> pd.DataFrame:
    """NSE announcements frame (symbol/sub/ns/hl/known_at_utc/entity_id/seq_id/src_row).

    Source order: an ``nse_ann`` table in the snapshot when held; else the fetched
    per-symbol JSON files (R6, ``nse_dir`` defaulting to DEFAULT_NSE_ANNOUNCEMENTS_DIR when
    present) mapped desc->sub / attchmntText->ns with exchdisstime->UTC known_at_utc.
    Empty is honest: no NSE rows, never invented.
    """
    cols = ["symbol", "sub", "ns", "hl", "known_at_utc", "entity_id", "seq_id", "src_row"]
    tables = {r[0] for r in con.execute("SELECT table_name FROM information_schema.tables").fetchall()}
    if "nse_ann" in tables:
        have = {r[0] for r in con.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name='nse_ann'").fetchall()}
        sel = {"symbol": "symbol", "sub": "sub", "ns": "ns", "hl": "hl", "known_at_utc": "known_at_utc"}
        if set(sel.values()) <= have:
            out = con.execute("SELECT symbol, sub, ns, hl, known_at_utc FROM nse_ann").fetchdf()
            for c in ("entity_id", "seq_id", "src_row"):
                out[c] = ""
            return out[cols]
    if nse_dir is None and DEFAULT_NSE_ANNOUNCEMENTS_DIR.is_dir():
        nse_dir = DEFAULT_NSE_ANNOUNCEMENTS_DIR
    if not nse_dir or not Path(nse_dir).is_dir():
        return pd.DataFrame(columns=cols)
    from reality_engine.research import silo_holdings as _silo
    frame = _silo.load_nse_announcement_files(nse_dir)
    if frame.empty:
        return pd.DataFrame(columns=cols)
    cov = _silo.nse_coverage_isin_map(nse_dir)
    sym_ent: dict[str, str] = {}
    try:
        for isin, sym in con.execute(
                "SELECT isin, nse_symbol FROM security_master WHERE nse_symbol IS NOT NULL").fetchall():
            sym_ent.setdefault(str(sym).upper(), str(isin)[:7])
    except Exception:
        pass
    def ent_of(sym, sm_isin):
        s = str(sym).upper()
        if s in cov:
            return str(cov[s])[:7]
        if sm_isin is not None and pd.notna(sm_isin) and str(sm_isin).strip():
            return str(sm_isin).strip()[:7]
        return sym_ent.get(s, "")
    out = pd.DataFrame({
        "symbol": frame["symbol"].astype(str),
        "sub": frame["desc"].astype(str),
        "ns": frame["attchmntText"].astype(str),
        "hl": "",
        "known_at_utc": pd.to_datetime(frame["known_at_utc"], errors="coerce"),
        "entity_id": [ent_of(s, i) for s, i in zip(frame["symbol"], frame["sm_isin"])],
        "seq_id": frame["seq_id"].astype(str),
        "src_row": frame["src_row"].astype(str),
    })
    return out[cols]


def classified_events(con: Any, nse_dir: Path | None = None) -> pd.DataFrame:
    """All veto-triggering announcements: ``sc, sub, text, known_at_utc`` + ``<cat>_tag/_sev``.

    BSE rows keep their scrip (``sc``); NSE rows (R6) carry ``sc=''`` and a direct
    ``entity_id`` from the symbol map. With ``nse_dir=None`` the fetched directory is used
    when present; an empty/missing dir reproduces the BSE-only behaviour exactly.
    """
    raw = load_bse_ann(con)
    cls = classify_frame(raw)
    fired = np.zeros(len(cls), dtype=bool)
    for c in CATEGORIES:
        fired |= (cls[f"{c}_sev"] > 0).to_numpy()
    keep_cols = ["sc", "symbol", "sub", "text", "known_at_utc"] + [f"{c}_{k}" for c in CATEGORIES for k in ("tag", "sev")]
    bse_out = cls.loc[fired, keep_cols].copy()
    bse_out["entity_id"] = ""
    if nse_dir is None and DEFAULT_NSE_ANNOUNCEMENTS_DIR.is_dir():
        nse_dir = DEFAULT_NSE_ANNOUNCEMENTS_DIR
    if nse_dir and Path(nse_dir).is_dir():
        nse_raw = load_nse_announcements(con, Path(nse_dir))
        if not nse_raw.empty:
            nse_cls = classify_frame(nse_raw.rename(columns={"entity_id": "_ent"}))
            nfired = np.zeros(len(nse_cls), dtype=bool)
            for c in CATEGORIES:
                nfired |= (nse_cls[f"{c}_sev"] > 0).to_numpy()
            nse_out = nse_cls.loc[nfired].copy()
            nse_out["sc"] = ""
            nse_out["entity_id"] = nse_out["_ent"].astype(str)
            nse_out = nse_out[keep_cols + ["entity_id"]]
            bse_out = pd.concat([bse_out, nse_out], ignore_index=True, sort=False)
    return bse_out.reset_index(drop=True)


# --------------------------------------------------------------------------- #
# Causal window flags
# --------------------------------------------------------------------------- #
def explode_events_to_entities(events: pd.DataFrame, scrip_map: dict[str, set[str]]) -> pd.DataFrame:
    """Attach ``entity_id`` to classified events (one row per event x entity; unmapped scrips dropped).

    Rows carrying a direct ``entity_id`` (NSE feed, R6) use it; all other rows resolve via
    the BSE scrip map exactly as before.
    """
    def _ents(row):
        direct = row.get("entity_id") if hasattr(row, "get") else None
        if direct is not None and pd.notna(direct) and str(direct).strip():
            return [str(direct).strip()]
        if isinstance(direct, (list, tuple, set)) and direct:
            return sorted(str(x) for x in direct)
        return sorted(scrip_map.get(str(row.get("sc", "")).strip(), ()))
    out = events.copy()
    out["entity_id"] = [_ents(r) for r in events.to_dict("records")]
    out = out[out["entity_id"].map(len) > 0].explode("entity_id")
    return out.reset_index(drop=True)


def window_flags(
    ent_events: pd.DataFrame,
    dates: Iterable[Any],
    lookback_days: int = LOOKBACK_DAYS,
) -> pd.DataFrame:
    """Per ``(entity_id, date)`` strongest active event per category within ``[cutoff-lookback, cutoff]``.

    ``cutoff`` is 15:30 IST of the panel date, so post-close filings only count from the next session.
    Returns long frame ``entity_id, date, category, tag, sev, known_at_utc, text``.
    """
    pieces: list[pd.DataFrame] = []
    d_list = sorted({pd.Timestamp(d).normalize() for d in dates})
    for cat in CATEGORIES:
        sev_col, tag_col = f"{cat}_sev", f"{cat}_tag"
        sub = ent_events[ent_events[sev_col] > 0].copy()
        if sub.empty:
            continue
        sub["_k"] = pd.to_datetime(sub["known_at_utc"]).astype("datetime64[ns]")
        sub = sub.sort_values("_k").reset_index(drop=True)
        k = sub["_k"].to_numpy()
        for d in d_list:
            cut = np.datetime64(pd.Timestamp(session_cutoff_utc(d)).tz_convert("UTC").tz_localize(None), "ns")
            lo = np.searchsorted(k, cut - np.timedelta64(lookback_days, "D"), side="left")
            hi = np.searchsorted(k, cut, side="right")
            if hi <= lo:
                continue
            w = sub.iloc[lo:hi]
            # strongest severity per entity; ties -> most recent
            w = w.sort_values([sev_col, "_k"]).groupby("entity_id", sort=False).tail(1)
            pieces.append(pd.DataFrame({
                "entity_id": w["entity_id"].to_numpy(),
                "date": d,
                "category": cat,
                "tag": w[tag_col].to_numpy(),
                "sev": w[sev_col].to_numpy(),
                "known_at_utc": w["known_at_utc"].to_numpy(),
                "text": w["text"].to_numpy(),
            }))
    if not pieces:
        return pd.DataFrame(columns=["entity_id", "date", "category", "tag", "sev", "known_at_utc", "text"])
    return pd.concat(pieces, ignore_index=True)


def assemble_veto_table(panel_keys: pd.DataFrame, flags: pd.DataFrame) -> pd.DataFrame:
    """Frozen output schema (``OUTPUT_COLUMNS``): one row per panel ``(entity_id, isin, date)``."""
    base = panel_keys[["entity_id", "isin", "date"]].copy()
    base["entity_id"] = base["entity_id"].astype(str)
    base["isin"] = base["isin"].astype(str)
    base["_d"] = pd.to_datetime(base["date"]).dt.normalize()
    for cat, col in VETO_COLS.items():
        base[col] = False
    base["reg30_reason"] = ""
    base["_best"] = 0
    if len(flags):
        f = flags.copy()
        f["_d"] = pd.to_datetime(f["date"]).dt.normalize()
        order = {c: i for i, c in enumerate(CATEGORIES)}
        f["_ord"] = f["category"].map(order)
        # strongest overall: sev desc, category order asc
        f = f.sort_values(["sev", "_ord"], ascending=[False, True])
        top = f.drop_duplicates(["entity_id", "_d"])[["entity_id", "_d", "category", "tag", "sev"]]
        base = base.merge(top, on=["entity_id", "_d"], how="left")
        has = base["sev"].notna()
        base.loc[has, "reg30_reason"] = base.loc[has, "category"].astype(str) + ":" + base.loc[has, "tag"].astype(str)
        base = base.drop(columns=["category", "tag", "sev"])
        for cat, col in VETO_COLS.items():
            keys = f[f["category"] == cat][["entity_id", "_d"]].drop_duplicates().assign(_flag=True)
            base = base.merge(keys, on=["entity_id", "_d"], how="left")
            base[col] = base["_flag"].fillna(False).astype(bool)
            base = base.drop(columns=["_flag"])
    base["veto_any_reg30"] = base[list(VETO_COLS.values())].any(axis=1)
    base["date"] = base["_d"].dt.strftime("%Y-%m-%d")
    out = base[list(OUTPUT_COLUMNS)].sort_values(["date", "entity_id", "isin"]).reset_index(drop=True)
    return out


# --------------------------------------------------------------------------- #
# Reusable gating helper (zero-token workflows)
# --------------------------------------------------------------------------- #
def load_veto_table(path: Path | str | None = None) -> pd.DataFrame:
    """Read the frozen veto parquet (default ``D:/RealityEngine/t260_v3/bse_reg30_vetoes.parquet``)."""
    p = Path(path) if path else DEFAULT_OUT_DIR / PARQUET_NAME
    return pd.read_parquet(p)


def filter_finalists_with_vetoes(
    finalists: pd.DataFrame,
    vetoes: pd.DataFrame | Path | str | None = None,
    *,
    key: str = "isin",
    date_col: str = "date",
    veto_col: str = "veto_any_reg30",
    ignore_reasons: Iterable[str] = (),
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Split top-N monthly ``finalists`` into ``(kept, dropped)`` by the deterministic Reg-30 vetoes.

    ``finalists`` needs ``key`` (``isin`` or ``entity_id``) and ``date_col`` (month-end rebalance date).
    ``dropped`` carries the four veto booleans and ``reg30_reason``. Finalists with no row in the veto
    table are *kept* (no evidence) and counted in ``kept.attrs['n_missing_veto_rows']``.
    ``ignore_reasons`` lists ``reg30_reason`` values (e.g. ``"regulatory_tax:gst_order"``) that should NOT veto: because
    ``reg30_reason`` is the highest-severity match, ignoring a reason only releases rows whose strongest event is that tag.
    Pure pandas, zero LLM tokens.
    """
    if key not in finalists.columns or date_col not in finalists.columns:
        raise KeyError(f"finalists must contain {key!r} and {date_col!r}; got {list(finalists.columns)}")
    vt = vetoes if isinstance(vetoes, pd.DataFrame) else load_veto_table(vetoes)
    vcols = [c for c in OUTPUT_COLUMNS if c.startswith("veto_")] + ["reg30_reason"]
    v = vt[[key, "date", *vcols]].copy()
    v["date"] = pd.to_datetime(v["date"]).dt.strftime("%Y-%m-%d")
    v = v.drop_duplicates([key, "date"])
    f = finalists.copy()
    f["_vdate"] = pd.to_datetime(f[date_col]).dt.strftime("%Y-%m-%d")
    merged = f.merge(v, how="left", left_on=[key, "_vdate"], right_on=[key, "date"], suffixes=("", "_veto"))
    missing = merged[veto_col].isna()
    flagged = merged[veto_col].fillna(False).astype(bool)
    ign = set(ignore_reasons)
    if ign and "reg30_reason" in merged.columns:
        flagged &= ~merged["reg30_reason"].isin(ign)
    drop_cols = ["_vdate"] + (["date_veto"] if "date_veto" in merged.columns else [])
    if date_col != "date" and "date" in merged.columns:
        drop_cols.append("date")
    kept = merged.loc[~flagged].drop(columns=[c for c in vcols if c in merged.columns] + drop_cols, errors="ignore").reset_index(drop=True)
    dropped = merged.loc[flagged].drop(columns=drop_cols, errors="ignore").reset_index(drop=True)
    kept.attrs["n_missing_veto_rows"] = int(missing.sum())
    dropped.attrs["n_missing_veto_rows"] = int(missing.sum())
    return kept, dropped


# --------------------------------------------------------------------------- #
# Free-Kilo second look at UNFLAGGED entrants (never paid; mocked in tests)
# --------------------------------------------------------------------------- #
KILO_VETO_PROMPT_VERSION = "t260_v3a_veto_v1"
_KILO_VERDICTS = frozenset({"clear", "red_flag"})


def build_kilo_veto_prompt(symbol: str, as_of: str, snippets: list[str], max_chars: int = 7000) -> str:
    """Compact PIT prompt for an entrant the deterministic regexes did NOT flag."""
    lines: list[str] = []
    used = 0
    for i, s in enumerate(snippets, 1):
        s = _WS_RX.sub(" ", str(s)).strip()
        entry = f"[{i}] {s}"
        if used + len(entry) + 1 > max_chars:
            break
        lines.append(entry)
        used += len(entry) + 1
    block = "\n".join(lines) if lines else "(no announcements supplied)"
    return (
        "You are screening an Indian listed company for a hidden adverse corporate event using ONLY the "
        f"exchange announcements below, all disclosed on or before {as_of}.\n"
        f"Company: {symbol}\n"
        "Red flags: (a) default_distress = loan/NCD default, insolvency (CIRP/IBC/NCLT petition), OTS, lender recovery action; "
        "(b) demerger_break = approved/filed demerger, amalgamation, slump sale, composite scheme; "
        "(c) regulatory_tax = adverse GST/Income-Tax demand or penalty order, CCI penalty, SAED/RIC/anti-dumping, "
        "licence or trading suspension, USFDA warning letter.\n\n"
        f"Announcements:\n{block}\n\n"
        'Return ONLY JSON: {"verdict": "clear|red_flag", "category": "default_distress|demerger_break|regulatory_tax|none", '
        '"evidence_quote": "<short verbatim quote or empty>", "confidence": "high|medium|low"}'
    )


def parse_kilo_veto_reply(raw: str) -> dict[str, Any] | None:
    """Parse the JSON verdict; ``None`` when malformed."""
    if not raw or not raw.strip():
        return None
    text = raw.strip()
    if m := re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S):
        text = m.group(1)
    elif not text.startswith("{") and (m := re.search(r"\{.*\}", text, re.S)):
        text = m.group(0)
    try:
        obj = json.loads(text)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    verdict = str(obj.get("verdict") or "").strip().lower()
    if verdict not in _KILO_VERDICTS:
        return None
    cat = str(obj.get("category") or "none").strip().lower()
    if cat not in (*CATEGORIES, "none"):
        cat = "none"
    if verdict == "clear":
        cat = "none"
    conf = str(obj.get("confidence") or "medium").strip().lower()
    if conf not in {"high", "medium", "low"}:
        conf = "medium"
    return {"verdict": verdict, "category": cat, "evidence_quote": str(obj.get("evidence_quote") or "").strip()[:300], "confidence": conf}


def check_top_entrants_free_kilo(
    entrants: pd.DataFrame,
    snippets: dict[tuple[str, str], list[str]] | Callable[[str, str], list[str]],
    *,
    key: str = "isin",
    date_col: str = "date",
    symbol_col: str | None = "symbol",
    model: str = DEFAULT_KILO_MODEL,
    base: str = KILO_BASE,
    keys_override: list[tuple[str, str]] | None = None,
    chat_fn: Callable[[str, str, str, str], tuple[int, str, float]] | None = None,
    allow_live: bool = True,
    max_live_calls: int = 40,
) -> pd.DataFrame:
    """Free-Kilo second look at *unflagged* top entrants. Never falls back to a paid model.

    Enforces the ``:free`` + Kilo-gateway contract through ``validate_free_kilo_model`` before any call.
    Returns ``entrants`` plus ``kilo_status`` (``ok|skipped_no_live|skipped_no_key|http_<code>|capped|no_snippets|parse_error``),
    ``kilo_verdict`` (``clear|red_flag|unknown``), ``kilo_category``, ``kilo_evidence``. HTTP 401/402/403/429 stop all
    further calls (remaining rows ``skipped_after_<code>``).
    """
    validate_free_kilo_model(model, base)
    from reality_engine.research import forward_miss_audit as fma

    caller = chat_fn if chat_fn is not None else (lambda b, m, k, p: fma._default_kilo_http_call(b, m, k, p))
    keys = keys_override if keys_override is not None else (fma._resolve_kilo_keys() if allow_live else [])
    out = entrants.copy().reset_index(drop=True)
    out["kilo_status"] = ""
    out["kilo_verdict"] = "unknown"
    out["kilo_category"] = ""
    out["kilo_evidence"] = ""
    live_calls = 0
    stop_code: int | None = None
    key_idx = 0
    for i, row in out.iterrows():
        k = str(row[key])
        d = pd.Timestamp(row[date_col]).strftime("%Y-%m-%d")
        snips = snippets((k, d)) if callable(snippets) else snippets.get((k, d), [])
        if not snips:
            out.at[i, "kilo_status"] = "no_snippets"
            continue
        if not allow_live:
            out.at[i, "kilo_status"] = "skipped_no_live"
            continue
        if not keys:
            out.at[i, "kilo_status"] = "skipped_no_key"
            continue
        if stop_code is not None:
            out.at[i, "kilo_status"] = f"skipped_after_{stop_code}"
            continue
        if live_calls >= max_live_calls:
            out.at[i, "kilo_status"] = "capped"
            continue
        sym = str(row[symbol_col]) if symbol_col and symbol_col in out.columns else k
        prompt = build_kilo_veto_prompt(sym, d, snips)
        live_calls += 1
        code, body, _retry = caller(base, model, keys[min(key_idx, len(keys) - 1)][1], prompt)
        if code == 200 and body:
            parsed = parse_kilo_veto_reply(body)
            if parsed is None:
                out.at[i, "kilo_status"] = "parse_error"
                continue
            out.at[i, "kilo_status"] = "ok"
            out.at[i, "kilo_verdict"] = parsed["verdict"]
            out.at[i, "kilo_category"] = parsed["category"]
            out.at[i, "kilo_evidence"] = parsed["evidence_quote"]
        else:
            out.at[i, "kilo_status"] = f"http_{code}"
            if code in (401, 402, 403, 429):
                if key_idx + 1 < len(keys):
                    key_idx += 1  # try the next free key once before stopping
                else:
                    stop_code = code
    return out


# --------------------------------------------------------------------------- #
# Orchestration: build parquet + summary + trap recall
# --------------------------------------------------------------------------- #
def _pct(n: float, d: float) -> float:
    return round(100.0 * n / d, 3) if d else 0.0


def monthly_coverage(table: pd.DataFrame, mapped_entities: set[str]) -> list[dict[str, Any]]:
    """Per month-end: panel rows, rows whose entity maps to a BSE scrip, and % flagged per category."""
    rows: list[dict[str, Any]] = []
    t = table.copy()
    t["_mapped"] = t["entity_id"].isin(mapped_entities)
    for d, g in t.groupby("date", sort=True):
        n = len(g)
        nm = int(g["_mapped"].sum())
        rec: dict[str, Any] = {
            "date": d,
            "n_panel": n,
            "n_bse_mapped": nm,
            "window_complete": bool(pd.Timestamp(d).date() >= BSE_ANN_START + timedelta(days=LOOKBACK_DAYS)),
            "n_any": int(g["veto_any_reg30"].sum()),
        }
        for col in (*VETO_COLS.values(), "veto_any_reg30"):
            k = int(g[col].sum())
            rec[f"n_{col}"] = k
            rec[f"pct_{col}"] = _pct(k, n)
            rec[f"pct_{col}_of_mapped"] = _pct(int((g[col] & g["_mapped"]).sum()), nm)
        rows.append(rec)
    return rows


def _aggregate_months(months: list[dict[str, Any]]) -> dict[str, Any]:
    cols = [f"pct_{c}" for c in (*VETO_COLS.values(), "veto_any_reg30")]
    df = pd.DataFrame([m for m in months if m["window_complete"]])
    out: dict[str, Any] = {"n_months": int(len(df))}
    if df.empty:
        return out
    for c in cols:
        out[c] = {"mean": round(float(df[c].mean()), 3), "median": round(float(df[c].median()), 3),
                  "min": round(float(df[c].min()), 3), "max": round(float(df[c].max()), 3)}
    df["year"] = df["date"].str[:4]
    out["by_year_mean_pct"] = {
        y: {c: round(float(g[c].mean()), 3) for c in cols} for y, g in df.groupby("year")
    }
    return out


def evaluate_trap_recall(
    table: pd.DataFrame,
    flags_by_lookback: dict[int, pd.DataFrame],
    cases_csvs: Iterable[Path | str],
    named: Iterable[str] = NAMED_SHOCK_SYMBOLS,
) -> dict[str, Any]:
    """Causal recall on the v1/v2 38-case miss/trap audits (flags only from announcements <= as_of 15:30 IST)."""
    tab = table.copy()
    tab["_key"] = tab["isin"] + "|" + tab["date"]
    tab_idx = tab.set_index("_key")
    ent_idx = tab.assign(_ek=tab["entity_id"] + "|" + tab["date"]).drop_duplicates("_ek").set_index("_ek")
    named_set = {s.upper() for s in named}
    result: dict[str, Any] = {"named_symbols": sorted(named_set), "audits": {}}
    named_best: dict[str, dict[str, Any]] = {}
    f180 = flags_by_lookback.get(LOOKBACK_DAYS)
    f365 = flags_by_lookback.get(365)
    for csv_path in cases_csvs:
        p = Path(csv_path)
        if not p.exists():
            result["audits"][str(p)] = {"error": "missing"}
            continue
        cases = pd.read_csv(p)
        recs: list[dict[str, Any]] = []
        for _, r in cases.iterrows():
            isin = str(r.get("isin"))
            d = str(r.get("as_of_date"))[:10]
            sym = str(r.get("symbol") or "").upper()
            ent = isin[:7]
            row = None
            if f"{isin}|{d}" in tab_idx.index:
                row = tab_idx.loc[f"{isin}|{d}"]
            elif f"{ent}|{d}" in ent_idx.index:
                row = ent_idx.loc[f"{ent}|{d}"]
            rec: dict[str, Any] = {
                "case_id": str(r.get("case_id")), "symbol": sym, "isin": isin, "as_of_date": d,
                "bucket": str(r.get("bucket")), "in_panel": row is not None,
                "bse_ann_coverage_before_as_of": bool(pd.Timestamp(d).date() >= BSE_ANN_START),
            }
            if row is not None:
                rec.update({
                    "veto_default_distress": bool(row["veto_default_distress"]),
                    "veto_demerger_break": bool(row["veto_demerger_break"]),
                    "veto_regulatory_tax": bool(row["veto_regulatory_tax"]),
                    "veto_any_reg30": bool(row["veto_any_reg30"]),
                    "reg30_reason": str(row["reg30_reason"]),
                })
            else:
                rec.update({"veto_default_distress": False, "veto_demerger_break": False,
                            "veto_regulatory_tax": False, "veto_any_reg30": False, "reg30_reason": ""})
            ev: list[dict[str, Any]] = []
            if f180 is not None and len(f180):
                m = f180[(f180["entity_id"] == ent) & (pd.to_datetime(f180["date"]) == pd.Timestamp(d))]
                ev = [{"category": x.category, "tag": x.tag, "known_at_utc": str(x.known_at_utc)[:19],
                       "text": str(x.text)[:220]} for x in m.itertuples()]
            rec["evidence"] = ev
            rec["veto_any_reg30_365d_sensitivity"] = bool(
                f365 is not None and len(f365) and ((f365["entity_id"] == ent) & (pd.to_datetime(f365["date"]) == pd.Timestamp(d))).any()
            )
            recs.append(rec)
            if sym in named_set:
                prev = named_best.get(sym)
                if prev is None or (rec["veto_any_reg30"] and not prev["veto_any_reg30"]):
                    named_best[sym] = {k: rec[k] for k in ("symbol", "as_of_date", "case_id", "veto_any_reg30", "reg30_reason",
                                                           "veto_default_distress", "veto_demerger_break", "veto_regulatory_tax",
                                                           "veto_any_reg30_365d_sensitivity")} | {"audit_csv": str(p)}
        n = len(recs)
        cov = [x for x in recs if x["in_panel"] and x["bse_ann_coverage_before_as_of"]]
        caught = [x for x in recs if x["veto_any_reg30"]]
        result["audits"][str(p)] = {
            "n_cases": n,
            "n_in_panel_with_bse_coverage": len(cov),
            "n_caught_any": len(caught),
            "recall_any_of_all_cases_pct": _pct(len(caught), n),
            "recall_any_of_covered_cases_pct": _pct(len(caught), len(cov)),
            "n_caught_by_category": {c: int(sum(x[v] for x in recs)) for c, v in VETO_COLS.items()},
            "n_caught_365d_sensitivity": int(sum(x["veto_any_reg30_365d_sensitivity"] for x in recs)),
            "cases": recs,
        }
    missing = sorted(named_set - set(named_best))
    caught_named = sorted(s for s, v in named_best.items() if v["veto_any_reg30"])
    result["named_shocks"] = {
        "n_named": len(named_set),
        "n_present_in_audits": len(named_best),
        "n_caught": len(caught_named),
        "caught": caught_named,
        "not_caught": sorted(set(named_best) - set(caught_named)),
        "absent_from_audits": missing,
        "detail": [named_best[k] for k in sorted(named_best)],
    }
    return result


def sample_matches(ent_events: pd.DataFrame, n: int = 10, seed: int = 7) -> dict[str, list[dict[str, str]]]:
    """``n`` random matched announcements per category for manual precision review."""
    out: dict[str, list[dict[str, str]]] = {}
    for cat in CATEGORIES:
        m = ent_events[ent_events[f"{cat}_sev"] > 0].drop_duplicates(["sc", "known_at_utc", "text"])
        if m.empty:
            out[cat] = []
            continue
        s = m.sample(min(n, len(m)), random_state=seed)
        out[cat] = [
            {"date": str(r.known_at_utc)[:10], "tag": str(getattr(r, f"{cat}_tag")), "scrip": str(r.sc), "subcat": str(r.sub)[:40],
             "text": str(r.text)[:240]}
            for r in s.itertuples()
        ]
    return out


def forward_return_diagnostics(table: pd.DataFrame, fwd: pd.DataFrame) -> dict[str, Any]:
    """Diagnostic only (never used to build flags): 12m forward excess return of flagged vs unflagged rows.

    ``fwd`` has ``isin, date, ret_ex_12m``. Reports mean/median forward return and the share landing in the
    within-month bottom quintile, per veto and for rows with no veto.
    """
    f = fwd[["isin", "date", "ret_ex_12m"]].copy()
    f["date"] = pd.to_datetime(f["date"]).dt.strftime("%Y-%m-%d")
    t = table.merge(f, on=["isin", "date"], how="left")
    t = t[t["ret_ex_12m"].notna()].copy()
    t["_q"] = t.groupby("date")["ret_ex_12m"].rank(pct=True)
    out: dict[str, Any] = {"n_rows_with_fwd_return": int(len(t))}
    base = t[~t["veto_any_reg30"]]
    out["unflagged"] = {"n": int(len(base)), "mean_ret_ex_12m": round(float(base["ret_ex_12m"].mean()), 4),
                        "median_ret_ex_12m": round(float(base["ret_ex_12m"].median()), 4),
                        "bottom_quintile_pct": round(float((base["_q"] <= 0.2).mean() * 100), 2)}
    for col in (*VETO_COLS.values(), "veto_any_reg30"):
        g = t[t[col]]
        out[col] = {"n": int(len(g)),
                    "mean_ret_ex_12m": round(float(g["ret_ex_12m"].mean()), 4) if len(g) else None,
                    "median_ret_ex_12m": round(float(g["ret_ex_12m"].median()), 4) if len(g) else None,
                    "bottom_quintile_pct": round(float((g["_q"] <= 0.2).mean() * 100), 2) if len(g) else None}
    return out


def run_build(
    out_dir: Path,
    *,
    snapshot: Path | None = None,
    panel_path: Path = DEFAULT_PANEL,
    cases_csvs: Iterable[Path | str] = DEFAULT_CASES_CSVS,
    lookback_days: int = LOOKBACK_DAYS,
    n_samples: int = 10,
    seed: int = 7,
    verbose: bool = True,
) -> dict[str, Any]:
    """Build ``bse_reg30_vetoes.parquet`` + ``bse_veto_summary.json`` (read-only snapshot, small outputs)."""
    import duckdb

    if snapshot is None:
        from reality_engine.research.forward_ocf_check import default_snapshot
        snapshot = default_snapshot()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    panel = pd.read_parquet(panel_path, columns=["entity_id", "isin", "date"])
    panel["date"] = pd.to_datetime(panel["date"]).dt.strftime("%Y-%m-%d")
    entities = set(panel["entity_id"].astype(str))
    con = duckdb.connect(str(snapshot), read_only=True)
    try:
        raw = load_bse_ann(con)
        cls = classify_frame(raw)
        fired = np.zeros(len(cls), dtype=bool)
        for c in CATEGORIES:
            fired |= (cls[f"{c}_sev"] > 0).to_numpy()
        keep_cols = ["sc", "symbol", "sub", "text", "known_at_utc"] + [f"{c}_{k}" for c in CATEGORIES for k in ("tag", "sev")]
        events = cls.loc[fired, keep_cols].reset_index(drop=True)
        scrip_map = build_scrip_entity_map(con, entities)
        meta = con.execute("SELECT COUNT(*), MIN(known_at_utc), MAX(known_at_utc) FROM bse_ann WHERE known_at_utc IS NOT NULL").fetchone()
    finally:
        con.close()
    mapped_entities = {e for s in scrip_map.values() for e in s}
    ent_events = explode_events_to_entities(events, scrip_map)
    dates = sorted(panel["date"].unique())
    flags = window_flags(ent_events, dates, lookback_days)
    table = assemble_veto_table(panel, flags)
    # causal self-check: every flagged event is inside [cutoff - lookback, cutoff]
    viol = 0
    if len(flags):
        cut = flags["date"].map(lambda d: pd.Timestamp(session_cutoff_utc(d)).tz_convert("UTC").tz_localize(None))
        k = pd.to_datetime(flags["known_at_utc"])
        viol = int(((k > cut) | (k < cut - pd.Timedelta(days=lookback_days))).sum())
    # case-date sensitivity at 365d and 180d (for the trap audit)
    case_dates: set[str] = set()
    for p in cases_csvs:
        if Path(p).exists():
            case_dates |= {str(x)[:10] for x in pd.read_csv(p)["as_of_date"]}
    flags_cases = {
        lookback_days: window_flags(ent_events, sorted(case_dates), lookback_days) if case_dates else flags.iloc[0:0],
        365: window_flags(ent_events, sorted(case_dates), 365) if case_dates else flags.iloc[0:0],
    }
    table_path = out_dir / PARQUET_NAME
    table.to_parquet(table_path, index=False)
    months = monthly_coverage(table, mapped_entities)
    post_close = int((pd.to_datetime(events["known_at_utc"]).dt.tz_localize("UTC").dt.tz_convert(IST).dt.time > datetime(2000, 1, 1, 15, 30).time()).sum())
    tag_counts: dict[str, dict[str, int]] = {}
    for c in CATEGORIES:
        vc = events.loc[events[f"{c}_sev"] > 0, f"{c}_tag"].value_counts()
        tag_counts[c] = {str(k): int(v) for k, v in vc.items()}
    summary: dict[str, Any] = {
        "ticket": "T-260 v3-a",
        "snapshot": str(snapshot),
        "panel": str(panel_path),
        "output_parquet": str(table_path),
        "schema": list(OUTPUT_COLUMNS),
        "lookback_days": lookback_days,
        "session_cutoff": "15:30 IST on the panel date; post-close filings active from the next session",
        "bse_ann": {"rows": int(meta[0]), "first_known_at_utc": str(meta[1]), "last_known_at_utc": str(meta[2]),
                    "non_noise_rows": int(len(raw)), "veto_events": int(len(events)),
                    "veto_events_after_1530_ist": post_close,
                    "scrips_mapped_to_panel_entities": int(len(scrip_map)),
                    "panel_entities": len(entities), "panel_entities_with_bse_map": len(mapped_entities & entities)},
        "event_counts_by_tag": tag_counts,
        "panel_rows": int(len(table)),
        "flagged_rows": {v: int(table[v].sum()) for v in (*VETO_COLS.values(), "veto_any_reg30")},
        "pit_violations": viol,
        "monthly": months,
        "aggregate_windows_complete": _aggregate_months(months),
        "samples": sample_matches(ent_events, n_samples, seed),
        "trap_recall": evaluate_trap_recall(table, flags_cases, cases_csvs),
    }
    try:
        fwd = pd.read_parquet(panel_path, columns=["isin", "date", "ret_ex_12m"])
        summary["forward_return_diagnostics"] = forward_return_diagnostics(table, fwd)
    except Exception as exc:  # panel without a forward-return column: diagnostics are optional
        summary["forward_return_diagnostics"] = {"skipped": f"{type(exc).__name__}: {exc}"[:200]}
    (out_dir / SUMMARY_NAME).write_text(json.dumps(summary, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    if verbose:
        print_build_report(summary)
    return summary


def print_build_report(summary: dict[str, Any]) -> None:
    agg = summary["aggregate_windows_complete"]
    print(f"panel rows {summary['panel_rows']}  flagged {summary['flagged_rows']}  pit_violations {summary['pit_violations']}")
    for c in (*VETO_COLS.values(), "veto_any_reg30"):
        a = agg.get(f"pct_{c}", {})
        print(f"  {c}: monthly % flagged mean {a.get('mean')} median {a.get('median')} min {a.get('min')} max {a.get('max')}")
    for cat, rows in summary["samples"].items():
        print(f"--- 10 random matches: {cat}")
        for r in rows:
            print(f"  {r['date']} [{r['tag']}] {r['subcat']} | {r['text'][:200]}")
    tr = summary["trap_recall"]
    for csv_path, a in tr["audits"].items():
        if "error" in a:
            print(f"trap audit {csv_path}: {a['error']}")
            continue
        print(f"trap audit {csv_path}: caught {a['n_caught_any']}/{a['n_cases']} ({a['recall_any_of_all_cases_pct']}%)  by cat {a['n_caught_by_category']}  365d {a['n_caught_365d_sensitivity']}")
    ns = tr["named_shocks"]
    print(f"named shocks caught {ns['n_caught']}/{ns['n_present_in_audits']}: {ns['caught']}  not caught: {ns['not_caught']}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="T-260 v3-a deterministic BSE Reg-30 vetoes")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR, help="output dir for parquet + summary json")
    ap.add_argument("--panel", type=Path, default=DEFAULT_PANEL)
    ap.add_argument("--snapshot", type=Path, default=None)
    ap.add_argument("--cases", type=Path, nargs="*", default=list(DEFAULT_CASES_CSVS))
    ap.add_argument("--lookback-days", type=int, default=LOOKBACK_DAYS)
    ap.add_argument("--samples", type=int, default=10)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args(argv)
    run_build(args.out, snapshot=args.snapshot, panel_path=args.panel, cases_csvs=args.cases,
              lookback_days=args.lookback_days, n_samples=args.samples, seed=args.seed)
    return 0


if __name__ == "__main__":
    sys.exit(main())
