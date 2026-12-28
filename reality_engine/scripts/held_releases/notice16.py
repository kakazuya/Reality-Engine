"""Round 14: serve the whole notice; rows are only search keys (key, not a fact)."""; import argparse, datetime, json, os, re, sys, time; from collections import Counter, defaultdict; HERE = os.path.dirname(os.path.abspath(__file__)); ROUND10 = os.path.abspath(os.path.join(HERE, '..', 'round10')); ROUND11 = os.path.abspath(os.path.join(HERE, '..', 'round11')); ROUND6 = os.path.abspath(os.path.join(HERE, '..', 'round6')); ROUND4 = os.path.abspath(os.path.join(HERE, '..', 'round4')); VENDOR = os.path.join(ROUND6, 'vendor'); PY313_SITE = 'C:\\RE\\subq-night-20261221\\.venv\\Lib\\site-packages'
for _p in (PY313_SITE, VENDOR, ROUND10, ROUND4):
    if _p not in sys.path and os.path.isdir(_p): sys.path.insert(0, _p)
SNAP_DEFAULT = os.path.join(ROUND10, 'snapshot_docs.jsonl'); OCR_CACHE = os.path.join(HERE, 'ocr_cache'); R11_OCR = os.path.join(ROUND11, 'ocr_cache'); R10_OCR = os.path.join(ROUND10, 'ocr_cache'); PDF_DIR = os.path.join(ROUND10, 'pdfs_pages'); SHORT_TEXT_LIMIT, MAX_PAGES, DPI = (80, 30, 150); IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
COMMON_WORDS = set('the of and to in a is that for on with as by at from this be are was were\nhas have had it its not or an will would shall should may might can could been being which who whom\nwe our us you your they their he she his her them company limited ltd director directors board\nsecretary officer chief financial executive independent non additional managing whole time\nshareholders members meeting held dated date dear sir madam pursuant regulation regulations sebi\nlodr listing disclosure requirements act 2013 further hereby inform information please take record\nrecords kind regards thank thanking yours faithfully sincerely for under circular mumbai india\nregistered office website email tel fax cin scrip code subject reference ref resignation resigned\nappointment appointed auditor auditors statutory cease ceased cessation retirement retire\nsuperannuation effective effect w e f close business hours end day immediate'.split())
PAGE_RE = re.compile('(?m)^=== p(\\d+)[ \\t]*\\r?\\n?'); CTRL_RE = re.compile('[\\x00-\\x08\\x0b\\x0c\\x0e-\\x1f]'); DATE_RE = re.compile('(?i)\\b(?:\\d{1,2}(?:st|nd|rd|th)?[\\s./-]+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*[\\s.,\\-/]+\\d{2,4}|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*[\\s.]+\\d{1,2}(?:st|nd|rd|th)?,?[\\s]+\\d{4}|\\d{1,2}[./-]\\d{1,2}[./-]\\d{2,4})\\b')
TITLE_RE = re.compile("(?<![A-Za-z])((?:Mr|Mrs|Ms|Dr|Shri|Shrimati|Smt|Sri|Tmt|Thiru|Selvi|Miss|Kum)\\.?)(?:[ \\t\\r\\n\\u00a0'\\u2019]+|,\\s*|(?=(?-i:[A-Z])))", re.I); FIRM_RE = re.compile('(?<![A-Za-z])M\\s*/\\s*s\\.?(?=[ \\t\\r\\n\\u00a0])', re.I); TOKEN_RE = re.compile("(?:[A-Z]\\.){1,4}[A-Z][A-Za-z\\u2019'\\-]+\\.?|[A-Z][A-Za-z\\u2019'\\-]+\\.?|[A-Z]\\.|[A-Z](?=[\\s,;:()\\n]|$)")
STOP_WORDS = set("director directors chairman chairperson managing executive non-executive independent\nadditional whole time wholetime chief financial officer company secretary compliance auditor auditors\nstatutory statutary internal secretarial cost partner proprietor manager management board limited ltd pvt private\nllp co and of the from as has have had will would shall should w.e.f effective dated resignation appoint\nappointed appointment cessation retired retirement superannuation member membership din pan address email\nson wife husband daughter father mother brother sister relation relative in to for at on by with pursuant\nfurther this that who was is are been being vide letter reference ref subject sub dear sir madam\nceases ceased resigned stepping step down steps steps tendered tender tendering noted note taking taken\napproved approve acceptance accepted received receive receiving registered office corporate shares share\nstock exchange national sebi listing regulations regulation act kolkata mumbai delhi india din:- karta\ncompany's its his her their our we they he she you your am also not no other material reasons reason\nduring which whose who whom detailed detail after before upon consequent accordingly therefore\nhereby herein mentioned aforesaid above below thereto whereas having mentioned named titled\nchange designation designated charge additional whole-time none-exective nonexective mr mrs ms dr shri\nsmt sri tmt thiru selvi kum shrimati details name date sr no nos page profile brief category relationship\ndisclosure place thanking yours sincerely faithfully herewith annexure annexures signature sd enclose enclosed\nenclosing copy copies request requested kind regard regards assure assurances comply compliance satisfaction\nsubmitted submitting submit certified certify true correct extracted extract".split())
ROLE_UNIT = '(?:company\\s+secretary\\s*(?:&|and)\\s*(?:chief\\s+)?compliance\\s+officer(?:\\s*\\(kmp\\))?|company\\s+secretary\\s*(?:&|and)\\s*compliance\\s+officer|chief\\s+financial\\s+officer(?:\\s*(?:&|and)\\s*kmp)?|chief\\s+executive\\s+officer(?:\\s*(?:&|and)\\s*(?:director|managing\\s+director))?|chief\\s+compliance\\s+officer|chief\\s+operating\\s+officer|compliance\\s+officer|key\\s+managerial\\s+personnel(?:s)?|company\\s+secretary|additional\\s+non[-\\s]*executive,?\\s+non[-\\s]*independent\\s+director|additional\\s+non[-\\s]*executive,?\\s+independent\\s+director|non[-\\s]*executive,?\\s+non[-\\s]*independent\\s+director|non[-\\s]*executive,?\\s+independent\\s+director|independent\\s+director|whole[\\s-]*time\\s+director|wholetime\\s+director|managing\\s+director|joint\\s+managing\\s+director|deputy\\s+managing\\s+director|executive\\s+director|additional\\s+director|nominee\\s+director|government\\s+nominee\\s+director|non[-\\s]*executive\\s+director|director(?:\\s*[-–]\\s*finance(?:\\s*\\(additional\\s+charge\\))?)?|statutory\\s+auditors?|secretarial\\s+auditor|[il1]nternal\\s+auditors?|cost\\s+auditor|scrutinizer|md\\s*(?:&|and)\\s*ceo|md\\s*(?:&|and)\\s*chief\\s+executive\\s+officer|cfo(?:\\s*(?:&|and)\\s*kmp)?|ceo|coo|kmp|chairman|chairperson|vice\\s+chairman|general\\s+manager(?:\\s*\\([^)]{1,30}\\))?|key\\s+managerial\\s+person|president(?:\\s*[-–]\\s*[^,.;]{1,35})?|chief\\s+quality\\s+officer|chief\\s+human\\s+resource\\s+officer|general\\s+counsel|senior\\s+management\\s+personnel)'
ROLE_RE = re.compile('(?i)\\b(?:addl\\.?|additional|deputy|joint|senior|general|assistant|practicing|company|chief|executive|non[-\\s]*executive|independent|whole[\\s-]*time|wholetime|managing|statutory|secretarial|internal|cost|government|nominee|designate|director|[il1]nternal|,|\\s|&|-){0,30}?(?:' + ROLE_UNIT + ')s?\\b')
MOVE_RE = re.compile('(?i)\\b(?:resign\\w*|appoint\\w*|re[\\s\\-_]*appoint\\w*|cessation|ceased|ceases|cease|reliev\\w*|retir\\w*|superannuat\\w*|tenure|re[\\s\\-_]*designat\\w*|demis\\w*|vacat\\w*|remov\\w*|stepp?ing\\s+down|stepped\\s+down|step\\s+down|change[ds]?\\s+(?:in\\s+)?(?:the\\s+)?(?:designation|role|position)|designation\\s+(?:of\\s+[^.;]{0,90}\\s+)?(?:has\\s+been\\s+|have\\s+been\\s+)?changed|completion\\s+of(?:\\s+\\w+){0,4}\\s+term|end(?:s|ed)?\\s+of\\s+(?:the\\s+)?(?:term|tenure)|tenure(?:\\s+\\w+){0,5}\\s+(?:ended|completed)|terminat\\w*|relinquish\\w*|designated|discontinu\\w*)\\b')
CUES = [('re-appointment', re.compile('(?i)\\bre[\\s\\-_]*appoint(?:ed|ment|ing|s)?(?![A-Za-z])')), ('leaving', re.compile('(?i)\\b(?:resign\\w*|ceas(?:e|ed|es|ing)|cessation|reliev\\w*|retir\\w*|superannuat\\w*|stepp?(?:ing)?\\s+down|stepped\\s+down|step\\s+down|vacat\\w*|demis\\w*|demit\\w*|rescind\\w*|expir(?:y|ed|es|ation)|completion\\s+of(?:\\s+\\w+){0,5}\\s+term|tenure(?:\\s+\\w+){0,5}\\s+(?:ended|completed|end)|end(?:s|ed)?\\s+of\\s+(?:the\\s+)?(?:term|tenure)|relinquish\\w*|remov(?:e|ed|al|ing)|terminat\\w*|exit(?:ed)?|discontinu\\w*)\\b')), ('joining', re.compile('(?i)\\b(?:appoint(?:ed|s|ment|ing)?|induct\\w*|join(?:ed|s|ing)?|assum(?:e|ed|es|ing)\\s+(?:the\\s+)?(?:office|charge|role)|co-?opted|elected|taken?\\s+over|nominat\\w*|designated)\\b')), ('change of role', re.compile('(?i)\\b(?:change[ds]?\\s+(?:in\\s+)?(?:the\\s+)?(?:designation|role|position)|designation\\b.{0,110}?\\bchanged\\b|re[\\s\\-_]*designat\\w*|change\\s+in\\s+(?:designation|role)|step\\s+down\\s+as\\s+an?\\s+executive)\\b'))]
REG_RE = re.compile('(?i)(?:firm\\s*(?:registration|reg\\.?)\\s*(?:no\\.?|number)?|frn\\.?|registration\\s*(?:no\\.?|number)|reg\\.?\\s*no\\.?|peer\\s*review\\s*cert(?:ificate)?\\s*(?:no\\.?)?)\\s*[:\\-–.]?\\s*((?:\\d{6}[A-Z](?:/[A-Z0-9]+)?)|(?:[A-Z]\\s?\\d{5})|(?:\\d{5}[A-Z]))')
FOREIGN_FIN_RE = re.compile("(?i)independent\\s+auditor'?s?\\s+report|balance\\s+sheet|statement\\s+of\\s+profit|statement\\s+of\\s+financial\\s+results|financial\\s+results|cash\\s+flow\\s+statement"); FOREIGN_POLICY_RE = re.compile('(?i)code\\s+of\\s+conduct|whistle\\s+blower\\s+policy|policy\\s+on\\s+')
def now_iso():
    return datetime.datetime.now(IST).isoformat(timespec='seconds')
