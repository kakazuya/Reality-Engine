"""Conference-call reader: script owns pages, turns, speakers, roles, figures and checks; the model only labels.
The model picks a turn id, an exact quote and labels (kind, certainty, topic, measure, scope, period, condition,
answers_turn). Every row that fails a script check is held with its reason, never served as sure.
"""
from __future__ import annotations
import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation
HOST_WORDS = {"moderator", "operator", "coordinator", "host", "conference call host", "host moderator",
              "moderator operator", "conference coordinator", "event manager"}
MGMT_WORDS = {"management", "company management", "management team", "management representative",
              "management side", "senior management"}
UNKNOWN_WORDS = {"participant", "analyst", "speaker", "investor", "questioner", "caller", "audience"}
NON_NAME = set("""add less note notes total market capitalisation capitalization highlights revenue ebitda pat income
expense expenses assets liabilities cash page date subject sub ref reference encl cc to from dear regards cin symbol
scrip code isin phone fax email website address registered corporate office limited ltd company corporation inc call
conference earnings transcript results quarter quarterly annual disclaimer safe harbor harbour kind attn attention
overview summary outlook guidance strategy business financial performance update speaker speakers participants
management analyst analysts moderator operator host agenda contents index membership mem tel telephone event duration
investor relations listing department alternate key parameters biosimilars yeah okay sir madam mam plaza towers
street fort road marg nagar sector floor building complex campus village taluk district state india mumbai delhi pune
chennai bengaluru bangalore hyderabad kolkata exchange national stock for and the of in on at by as is are was were
will director finance chief officer executive vice president managing group head senior deputy general manager chairman
chairperson whole time cfo ceo coo md ir representative team participant session prepared remarks speech dept services
secretary compliance electronic city hosur salaried employed self occupation disclaimer errors omissions""".split())
DESIGNATION = set("""limited ltd chief managing director officer executive vice president group company financial investor
relations secretary compliance advisor head senior deputy general manager chairman chairperson founder promoter
independent non whole time wholetime cfo ceo coo cto md ir representative team participant credit risk banking bank
business branch cards merchant affluent treasury operations technology digital legal human resources joint co capital
securities amc finance retail wholesale commercial corporate strategy products services marketing sales""".split())
FIELD_RE = re.compile(r"(?i)^(date\b|subject\b|sub\b|ref\.?\b|reference\b|encl\.?\b|cc\b|to\b|from\b|dear\b|"
                      r"regards\b|cin\b|symbol\b|scrip\s*(code|symbol)\b|bse\s+scrip\s+code\b|nse\s+symbol\b|"
                      r"security\s+code\b.*|isin\b|phone\b|fax\b|email\b|e-mail\b|website\b|address\b|"
                      r"registered\s+office\b|corporate\s+office\b|regd\.?\s*office\b|note\b|notes\b|disclaimer\b|"
                      r"safe\s+harbor\b|highlights\b|market\s+capitalisation\b.*|add\b|less\b|page\b|tel\.?\b|"
                      r"tel\s+no\.?\b|membership\s+no\.?\b|mem\.?\s+no\.?\b|alternate\s+no\.?\b|event\s+duration\b|"
                      r"investor\s+relations\b|listing\s+department\b|key\s+parameters\b|biosimilars\b|"
                      r"yeah\.?\s*okay\b|digitally\s+signed\b.*|dn:|serialnumber\b.*|cn=.*|pseudonym\b.*|title=.*)")
HONORIFIC_RE = re.compile(r"(?i)^(mr|ms|mrs|dr|ca|prof|shri|smt|sri|er)\.?\s+")
NAME_TOKEN = re.compile(r"^[A-Z][A-Za-z.'’\-]*$")
HOST_RE = re.compile(r"(?i)\b(host|moderator|operator|coordinator)\b")
HEADER_MGMT = re.compile(r"(?i)^\s*(management|corporate\s+participa\w*|management\s+participants?|"
                         r"company\s+participants?)\s*(?::\s*(.*)|\s*)$")
HEADER_SP = re.compile(r"(?i)^\s*(speakers?\s+and\s+participants?.*?)\s*$")
HEADER_OTHER = re.compile(r"(?i)^\s*(analysts?|q&a\s+participa\w*|conference\s+call\s+participants?|participants?|"
                          r"external\s+participants?.*?|analyst\s+participants?)\s*(?::\s*(.*)|\s*)$")
PAGE_MARK = re.compile(r"(?i)^\s*page\s+\d+(\s+of\s+\d+)?\s*$")
PAGE_OF = re.compile(r"(?i)page\s+(\d+)\s+of\s+(\d+)")
ASK_RE = re.compile(r"(?i)question[^.]{0,80}(from|line of)|(first|next|last) question|question queue|"
                    r"take (a|the|one|our) question|q&a session|question[- ]and[- ]answer session|"
                    r"open (up )?(the )?(floor|forum)|take (the )?(first|next) question")
INVITE_RE = re.compile(r"(?i)question|query|line of|go ahead|ask")
STOP_WORDS = set("the and for with from that this its are was were has have had not but our your their his her you "
                 "they will shall into over under about than then also been being can could would should may might "
                 "does did doing such each per via".split())
SCOPE_GENERIC = set("brand segment business division subsidiary plant country geography company unit product group "
                    "entity operations operation standalone consolidated not stated".split())
TOPICS = {"growth", "margin", "capex", "orders", "new_business", "competition", "balance_sheet",
          "regulation", "one_off", "delivery", "governance", "other"}
KINDS = {"fact", "expectation", "view", "question"}
CERTAINTIES = {"committed", "expected", "aspiration", "possible", "declined", "stated plan"}
BASES = {"standalone", "consolidated", "not stated"}
MAX_QUOTE_WORDS = 90
# Rule 5: certainty by script (modal words decide; "done" is a fact).
POSSIBLE_RE = re.compile(r"(?i)\b(may|might|maybe|possibly|possible|could|hopefully|hopeful|perhaps)\b")
EXPECTED_RE = re.compile(r"(?i)\b(should|expect|expects|expected|expecting|likely|probably|anticipate|"
                         r"anticipates|anticipated|envisage|envisages)\b")
PLAN_RE = re.compile(r"(?i)\b(will|shall|going to|plan to|plans to|planned to|plan on|intend to|intends to|"
                     r"intend|intends|intended to)\b")
DONE_START_RE = re.compile(r"(?i)^\s*(?:we|the\s+company|it|our\s+\w+|the\s+\w+)\s+(?:(?:have|has|had)\s+)?"
                           r"(?:already\s+)?(?:completed|achieved|stood|reported|posted|delivered|launched|"
                           r"commissioned|added|executed|concluded|recorded|paid)\b")
# Rule 6: sign words and capacity.
DOWN_RE = re.compile(r"(?i)\b(dip|dips|dipped|decline|declines|declined|declining|fall|falls|fell|fallen|"
                     r"falling|lower|lowered|lowering|loss|losses|drop|drops|dropped|dropping|decrease|decreases|"
                     r"decreased|decreasing|reduce|reduces|reduced|reduction|down|degrowth|negative|contraction|"
                     r"contracted|shrink|shrank|shrunk|worsen|worsened|dented|hit|impacted)\b")
UP_RE = re.compile(r"(?i)\b(rise|rises|rose|risen|rising|increase|increases|increased|increasing|growth|grow|"
                   r"grows|grew|grown|growing|up|higher|improve|improves|improved|improving|improvement|gain|"
                   r"gains|gained|expand|expands|expanded|expanding|expansion|double|doubled|jump|jumped|"
                   r"climb|climbed|recover|recovered|recovery|outstrip|outstripping)\b")
CAPACITY_RE = re.compile(r"(?i)\b(capacity|capacities|capable|capability|can\s+(?:load|produce|handle|process|"
                         r"generate|do|make|supply|serve)|potential\s+to)\b")
# Rule 2: scope helpers.
ECONOMY_RE = re.compile(r"(?i)\b(gdp|inflation|cpi|wpi|deflation|economy|economic\s+growth|repo\s+rate|"
                        r"fiscal\s+deficit|current\s+account\s+deficit)\b")
INDUSTRY_RE = re.compile(r"(?i)\b(industry|industries|sector|sectors|peers?|competitors?|market\s+demand)\b")
WHOLE_COMPANY_RE = re.compile(r"(?i)\b(company|consolidated|standalone|stand-alone|stand\s+alone|overall|"
                              r"group|total|we|our|us|business|organisation|organization)\b")
EXPLICIT_WHOLE_RE = re.compile(r"(?i)\b(the\s+company|our\s+company|whole\s+company|consolidated|"
                               r"stand[\s-]?alone|overall\s+company|total\s+company)\b")
GEO_SCOPE_RE = re.compile(r"(?i)\b((?:international|overseas|domestic|export|exports|rural|urban)\s+"
                          r"(?:projects?|business|operations?|markets?|sales|revenue|book|segment|portfolio))\b")
ASSET_SCOPE_RE = re.compile(r"\b([A-Z][A-Za-z0-9&.-]+(?:\s+[A-Z][A-Za-z0-9&.-]+){0,2})\s+"
                            r"(line|plant|unit|brand|segment|division|business|facility|portfolio|product|"
                            r"category|vertical|subsidiary|arm|network)\b")
