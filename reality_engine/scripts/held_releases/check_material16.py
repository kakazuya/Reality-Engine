"""Frozen checks for the HP review copy. Run inside round14 with Python -B."""
import csv
import importlib
import sys
import unittest
from pathlib import Path

module = importlib.import_module(sys.argv.pop(1) if len(sys.argv) > 1 else 'notice14')


class IdentityProof(unittest.TestCase):
    def test_listing(self):
        # BSE letter of offer, page 59, listing on 2016-09-14.
        for query in ('Spray King Agro Equipment', 'Sprayking Agro Equipment Limited',
                      'INE537U01011', 'INE537U01029', 'INE537U01037'):
            with self.subTest(query=query):
                self.assertEqual(module.directory.resolve(query)['scrip_codes'], ['540079'])

    def test_reused_symbol(self):
        answer = module.ask('SHREE', notices=[])
        self.assertEqual({x['code'] for x in answer['company']['candidates']}, {'513349', '544083'})
        self.assertFalse(answer['company']['resolved'])
        self.assertEqual(answer['matches'], [])

    def test_unknown(self):
        for query in ('NOPE', 'Spray King Agro', 'Sprayking Agro Equiprnent Ltd'):
            answer = module.ask(query, notices=[])
            self.assertFalse(answer['company']['resolved'])
            self.assertIn('not recognised', answer['message'])
            self.assertNotIn('No notice at all', answer['message'])

    def test_all_known_people(self):
        import cases
        records = list(cases.records())
        codes = {r['doc_id']: r['scrip_code'] for r in records}
        with Path('pairs100.tsv').open(encoding='utf8') as f:
            rows = list(csv.DictReader(f, delimiter='\t'))
        self.assertEqual(len(rows), 100)
        for row in rows:
            code = codes[row['doc_id']]
            answer = module.ask(code, person=row['person'], notices=records, page_size=500)
            self.assertIn(row['doc_id'], [m['doc_id'] for m in answer['matches']])
            self.assertTrue(all(m['scrip_code'] == code for m in answer['matches']))


if __name__ == '__main__':
    unittest.main()