def norm_ws(s):
    return re.sub('\\s+', ' ', str(s or '')).strip()
def norm_name(s):
    s = norm_ws(s).lower(); s = re.sub('^m\\s*/\\s*s\\.?\\s*', 'm/s ', s); return re.sub('\\s+', ' ', re.sub('[^a-z0-9& ]+', '', s)).strip()
def norm_role(s):
    s = re.sub('\\bauditors\\b', 'auditor', norm_ws(s).lower()); s = re.sub('\\bpersons\\b', 'person', re.sub('[^a-z0-9]+', ' ', s)); return re.sub('\\s+', ' ', s).strip()
def parse_marked(text):
    ms = list(PAGE_RE.finditer(text))
    if not ms: return None
    return [text[m.end():ms[i + 1].start() if i + 1 < len(ms) else len(text)].rstrip('\n') for i, m in enumerate(ms)]
def _common_ratio(body):
    words = re.findall('[A-Za-z]{3,}', body)
    if len(words) < 15: return 1.0
    return sum((1 for w in words if w.lower() in COMMON_WORDS)) / len(words)
def looks_bad(text):
    body = PAGE_RE.sub('', str(text or '')).strip()
    if len(body) < SHORT_TEXT_LIMIT: return True
    ctrl, ratio = (len(CTRL_RE.findall(body)), _common_ratio(body)); chars = [c for c in body if not c.isspace()]
    if not chars or sum((1 for c in chars if c.isalpha())) < 0.5 * len(chars): return True
    return ctrl > max(3, 0.02 * len(body)) and ratio < 0.18 or ratio < 0.07
def decode_shifted(text):
    ctrl = sum((1 for c in text if c not in '\n\r\t' and 3 <= ord(c) <= 31))
    if ctrl < 3 and _common_ratio(text) >= 0.07: return text
    out = []
    for ch in text:
        o = ord(ch); out.append(ch if ch in '\n\r\t' else chr(o + 29) if 3 <= o <= 94 else ' ' if o < 32 else ch)
    dec = ''.join(out); return dec if _common_ratio(dec) > max(0.18, _common_ratio(text) * 2) else text
def find_pdf(did):
    if did and os.path.isdir(PDF_DIR):
        for fn in os.listdir(PDF_DIR):
            if fn.startswith(did + '_') and fn.lower().endswith('.pdf'): return os.path.join(PDF_DIR, fn)
    return None
class OcrRunner:
    def __init__(self):
        self._engine = None
    def engine(self):
        if self._engine is None:
            from rapidocr import RapidOCR
            try:
                self._engine = RapidOCR(params={'Global.log_level': 'ERROR', 'EngineConfig.onnxruntime.intra_op_num_threads': 2, 'EngineConfig.onnxruntime.inter_op_num_threads': 1})
            except Exception:
                self._engine = RapidOCR(params={'Global.log_level': 'ERROR'})
        return self._engine
    def ocr_page(self, page):
        import numpy as np, fitz; pix = page.get_pixmap(dpi=DPI, colorspace=fitz.csRGB, alpha=False); arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3); res = self.engine()(arr[:, :, ::-1].copy()); return '\n'.join((str(x) for x in getattr(res, 'txts', None) or [] if str(x).strip()))
_RUNNER = None
def get_runner():
    global _RUNNER
    if _RUNNER is None: _RUNNER = OcrRunner()
    return _RUNNER
def _cache_pages(path):
    try:
        with open(path, encoding='utf-8') as f:
            j = json.load(f)
        if j.get('status') != 'read': return None
        pt = j.get('page_texts') or {}
        if pt: pages = [str(pt[k]) for k in sorted(pt, key=lambda x: int(x))]
        else:
            ct = str(j.get('ocr_text') or '')
            if not ct.strip(): return None
            pages = [ct]
        if len('\n'.join(pages).strip()) < SHORT_TEXT_LIMIT: return None
        src = j.get('page_sources') or {}; ocr_used = any((str(v) == 'ocr' for v in src.values())) or (not src and float(j.get('ocr_seconds') or 0) > 0); return (pages, 'OCR' if ocr_used else 'text', j)
    except Exception:
        return None