COUNTRY_SCOPE_RE = re.compile(r"\b([A-Z][A-Za-z0-9&.-]+)\s+(India|US|USA|UK|Europe|China|Japan|Brazil|Africa)\b")
ADJ_GEO_RE = re.compile(r"(?i)\b(Russian|Indian|Chinese|European|American|US|UK|Domestic|Global)\s+"
                        r"(sources?|market|operations?|business|projects?|spares?|supply|segment)\b")
SCOPE_STOP = {"The", "Our", "This", "That", "These", "Those", "We", "It", "In", "And", "But", "If", "For", "So",
              "As", "At", "On", "By", "To", "Its", "Their", "His", "Her", "Your", "No", "Yes", "Now", "Then",
              "There", "Here", "When", "While", "With", "From", "After", "Before", "During"}
FIN_ACRONYMS = {"EBITDA", "EBIT", "PAT", "PBT", "INR", "USD", "EPS", "ROE", "ROCE", "ROA", "CAGR", "YOY", "QOQ",
                "NSE", "BSE", "SEBI", "RBI", "IPO", "ESG", "AGM", "EGM", "CEO", "CFO", "COO", "ISIN", "GST", "PAN"}
# Rule 3: basis words.
STANDALONE_RE = re.compile(r"(?i)\b(stand[\s-]*alone)\b")
CONSOLIDATED_RE = re.compile(r"(?i)\b(consolidated|consolidation)\b")
# Rule 6: units are a closed vocabulary, never a product or platform name such as "SU 30".
UNIT_WORDS = set("""
pct percent percentage % bps bp basis point points crore crores cr rs inr rupee rupees usd us$ $ dollar dollars
million mn billion bn trillion lakh lakhs lac lacs thousand per share tonne tonnes ton tons kg mt mtpa ktpa tpa
metric annum mw megawatt megawatts gw gigawatt gigawatts kw kwh mwh kva liter liters litre litres day days week
weeks month months quarter quarters year years hour hours minute minutes second seconds x times fold unit units
site sites branch branches town towns city cities state states country countries outlet outlets store stores
dealer dealers customer customers account accounts employee employees people person persons vial vials molecule
molecules tower towers train trains project projects contract contracts circle circles order orders sku skus km
kms kilometer kilometers kilometre kilometres mile miles acre acres hectare hectares sq square feet foot sf
decibel decibels pair pairs rank game games channel channels station stations hospital hospitals patient patients
approval approvals certification certifications agent agents cycle cycles publication publications player players
company companies brand brands product products category categories market markets nps cxo cxos bed beds seat
seats room rooms vehicle vehicles bus buses truck trucks ship ships vessel vessels aircraft aircrafts helicopter
helicopters rake rakes
""".split())
# Rule 1: bare affirmation replies are no quote alone.
AFFIRM_RE = re.compile(r"(?i)^\s*(yes|correct|right|absolutely|exactly|true|indeed|agreed|yeah|yep|totally|"
                       r"that('s|s| is) right|that('s|s| is) correct|yes,? (sir|madam|ma'am|maam)?|"
                       r"correct,? (sir|madam)?)\s*[.!]*\s*$")
# Period expressions (rule 4): keep the printed words, search sentence -> turn -> question.
_MONTHS = r"(?:january|february|march|april|may|june|july|august|september|october|november|december)"
_ORD = r"(?:first|second|third|fourth)"
_Q = r"q\s*[1-4]"
PERIOD_PATTERNS = [re.compile(p, re.I) for p in (
    r"from\s+the\s+" + _ORD + r"\s+quarter\s+on(?:wards)?",
    r"from\s+" + _Q + r"(?:\s*fy\s*['’]?\s*\d{2,4})?\s+on(?:wards)?",
    r"(?:as\s+of|as\s+at|for)\s+(?:the\s+)?(?:nine|six|three|twelve|9|6|3|12)\s*months?\s+ended[,\s]+" + _MONTHS +
    r"(?:[,\s]+\d{4})?",
    r"(?:as\s+of|as\s+at)\s+(?:the\s+)?(?:half\s+year|year)\s+ended[,\s]+" + _MONTHS + r"(?:[,\s]+\d{4})?",
    r"during\s+the\s+period\s+of\s+" + _Q + r"(?:,\s*during\s+[a-z ]+season)?",
    r"(?:first|second|third|fourth)\s+quarter\s+(?:ended|ending)\s+" + _MONTHS + r"\s+\d{4}",
    r"quarter\s+(?:ended|ending)\s+" + _MONTHS + r"\s+\d{4}",
    r"(?:calendar\s+year|cy)\s*\d{4}",
    r"(?:9|6|3|12)\s*months?\s*(?:fy\s*['’]?\s*\d{2,4}|ended\s+" + _MONTHS + r"(?:[,\s]+\d{4})?)?",
    r"9m\s*(?:fy\s*['’]?\s*\d{2,4})?",
    r"h[12]\s*(?:fy\s*['’]?\s*\d{2,4})?",
    _Q + r"\s*(?:and\s+(?:h[12]\s*)?(?:fy\s*['’]?\s*\d{2,4})?)?(?:\s*fy\s*['’]?\s*\d{2,4})?",
    r"(?:fy|f\.y\.?)\s*['’]?\s*\d{2,4}",
    r"from\s+the\s+" + _ORD + r"\s+quarter",
    _MONTHS + r"(?:\s*['’]?\s*\d{2,4}|\s+\d{4})(?:\s+quarter)?",
    r"\b(?:in|during|by|since|from|until|till)\s+" + _MONTHS + r"\b(?!\s*['’]?\s*\d{2,4})",
    r"(?:this|current|next|coming|last|previous|these)\s+(?:two|three|four|five|\d+)?\s*"
    r"(?:quarter|quarters|year|years|month|months|week|weeks|day|days|fiscal|financial\s+year|half)",
    r"(?:next|last|coming|previous|past)\s+\d+(?:\s*(?:-|to)\s*\d+)?\s*(?:years?|months?|quarters?|days?|weeks?)",
    r"(?:next|last)\s+(?:two|three|four|five)\s*(?:years?|months?|quarters?|days?|weeks?)",
    r"\d+(?:\.\d+)?\s*(?:-|to)\s*\d+(?:\.\d+)?\s*(?:years?|months?|quarters?|days?|weeks?)",
    r"\d+(?:\.\d+)?\s*(?:years?|months?|quarters?|days?|weeks?)",
    r"(?:many\s+more|a\s+few\s+more|few\s+more|several)\s+(?:quarters?|years?|months?)",
    r"(?:by\s+)?(?:the\s+)?year[-\s]?end",
    r"(?:this|the\s+current|the\s+last|the\s+next)\s+(?:quarter|year|month|half)",
    r"\b(?:currently|now|today|recently|ongoing|annually|annual)\b",
)]
NUM_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")
NOT_STATEMENT_RE = re.compile(r"(?i)\b(i will (just )?check|will check (and|on)|come back to you|will get back to you|"
                              r"cannot comment|can not comment|do not comment|don't comment|no comment|cannot share|"
                              r"can't share|not able to (give|share|comment)|won't be able to (give|share))\b")
def norm_space(s: str) -> str:
    s = str(s or "").replace("\u2018", "'").replace("\u2019", "'").replace("\u201c", '"').replace("\u201d", '"')
    s = s.replace("\u2013", "-").replace("\u2014", "-").replace("\u2212", "-").replace("\xa0", " ")
    return " ".join(s.split())
def norm_name(s: str) -> str:
    s = re.sub(r"[.'’]", "", HONORIFIC_RE.sub("", norm_space(s).lower()))
    return " ".join(re.sub(r"[^a-z0-9& ]+", " ", s).split())
def _tokens(s: str) -> list[str]: return re.findall(r"[a-z0-9]+", s.lower())
def _dec(d: Decimal) -> str: return format(d.normalize(), "f")
def _has_token(tok: str, hay: str) -> bool: return re.search(r"(?<![a-z0-9])" + re.escape(tok) + r"(?![a-z0-9])", hay) is not None
def _name_key(s: str) -> tuple:
    return tuple(t[:-2] if len(t) > 4 and t.endswith("ji") else t for t in norm_name(s).split() if len(t) > 1)
def _parse_left(left: str):
    left = norm_space(left)
    if not left or len(left) > 90 or FIELD_RE.match(left): return None
    desig = []
    m = re.search(r"\(([^)]*)\)", left)
    if m:
        desig.append(m.group(1)); left = norm_space(left[:m.start()] + " " + left[m.end():])
    title_m = HONORIFIC_RE.match(left)
    if title_m: left = left[title_m.end():]
    for sep in (",", " - ", " – ", " — "):
        if sep in left:
            head, tail = left.split(sep, 1)
            if head.strip(): desig.append(tail); left = head
            break
    name = norm_space(left).strip(" :-")
    if not name: return None
    toks = name.split()
    if not (1 <= len(toks) <= 5) or any(not NAME_TOKEN.match(t) for t in toks): return None
    low = [re.sub(r"[^a-z]", "", t.lower()) for t in toks]
    nn = norm_name(name)
    if nn in HOST_WORDS or HOST_RE.search(" ".join(desig)): return name, " ".join(desig), "host"
    if nn in MGMT_WORDS: return name, " ".join(desig), "mgmt"
    if nn in UNKNOWN_WORDS: return name, " ".join(desig), "unknown"
    if any(w in NON_NAME or w in DESIGNATION for w in low) or any(w in STOP_WORDS for w in low): return None
    if len(toks) == 1 and len(low[0]) < 2: return None
    return name, " ".join(desig), "person"
