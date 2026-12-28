"""Freeze disjoint HP holdouts from stored text and identity history, before replay."""
import json
import random
import re
import zlib
from pathlib import Path


def load(path):
    return json.loads(Path(path).read_bytes())


def freeze():
    rows, names, master, _ = json.loads(zlib.decompress(Path('identity.z').read_bytes()))
    prior = load('truth14.json')
    rng = random.Random(16140626)
    used = set(load('../judge60i/meta.json'))
    used.update(row[0] for row in prior['fresh'] + prior['negative'])
    for path in Path('.').glob('*.jsonl'):
        with path.open(encoding='utf8') as f:
            used.update(json.loads(line)['doc_id'] for line in f)
    with Path('../judge60i/store.jsonl').open(encoding='utf8') as f:
        docs = sorted(map(json.loads, f), key=lambda r: r['doc_id'])
    codes = {d['scrip_cd'] for d in docs}
    rng.shuffle(docs)
    fresh = []
    for d in docs:
        if d['doc_id'] in used:
            continue
        person = re.search(
            r'\b(?:Mr|Ms|Mrs|Dr|Shri)\.?\s+([A-Z][a-z]{3,}(?:\s+[A-Z][a-z]{2,}){1,3})'
            r'(?=\s*(?:,|\(|\b(?:as|has|is|was|who|from)\b))', d['text'])
        if person and not re.search('House|Limited|Company|Director|Officer|Secretary|Board|Exchange|Regulation|India|Auditor', person[1]):
            fresh.append([d['doc_id'], d['scrip_cd'], ' '.join(person[1].split())])
        if len(fresh) == 60:
            break
    previous = {q.lower() for q, _ in prior['hard']}
    by_id = {sid: code for sid, code, *_ in rows if code in codes}
    short = {(n, c) for _, _, c, n in master if n and c in codes}
    old = {(v, by_id[sid]) for sid, kind, v, _, end, src in names
           if sid in by_id and kind == 'name' and src == 'NSE namechange.csv' and end and len(v) > 8}
    ocr = {(re.sub('India', 'lndia', n, flags=re.I), c) for n, c in short if re.search(r'\bIndia\b', n, re.I)}
    hard = []
    for group, count in ((short, 35), (old, 35), (ocr, 30)):
        pool = sorted(((n, c) for n, c in group if n.lower() not in previous),
                      key=lambda pair: (len(pair[0]), pair))
        chosen = rng.sample(pool[:80] if group is short else pool, count)
        hard.extend(chosen)
        previous.update(n.lower() for n, _ in chosen)
    if len(fresh) != 60 or len({q.lower() for q, _ in hard}) != 100:
        raise ValueError('Incomplete fresh draw')
    with Path('truth16.json').open('x', encoding='utf8') as f:
        json.dump(dict(seed=16140626, fresh=fresh, hard=hard), f, indent=1)
    print([p for _, _, p in fresh])


if __name__ == '__main__':
    freeze()
