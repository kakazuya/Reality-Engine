"""Exercise the HP candidate independently of the unchanged legacy acceptance run."""
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import notice16 as tool


class Material16(unittest.TestCase):
    def test_fresh_full_build(self):
        truth = json.loads(Path('truth16.json').read_bytes())
        wanted = {doc for doc, _, _ in truth['fresh']}
        self.assertEqual(len(wanted), 60)
        with Path('../judge60i/store.jsonl').open(encoding='utf8') as f:
            docs = [r for r in map(json.loads, f) if r['doc_id'] in wanted]
        with patch.multiple(tool, OCR_CACHE='empty16', R11_OCR='empty16', PDF_DIR='empty16'):
            records = [tool.build_record(d) for d in docs]
        for doc, code, person in truth['fresh']:
            answer = tool.ask(code, person=person, notices=records, page_size=60)
            self.assertIn(doc, [r['doc_id'] for r in answer['matches']])
            self.assertTrue(all(r['scrip_code'] == code for r in answer['matches']))

    def test_lookup_with_explicit_fixture_directory(self):
        # Keep fictitious identities out of the candidate and its acceptance suite.
        fixtures = {'ORD': '111111', 'UNR': '222222', 'PAGE': '700000'}
        directory = tool.directory
        index = {q: {code: {'symbol'}} for q, code in fixtures.items()}
        records = []
        for symbol, count in [('ORD', 3), ('UNR', 1), ('PAGE', 7)]:
            for i in range(count):
                records.append(dict(doc_id=symbol + str(i), scrip_code=fixtures[symbol],
                                    filing_date=f'2024-01-{i+1:02}', symbol=symbol,
                                    text_state='not read' if symbol == 'UNR' else 'text',
                                    text='=== p1\nMr. Test Person resigns.', core_pages=[1]))
        self.assertFalse(tool.ask('ORD', notices=records)['company']['resolved'])
        with patch.dict(directory.idx, index), patch.dict(directory.alias):
            result = tool.ask('ORD', person='Test Person', notices=records)
            self.assertEqual([r['doc_id'] for r in result['matches']], ['ORD2', 'ORD1', 'ORD0'])
            unread = tool.ask('UNR', notices=records)
            self.assertEqual([r['doc_id'] for r in unread['unread_notices']], ['UNR0'])
            pages = [tool.ask('PAGE', person='Test Person', notices=records, page=i, page_size=3)
                     for i in (1, 2, 3)]
            self.assertEqual([len(p['matches']) for p in pages], [3, 3, 1])
            self.assertEqual([r['doc_id'] for p in pages for r in p['matches']],
                             ['PAGE' + str(i) for i in reversed(range(7))])
            self.assertFalse(pages[-1]['has_more'])
        self.assertFalse(tool.ask('PAGE', notices=records)['company']['resolved'])


if __name__ == '__main__':
    unittest.main()