def parse_label(line: str):
    """Parse one PDF line as a speaker label: dict(name, cat, rest, colon) or None."""
    s = norm_space(line)
    if not s: return None
    s = re.sub(r"^[-–—−•·]\s*", "", s)
    if not s or FIELD_RE.match(s): return None
    colon = False; left, rest = s, ""
    if ":" in s:
        i = s.index(":"); cand = s[:i]
        if len(cand) <= 90 and not any(c in cand for c in "?!") and not cand.lower().startswith(("http", "www")):
            left, rest = cand, s[i + 1:].strip(); colon = True
    if not colon:
        if len(s) > 90 or re.search(r"[?!:]", s) or re.search(r"\d", s) or s.endswith((".", ",", ";")): return None
        if len(s.split()) > 7: return None
        if s.isupper() and len(s.split()) <= 2 and norm_name(s) not in HOST_WORDS | MGMT_WORDS | UNKNOWN_WORDS: return None
    got = _parse_left(left)
    if not got: return None
    return {"name": got[0], "cat": got[2], "rest": rest, "colon": colon}
def _raw_lines(doc, sort=True):
    lines = []
    for pno, page in enumerate(doc, 1):
        for raw in page.get_text(sort=sort).split("\n"):
            s = norm_space(raw)
            if s:
                lines.append([pno, s])
    return lines
def _clean_lines(doc, sort=True):
    lines = _raw_lines(doc, sort=sort)
    npages = doc.page_count
    last_marked = marked = 0
    for pno, s in lines:
        if PAGE_OF.search(s):
            marked += 1; last_marked = max(last_marked, pno)
    if marked >= 3 and npages > last_marked + 1:
        lines = [x for x in lines if x[0] <= last_marked]
    where = defaultdict(set)
    for pno, s in lines:
        if 2 <= len(s) <= 90:
            where[re.sub(r"\d+", "#", s.lower())].add(pno)
    boiler = {k for k, v in where.items() if len(v) >= max(3, 0.35 * npages)}
    out = []
    for pno, s in lines:
        if PAGE_MARK.match(s) or re.fullmatch(r"\d{1,3}", s):
            continue
        if re.sub(r"\d+", "#", s.lower()) in boiler and parse_label(s) is None:
            continue
        out.append((pno, s))
    return out
def _block_name(s: str, analyst=False):
    m = HONORIFIC_RE.match(s)
    if m:
        rest = s[m.end():]
        for sep in (" - ", " – ", " — ", ",", "(", "|", "\t"):
            if sep in rest:
                rest = rest.split(sep, 1)[0]; break
        toks = []
        for t in norm_space(rest).split():
            if not NAME_TOKEN.match(t) or re.sub(r"[^a-z]", "", t.lower()) in DESIGNATION | NON_NAME:
                break
            toks.append(t)
            if len(toks) == 5:
                break
        return norm_name(" ".join(toks)) if toks else None
    if analyst:
        rest = s
        for sep in (" - ", " – ", " — ", ",", "|"):
            if sep in rest:
                rest = rest.split(sep, 1)[0]; break
        toks = rest.split()
        if 1 <= len(toks) <= 4 and all(NAME_TOKEN.match(t) for t in toks):
            if not any(re.sub(r"[^a-z]", "", t.lower()) in NON_NAME | DESIGNATION for t in toks):
                return norm_name(" ".join(toks))
    return None
def _caps_name(s: str):
    if not s or not s.isupper() or len(s) > 120:
        return None
    head = re.split(r"\s*[-–—]\s*", s, 1)[0].split(",", 1)[0].strip()
    toks = head.split()
    if not (2 <= len(toks) <= 4) or not all(NAME_TOKEN.match(t) for t in toks):
        return None
    if any(re.sub(r"[^a-z]", "", t.lower()) in DESIGNATION | NON_NAME | STOP_WORDS for t in toks):
        return None
    return norm_name(head)
def _scan_blocks(lines):
    """Participant header blocks anywhere in the transcript: names collected, block lines skipped."""
    mgmt, analyst, skip = [], [], set()
    mode = count = None; pending = None
    for idx, (pno, s) in enumerate(lines):
        hm = HEADER_MGMT.match(s) if len(s) <= 160 else None
        hm_text = (hm.group(2) or "") if hm else ""
        if not hm and len(s) <= 160 and HEADER_SP.match(s):
            hm, hm_text = re.match(r"(?i)^(.*)$", s), ""
        ho = HEADER_OTHER.match(s) if len(s) <= 120 else None
        if hm:
            nxt = lines[idx + 1][1] if idx + 1 < len(lines) else ""
            if hm.group(1).lower() == "management" and not hm_text and not HONORIFIC_RE.match(nxt) \
                    and not re.match(r"^(MR|MS|MRS|DR|SHRI|SMT|SRI)\.?$", nxt.upper()) and not _caps_name(nxt):
                hm = None
        if ho and re.search(r"\d", s[:40]) and "participant" not in s.lower():
            ho = None
        if hm:
            mode, count, pending = "mgmt", 0, None; skip.add(idx)
            nm = _block_name(hm_text)
            if nm:
                mgmt.append(nm)
            for mm in re.finditer(r"(?i)(?:Mr|Ms|Mrs|Dr|Shri|Smt|Sri|Prof)\.?\s+([A-Z][A-Za-z.'’\- ]{2,60})", hm_text):
                nm2 = _block_name("Mr. " + mm.group(1))
                if nm2:
                    mgmt.append(nm2)
            continue
        if ho:
            mode, count, pending = "analyst", 0, None; skip.add(idx); continue
        if mode is None:
            continue
        count += 1
        if count > 45 or re.match(r"(?i)^(disclaimer|safe\s+harbor)", s) or len(s) > 150:
            mode = pending = None; continue
        lab = parse_label(s)
        if lab and lab["colon"] and (lab["cat"] == "host" or len(lab["rest"]) >= 20 or not lab["rest"]):
            if not (mode == "mgmt" and HONORIFIC_RE.match(s)):
                mode = pending = None; continue
        if pending is not None:
            if re.fullmatch(r"[A-Z][A-Za-z.'’\-]+", s) and s.upper() == s and \
                    re.sub(r"[^a-z]", "", s.lower()) not in DESIGNATION | NON_NAME:
                pending.append(s); skip.add(idx); continue
            mgmt.append(norm_name(" ".join(pending))); pending = None
            if re.fullmatch(r"(?i)(mr|ms|mrs|dr|shri|smt|sri|prof|ca)\.?", s):
                pending = []; skip.add(idx); continue
        if re.fullmatch(r"(?i)(mr|ms|mrs|dr|shri|smt|sri|prof|ca)\.?", s):
            pending = []; skip.add(idx); continue
        if HONORIFIC_RE.match(s):
            nm = _block_name(s)
            if nm:
                (mgmt if mode == "mgmt" else analyst).append(nm)
            skip.add(idx); continue
        if mode == "mgmt":
            nm = _caps_name(s)
            if nm:
                mgmt.append(nm); skip.add(idx); continue
            if s.isupper() or len(s) <= 70:
                skip.add(idx); continue
        else:
            mm = re.match(r"^\d+\.\s*([A-Z][A-Za-z.'’\- ]{2,50})", s)
            if mm:
                analyst.append(norm_name(mm.group(1))); skip.add(idx); continue
            if len(s) <= 100:
                nm = _block_name(s, analyst=True)
                if nm:
                    analyst.append(nm); skip.add(idx); continue
            if s.isupper() or len(s) <= 60:
                skip.add(idx); continue
        mode = pending = None
    if pending:
        mgmt.append(norm_name(" ".join(pending)))
    first_turn = next((i for i, (pg, s) in enumerate(lines)
                       if (lab := parse_label(s)) and (lab["cat"] == "host" or lab["colon"])), 0)
    for idx in range(min(first_turn, 260)):
        pno, s = lines[idx]
        if pno > 1 and idx not in skip and HONORIFIC_RE.match(s):
            nm = _block_name(s)
            if nm:
                mgmt.append(nm); skip.add(idx)
    return [x for x in dict.fromkeys(mgmt) if x], [x for x in dict.fromkeys(analyst) if x], skip
def _is_cover_page(lines) -> bool:
    txt = " ".join(s for pno, s in lines if pno == 1).lower()
    return any(k in txt for k in ("dear sir", "dear sir/madam", "sub:", "subject:", "scrip code", "scrip symbol",
                                  "listing", "ref:", "ref.", "kind attn"))
def read_pdf(path) -> list[dict]:
    """Read a transcript PDF into speaker turns: id, page, speaker, role, text."""
    import pymupdf
    doc = pymupdf.open(path)
    best = []
    for sort in (False, True):
        try:
            got = _turns_from_lines(_clean_lines(doc, sort=sort))
        except Exception:
            continue
        if (len(got), sum(1 for t in got if t["role"] != "unknown")) > \
                (len(best), sum(1 for t in best if t["role"] != "unknown")):
            best = got
    return best
