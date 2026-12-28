"""MSI offline audit. A large enough pool still requires a blind PDF review."""
from collections import Counter, defaultdict
from contextlib import closing
import hashlib
import json
from pathlib import Path


def require_sample(rows):
    if len(rows) < 40:
        raise SystemExit(f'HOLD: {len(rows)}/40 lines before independent PDF checks')
    print('Candidate pool only. Review 40 against the PDF images before release.')


def replay():
    for name, digest in {
        'truth5127.json': '7110af251a2ac7b6ae63f8bd01941a0a4dd939707c652679a5356e6fb8d00d14',
        'ratings_ask2.py': '14aa8cace4671794afa41ce217066c52c6053a76a9b1f233934ea65a5f17cee0',
        'sample.py': 'e2e85e3b8f5c3920b18bf9f4654afa24f2bf4264af0eaa4e038f997f8a3a75f4',
        'truth.py': '6bc4cac62f552d2d1ebc5fe192df807d915ac4e50577a433c2695029f7ec7bd7',
    }.items():
        if hashlib.sha256(Path(name).read_bytes()).hexdigest() != digest:
            raise SystemExit(f'HOLD: different input {name}')
    import ratings_ask2 as tool
    import truth

    frozen = json.loads(Path('truth5127.json').read_text())
    if frozen['pool'] != list(map(list, truth.pool)):
        raise SystemExit('HOLD: the frozen pool changed')
    by_code = defaultdict(set)
    for doc in truth.fresh:
        if truth.eligible(doc):
            by_code[doc[1]].add(doc[0])
    ids = set().union(*by_code.values())
    stats = Counter(companies=len(by_code), filings=len(ids))
    rejections = []
    lines = []
    # Compare each public answer with the pre-deduplication evidence funnel.
    with closing(tool._open(tool.DEFAULT_DB)) as db:
        for code, eligible in sorted(by_code.items()):
            own, _ = tool.company_events_split(db, dict(scrip=code))
            own = [e for e in own if e['newsid'] in eligible]
            stats['own_rows'] += len(own)
            sure = [e for e in own if e['sure'] == 1 and e['is_root'] == 1]
            stats['sure_roots'] += len(sure)
            accepted, rejected = tool.judge(own)
            stats['before_witness'] += len(accepted) + len(rejected)
            stats['before_grouping'] += len(accepted)
            rejections.extend({k: r[k] for k in ('source_id', 'page', 'reason')} for r in rejected)
            answer = tool.ask_changes(code)
            if 'changes' not in answer and own:
                raise SystemExit(f'HOLD: unresolved {code}')
            for row in answer.get('changes', []):
                sources = {s['source_id'] for s in row['sources']}
                if not sources or not sources <= eligible:
                    stats['outside_pool'] += 1
                    continue
                lines.append(dict(code=code, **row))
    stats['lines'] = len(lines)
    stats['source_filings'] = len({s['source_id'] for row in lines for s in row['sources']})
    stats['issuers'] = len({row['code'] for row in lines})
    stats['outside_frozen_pdfs'] = sum(
        any(s['source_id'] not in frozen['hashes'] for s in row['sources']) for row in lines)
    evidence = dict(seed=frozen['seed'], counts=stats, rejected=rejections, lines=lines)
    Path('ratings16.json').write_text(json.dumps(evidence, indent=2, sort_keys=True))
    print(stats, rejections)
    require_sample(lines)


if __name__ == '__main__':
    replay()