def load_pages(doc, txt_dir=None):
    """Return (pages, state, info); state in text / OCR / not read."""; did = str(doc.get('doc_id') or '')
    if txt_dir:
        p = os.path.join(txt_dir, did + '.txt')
        if os.path.exists(p):
            with open(p, encoding='utf-8') as f:
                pages = parse_marked(f.read())
            if pages is not None:
                text = '\n'.join(pages)
                if looks_bad(text): return ([], 'not read', {'reason': 'unreadable_page_text'})
                words = re.findall('[A-Za-z]{3,}', text); odd = sum((1 for t in words if t.lower() not in COMMON_WORDS)); return (pages, 'OCR' if odd > 0.72 * max(1, len(words)) else 'text', {'source': 'page_text', 'txt': p})
    for cache_dir in (OCR_CACHE, R11_OCR):
        p = os.path.join(cache_dir, did + '.json')
        if os.path.exists(p):
            got = _cache_pages(p)
            if got:
                pages, state, j = got
                if looks_bad('\n'.join(pages)): return ([], 'not read', {'reason': 'unreadable_ocr_text'})
                return (pages, state, {'source': 'ocr_cache', 'cache': p, 'page_sources': j.get('page_sources') or {}})
    pdf = find_pdf(did); info = {}
    if pdf:
        try:
            import fitz; pdoc = fitz.open(pdf); total = min(pdoc.page_count, MAX_PAGES); pages, sources, secs, any_ocr = ([], [], {}, False)
            for i in range(total):
                page = pdoc.load_page(i); layer = page.get_text('text') or ''
                if len(layer.strip()) >= SHORT_TEXT_LIMIT:
                    pages.append(layer); sources.append('text_layer'); secs[str(i)] = 0.0
                else:
                    t0 = time.perf_counter(); txt = get_runner().ocr_page(page); secs[str(i)] = round(time.perf_counter() - t0, 3); pages.append(txt if len(txt.strip()) >= len(layer.strip()) else layer); sources.append('ocr'); any_ocr = True
            pdoc.close(); combined = '\n'.join(pages).strip()
            if len(combined) >= SHORT_TEXT_LIMIT:
                rec = {'doc_id': did, 'status': 'read', 'mode': 'per_page_supplement', 'ocr_text': combined, 'page_texts': {str(i): p for i, p in enumerate(pages)}, 'page_sources': {str(i): s for i, s in enumerate(sources)}, 'pages_total': total, 'ocr_chars': len(combined), 'ocr_seconds': round(sum(secs.values()), 3), 'engine': 'RapidOCR CPU', 'finished_at': now_iso()}
                try:
                    os.makedirs(OCR_CACHE, exist_ok=True); tmp = os.path.join(OCR_CACHE, did + '.json.tmp')
                    with open(tmp, 'w', encoding='utf-8') as f:
                        json.dump(rec, f, ensure_ascii=False)
                    os.replace(tmp, os.path.join(OCR_CACHE, did + '.json'))
                except Exception:
                    pass
                if looks_bad('\n'.join(pages)): return ([], 'not read', {'reason': 'unreadable_pdf_text'})
                return (pages, 'OCR' if any_ocr else 'text', {'source': 'pdf', 'pdf': pdf, 'mode': 'per_page_supplement', 'page_sources': rec['page_sources']})
        except Exception as ex:
            info = {'pdf_error': repr(ex)[:160]}
    stored = str(doc.get('text') or '')
    if len(stored.strip()) >= SHORT_TEXT_LIMIT and (not looks_bad(stored)): return (stored.split('\x0c') if '\x0c' in stored else [stored], 'text', {'source': 'stored'})
    p = os.path.join(R10_OCR, did + '.json')
    if os.path.exists(p):
        got = _cache_pages(p)
        if got:
            pages, _state, j = got
            if not looks_bad('\n'.join(pages)): return (pages, 'OCR', {'source': 'round10_cache', 'cache': p})
    if len(stored.strip()) >= SHORT_TEXT_LIMIT:
        dpages = [decode_shifted(x) for x in (stored.split('\x0c') if '\x0c' in stored else [stored])]; dtext = '\n'.join(dpages)
        if dtext != stored and (not looks_bad(dtext)): return (dpages, 'text', {'source': 'decoded_font_text'})
        info['reason'] = 'unreadable_text'; return ([], 'not read', info)
    info['reason'] = 'no_text_not_cached'; return ([], 'not read', info)
ABBREV = set('m/s ms mr mrs dr shri smt sri tmt thiru selvi kum co ltd limited no nos w.e.f i.e e.g\nviz reg ref sub subject rs st pvt inc llp din pan fy dated page p l l.l.p shri. smt. shrimati'.split())
def split_chunks(text):
    cuts = [0]
    for m in re.finditer('\\n[ \\t]*\\n[ \\t\\n]*|=== p\\d+[ \\t]*\\n|;[ \\t]*\\n?|(?m:^[ \\t]*(?=\\d{1,2}[).][ \\t]+|[a-z]\\)[ \\t]+))', text):
        cuts.append(m.end())
    for m in re.finditer('[.!?](\\s+)(?=[A-Z0-9(\\"\'])', text):
        pre = text[max(0, m.start() - 25):m.start() + 1]; wm = re.search('([A-Za-z][A-Za-z./]*)[.!?]$', pre)
        if wm:
            w = wm.group(1).lower().strip('.')
            if len(w) <= 1 or w in ABBREV or '.' in w or ('/' in w): continue
        cuts.append(m.end())
    cuts = sorted(set((c for c in cuts + [len(text)] if 0 <= c <= len(text)))); return [(cuts[i], cuts[i + 1]) for i in range(len(cuts) - 1)]
def page_of(text, pos):
    m = None
    for mm in PAGE_RE.finditer(text):
        if mm.start() <= pos: m = mm
        else: break
    return int(m.group(1)) if m else 1
def read_person_name(text, pos, max_tokens=7):
    toks, start, end, i = ([], None, None, pos)
    while len(toks) < max_tokens:
        m = re.match('[\\s\\u00a0]+', text[i:])
        if m: i += m.end()
        tm = TOKEN_RE.match(text, i)
        if not tm: break
        tok, j = (tm.group(0), tm.end()); possessive = len(tok) > 2 and tok.endswith(('’s', "'s"))
        if possessive: tok, j = (tok[:-2], j - 2)
        core = tok.strip('.-'); low = core.lower()
        if low in STOP_WORDS or not core: break
        prev_ws = text[end if end is not None else pos:i]
        if toks and tok.isupper() and (2 <= len(core) <= 4) and ('\n' in prev_ws) and (not toks[-1].isupper()): break
        if start is None: start = i
        end = j; toks.append(tok); i = j
        if possessive: break
        nm = re.match('[ \\t\\r\\n\\u00a0]+([a-z]{2,})', text[i:])
        if nm and (nm.group(1) in STOP_WORDS or len(nm.group(1)) > 6 or (not toks)): nm = None
        if nm and (not re.match('[\\s,;:.)\\]\\-]*[A-Z]', text[i + nm.end():])): nm = None
        if nm:
            i += nm.start(1); tm2 = re.match('[a-z]{2,}', text[i:])
            if end is None: start = i
            end = i + tm2.end(); toks.append(tm2.group(0)); i = end
    if start is None or end is None: return None
    span = text[start:end]; letters = len(re.findall('[A-Za-z]', span))
    if letters < 4: return {'span': '', 'start': None, 'end': None, 'letters': letters, 'tokens': toks}
    return {'span': span, 'start': start, 'end': end, 'letters': letters, 'tokens': toks}
def read_firm_name(text, mstart, mend):
    i, tokens, start, end = (mend, [], mstart, mend)
    while len(tokens) < 12:
        ws = re.match('[ \\t\\r\\n\\u00a0]+', text[i:])
        if ws: i += ws.end()
        if i >= len(text) or text[i] in ',;()[]\n': break
        tm = re.match('(?:[A-Z]\\.|[A-Za-z][A-Za-z0-9&.\\-]*\\.?|&)', text[i:])
        if not tm: break
        tok = tm.group(0); low = tok.rstrip('.').lower()
        if not (tok == '&' or low in ('and', 'of', 'co', 'llp', 'associates', 'company', 'chartered', 'accountants', 'secretaries', 'practicing', 'llp.') or tok[0].isupper() or tok.isupper()): break
        if low in ('ltd', 'limited', 'private', 'pvt', 'inc', 'bank'): return None
        if low in ('registration', 'number', 'membership', 'address', 'email', 'website', 'phone', 'date'): break
        end = i + len(tok); tokens.append(tok); i = end
    return None if not tokens else {'span': text[start:end], 'start': start, 'end': end}
def name_is_unsure(span, kind='person'):
    if not span: return False
    if re.search('[0-9\\x00-\\x08\\x0b\\x0c\\x0e-\\x1f]', span): return True
    toks = re.findall('[A-Za-z]+', span)
    for t in toks:
        tl = t.lower()
        if len(t) >= 3 and (not re.search('[aeiouy]', tl)) or re.search('[bcdfghjklmnpqrstvwxz]l[bcdfghjklmnpqrstvwxz]', tl): return True
    return kind == 'person' and any((t[0].islower() for t in toks))