def _turns_from_lines(lines):
    mgmt_names, analyst_names, skip = _scan_blocks(lines)
    cover = _is_cover_page(lines)
    cands = {}
    for idx, (pno, s) in enumerate(lines):
        if idx in skip or (cover and pno == 1):
            continue
        lab = parse_label(s)
        if lab:
            cands[idx] = lab
    counts = {}
    for lab in cands.values():
        key = _name_key(lab["name"]); counts[key] = counts.get(key, 0) + 1
    mention_text = " ".join(s.lower() for _, s in lines
                            if re.search(r"(?i)question|query|line of|go ahead|ask|hand over|hand the|over to|welcome|invite", s))
    mgmt_keys = {_name_key(x) for x in mgmt_names}
    analyst_keys = {_name_key(x) for x in analyst_names}
    def in_keys(nn, keys):
        k = _name_key(nn)
        if not k:
            return False
        if k in keys:
            return True
        for m in keys:
            if not m:
                continue
            if set(k) <= set(m) or set(m) <= set(k):
                return True
            if len(k) == 1 and m[0] == k[0] and sum(1 for x in keys if x and x[0] == k[0]) == 1:
                return True
        return False
    def mentioned(nn):
        toks = [t for t in norm_name(nn).split() if len(t) >= 3]
        return bool(toks) and any(re.search(r"\b" + re.escape(t) + r"\b", mention_text) for t in toks)
    turns, cur = [], None
    for idx, (pno, s) in enumerate(lines):
        if idx in skip:
            continue
        lab = cands.get(idx)
        valid = False
        if lab:
            nn = norm_name(lab["name"])
            if lab["cat"] in ("host", "mgmt", "unknown"):
                valid = True
            elif lab["cat"] == "person":
                if lab["colon"] and len(lab["name"].split()) >= 2:
                    valid = True
                elif counts.get(_name_key(nn), 0) >= 2 or in_keys(nn, mgmt_keys) or in_keys(nn, analyst_keys) or mentioned(nn):
                    valid = True
        if valid:
            if cur:
                turns.append(cur)
            cur = {"page": pno, "speaker": lab["name"], "cat": lab["cat"],
                   "parts": [(pno, norm_space(lab["rest"]))] if lab["rest"] else []}
        elif cur:
            cur["parts"].append((pno, s))
    if cur:
        turns.append(cur)
    for t in turns:
        # Keep each printed line's page so a quote (and its figure) points at its own page, not the turn's first page.
        text = ""
        spans = []
        for pno, s in t["parts"]:
            if not s:
                continue
            if text:
                text += " "
            start = len(text)
            text += s
            spans.append([start, len(text), pno])
        t["text"] = text
        t["spans"] = spans
    start = 0
    for i, t in enumerate(turns):
        if len(t["text"]) >= 30 and (t["cat"] in ("host", "mgmt") or in_keys(t["speaker"], mgmt_keys) or t["cat"] == "person"):
            start = i; break
    out = []
    for t in turns[start:]:
        if t["text"]:
            out.append({"id": len(out) + 1, "page": t["page"], "speaker": t["speaker"], "cat": t["cat"],
                        "text": t["text"], "spans": t["spans"]})
    close = re.compile(r"(?i)concludes (this|the) (conference|earnings )?(call|conference)|you may now disconnect|"
                       r"call is concluded|conference (is|has been) concluded")
    for i, t in enumerate(out):
        if close.search(t["text"]):
            out = out[:i + 1]; break
    assign_roles(out, mgmt_names, analyst_names)
    return out
def assign_roles(turns: list[dict], mgmt_names=None, analyst_names=None) -> None:
    """Host = moderator/operator; management = participant block or pre-question speakers (when no block);
    analyst = participant block or named by the host; anyone else unknown, never guessed."""
    mgmt_keys = {_name_key(x) for x in (mgmt_names or [])}
    analyst_keys = {_name_key(x) for x in (analyst_names or [])}
    def in_keys(name, keys):
        k = _name_key(name)
        if not k:
            return False
        if k in keys:
            return True
        for m in keys:
            if not m:
                continue
            if set(k) <= set(m) or set(m) <= set(k):
                return True
            if len(k) == 1 and m[0] == k[0] and sum(1 for x in keys if x and x[0] == k[0]) == 1:
                return True
        return False
    host_mark = re.compile(r"(?i)take the (first|next) question|raise hand|on behalf of.{0,60}welcome|"
                           r"moderator for|take the (first|next) online|we('ll| will) take the")
    for t in turns:
        if t.get("cat") == "person" and not in_keys(t["speaker"], mgmt_keys) and host_mark.search(t["text"]):
            t["cat"] = "host"
    host = lambda t: t.get("cat") == "host"
    start = next((i for i, t in enumerate(turns) if host(t) and ASK_RE.search(t["text"])
                  and any(not host(x) for x in turns[:i])), None)
    if start is None:
        start = next((i for i, t in enumerate(turns) if host(t) and ASK_RE.search(t["text"])), len(turns))
    had_block = bool(mgmt_keys)
    for t in turns[:start]:
        if not re.search(r"(?i)with us|we have|represent|management|along with", t["text"]):
            continue
        for mm in re.finditer(r"(?i)(?:Mr|Ms|Mrs|Dr|Shri|Smt|Sri|Prof)\.?\s+"
                              r"([A-Z][A-Za-z.'’\-]+(?:\s+[A-Z][A-Za-z.'’\-]*){0,3})", t["text"]):
            nm = _block_name("Mr. " + mm.group(1))
            if nm:
                mgmt_keys.add(_name_key(nm))
    pre_keys = set()
    if not had_block:
        pre_keys = {_name_key(t["speaker"]) for t in turns[:start] if not host(t) and t.get("cat") == "person"}
    invited_keys = set()
    for i, t in enumerate(turns):
        if i < start or host(t) or t.get("cat") != "person":
            continue
        if in_keys(t["speaker"], mgmt_keys) or in_keys(t["speaker"], analyst_keys) or _name_key(t["speaker"]) in pre_keys:
            continue
        toks = [w for w in norm_name(t["speaker"]).split() if len(w) >= 3]
        for p in reversed(turns[max(0, i - 4):i]):
            if host(p) and INVITE_RE.search(p["text"]):
                if toks and any(re.search(r"\b" + re.escape(w) + r"\b", p["text"].lower()) for w in toks):
                    invited_keys.add(_name_key(t["speaker"])); break
    for i, t in enumerate(turns):
        if host(t):
            t["role"] = "host"
        elif t.get("cat") == "mgmt" or in_keys(t["speaker"], mgmt_keys) or _name_key(t["speaker"]) in pre_keys:
            t["role"] = "management"
        elif in_keys(t["speaker"], analyst_keys) or _name_key(t["speaker"]) in invited_keys:
            t["role"] = "analyst"
        else:
            t["role"] = "unknown"
def extract_figures(text: str) -> list[str]:
    """Every figure copied from the quoted words by code (raw number plus following unit word)."""
    out = []
    for m in re.finditer(r"(?<![\w.])(?:Rs\.?\s*|INR\s*|US\$\s*|\$\s*)?\d[\d,]*(?:\.\d+)?"
                         r"(?:\s*(?:%|percent|per cent|bps|bp|basis points?|crore|crores|cr\b|lakh|lakhs|"
                         r"million|mn|billion|bn|trillion|tonnes?|tons?|units?|kg|mw|gw|kwh|x\b|times))?",
                         text, re.I):
        out.append(norm_space(m.group(0)))
    return out
WORD_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
            "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
            "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30,
            "forty": 40, "fifty": 50, "hundred": 100, "thousand": 1000, "lakh": 100000, "million": 1000000}


def quote_numbers(text: str) -> set[str]:
    vals = set()
    for m in NUM_RE.finditer(text):
        try:
            vals.add(_dec(Decimal(m.group(0).replace(",", ""))))
        except InvalidOperation:
            continue
    for w in _tokens(text):
        if w in WORD_NUM:
            vals.add(_dec(Decimal(WORD_NUM[w])))
    return vals
def _to_dec(v):
    if v is None or v == "" or isinstance(v, bool):
        return None
    if isinstance(v, (int, float, Decimal)):
        try:
            return Decimal(str(v))
        except InvalidOperation:
            return None
    s = str(v).strip().replace(",", "").replace("%", "").replace("INR", "").replace("Rs", "").strip()
    try:
        return Decimal(s)
    except InvalidOperation:
        return None
def _norm_period_text(s: str) -> str:
    s = norm_space(s).lower()
    s = re.sub(r"\bfy\s*['’]?\s*(\d{2,4})", r"fy\1", s)
    s = re.sub(r"\bq\s*([1-4])\s*['’]?\s*(\d{2,4})", r"q\1 fy\2", s)
    s = re.sub(r"\bq\s*([1-4])\b", r"q\1", s)
    return re.sub(r"['’]", "", s)
def _evidence_ok(label: str, haystack: str, generic=()) -> bool:
    if not label or not str(label).strip():
        return True
    hay = _norm_period_text(haystack)
    for tok in _tokens(_norm_period_text(label)):
        if len(tok) < 2 or tok in STOP_WORDS or tok in generic:
            continue
        if not _has_token(tok, hay):
            return False
    return True
