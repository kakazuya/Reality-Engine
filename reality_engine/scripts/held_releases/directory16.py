"""Build company lookup from the frozen PC security and symbol history export."""
import json, zlib, re, difflib
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

def legal(s):
    s = re.sub(r'\b(?:limited|ltd)\.?\s*$', '', s.lower().strip())
    return re.sub('[^a-z0-9]', '', s.replace('&','and'))

class Directory:
    def __init__(self):
        rows, names, master, history = json.loads(zlib.decompress(
            Path(__file__).with_name('identity16.z').read_bytes()))
        self.labels = {}
        self.idx = defaultdict(lambda: defaultdict(set))
        self.alias = defaultdict(lambda: defaultdict(set))
        by_id = defaultdict(set)
        by_isin = defaultdict(set)

        def add(code, kind, value):
            if not code or not value:
                return
            code = str(code)
            value = str(value).strip()
            key = legal(value) if kind == 'name' else value.upper()
            if not key:
                return
            self.idx[key][code].add(kind)
            self.alias[code][kind].add(value)
            if kind == 'isin':
                by_isin[value].add(code)

        canonical = {i:str(c) for i,s,c,n in master if i and c}
        for sid, code, name, isin, sym in rows:
            observed = code
            code = canonical.get(isin,code)
            if observed and code:
                add(code,'bse_code',observed)
            if code:
                by_id[sid].add(code)
                self.labels[code] = name or code
                for k,v in zip(('bse_code','name','isin','symbol'),(code,name,isin,sym)):
                    add(code,k,v)
        for isin,sym,code,name in master:
            if code:
                code = str(code)
                self.labels[code] = name or code
                for k,v in zip(('bse_code','name','isin','symbol'),(code,name,isin,sym)):
                    add(code,k,v)
        # A switched ISIN stays attached to the security across all intervals.
        # Preserve conflicting owners as candidates, never pick the latest one.
        for sid,kind,val,start,end,source in names:
            if kind == 'isin':
                by_id[sid].update(by_isin.get(val,()))
        for sid,kind,val,start,end,source in names:
            for code in by_id[sid]:
                add(code, 'symbol' if kind=='nse_symbol' else kind,val)
        for exchange,symbol,isin,start,end in history:
            for code in by_isin.get(isin,()):
                add(code,'symbol' if exchange=='NSE' else 'bse_code',symbol)
        self.display = [(c,k) for c,a in self.alias.items() for k in sorted({legal(n) for n in a['name']})]

    def candidate(self,c):
        return dict(name=self.labels[c],code=c)

    @lru_cache(maxsize=512)
    def nearest(self,q):
        # Suggestions never participate in resolution.
        seq = difflib.SequenceMatcher(None,'',q,autojunk=False)
        scores = []
        for code,key in self.display:
            seq.set_seq1(key)
            if len(scores)<3 or seq.quick_ratio() >= scores[-1][0]:
                score = seq.ratio()
                if any(c==code and s>=score for s,c in scores):
                    continue
                scores = [(s,c) for s,c in scores if c!=code]
                scores.append((score,code))
                scores.sort(reverse=True)
                del scores[3:]
        return [self.candidate(c) for _,c in scores]

    def resolve(self,q):
        found = defaultdict(set)
        for key in (q.upper(),legal(q)):
            for c,kinds in self.idx.get(key,{}).items():
                found[c].update(kinds)
        if len(found)!=1:
            info = dict(resolved=False,matched_by=[],scrip_codes=[])
            if found:
                info.update(candidates=[self.candidate(c) for c in sorted(found)],
                            message='Ambiguous company. Choose a BSE code.')
            else:
                info.update(nearest=self.nearest(legal(q)),message='Company not recognised.')
            return info
        code,kinds = next(iter(found.items()))
        a = self.alias[code]
        return dict(resolved=True,matched_by=sorted(kinds),scrip_codes=[code],
                    symbols=sorted(a['symbol']),isins=sorted(a['isin']),names=sorted(a['name']),
                    codes=sorted(a['bse_code']))

directory = Directory()