def collapse_ctx(text, a, b, p0, p1):
    raw = text[a:b]; col = re.sub('[\\s\\u00a0]+', ' ', raw).replace('–', '-').replace('—', '-').replace('−', '-'); n0 = len(re.sub('[\\s\\u00a0]+', ' ', text[a:p0])); n1 = n0 + len(re.sub('[\\s\\u00a0]+', ' ', text[p0:p1])); return (col, n0, n1)
def pick_direction(col, n0, n1):
    bests = {}
    for cat, rx in CUES:
        best = None
        for m in rx.finditer(col):
            dist = n0 - m.end() if m.end() <= n0 else m.start() - n1 if m.start() >= n1 else 0
            if best is None or dist < best[0]: best = (dist, cat, m.group(0))
        if best is not None: bests[cat] = best
    if not bests: return ('unclear', '')
    ch, lv = (bests.get('change of role'), bests.get('leaving'))
    if ch is not None and (lv is None or ch[0] <= lv[0] + 60) and (ch[0] <= 170): return (ch[1], ch[2])
    ra, jn = (bests.get('re-appointment'), bests.get('joining'))
    if ra is not None and jn is not None and (ra[0] <= 220) and (ra[0] <= jn[0] + 130): bests.pop('joining', None)
    b = min(bests.values(), key=lambda x: x[0]); return (b[1], b[2])
def pick_roles(col, n0, n1):
    """Every role near the person, best first (not one best only)."""
    bests = {}
    for m in ROLE_RE.finditer(col):
        r = m.group(0)
        if not r.strip(): continue
        dist = n0 - m.end() if m.start() <= n0 else m.start() - n1 if m.start() >= n1 else 0; raw = re.sub('(?i)\\blnternal\\b', 'Internal', r.strip(' ,;:-&'))
        if dist > 500: continue
        low = raw.lower()
        if low.startswith(('board of', 'the company', 'company ', 'and ', '& ')) and len(raw) > 45: continue
        bonus = 0; pre = col[max(0, m.start() - 60):m.start()]
        if re.search('(?i)\\b(?:resign\\w*|ceas\\w*|stepp?\\w*|retir\\w*|reliev\\w*|remov\\w*|exit\\w*)\\b[^.;]{0,25}\\b(?:from\\s+)?(?:the\\s+)?(?:post|position|role)?\\s*(?:of|as)?\\s*(?:its\\s+)?$', pre): bonus = 450
        elif re.search('(?i)\\b(?:appoint\\w*|designat\\w*|elect\\w*)\\b[^.;]{0,25}\\b(?:as|to)\\s+(?:the\\s+)?(?:its\\s+)?$', pre): bonus = 300
        elif m.start() >= n1 and re.search('(?i)\\b(?:as|post of|position of|designation)\\b[^.]{0,25}$', col[max(0, n0):m.start()]): bonus = 22
        if m.start() >= n1 and dist <= 4: bonus = max(bonus, 15)
        score = dist - bonus + (0 if len(raw) > 5 else 6)
        nk = norm_role(raw)
        if not nk: continue
        if nk not in bests or score < bests[nk][0]: bests[nk] = (score, raw)
    return [raw for _, raw in sorted(bests.values(), key=lambda x: x[0])[:8]]
def dates_in(s):
    out = []
    for m in DATE_RE.finditer(s):
        d = norm_ws(m.group(0)).strip(' ,.;')
        if d and d not in out: out.append(d)
    return out[:6]
def extract_keys(text, pages, meta):
    chunks = split_chunks(text); starts = [c[0] for c in chunks]; sig_re = re.compile('(?i)yours\\s+(?:faithfully|sincerely)|thanking\\s+you|for\\s+[A-Z][\\w&.\\s]{2,60}(?:limited|ltd)|for\\s+m\\s*/\\s*s'); rel_re = re.compile('(?i)\\b(?:wife|husband|spouse|son|daughter|father|mother|brother|sister|relative)\\s+(?:in[\\s-]*law\\s+)?of\\s+(?:(?:mr|mrs|ms|dr|shri|smt|smt\\.|shri\\.|tmt)\\.?\\s+)?$')
    def chunk_of(pos):
        lo, hi = (0, len(starts) - 1)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if starts[mid] <= pos: lo = mid
            else: hi = mid - 1
        a, b = chunks[lo]
        if pos > b and lo + 1 < len(chunks): a, b = chunks[lo + 1]
        return (a, b)
    raw_keys = []
    def add_mention(kind, span, s, e):
        if rel_re.search(text[max(0, s - 45):s]): return
        ca, cb = chunk_of(s)
        if cb - ca > 1400: ca, cb = (max(ca, s - 450), min(cb, e + 450))
        col, n0, n1 = collapse_ctx(text, ca, cb, s, e); direction, cue = pick_direction(col, n0, n1); roles = pick_roles(col, n0, n1)
        if direction == 'unclear':
            before = text[max(0, ca - 450):s]; best_pre = None
            for cat, rx in CUES:
                for mm in rx.finditer(before):
                    if best_pre is None or mm.end() > best_pre[0]: best_pre = (mm.end(), cat, mm.group(0))
            if best_pre is not None: direction, cue = (best_pre[1], best_pre[2])
        if direction == 'unclear' and roles and (kind == 'person'):
            pg = page_of(text, s); pmarks = list(PAGE_RE.finditer(text)); pa = pmarks[pg - 1].end() if pg - 1 < len(pmarks) else 0; pb = pmarks[pg].start() if pg < len(pmarks) else len(text)
            if re.search('(?i)reason\\s+for\\s+(?:change|resignation)|date\\s+of\\s+(?:cessation|appointment)|nature\\s+of\\s+change|details\\s+of\\s+(?:change|event)', text[pa:pb]):
                wcol, wn0, wn1 = collapse_ctx(text, max(pa, s - 900), min(pb, e + 900), s, e); d2, c2 = pick_direction(wcol, wn0, wn1)
                if d2 != 'unclear': direction, cue = (d2, c2)
        if re.search("(?i)\\b(?:issued\\s+by|limited\\s+review\\s+report|financial\\s+results|auditor'?s?\\s+report)\\b", col) and (not re.search('(?i)\\b(?:resign|appoint|cessation|ceased)\\w*', col)): return
        is_signature = bool(sig_re.search(col)); phrase = col
        if kind == 'firm' and is_signature and (direction == 'unclear' or not roles):
            wcol, wn0, wn1 = collapse_ctx(text, max(0, s - 700), min(len(text), e + 700), s, e)
            if direction == 'unclear':
                d2, c2 = pick_direction(wcol, wn0, wn1)
                if d2 != 'unclear': direction, cue = (d2, c2)
            if not roles: roles = pick_roles(wcol, wn0, wn1)
            phrase = wcol
        reg = ''
        if kind == 'firm':
            win = text[e:min(len(text), e + 260)]; other = FIRM_RE.search(win)
            if other: win = win[:other.start()]
            m = REG_RE.search(win)
            if not m:
                win2 = text[max(0, s - 160):s]
                if not FIRM_RE.search(win2): m = REG_RE.search(win2)
            if m: reg = norm_ws(m.group(1))
        if kind == 'firm' and (not roles) and re.search('(?i)auditor|anditar|statut', phrase):
            lowp = phrase.lower(); roles = ['Internal Auditor' if re.search('\\b(?:internal|lnternal)\\b', lowp) else 'Cost Auditor' if re.search('\\bcost\\b', lowp) else 'Secretarial Auditor' if re.search('\\bsecretarial\\b', lowp) else 'Statutory Auditor']
        if direction == 'unclear' and (not roles): return
        dates = dates_in(col if len(col) < 900 else col[max(0, n0 - 260):n1 + 360])
        if not dates: dates = dates_in(phrase[:900])
        key = {'key': 'key, not a fact', 'kind': kind + '_name', 'person': span, 'name_state': 'unsure' if not span or name_is_unsure(span, kind) else 'sure', 'roles': roles, 'date_candidates': dates, 'page': page_of(text, s), 'start': s if span else None, 'end': e if span else None, '_clear': direction != 'unclear'}
        if reg: key['registration'] = reg
        raw_keys.append(key)
    for m in TITLE_RE.finditer(text):
        title = m.group(1)
        if title.isupper() and (not title.endswith('.')): continue
        line_a = text.rfind('\n', 0, m.start()) + 1
        if re.search('(?i)\\b(?:for|m/s)\\s*$', text[line_a:m.start()]): continue
        if re.match('(?i)^[^\\n]{0,45}\\b(?:marg|road|street|nagar|floor|building|complex|chowk|colony|layout|estate|tower|chambers|hyper)\\b', text[m.end():m.end() + 70]): continue
        nm = read_person_name(text, m.end())
        if nm is None: continue
        if nm['span'] == '':
            if nm.get('start') is None: add_mention('person', '', m.start(), nm['end'] or m.end())
            else: add_mention('person', '', nm['start'], nm['end'])
        else: add_mention('person', nm['span'], nm['start'], nm['end'])
    for m in re.finditer('(?i)\\b(?:resignation|appointment|cessation|change\\s+in\\s+(?:designation|role)|re[\\s\\-]*appointment|relieving)\\s+of\\s+', text):
        if TITLE_RE.match(text, m.end()) or FIRM_RE.match(text, m.end()): continue
        nm = read_person_name(text, m.end())
        if nm and nm['span']: add_mention('person', nm['span'], nm['start'], nm['end'])
    for m in FIRM_RE.finditer(text):
        fn = read_firm_name(text, m.start(), m.end())
        if fn: add_mention('firm', fn['span'], fn['start'], fn['end'])
    merged, order = ({}, [])
    for k in raw_keys:
        nm0 = norm_name(k['person']); nkey = (nm0, k.get('kind')) if nm0 else (nm0, k.get('kind'), k.get('start'))
        if nkey not in merged:
            merged[nkey] = k; order.append(nkey)
        else:
            old = merged[nkey]
            if len(k.get('date_candidates') or []) > len(old.get('date_candidates') or []): old['date_candidates'] = k['date_candidates']
            if k.get('registration') and (not old.get('registration')): old['registration'] = k['registration']
            if k.get('_clear') and not old.get('_clear'): old['_clear'] = True
            have = {norm_role(r) for r in old.get('roles') or []}
            for r in k.get('roles') or []:
                if norm_role(r) not in have: old.setdefault('roles', []).append(r); have.add(norm_role(r))
            old['roles'] = (old.get('roles') or [])[:8]
    keys = [merged[nk] for nk in order]
    full_tokens = [set(norm_name(k['person']).split()) for k in keys if len(norm_name(k['person']).split()) > 1]; keys = [k for k in keys if not (len(norm_name(k['person']).split()) == 1 and any((norm_name(k['person']).split()[0] in ft for ft in full_tokens)))]
    concrete = [k for k in keys if k.get('_clear')]; kept = concrete if concrete else keys[:1]
    if not kept and MOVE_RE.search(text):
        m = MOVE_RE.search(text); col = norm_ws(text[max(0, m.start() - 60):m.end() + 80])
        kept.append({'key': 'key, not a fact', 'kind': 'notice_move', 'person': '', 'name_state': 'unsure', 'roles': [], 'date_candidates': dates_in(col), 'page': page_of(text, m.start()), 'start': None, 'end': None, 'move_words': m.group(0)})
    out, seen = ([], set())
    for k in kept:
        k = {a: b for a, b in k.items() if a != '_clear'}
        sig = (norm_name(k['person']), tuple(sorted(norm_role(r) for r in k.get('roles') or [])), k.get('kind'), k.get('start'))
        if sig not in seen:
            seen.add(sig); out.append(k)
    return out