def _period_ok(p: str) -> bool:
    s = p.lower()
    if re.search(r"\d", s):
        return True
    return bool(re.search(r"\b(fy|q[1-4]|year|years|quarter|quarters|month|months|week|weeks|day|days|half|h1|h2|"
                          r"next|last|current|coming|future|long[- ]term|near[- ]term|medium[- ]term|short[- ]term|"
                          r"now|today|since|annual|annually|calendar|soon|currently|recently|ongoing|yet|earlier|"
                          r"later|january|february|march|april|may|june|july|"
                          r"august|september|october|november|december)\b", s))
def windows(turns: list[dict], max_chars: int = 14000) -> list[dict]:
    """Cut a call between turns into ~14,000-char windows; repeat the running question at the top."""
    def pieces(t):
        prefix = f"[{t['id']}|{t['role']}|{t['speaker']}] "
        if len(prefix) + len(t["text"]) <= max_chars:
            return [prefix + t["text"]]
        out, rest = [], t["text"]
        while len(prefix) + len(rest) > max_chars:
            cut = rest.rfind(". ", 0, max_chars - len(prefix) - 200)
            if cut < 200:
                cut = rest.rfind(" ", 0, max_chars - len(prefix) - 50)
            if cut < 200:
                cut = max_chars - len(prefix) - 100
            out.append(prefix + rest[:cut + 1].strip()); rest = rest[cut + 1:].strip()
        if rest:
            out.append(prefix + rest)
        return out
    wins, cur, n = [], [], 0
    for t in turns:
        for part in pieces(t):
            if cur and n + len(part) + 1 > max_chars:
                wins.append(cur); cur, n = [], 0
            cur.append(part); n += len(part) + 1
    if cur:
        wins.append(cur)
    by_id = {t["id"]: t for t in turns}
    out = []
    for i, parts in enumerate(wins):
        ids = [int(re.match(r"\[(\d+)\|", p).group(1)) for p in parts]
        first = by_id[ids[0]]
        q = None
        if first["role"] != "host":
            for t in turns:
                if t["id"] >= first["id"]:
                    break
                if t["role"] == "analyst":
                    q = t
        head = f"[continuing question turn {q['id']} | analyst | {q['speaker']}] {q['text']}\n" if q else ""
        out.append({"index": i, "turn_ids": sorted(set(ids)), "running_question": q["id"] if q else None,
                    "text": head + "\n".join(parts)})
    return out
ABBREV = {"mr", "mrs", "ms", "dr", "shri", "smt", "sri", "prof", "ca", "rs", "ltd", "co", "inc", "corp", "pvt",
          "no", "vs", "etc", "i.e", "e.g", "u.s", "u.k", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep",
          "sept", "oct", "nov", "dec", "q1", "q2", "q3", "q4", "fy", "h1", "h2", "st", "jr", "sr", "approx"}


def page_at(turn: dict, idx: int) -> int:
    spans = turn.get("spans") or []
    for a, b, p in spans:
        if a <= idx < b:
            return p
    if spans:
        return spans[-1][2] if idx >= spans[-1][1] else spans[0][2]
    return turn.get("page", 1)


def quote_page(turn: dict, quote: str, low=None, high=None) -> int:
    """Rule 7: the page on which the quote's figure stands (else the quote's own page)."""
    text = turn.get("text") or ""
    pos = text.find(quote)
    if pos < 0:
        pos = text.lower().find(quote.lower())
    if pos < 0:
        return turn.get("page", 1)
    targets = {_dec(v) for v in (low, high) if v is not None}
    for m in re.finditer(r"\d[\d,]*(?:\.\d+)?", quote):
        try:
            val = _dec(Decimal(m.group(0).replace(",", "")))
        except InvalidOperation:
            continue
        if not targets or val in targets:
            return page_at(turn, pos + m.start())
    return page_at(turn, pos)


def sentence_spans(text: str) -> list[tuple[int, int]]:
    spans, n, start, i = [], len(text), 0, 0
    while i < n:
        c = text[i]
        if c in ".!?":
            if c == "." and 0 < i < n - 1 and text[i - 1].isdigit() and text[i + 1].isdigit():
                i += 1
                continue
            k = i - 1
            while k >= start and (text[k].isalnum() or text[k] in ".'’"):
                k -= 1
            tok = text[k + 1:i].lower().strip(".'’")
            if c == "." and (tok in ABBREV or len(tok) == 1):
                i += 1
                continue
            m = i + 1
            while m < n and text[m] in ".!?":
                m += 1
            nxt = m
            while nxt < n and text[nxt].isspace():
                nxt += 1
            if c == "." and nxt < n and text[nxt].islower():
                i += 1
                continue
            spans.append((start, m))
            start = nxt
            i = nxt
            continue
        i += 1
    if start < n and text[start:].strip():
        spans.append((start, n))
    return spans


def expand_quote(turn_text: str, quote: str) -> str:
    """Rule 1: expand a clipped quote to the full sentence(s) it belongs to."""
    if not quote or not turn_text:
        return quote
    pos = turn_text.find(quote)
    if pos < 0:
        pos = turn_text.lower().find(quote.lower())
    if pos < 0:
        return quote
    end = pos + len(quote)
    ss = sentence_spans(turn_text)
    a = next((s for s, e in ss if s <= pos < e), pos)
    b = next((e for s, e in ss if s <= end - 1 < e), end)
    return turn_text[a:b].strip()


def _question_claim(question_text: str) -> str:
    ss = sentence_spans(question_text)
    if not ss:
        return question_text.strip()
    for s, e in reversed(ss):
        part = question_text[s:e].strip()
        if "?" in part:
            return part
    s, e = ss[-1]
    return question_text[s:e].strip()


def _call_quarter(call_date):
    """The quarter the call is about: an earnings call held in a calendar quarter reports the one just ended."""
    if not call_date:
        return None
    m = re.search(r"(\d{4})[-/](\d{1,2})", str(call_date))
    if not m:
        return None
    y, mo = int(m.group(1)), int(m.group(2))
    if not 1 <= mo <= 12:
        return None
    if 4 <= mo <= 6:      # Apr-Jun call reports Jan-Mar (Q4 of FY y)
        return (4, y)
    if 7 <= mo <= 9:      # Jul-Sep call reports Apr-Jun (Q1 of FY y+1)
        return (1, y + 1)
    if 10 <= mo <= 12:    # Oct-Dec call reports Jul-Sep (Q2 of FY y+1)
        return (2, y + 1)
    return (3, y)         # Jan-Mar call reports Oct-Dec (Q3 of FY y)