def sentence_units(text):
    """Split the whole notice into exact sentence/heading units (whitespace collapsed, original words kept)."""
    s = PAGE_RE.sub('\n', text); lines = []
    for raw in s.split('\n'):
        line = norm_ws(raw)
        if not re.search('[A-Za-z0-9]', line): lines.append(None); continue
        lines.append(line)
    units, cur = [], []
    def is_abbr(w):
        w = w.lower().strip('.')
        return len(w) <= 1 or w in ABBREV or w in ('ltd', 'limited', 'co', 'pvt', 'inc', 'llp', 'no', 'nos', 'mr', 'mrs', 'ms', 'dr', 'shri', 'smt', 'sri', 'bse', 'nse')
    def flush():
        if not cur: return
        para = ' '.join(cur); cur.clear(); start = 0
        for m in re.finditer('[.!?](?=\\s|$)', para):
            end = m.end()
            if end >= len(para): break
            nxt = para[end:].lstrip()
            if not nxt or not (nxt[0].isupper() or nxt[0].isdigit() or nxt[0] in '"\'“‘(['): continue
            wm = re.search('([A-Za-z][A-Za-z./]*)[.!?]$', para[max(0, m.start() - 25):m.start() + 1])
            if wm and ('.' in wm.group(1).rstrip('.') or is_abbr(wm.group(1))): continue
            seg = para[start:end].strip()
            if seg: units.append(seg)
            start = end
        tail = para[start:].strip()
        if tail: units.append(tail)
    head_re = re.compile('(?i)^(?:sub|subject|ref|reference|reg|re)\\s*[:.\\-]|^dear\\s+(?:sir|madam|sirs)|^to,?$|^thanking\\s+you|^yours\\s+(?:faithfully|sincerely)|^kind\\s+regards|^with\\s+regards')
    for line in lines:
        if line is None: flush(); continue
        if head_re.match(line):
            flush(); cur.append(line)
            if re.match('(?i)^(?:dear|thanking|yours|kind\\s+regards|with\\s+regards)', line): flush()
            continue
        cur.append(line)
        if re.search('[.!?]["\'”’)]?$', line):
            wm = re.search('([A-Za-z][A-Za-z./]*)[.!?]["\'”’)]?$', line)
            if not (wm and ('.' in wm.group(1).rstrip('.') or is_abbr(wm.group(1)))): flush()
    flush(); return units
REPLY_PATS = [re.compile('(?i)\\b(?:reply|response)\\s+(?:to|of|for)\\b.{0,60}\\b(?:exchange|bse|nse|query|queries|e-?mail)\\b'), re.compile('(?i)\\b(?:exchange|bse|nse)\\b.{0,45}\\b(?:query|queries|e-?mail)\\b'), re.compile('(?i)\\b(?:your|bse|nse|exchange)\\s+(?:e-?mail|query|queries)\\b'), re.compile('(?i)\\b(?:e-?mail|correspondence)\\s+(?:dated|received)\\b.{0,95}\\b(?:seeking|sought|additional\\s+details|clarification|query|queries|discrepanc)'), re.compile('(?i)\\b(?:seeking|sought)\\s+(?:additional\\s+)?(?:details|clarification)\\b'), re.compile('(?i)\\bin\\s+reference\\s+to\\b.{0,90}\\b(?:e-?mail|query|queries|clarification|correspondence)\\b'), re.compile('(?i)\\bquery\\s+(?:dated|received|raised)\\b'), re.compile('(?i)\\bquery\\s*lodr\\b'), re.compile('(?i)\\bre\\s*:\\s*additional\\s+details\\s+required\\b'), re.compile('(?i)\\bdiscrepanc(?:y|ies)\\b.{0,80}\\b(?:additional\\s+details|corporate\\s+announcement|query|queries|exchange)\\b')]
def notice_warnings(text):
    warns = []
    def add(label, seg):
        seg = norm_ws(seg).strip(' ,;:-')
        if seg and not any((w['type'] == label for w in warns)): warns.append({'type': label, 'quoted': seg})
    for seg in sentence_units(text):
        low = seg.lower()
        if re.search('\\b(?:sebi\\s+circular|listing\\s+regulations?)\\b', low) and re.search('\\badditional\\s+details\\s+required\\s+pursuant\\s+to\\b', low) and not re.search('\\b(?:e-?mail|query|queries)\\b', low): pass
        elif any((rx.search(seg) for rx in REPLY_PATS)): add('reply to exchange query', seg)
        if re.search('\\bre[\\s\\-]*fil(?:e|ed|ing)\\b|\\brevised\\s+(?:disclosure|outcome|intimation)\\b|\\bre[\\s\\-]*submi(?:t|tted|ssion)|resubmi\\w*|filed\\s+again', low): add('re-filing', seg)
        if re.search('\\bcommittee\\s+note\\b|\\bnote\\s+(?:from|of)\\s+(?:the\\s+)?[\\w\\s]{0,30}committee\\b|\\bre[\\-\\s]*constitut\\w*\\b.{0,70}\\bcommittee', low): add('committee note', seg)
        if re.search("(?i)\\baudit\\s+committee(?:\\s*[’']?s)?\\s+views?\\b|\\baudit\\s+committee\\s+view(?:s|['’]s)?\\b|\\bviews?\\s+of\\s+the\\s+audit\\s+committee\\b", seg): add("audit committee's views", seg)
    return warns
def pick_core_pages(pages, dropped, keys, text):
    kept = [(i + 1, p) for i, p in enumerate(pages) if i + 1 not in dropped]; nonempty = [(n, p) for n, p in kept if p.strip()]
    if len(nonempty) <= 4: return [n for n, _ in nonempty] or [1]
    core = set(); names = [norm_ws(k['person']).lower() for k in keys if k.get('person')]
    for n, p in kept:
        low = p.lower()
        if MOVE_RE.search(p) or re.search('(?i)name\\s+of\\s+(?:the\\s+)?(?:director|auditor)|reason\\s+for\\s+(?:change|resignation)|date\\s+of\\s+(?:appointment|cessation)|firm\\s+registration', p) or (re.search('(?i)\\b(?:dear\\s+sir|yours\\s+(?:faithfully|sincerely)|thanking\\s+you)\\b', p) and (MOVE_RE.search(p) or any((nm in norm_ws(low) for nm in names)))) or any((nm and nm in norm_ws(low) for nm in names)): core.add(n)
    if core:
        for n, p in kept:
            if n not in core and n + 1 in core:
                tail = p.rstrip()
                if tail and tail[-1] not in '.!?:;' and (not re.search('\\n\\s*$', p)): core.add(n)
    return sorted(core) or [nonempty[0][0]] if nonempty else [1]
def drop_pages(pages):
    dropped = {}
    for i, p in enumerate(pages):
        if i == 0 or not p.strip() or MOVE_RE.search(p): continue
        if len(p) > 180 and (FOREIGN_FIN_RE.search(p) or FOREIGN_POLICY_RE.search(p)) and (not TITLE_RE.search(p)): dropped[i + 1] = 'attached financial statements/report, not the notice' if FOREIGN_FIN_RE.search(p) else 'attached policy, not the notice'
    return dropped
ISIN_RE = re.compile('\\bIN[A-Z0-9]{9}[0-9]\\b')
def extract_isins(text):
    return sorted(set(ISIN_RE.findall(str(text or '').upper())))[:10]
EXTRA_NAME_NOISE = {'india', 'bse', 'nse', 'stock', 'exchange', 'securities', 'board', 'listing', 'services', 'department', 'mumbai', 'bombay', 'national', 'ltd', 'limited', 'company', 'the', 'and', 'of', 'co', 'llp', 'inc', 'private', 'pvt'}
def extract_company_names(doc, text):
    names = []
    def add(n):
        n = norm_ws(n).strip(' .,:;-|')
        if not (2 <= len(n) <= 110 and re.search('[A-Za-z]{2,}', n)) or n in names: return
        if re.match('(?i)^(?:bse|nse|bombay\\s+stock|national\\s+stock|listing\\s+department)\\b', n): return
        words = re.findall('[a-z0-9]+', n.lower())
        if not any((w not in EXTRA_NAME_NOISE and len(w) >= 2 and any((c.isalpha() for c in w)) for w in words)): return
        names.append(n)
    subj = str(doc.get('subject') or '')
    m = re.match('^\\s*(.{2,90}?)\\s*-\\s*\\d{6}\\s*-', subj)
    if m: add(m.group(1))
    t = str(text or '')
    for m in re.finditer('(?im)^\\s*Company\\s*Name\\s*[:\\-]\\s*(.{2,100})$', t): add(m.group(1))
    for m in re.finditer("(?im)^\\s*For[,:]?\\s+(.{2,90}?(?:Limited|Ltd\\.?|LLP|Private\\s+Limited|Pvt\\.?\\s*Ltd\\.?))\\s*$", t): add(m.group(1))
    for line in t.split('\\n')[:25]:
        l = norm_ws(line).strip(' .,:;-|')
        if 4 <= len(l) <= 90 and re.search('(?i)\\b(?:limited|ltd\\.?|llp|industries|enterprises|corporation|bank|technologies|ventures|finance)\\b', l) and not re.search('(?i)registered|corporate\\s+office|address|\\bcin\\b|email|website|phone|scrip|subject|announcement|resignation|appointment|regulation|sebi|dear|exchange|liability|pursuant|intimation|^\\s*(?:bse|nse|bombay\\s+stock|national\\s+stock)\\b', l) and not l.lower().startswith(('for ', 'to,', 'the ')):
            add(l)
            if len(names) >= 6: break
    if not names and t:
        cand = Counter(norm_ws(m.group(0)) for m in re.finditer('\\b[A-Z][A-Za-z&.\\-]+(?:[ \\t]+[A-Z][A-Za-z&.\\-]+){0,4}[ \\t]+(?:Limited|Ltd\\.?|LLP|Bank)\\b', t))
        for nm, _c in cand.most_common(3): add(nm)
    return names[:8]
def build_record(doc, txt_dir=None):
    pages, state, info = load_pages(doc, txt_dir); did, known = (str(doc.get('doc_id') or ''), str(doc.get('known_at') or ''))
    rec = {'doc_id': did, 'symbol': str(doc.get('symbol') or ''), 'exchange_notice_id': str(doc.get('newsid') or ''), 'attachment': str(doc.get('attachment') or ''), 'scrip_code': str(doc.get('scrip_cd') or ''), 'filing_date': known[:10], 'filed_at': known, 'subject': str(doc.get('subject') or ''), 'text_state': state, 'text_source': info.get('source', ''), 'pages': len(pages), 'text': '', 'dropped_pages': [], 'core_pages': [], 'keys': [], 'warnings': [], 'see_also': [], 'isins': [], 'company_names': []}
    if state == 'not read':
        rec['not_read_reason'] = info.get('reason', 'not read'); rec['company_names'] = extract_company_names(doc, ''); return rec
    dropped = drop_pages(pages); rec['dropped_pages'] = [{'page': n, 'reason': why} for n, why in sorted(dropped.items())]; parts = [f'=== p{i + 1}\n{p.strip(chr(10))}' for i, p in enumerate(pages) if i + 1 not in dropped]
    text = '\n'.join(parts); rec['text'], rec['pages'] = (text, len(pages)); keys = extract_keys(text, pages, rec); rec['keys'] = keys; rec['core_pages'] = pick_core_pages(pages, dropped, keys, text); rec['warnings'] = notice_warnings(text); rec['isins'] = extract_isins(text); rec['company_names'] = extract_company_names(doc, text); return rec
def core_text(rec):
    if not rec.get('text'): return ''
    out = []
    for i, part in enumerate(rec['text'].split('\n=== p')):
        body = part if i == 0 else '=== p' + part; m = PAGE_RE.search(body)
        if int(m.group(1)) if m else 1 in (rec.get('core_pages') or []): pass
        pg = int(m.group(1)) if m else 1
        if pg in set(rec.get('core_pages') or []): out.append(body.rstrip('\n'))
    return '\n'.join(out)
def attach_see_also(records):
    by_company = defaultdict(list)
    for r in records:
        by_company[(r.get('symbol') or '').strip().upper() or 'HS:' + (r.get('scrip_code') or '')].append(r)
    links = 0
    for recs in by_company.values():
        if len(recs) < 2: continue
        index = defaultdict(list)
        for r in recs:
            for k in r.get('keys') or []:
                nm, reg = (norm_name(k.get('person') or ''), (k.get('registration') or '').strip())
                for role in k.get('roles') or []:
                    nr = norm_role(role)
                    if not nr or (not nm and (not reg)): continue
                    if nm: index[nm, nr].append(r['doc_id'])
                    if reg: index['REG:' + reg, nr].append(r['doc_id'])
        for dids in index.values():
            uniq = sorted(set(dids))
            if len(uniq) < 2: continue
            for r in recs:
                if r['doc_id'] in uniq:
                    for other in uniq:
                        if other != r['doc_id'] and other not in r['see_also']:
                            r['see_also'].append(other)
                            if r['doc_id'] < other: links += 1
    for r in records:
        r['see_also'] = sorted(set(r.get('see_also') or []))
    return links
def read_snapshot(path):
    with open(path, encoding='utf-8') as f:
        return [json.loads(line) for line in f if line.strip()]