def _shift_quarter(q_fy, delta):
    q, fy = q_fy
    idx = (fy * 4 + (q - 1)) + delta
    return ((idx % 4) + 1, idx // 4)


def _quarter_label(q: int, fy: int) -> str:
    return f"Q{q} FY{fy % 100:02d}"


def _norm_abs_period(p: str):
    s = norm_space(p)
    m = re.search(r"(?i)\bq\s*([1-4])\s*(?:fy\s*)?['’]?\s*(\d{2,4})", s)
    if m:
        return _quarter_label(int(m.group(1)), int(m.group(2)))
    m = re.search(r"(?i)\bh\s*([12])\s*(?:fy)?\s*['’]?\s*(\d{2,4})", s)
    if m:
        return f"H{m.group(1)} FY{int(m.group(2)) % 100:02d}"
    m = re.search(r"(?i)\b(?:fy|f\.y\.?)\s*['’]?\s*(\d{2,4})", s)
    if m:
        fy = int(m.group(1))
        mq = re.search(r"(?i)\bq\s*([1-4])", s)
        if mq:
            return _quarter_label(int(mq.group(1)), fy)
        return f"FY{fy % 100:02d}"
    return None


def resolve_period(period: str, call_q) -> str:
    """Rule 4: keep printed words and add the resolved quarter/FY when the call's quarter fixes it."""
    p = norm_space(period or "")
    if not p or p.lower() == "not stated":
        return "not stated"
    abs_p = _norm_abs_period(p)
    if abs_p:
        return abs_p
    if not call_q:
        return "not stated"
    s = p.lower()
    if re.search(r"\b(?:this|current)\s+quarter\b", s) or s.strip() in ("quarter", "the quarter"):
        return _quarter_label(*call_q)
    if re.search(r"\b(?:next|coming)\s+quarter\b", s):
        return _quarter_label(*_shift_quarter(call_q, 1))
    if re.search(r"\b(?:last|previous|past)\s+quarter\b", s):
        return _quarter_label(*_shift_quarter(call_q, -1))
    if re.search(r"\b(?:this|current)\s+(?:year|financial\s+year|fiscal)\b", s):
        return f"FY{call_q[1] % 100:02d}"
    if re.search(r"\b(?:next|coming)\s+(?:year|financial\s+year|fiscal)\b", s):
        return f"FY{(call_q[1] + 1) % 100:02d}"
    if re.search(r"\b(?:last|previous|past)\s+(?:year|financial\s+year|fiscal)\b", s):
        return f"FY{(call_q[1] - 1) % 100:02d}"
    return "not stated"


def extract_basis(quote: str, turn_text: str = "", quote_pos: int = 0, question_text: str = "") -> str:
    """Rule 3: basis from the quote sentence, else a nearby section header (not a distant mention)."""
    has_s, has_c = STANDALONE_RE.search(quote), CONSOLIDATED_RE.search(quote)
    if has_s and has_c:
        return "standalone" if has_s.start() < has_c.start() else "consolidated"
    if has_s:
        return "standalone"
    if has_c:
        return "consolidated"
    if turn_text and quote:
        qpos = turn_text.find(quote)
        if qpos < 0:
            qpos = turn_text.lower().find(quote.lower())
        if qpos >= 0:
            lo = max(0, qpos - 220)
            window = turn_text[lo:qpos + len(quote) + 120]
            ws, wc = STANDALONE_RE.search(window), CONSOLIDATED_RE.search(window)
            if ws and not wc:
                return "standalone"
            if wc and not ws:
                return "consolidated"
    if question_text:
        if STANDALONE_RE.search(question_text):
            return "standalone"
        if CONSOLIDATED_RE.search(question_text):
            return "consolidated"
    return "not stated"


def _period_matches(text: str):
    out = []
    for rx in PERIOD_PATTERNS:
        for m in rx.finditer(text):
            s, e = m.start(), m.end()
            prefix = text[max(0, s - 40):s].lower()
            cmp_m = re.search(r"(?:compared\s+to|versus|vs\.?|against)", prefix)
            if cmp_m and re.search(r"\d", prefix[cmp_m.end():]):
                continue
            out.append((s, e, m.group(0)))
    out.sort(key=lambda x: (x[0], -(x[1] - x[0])))
    chosen, last_end = [], -1
    for s, e, g in out:
        if s < last_end:
            continue
        chosen.append((s, e, g))
        last_end = e
    return chosen


def extract_period(sentence: str, turn_text: str, quote_pos: int, question_text: str):
    ms = _period_matches(sentence or "")
    if ms:
        return norm_space(ms[0][2]).strip(" ,.;")
    ms = _period_matches(turn_text or "")
    if ms:
        best = min(ms, key=lambda x: abs(x[0] - quote_pos))
        return norm_space(best[2]).strip(" ,.;")
    ms = _period_matches(question_text or "")
    if ms:
        return norm_space(ms[0][2]).strip(" ,.;")
    return None


def extract_condition(sentence: str):
    if not sentence:
        return None
    m = re.search(r"(?i)\bsubject\s+to\s+([^.;,]{3,70})", sentence)
    if m:
        return norm_space(m.group(0))
    def discourse(clause):
        toks = clause.lower().split()
        return bool(toks) and toks[0] in ("you", "we", "i", "they", "one") and \
            (toks[0] == "you" or (len(toks) > 1 and toks[1] in ("look", "see", "talk", "consider", "take", "compare")))
    m = re.match(r"(?i)^\s*if\s+([^.;,]{3,70}?)(?:\s+and\s+|,\s*and\s+|,\s*|\s+then\s+|\s*$)", sentence)
    if m and not discourse(m.group(1)):
        return norm_space("if " + m.group(1))
    for m in re.finditer(r"(?i)(?:^|[\s,;])(if\s+([^.;,]{3,50}?)),\s", sentence):
        if discourse(m.group(2).strip()):
            continue
        return norm_space(m.group(1))
    return None


def derive_certainty(text: str):
    """Rule 5: modal word decides possible / expected / stated plan."""
    if not text:
        return None
    if POSSIBLE_RE.search(text):
        return "possible"
    if EXPECTED_RE.search(text):
        return "expected"
    if PLAN_RE.search(text):
        return "stated plan"
    return None


def _future_in_main_clause(text: str) -> bool:
    """True only when a future/hedged modal sits in a main clause, not a subordinate 'that/when/if' clause."""
    for s, e in sentence_spans(text or ""):
        sent = text[s:e]
        head = re.split(r"(?i)\b(?:that|which|who|when|while|if|because|so\s+that|whereas|although|though|once)\b",
                        sent, maxsplit=1)[0]
        if derive_certainty(head):
            return True
    return False


def _find_move(text: str):
    num = r"(?:(?:rs\.?|inr|us\$|\$)\s*)?(\d[\d,]*(?:\.\d+)?)"
    unit = r"(?:\s*(?:%|percent|per\s+cent|bps|basis\s+points?|crores?|cr|lakhs?|million|mn|billion|bn|trillion|tonnes?|tons?|units?|rakes?|outlets?))?"
    pats = (
        r"(?i)\b(?:moved|move|moves|increased|increases|rose|rises|grown|grew|growing|jumped|declined|fell|"
        r"dropped|changed|climbed|expanded|improved|recovered|up|down)\s+from\s+"
        r"(?:about|around|~|approximately|close\s+to)?\s*" + num + unit +
        r"(?:\s+[a-z][a-z\s,]{0,45}?)?\s+\bto\s+(?:about|around|~|approximately)?\s*" + num,
        r"(?i)" + num + unit + r"\s+(?:of\s+)?[a-z][a-z\s]{0,40}?\b(?:reached|moved|rose|increased|grown|grew|"
        r"went\s+up|gone\s+up|improved|up|down|declined|fell|dropped|expanded|climbed)\s+to\s+"
        r"(?:about|around|~|approximately)?\s*" + num,
        r"(?i)\b(?:reached|moved|rose|increased|grown|grew|went\s+up|gone\s+up|improved|climbed|up)\s+to\s+" +
        num + unit + r"\s+from\s+(?:about|around|~|approximately)?\s*" + num,
    )
    for i, pat in enumerate(pats):
        m = re.search(pat, text)
        if m:
            a, b = _to_dec(m.group(1)), _to_dec(m.group(2))
            if i == 2:
                a, b = b, a
            if a is not None and b is not None and a != b:
                return a, b
    return None


def extract_direction(sentence: str, figure_pos: int = None) -> str:
    """Rule 6: direction from sign words, closest to the figure when both kinds stand."""
    if not sentence:
        return "not stated"
    cands = []
    for rx, val in ((DOWN_RE, "down"), (UP_RE, "up")):
        for m in rx.finditer(sentence):
            cands.append((abs(m.start() - (figure_pos if figure_pos is not None else 0)), m.start(), val))
    if not cands:
        return "not stated"
    cands.sort()
    return cands[0][2]


def _unit_valid(unit) -> bool:
    toks = _tokens(str(unit or "").lower().replace("₹", "inr"))
    if not toks:
        return True
    for t in toks:
        if any(ch.isdigit() for ch in t) or t not in UNIT_WORDS:
            return False
    return True


def _scope_evidence(val: str, hay: str) -> bool:
    v = val.lower()
    if v == "economy":
        return bool(ECONOMY_RE.search(hay)) or _has_token("economy", hay.lower())
    if v == "industry":
        return bool(INDUSTRY_RE.search(hay)) or _has_token("industry", hay.lower())
    return _evidence_ok(val, hay, SCOPE_GENERIC)


def _named_scope_from_text(sentence: str):
    """Rule 2 catch: a sentence that names a segment, brand, plant, product, project or geography is not company."""
    if not sentence or EXPLICIT_WHOLE_RE.search(sentence):
        return None
    m = GEO_SCOPE_RE.search(sentence)
    if m:
        return norm_space(m.group(1))
    for m in ASSET_SCOPE_RE.finditer(sentence):
        head = m.group(1)
        if head.split()[0] not in SCOPE_STOP:
            return norm_space(m.group(0))
    m = COUNTRY_SCOPE_RE.search(sentence)
    if m and m.group(1) not in SCOPE_STOP:
        return norm_space(m.group(0))
    m = ADJ_GEO_RE.search(sentence)
    if m:
        return norm_space(m.group(0)).lower().replace("russian", "Russian").replace("indian", "Indian")
    m = re.search(r"\b(?:on|in|under)\s+([A-Z][A-Z0-9&]{2,7})\b", sentence)
    if m and m.group(1) not in FIN_ACRONYMS and not re.match(r"^(?:Q[1-4]|FY|H[12])", m.group(1)):
        return m.group(1)
    return None


def _prev_sentence_scope(turn_text: str, quote_pos: int):
    """An acronym introduced in the sentence just before ('SMA 10161 ...') names the scope of 'this 10161'."""
    ss = sentence_spans(turn_text or "")
    idx = next((i for i, (s, e) in enumerate(ss) if s <= quote_pos < e), None)
    if idx is None or idx == 0:
        return None
    for j in range(idx - 1, max(-1, idx - 3), -1):
        prev = turn_text[ss[j][0]:ss[j][1]]
        m = re.search(r"\b([A-Z]{2,6})\b\s*(?:\d[\d,]*(?:\.\d+)?|book|books|portfolio|segment|accounts?)\b", prev)
        if m and m.group(1) not in FIN_ACRONYMS:
            return m.group(1)
        m = re.search(r"(?i)\b(exports?|international|overseas|domestic|rural|urban)\b", prev)
        if m:
            return norm_space(m.group(1)).lower()
    return None


def _override_topic(topic: str, quote: str, question_text: str) -> str:
    q = quote or ""
    qq = q + " " + (question_text or "")
    growth_words = re.search(r"(?i)\b(grew|grow|growth|increase|increased|rise|rose|up|higher|lower|decline|"
                             r"declined|dip|fall|fell|drop|dropped|decrease|reduced|expand|improved)\b", q)
    if topic == "growth" and re.search(r"\d+(?:\.\d+)?\s*%", q) and not growth_words:
        return "other"
    no_orders = not re.search(r"(?i)order\s+(?:book|inflow|intake)|backlog", q)
    if topic == "orders":
        if re.search(r"(?i)\b(recoveries|recovery|nclt|write[-\s]?off|written\s+off)\b", q) and no_orders:
            return "balance_sheet"
        if re.search(r"(?i)\b(monetization|monetisation|asset\s+sale|disinvestment|dipam)\b", qq):
            return "other"
        if re.search(r"(?i)\b(launch|launches|launching)\b", q) and no_orders:
            return "new_business"
        if re.search(r"(?i)\b(contribution|export)\b", q) and no_orders:
            return "other"
    if topic in ("margin", "growth") and re.search(r"(?i)\b(stress|sma|npa|npl|ecl|moratorium|restructur\w*|"
                                                    r"asset\s+quality|credit\s+cost|write[-\s]?off|nclt)\b", q):
        if not re.search(r"(?i)\b(ebitda|margin|pat|profit|pricing|price|input\s+cost|grew|grow|growth|increase|"
                         r"rise|expand)\b", q):
            return "balance_sheet"
    if topic == "delivery" and re.search(r"(?i)\breach\b", q) and re.search(r"(?i)\b(increase|expand|grow|growth|higher)\b", q):
        return "growth"
    if topic == "governance" and re.search(r"(?i)\b(contract\s+agreement|franchise)\b", q) and not \
            re.search(r"(?i)\b(board|auditor|promoter|director|compliance|esop|related\s+party)\b", q):
        return "other"
    if topic == "balance_sheet" and re.search(r"(?i)\bgrowth\b", q) and not \
            re.search(r"(?i)\b(debt|cash|loan|borrow|receivable|inventory|provision|balance\s+sheet|fund)\b", q):
        return "growth"
    return topic


PROMPT = """You read one window of an Indian company's earnings conference call. Input lines are "[turn id|role|speaker] text". Roles: management, analyst, host, unknown.
Return ONLY a JSON array. Be exhaustive: one object for every distinct statement an investor looking 6-24 months ahead would want - every figure, guidance, target, plan, capex, capacity, order book, demand, margin, cost, cash/debt, competition, regulation, one-off, risk, and every analyst question. Do not skip a sentence that carries a number. Skip greetings, thanks, procedure, and remarks that only promise to check, come back later, or decline to comment.
Each object has exactly these fields:
- "t": turn id (integer) of the turn the quote is copied from.
- "kind": "fact" = has already happened, is true now, or is a current observed trend (including "we are seeing ..."); "expectation" = management's future forecast, plan, target, guidance or intention (any future statement with expect, will, shall, plan, intend, likely, may, might, could); "view" = an analyst's or other non-management opinion or claim (management statements are fact or expectation, never view); "question" = what an analyst asks.
- "certainty": for an expectation only, one of "possible" (may, might, maybe, could, possibly, hopefully), "expected" (should, expect, likely), "stated plan" (will, shall, going to, plan to, intend), "committed", "aspiration", "declined"; otherwise null.
- "topic": one of growth, margin, capex, orders, new_business, competition, balance_sheet, regulation, one_off, delivery, governance, other. growth is only for a change or guidance (not a static share, mix or contribution: use other). Use margin only for margins, profitability, pricing and input cost (not credit stress, SMA, NPA, NCLT recovery or return ratios: use balance_sheet or other); balance_sheet for loans, ECL, moratorium, asset quality, debt, cash and investments; orders only for order book, backlog and order inflow (not loan recovery, asset sale or project launches); capex for capex, plants, capacity and equipment; delivery for execution, volumes and deliveries (not dealership reach).
- "measure": the short measure named in the quote (for example revenue growth, EBITDA margin, capex, order intake, volume, effective tax rate), or "not stated". When the sentence says capacity, say capacity in the measure and never call it actual.
- "scope": only when the text speaks of the whole company write "company". Otherwise copy the exact named segment, brand, product, plant, country or geography (for example "After Dark", "respiratory", "India", "SU 30"); for a GDP, inflation, economy or macro statement write "economy"; for an industry, sector or peer statement write "industry"; if nothing is named write "not stated". Never use "company" as a default, and name every side of a comparison.
- "basis": "standalone", "consolidated", or "not stated"; take it from the sentence or surrounding lines, not from condition.
- "period": the printed time words from the quote's sentence, else the turn, else the answered question (for example "this quarter", "as of nine months ended, December", "from the fourth quarter onwards", "FY26", "Q2 FY26", "last year"), or "not stated". Never put a non-time word such as "exit" in period.
- "condition": any condition as said (for example "if it does not get delayed", "subject to approvals"), or "not stated".
- "low", "high": the figure(s) as numbers copied from the quote (low only for a single figure or a floor such as "35% plus"; low and high only for a true range such as "300 to 350 crores"). Never compute, convert or round a figure. For a move from X to Y put from_value X, to_value Y and null low/high. null if the statement has no figure.
- "from_value", "to_value": numbers for a move from something to something else, else null.
- "unit": a unit word as said (for example "crore", "pct", "bps", "million cases", "INR crore", "tonnes", "outlets", "rakes"), or null. Never put a product, aircraft or platform name such as "SU 30" in unit.
- "quote": copied EXACTLY, character for character, from that one turn: one complete sentence (or contiguous complete sentences) of at most 45 words that carries the statement, never a clipped half sentence. Do not paraphrase, join turns, correct spelling or change punctuation. When management answers only "Correct." or "Yes.", set t to the replying turn, quote that reply word exactly, set answers_turn to the analyst question, and take kind, certainty, scope, period, measure and figure from the claim stated in that question.
- "answers_turn": the integer turn id of the analyst question this answers, else null.
Rules:
- Never invent a number, name, period, scope or fact. Everything must stand in the quoted turn or, for a bare confirmation, the question it confirms.
- An analyst's words are never a fact or expectation of the company: use "question" for what they ask and "view" for their own claim or opinion.
- If a statement continues a question repeated at the top ("continuing question turn N"), answer with "answers_turn": N.
- Output only the JSON array, no prose."""


def check_rows(rows, turns: list[dict], call_date=None) -> list[dict]:
    """Script checks round 2: full-sentence quote, question context, scope/basis/period/certainty/sign by script,
    figure page, unit vocabulary, kind agrees with role."""
    by_id = {t["id"]: t for t in turns}
    call_q = _call_quarter(call_date)
    out = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        r = dict(row)
        reasons, notes = [], []
        t = by_id.get(_int(r.get("t")))
        if t is None:
            r.update(status="held", reasons=["turn_not_found"], page=None, turn=None, speaker=None, role=None,
                     figures=[])
            out.append(r)
            continue
        r["turn"] = t["id"]
        r["turn_page"] = t["page"]
        r["speaker"] = t["speaker"]
        r["role"] = t["role"]
        quote = norm_space(r.get("quote") or "")
        turn_text = norm_space(t.get("text") or "")
        kind = str(r.get("kind") or "").strip().lower()
        ans = _int(r.get("answers_turn"))
        qturn = by_id.get(ans) if ans is not None else None
        if ans is not None:
            if qturn is None or qturn["role"] != "analyst" or ans >= t["id"] or kind == "question":
                # The optional link is cleared (and re-inferred for a management answer); the row itself still stands.
                notes.append("answers_turn_invalid")
                r["answers_turn"] = None
                qturn = None
            else:
                r["answers_turn"] = ans
        else:
            r["answers_turn"] = None
        quote_turn = t
        answer_text = None
        force_kind = False
        if quote and AFFIRM_RE.match(quote):
            # Rule 1: "Correct." / "Yes" alone is no quote: the row holds the question's claim.
            answer_text = quote
            if qturn is None:
                reasons.append("bare_affirmation_no_question")
            else:
                quote = _question_claim(norm_space(qturn["text"]))
                quote_turn = qturn
                force_kind = True
        else:
            if quote and quote not in turn_text and re.search(r"\.\.\.|…", quote):
                # An ellipsis-joined quote: keep the longest verbatim piece, then expand it to its sentence(s).
                parts = [p.strip(" ,;") for p in re.split(r"\.\.\.|…", quote) if p.strip(" ,;")]
                exact = [p for p in parts if p in turn_text]
                if not exact:
                    exact = [p for p in parts if p.lower() in turn_text.lower()]
                if exact:
                    quote = max(exact, key=len)
            if quote and quote not in turn_text:
                pos = turn_text.lower().find(quote.lower())
                if pos >= 0:
                    quote = turn_text[pos:pos + len(quote)]
            if quote and quote in turn_text:
                quote = expand_quote(turn_text, quote)
        r["quote"] = quote
        if not quote:
            reasons.append("quote_empty")
        elif len(quote.split()) > MAX_QUOTE_WORDS:
            reasons.append("quote_too_long")
        elif quote not in norm_space(quote_turn.get("text") or ""):
            reasons.append("quote_not_in_turn")
        r["figures"] = extract_figures(quote) if quote else []
        role = t["role"]
        derived_cert = derive_certainty(quote)
        if force_kind and role == "management":
            kind = "expectation" if derived_cert else "fact"
        elif role == "management" and kind == "fact" and _future_in_main_clause(quote):
            # A fact with a future/hedged modal in its main clause is not served as a sure fact.
            reasons.append("fact_future_tense")
        elif role == "management" and kind == "expectation" and not derived_cert and DONE_START_RE.match(quote):
            # "done = fact": a claim that opens with a completed action is a fact.
            kind = "fact"
        r["kind"] = kind
        if kind not in KINDS:
            reasons.append("kind_invalid")
        if role == "host":
            reasons.append("role_host")
        elif role == "unknown":
            reasons.append("role_unknown")
        elif role == "analyst" and kind in ("fact", "expectation"):
            reasons.append("analyst_kind")
        elif role == "management" and kind == "question":
            reasons.append("management_question")
        elif role == "management" and kind == "view":
            reasons.append("management_view")
        if kind in ("fact", "expectation") and NOT_STATEMENT_RE.search(quote):
            reasons.append("not_a_statement")
        cert = r.get("certainty")
        cert = None if cert in ("", None, "null", "none") else str(cert).strip().lower()
        if kind == "expectation":
            if derived_cert:
                cert = derived_cert
            elif cert not in CERTAINTIES:
                reasons.append("certainty_missing")
                cert = None
        else:
            cert = None
        r["certainty"] = cert
        topic = str(r.get("topic") or "").strip().lower()
        if topic in TOPICS:
            topic = _override_topic(topic, quote, norm_space(qturn["text"]) if qturn else "")
        r["topic"] = topic
        if topic not in TOPICS:
            reasons.append("topic_invalid")
        # Figure fields (rules 6: moves are from/to, not low/high ranges).
        qnums = quote_numbers(quote) if quote else set()
        low = _to_dec(r.get("low"))
        high = _to_dec(r.get("high"))
        from_v = _to_dec(r.get("from_value"))
        to_v = _to_dec(r.get("to_value"))
        move = _find_move(quote) if quote else None
        if move and move[0] is not None and move[1] is not None and \
                _dec(move[0]) in qnums and _dec(move[1]) in qnums:
            from_v, to_v = move
            low, high = None, None
        for name, v in (("low", low), ("high", high), ("from_value", from_v), ("to_value", to_v)):
            if v is not None and _dec(v) not in qnums:
                reasons.append(f"{name}_not_in_quote")
        if low is not None and high is not None and low > high:
            reasons.append("low_gt_high")
        def _jnum(d):
            if d is None:
                return None
            return int(d) if d == d.to_integral_value() else float(d)
        r["low"], r["high"] = _jnum(low), _jnum(high)
        r["from_value"], r["to_value"] = _jnum(from_v), _jnum(to_v)
        unit = r.get("unit")
        unit = None if unit in ("", None, "null", "none", "not stated") else unit
        invalid_unit = None
        if unit and quote:
            u = norm_space(str(unit)).lower()
            if not _unit_valid(unit):
                invalid_unit = norm_space(str(unit))
                unit = None
            qlow = quote.lower()
            checks = {"pct": ("%", "percent", "per cent"), "percent": ("%", "percent", "per cent"),
                      "percentage": ("%", "percent", "per cent"), "bps": ("bps", "basis point"),
                      "bp": ("bps", "basis point"), "basis points": ("bps", "basis point"),
                      "cr": ("crore", "cr"), "crore": ("crore", "cr"), "crores": ("crore", "cr"),
                      "inr": ("inr", "rs", "rupee"), "rs": ("inr", "rs", "rupee"),
                      "usd": ("usd", "$", "us$"), "million": ("million", "mn"), "mn": ("million", "mn"),
                      "billion": ("billion", "bn"), "bn": ("billion", "bn"), "x": ("x", "times", "fold"),
                      "times": ("x", "times", "fold")}
            ok = True
            for tok in _tokens(u):
                ok = ok and (any(c in qlow for c in checks[tok]) if tok in checks else _has_token(tok, qlow))
            if ok is False and unit is not None:
                # A unit word that does not stand in the quote is dropped, not served.
                notes.append("unit_dropped_not_in_text")
                unit = None
        r["unit"] = unit
        # Infer the question for a management answer when the model omitted answers_turn.
        if qturn is None and role == "management" and kind in ("fact", "expectation"):
            best = None
            for x in turns:
                if x["id"] >= t["id"]:
                    break
                if x["role"] == "analyst":
                    best = x
            if best is not None:
                qturn = best
                r["answers_turn"] = best["id"]
        r["question"] = norm_space(qturn["text"]) if qturn else (quote if kind == "question" else None)
        if answer_text is not None:
            r["answer_text"] = answer_text
        else:
            r.pop("answer_text", None)
        r["quote_turn"] = quote_turn["id"]
        quote_pos_t = max(0, quote_turn.get("text", "").find(quote))
        qtext = norm_space(qturn["text"]) if qturn else ""
        turn_norm = norm_space(quote_turn.get("text") or "")
        if quote_pos_t == 0 and quote not in quote_turn.get("text", ""):
            quote_pos_t = max(0, quote_turn.get("text", "").lower().find(quote.lower()))
        hay = quote + " " + turn_norm + (" " + qtext if qtext else "")
        # Rule 2: scope never defaults to company.
        scope = r.get("scope")
        scope = "not stated" if scope in ("", None, "null", "none") else norm_space(str(scope))
        sl = scope.lower()
        if sl == "company":
            if not WHOLE_COMPANY_RE.search(hay):
                notes.append("company_not_evidenced")
                scope = "not stated"
        elif sl in ("economy", "industry"):
            scope = sl
            if not _scope_evidence(scope, hay):
                notes.append("scope_not_in_text")
                scope = "not stated"
        elif sl == "not stated":
            scope = "not stated"
        elif not _scope_evidence(scope, hay):
            notes.append("scope_not_in_text")
            scope = "not stated"
        claim_text = quote + (" " + qtext if qtext else "")
        if scope in ("not stated", "company") and ECONOMY_RE.search(claim_text):
            scope = "economy"
        elif scope in ("not stated", "company"):
            named = _named_scope_from_text(quote) or _prev_sentence_scope(turn_norm, quote_pos_t)
            if named and named.lower() not in ("company", "not stated"):
                scope = named
                notes.append("scope_from_text")
        r["scope"] = scope
        if invalid_unit:
            # A platform mislabeled as a unit (e.g. "SU 30") is dropped from unit when it is the scope; else held.
            if scope.lower() == invalid_unit.lower() or invalid_unit.lower() in scope.lower():
                notes.append("unit_dropped_as_scope")
            else:
                reasons.append("unit_invalid")
        # Rule 3: basis.
        basis = r.get("basis")
        basis = "not stated" if basis in ("", None, "null", "none") else norm_space(str(basis)).lower()
        basis = basis.replace("stand-alone", "standalone").replace("stand alone", "standalone")
        derived_basis = extract_basis(quote, turn_norm, quote_pos_t, qtext)
        if derived_basis != "not stated":
            basis = derived_basis
        else:
            if basis in ("standalone", "consolidated"):
                notes.append("basis_not_in_text")
            basis = "not stated"
        r["basis"] = basis
        # Rule 4: period from sentence -> turn -> question; printed words kept; script fills when missing.
        model_p = r.get("period")
        model_p = "not stated" if model_p in ("", None, "null", "none") else norm_space(str(model_p))
        if model_p.lower() != "not stated":
            if not _period_ok(model_p):
                notes.append("period_invalid")
                model_p = None
            elif not _evidence_ok(model_p, hay):
                notes.append("period_not_in_text")
                model_p = None
        else:
            model_p = None
        sp = extract_period(quote, turn_norm, quote_pos_t, qtext)
        period = model_p or sp or "not stated"
        r["period"] = period
        r["period_resolved"] = resolve_period(period, call_q)
        # Condition: model label if evidenced; script fills a clear if/subject-to clause when absent.
        cond = r.get("condition")
        cond = "not stated" if cond in ("", None, "null", "none") else norm_space(str(cond))
        if cond.lower() == "not stated":
            got_cond = extract_condition(quote)
            if got_cond and _evidence_ok(got_cond, hay):
                cond = got_cond
        elif not _evidence_ok(cond, hay):
            notes.append("condition_not_in_text")
            cond = "not stated"
        r["condition"] = cond
        # Rule 6: direction, capacity.
        fig_pos = None
        if quote:
            m_fig = re.search(r"\d[\d,]*(?:\.\d+)?", quote)
            if m_fig:
                fig_pos = m_fig.start()
        direction = extract_direction(quote, fig_pos)
        if from_v is not None and to_v is not None:
            direction = "up" if to_v > from_v else ("down" if to_v < from_v else "not stated")
        r["direction"] = direction
        has_fig = any(v is not None for v in (low, high, from_v, to_v))
        r["quantity_type"] = ("capacity" if CAPACITY_RE.search(quote) else "actual") if has_fig else "not stated"
        # Rule 7: page where the quote's figure stands.
        r["page"] = quote_page(quote_turn, quote, low, high)
        r["notes"] = sorted(set(notes))
        measure = r.get("measure")
        r["measure"] = "not stated" if measure in ("", None, "null", "none") else norm_space(str(measure))
        r["reasons"] = sorted(set(reasons))
        r["status"] = "passed" if not r["reasons"] else "held"
        out.append(r)
    return out
def _int(v):
    try:
        return None if isinstance(v, bool) or v is None else (int(v) if isinstance(v, (int, float)) else int(str(v).strip()))
    except (ValueError, TypeError):
        return None