def build_all(docs, out_dir=None, txt_dir=None, quiet=True):
    records = []
    for n, doc in enumerate(docs, 1):
        records.append(build_record(doc, txt_dir=txt_dir))
        if not quiet and n % 250 == 0: print(f'[{n}/{len(docs)}]', flush=True)
    links = attach_see_also(records)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
        with open(os.path.join(out_dir, 'notices.jsonl'), 'w', encoding='utf-8') as f:
            for r in records:
                f.write(json.dumps(r, ensure_ascii=False) + '\n')
        with open(os.path.join(out_dir, 'not_read.txt'), 'w', encoding='utf-8') as f:
            f.write('doc_id\tsymbol\texchange_notice_id\tattachment\treason\n')
            for r in records:
                if r['text_state'] == 'not read': f.write('\t'.join([r['doc_id'], r['symbol'], r['exchange_notice_id'], r['attachment'], r.get('not_read_reason', '')]) + '\n')
    return (records, links)
def load_notices(path=None):
    path = path or os.path.join(HERE, 'notices.jsonl'); return read_snapshot(path) if os.path.exists(path) else []
KEY_TITLES = {'mr', 'mrs', 'ms', 'dr', 'shri', 'shrimati', 'smt', 'sri', 'tmt', 'thiru', 'selvi', 'miss', 'kum'}
def _person_cands(person):
    raw = str(person or '')
    for p in [re.sub('\\([^)]*\\)', ' ', raw)] + re.findall('\\(([^)]*)\\)', raw):
        toks = [t for t in re.findall('[a-z0-9]+', p.lower()) if len(t) >= 2 and t not in KEY_TITLES]
        if toks: yield toks
def _edit1(a, b):
    if a == b: return True
    if abs(len(a) - len(b)) > 1 or min(len(a), len(b)) < 4: return False
    if len(a) == len(b): return sum((x != y for x, y in zip(a, b))) <= 1
    if len(a) > len(b): a, b = (b, a)
    i = j = 0; diff = False
    while i < len(a) and j < len(b):
        if a[i] == b[j]:
            i += 1; j += 1
        elif diff: return False
        else:
            diff = True; j += 1
    return True
NAME_STOP = KEY_TITLES | {'prof', 'sir', 'madam', 'ca', 'cs', 'cfo', 'ceo', 'md', 'co', 'm/s'}
ROLE_SYNONYMS = [(('managing director',), ('md',)), (('chief executive officer',), ('ceo',)), (('chief financial officer',), ('cfo',)), (('company secretary',), ('cs',)), (('chief operating officer',), ('coo',)), (('chief compliance officer',), ('cco',)), (('key managerial personnel',), ('kmp',)), (('whole time director',), ('wtd',)), (('non executive director',), ('ned',))]
def _norm_words(s):
    return re.findall('[a-z0-9]+', str(s or '').lower())
def _stem_tok(t):
    return t[:-1] if len(t) > 4 and t.endswith('s') and not t.endswith('ss') else t
def _role_tokens(s):
    return [_stem_tok(t) for t in _norm_words(s)]
def _replace_subseq(seq, sub, rep):
    n, m = len(seq), len(sub); out = []
    for i in range(n):
        if i + m <= n and seq[i:i + m] == sub: out.append((seq[:i] + list(rep) + seq[i + m:])); break
    return out
def text_role_match(text, role):
    q = _role_tokens(role)
    if not q: return True
    raw = set(_norm_words(text)); tset = {_stem_tok(w) for w in raw}
    def seq_present(seq):
        return all((t in raw or _stem_tok(t) in tset) for t in seq)
    alts = [q]
    for full, shorts in ROLE_SYNONYMS:
        ft = _role_tokens(' '.join(full)); sts = [_role_tokens(s) for s in shorts]
        for s in sts:
            alts.extend(_replace_subseq(q, ft, s)); alts.extend(_replace_subseq(q, s, ft))
        if q == ft: alts.extend(sts)
        elif any((q == s for s in sts)): alts.append(ft)
    return any((seq_present(a) for a in alts))
def _person_evidence(text,person):
    words = re.findall(r'[a-z]+',text.lower())
    same = False
    for raw in [re.sub(r'\([^)]*\)', ' ',person)] + re.findall(r'\(([^)]*)\)',person):
        want = [w for w in re.findall('[a-z]+',raw.lower()) if w not in NAME_STOP]
        if not want:
            continue
        if len(want)>2 and len(want[-1])==1:
            want.pop()
        first,last = want[0],want[-1]
        for i,surname in enumerate(words):
            if not _edit1(last,surname):
                continue
            same = True
            if len(want)<2 or len(last)<2:
                continue
            for j in range(i-1,max(-1,i-5),-1):
                given = words[j]
                if given in STOP_WORDS and len(given)>1:
                    break
                initial = len(first)==1 and given[0]==first
                if len(given)==1 and len(first)>1:
                    # A middle initial, table marker or detached OCR character
                    # is not evidence of a first name.
                    initial = (given==first[0] and surname==last and
                               (j==0 or words[j-1] in KEY_TITLES) and
                               all(len(t)==1 for t in words[j+1:i]))
                if first==given or initial or (last==surname and _edit1(first,given)):
                    return [first,last],True
    return [],same

def text_person_match(text,person):
    return _person_evidence(text,person)[0]

def key_roles(k):
    rs = k.get('roles')
    if rs is None:
        r = k.get('role'); rs = [r] if r else []
    return rs
def key_matches(k, person=None, role=None):
    if person:
        nm = norm_name(k.get('person') or ''); hay = nm + ' ' + (k.get('registration') or '').lower()
        if not nm and (not k.get('registration')): return False
        compact, words = (re.sub('[^a-z0-9]+', '', hay), set(re.findall('[a-z0-9]+', hay)))
        if not any((all((t in words or t in compact or (len(t) >= 4 and any((_edit1(t, w) for w in words))) for t in want)) for want in _person_cands(person))): return False
    if role:
        rs = key_roles(k)
        if not rs or not text_role_match(' ; '.join(str(x) for x in rs), role): return False
    return True
MONTHS = {'jan': 1, 'feb': 2, 'mar': 3, 'apr': 4, 'may': 5, 'jun': 6, 'jul': 7, 'aug': 8, 'sep': 9, 'sept': 9, 'oct': 10, 'nov': 11, 'dec': 12}
def parse_date_str(s):
    s = norm_ws(s).strip(' .,;'); mon = d = y = None
    m = re.match('^(\\d{1,2})(?:st|nd|rd|th)?[\\s./-]+([A-Za-z]{3,9})[a-z]*[\\s.,/-]+(\\d{2,4})$', s)
    if m: d = int(m.group(1)); mon = MONTHS.get(m.group(2)[:3].lower()); y = int(m.group(3))
    else:
        m = re.match('^([A-Za-z]{3,9})[a-z]*[\\s.]+(\\d{1,2})(?:st|nd|rd|th)?,?[\\s]+(\\d{4})$', s)
        if m: mon = MONTHS.get(m.group(1)[:3].lower()); d = int(m.group(2)); y = int(m.group(3))
        else:
            m = re.match('^(\\d{1,2})[./-](\\d{1,2})[./-](\\d{2,4})$', s)
            if m:
                d = int(m.group(1)); mon = int(m.group(2)); y = int(m.group(3))
                if mon > 12 and d <= 12: d, mon = mon, d
    if mon is None or d is None or y is None: return None
    if y < 100: y = 2000 + y if y < 70 else 1900 + y
    try: return datetime.date(y, mon, d).isoformat()
    except Exception: return None
def text_dates_in_range(text, start_s, end_s):
    out = []
    for m in DATE_RE.finditer(text or ''):
        iso = parse_date_str(m.group(0))
        if iso and (not start_s or iso >= start_s) and (not end_s or iso <= end_s) and iso not in out: out.append(iso)
    for m in re.finditer('\\b(\\d{4}-\\d{2}-\\d{2})\\b', text or ''):
        iso = m.group(1)
        try: datetime.date.fromisoformat(iso)
        except Exception: continue
        if (not start_s or iso >= start_s) and (not end_s or iso <= end_s) and iso not in out: out.append(iso)
    return sorted(out)
def _iso_arg(x):
    if not x: return ''
    s = str(x).strip()
    if re.fullmatch('\\d{4}-\\d{2}-\\d{2}', s):
        try: datetime.date.fromisoformat(s); return s
        except Exception: return s
    return parse_date_str(s) or s
NAME_NOISE = {'ltd', 'limited', 'pvt', 'private', 'co', 'company', 'the', 'and', 'of', 'llp', 'inc', 'corporation', 'corp'}
def _name_tokens(s):
    return {_stem_tok(w) for w in re.findall('[a-z0-9]+', str(s or '').lower()) if w not in NAME_NOISE}
from directory16 import directory

def _company_records(recs,q):
    info = directory.resolve(str(q or '').strip())
    if not info['resolved']:
        return [],info
    code = info['scrip_codes'][0]
    # A supplied issuer code always outranks incidental identifiers in the body.
    found = []
    for r in recs:
        actual = str(r.get('scrip_code') or '').strip()
        if actual == code or (actual in info['codes'] and
                              directory.resolve(actual)['scrip_codes']==[code]):
            found.append(r)
        elif not actual and r.get('symbol'):
            other = directory.resolve(r['symbol'].strip())
            if other['scrip_codes']==[code]:
                found.append(r)
    return found,info

def ask(company, person=None, role=None, start=None, end=None, notices=None, page=1, page_size=5):
    recs = notices if notices is not None else load_notices(); q = str(company or '').strip(); comp, cinfo = _company_records(recs, q)
    start_s, end_s = (_iso_arg(start), _iso_arg(end)); date_applied = bool(start_s or end_s); query = {'person': person, 'role': role, 'start': start, 'end': end}
    base = {'company': {'query': q, 'resolved': bool(comp), **cinfo}, 'query': query, 'date_filter': f"Filtered on filing_date from {start_s or '...'} to {end_s or '...'}; also returns notices whose full text holds a date inside that range (see date_basis in each notice)." if date_applied else 'No date filter: start/end not given.', 'keys_note': "A key is a search hint, not a fact; a key's direction (joining or leaving) is not a fact - direction was often wrong (4 of 5 in the round-12 check) and is dropped from keys."}
    base['same surname, other or unproven person'] = []
    if not comp:
        base.update({'message': cinfo.get('message', 'No matching records in the supplied store for this company.'), 'matches': [], 'no name match, look here': [], 'unread_notices': [], 'not_read': 'No reading status available.', 'page': 1, 'page_size': page_size, 'total_matches': 0, 'pages': 0, 'has_more': False, 'next_page': None, 'answer_chars': 0}); base['answer_chars'] = len(json.dumps(base, ensure_ascii=False)); return base
    surname_only = []
    window = []
    for r in comp:
        fd = r.get('filing_date') or ''; in_filing = date_applied and (not start_s or fd >= start_s) and (not end_s or fd <= end_s); tdates = text_dates_in_range(r.get('text') or '', start_s, end_s) if date_applied else []
        if date_applied and (not (in_filing or tdates)): continue
        window.append((r, {'filing_date_in_range': bool(in_filing), 'text_dates_in_range': tdates}))
    unread_all = [r for r in comp if r.get('text_state') == 'not read']; unread_brief = [{'doc_id': r['doc_id'], 'filing_date': r.get('filing_date'), 'subject': r.get('subject'), 'exchange_notice_id': r.get('exchange_notice_id'), 'text_state': 'not read'} for r in sorted(unread_all, key=lambda x: (x.get('filing_date') or '', x.get('doc_id') or ''), reverse=True)]
    read_win = [(r, b) for r, b in window if r.get('text_state') != 'not read']; matches, others = ([], []); needs_match = bool(person or role)
    for r, basis in read_win:
        pwords, same = _person_evidence(r.get('text') or '', person) if person else ([], False); pm = (not person) or bool(pwords); rm = (not role) or text_role_match(r.get('text') or '', role)
        kboost = bool((person or role) and any((key_matches(k, person, role) for k in r.get('keys') or [])))
        if same and not pm:
            surname_only.append(dict(doc_id=r['doc_id'],filing_date=r.get('filing_date'),
                                     subject=r.get('subject'),date_basis=basis,text=core_text(r)))
            continue
        if needs_match and not (pm and rm): others.append((r, basis)); continue
        matches.append((r, basis, pwords if person else None, (bool(role) and rm) if role else None, kboost))
    def sort_key(item):
        r, basis, _pw, _rm, kboost = item
        return (1 if kboost else 0, 1 if (basis.get('filing_date_in_range') or not date_applied) else 0, r.get('filing_date') or '', r.get('filed_at') or '', r.get('doc_id') or '')
    matches.sort(key=sort_key, reverse=True); others.sort(key=lambda rb: ((rb[0].get('filing_date') or ''), (rb[0].get('filed_at') or ''), rb[0].get('doc_id') or ''), reverse=True)
    total = len(matches); page = max(1, int(page or 1)); page_size = max(1, int(page_size or 5)); pages = (total + page_size - 1) // page_size if total else 0; start_i = (page - 1) * page_size; out = []
    for r, basis, pwords, rmatch, kboost in matches[start_i:start_i + page_size]:
        ks = [k for k in r.get('keys') or [] if key_matches(k, person, role)] if (person or role) else []
        out.append({'doc_id': r['doc_id'], 'symbol': r.get('symbol'), 'scrip_code': r.get('scrip_code'), 'filing_date': r.get('filing_date'), 'subject': r.get('subject'), 'exchange_notice_id': r.get('exchange_notice_id'), 'attachment': r.get('attachment'), 'text_state': r.get('text_state'), 'matched_keys': ks, 'match_basis': {'person_words_in_text': pwords, 'role_in_text': rmatch, 'key_boost': kboost}, 'date_basis': basis, 'core_pages': r.get('core_pages') or [], 'text': core_text(r), 'warnings': r.get('warnings') or [], 'see_also': r.get('see_also') or []})
    look_here = [{'doc_id': r['doc_id'], 'filing_date': r.get('filing_date'), 'subject': r.get('subject'), 'date_basis': basis} for r, basis in others]
    base.update({'matches': out, 'total_matches': total, 'page': page, 'page_size': page_size, 'pages': pages, 'has_more': page < pages, 'next_page': page + 1 if page < pages else None})
    if needs_match:
        base['no name match, look here'] = look_here
        if total == 0:
            base['message'] = f"No full-text match for the query among {len(window)} notice(s) in scope for {q}; see 'no name match, look here' ({len(look_here)} other read notice(s)) and unread_notices."
        elif look_here: base['message'] = f"{total} full-text match(es) first (keys only move a notice up); {len(look_here)} other notice(s) of the company under 'no name match, look here'."
    else:
        base['no name match, look here'] = []
        if not window: base['message'] = f"No notice of {q} falls in the asked date range; the company has {len(comp)} notice(s) in the store (see unread_notices if any)."
        elif not matches: base['message'] = f"{len(window)} notice(s) in scope for {q}, but none is read; see unread_notices."
    if surname_only:
        base['same surname, other or unproven person'] = surname_only
        base['surname_message'] = 'Surname evidence only. The first name is different or unproven.'
    base['unread_notices'] = unread_brief
    base['not_read'] = f"Not read: {len(unread_all)} notice(s) for {q} not read ({', '.join((r['doc_id'] for r in unread_all))}); listed in unread_notices and not_read.txt." if unread_all else f'Not read: no {q} notice is not read.'
    base['answer_chars'] = 0
    for _ in range(2): base['answer_chars'] = len(json.dumps(base, ensure_ascii=False))
    return base
def main(argv=None):
    ap = argparse.ArgumentParser(); ap.add_argument('--snapshot', default=SNAP_DEFAULT); ap.add_argument('--txt-dir', default=None); ap.add_argument('--out-dir', default=HERE); ap.add_argument('--quiet', action='store_true'); args = ap.parse_args(argv); docs = read_snapshot(args.snapshot); records, links = build_all(docs, args.out_dir, args.txt_dir, quiet=args.quiet)
    print(json.dumps({'generated_at': now_iso(), 'docs': len(records), 'text_states': dict(Counter((r['text_state'] for r in records))), 'keys': sum((len(r['keys']) for r in records)), 'keys_with_name': sum((1 for r in records for k in r['keys'] if k.get('person'))), 'not_read': [r['doc_id'] for r in records if r['text_state'] == 'not read'], 'see_also_links': links}, ensure_ascii=False))
if __name__ == '__main__': main()
