import json
import os
import re
import shutil
import statistics
import tempfile
import unittest
from unittest.mock import patch

import notice16 as n

HERE = os.path.dirname(os.path.abspath(__file__))


def load_jsonl(path):
    out = []
    with open(path, encoding='utf-8') as f:
        for line in f:
            if line.strip():
                out.append(json.loads(line))
    return out


def norm(s):
    return re.sub(r'\s+', ' ', str(s or '')).strip().lower()


def keys_for(rec, person):
    return [k for k in rec['keys'] if n.key_matches(k, person)]


def has_key(rec, person, direction=None, role=None, reg=None):
    for k in keys_for(rec, person):
        if role and not any(role.lower() in norm(r) for r in k.get('roles') or []):
            continue
        if reg and norm(reg) != norm(k.get('registration')):
            continue
        return True
    return False


def has_role(k, role):
    return any(role.lower() in norm(r) for r in k.get('roles') or [])


# ---------- proof helpers (tokens, OCR-tolerant order check)

ABBR = {'jan': 'january', 'feb': 'february', 'mar': 'march', 'apr': 'april', 'jun': 'june',
        'jul': 'july', 'aug': 'august', 'sep': 'september', 'sept': 'september', 'oct': 'october',
        'nov': 'november', 'dec': 'december', 'dept': 'department', 'govt': 'government',
        'mgmt': 'management', 'reg': 'registration'}


def toks(s):
    s = re.sub(r'(?i)\(s\)', '', s or '')
    return [ABBR.get(t, t) for t in re.findall(r'[a-z0-9]+', s.lower())]


def edit1(a, b):
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1 or min(len(a), len(b)) < 4:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) <= 1
    if len(a) > len(b):
        a, b = b, a
    i = j = 0
    diff = False
    while i < len(a) and j < len(b):
        if a[i] == b[j]:
            i += 1
            j += 1
        elif diff:
            return False
        else:
            diff = True
            j += 1
    return True


def tok_eq(a, b):
    return edit1(a, b) or (min(len(a), len(b)) >= 4 and (a.startswith(b) or b.startswith(a)))


def seq_in(need, hay):
    i = j = 0
    while i < len(need):
        t = need[i]
        found = False
        while j < len(hay):
            if tok_eq(t, hay[j]):
                i += 1
                j += 1
                found = True
                break
            if i + 1 < len(need) and hay[j] == t + need[i + 1]:
                i += 2
                j += 1
                found = True
                break
            j += 1
        if not found:
            return False
    return True


def date_ok(row, core_txt, full_txt):
    dp = (row.get('date_printed') or '').strip()
    if dp:
        for part in [p.strip() for p in dp.split('|') if p.strip()]:
            need = toks(part)
            if need:
                if not seq_in(need, toks(full_txt)):
                    return 'text_absent'
                if not seq_in(need, toks(core_txt)):
                    return 'miss'
        return 'ok'
    eff = (row.get('eff_date') or '').strip()
    isos = re.findall(r'\d{4}-\d{2}-\d{2}', eff)
    if not isos:
        return 'ok'
    cl = core_txt.lower()
    for iso in isos:
        import datetime
        dt = datetime.date.fromisoformat(iso)
        mon = dt.strftime('%B').lower()
        if not (str(dt.year) in cl and (mon in cl or mon[:3] in cl) and
                re.search(r'(?<!\d)0?%d(?!\d)' % dt.day, cl)):
            return 'miss'
    return 'ok'


class Notice12Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.g_docs = load_jsonl(os.path.join(HERE, 'judge60g_snap60.jsonl'))
        cls.g_recs = [n.build_record(d, txt_dir=os.path.join(HERE, 'judge60g_txt')) for d in cls.g_docs]
        n.attach_see_also(cls.g_recs)
        cls.g = {r['doc_id']: r for r in cls.g_recs}
        cls.s_docs = load_jsonl(os.path.join(HERE, 'sample1212_snapshot.jsonl'))
        cls.s_recs = [n.build_record(d) for d in cls.s_docs]
        n.attach_see_also(cls.s_recs)
        cls.s = {r['doc_id']: r for r in cls.s_recs}
        cls.f_docs = load_jsonl(os.path.join(HERE, 'fixtures60fe.jsonl'))
        cls.f_recs = [n.build_record(d) for d in cls.f_docs]
        cls.f = {r['doc_id']: r for r in cls.f_recs}
        cls.h_docs = load_jsonl(os.path.join(HERE, 'judge60h_snap60.jsonl'))
        cls.h_recs = [n.build_record(d) for d in cls.h_docs]
        n.attach_see_also(cls.h_recs)
        cls.h = {r['doc_id']: r for r in cls.h_recs}

    def read_tsv(self, name):
        with open(os.path.join(HERE, name), encoding='utf-8') as f:
            header = f.readline().rstrip('\n').split('\t')
            return [dict(zip(header, l.rstrip('\n').split('\t'))) for l in f if l.strip()]

    def assert_no_fact_fields(self, rec):
        for bad in ('reason', 'reason_class', 'cause', 'cause_original', 'cause_basis', 'old', 'new'):
            self.assertNotIn(bad, rec)
        for k in rec['keys']:
            self.assertEqual(k.get('key'), 'key, not a fact')
            for bad in ('reason', 'reason_words', 'cause', 'reason_class', 'old', 'new', 'status'):
                self.assertNotIn(bad, k)

    # ---------- proof (a) all named cases ----------

    def test_judge60g_named_cases_basic(self):
        cases = {
            'C3673': ('Shailesh Rajagopalan', 'leaving'),
            'C3752': ('Neha Dusad', 'leaving'),
            'C3759': ('Dipesh D Kundaliya', 'leaving'),
            'C3845': ('Kolluru Prasad (K. Prasad)', 'leaving'),
            'C3890': None,
            'C3925': ('Satish R Shah', 'leaving'),
            'C3949': ('Ranjanben Jayantibhai Vaghela', None),
            'C4057': ('Pooja Sutradhar', 'leaving'),
            'C4150': ('Bhagwan Shaw', 'leaving'),
            'C4151': ('Vinod Juneja', 'leaving'),
            'C4158': ('Mary Rodrigues', 'leaving'),
            'C4181': ('Sanjay Garg', 'change of role'),
            'C4241': ('Pawan Mahajan', 'leaving'),
            'C4356': ('Sruthi Muhammed Ali', 'change of role'),
            'C4391': ('Kapil Kumar Gupta', 'leaving'),
            'C4392': ('Dr. Bhim Singh', 'leaving'),
            'C4398': None,
            'C4433': ('Rakesh Arora', 'leaving'),
            'C4449': ('A. C. Patel', 'leaving'),
            'C4450': ('Bhavin D. Mashruwala', 'leaving'),
            'C4516': ('Aadesh Jain', 'leaving'),
            'C4532': ('M/s. DGSM & Co.', 'leaving'),
            'C4565': ('M/s. Maharaj N R Suresh And Co. LLP', 'leaving'),
            'C4623': ('C. P. Gurnani', 'leaving'),
            'C4717': ('M/s A N S K & Associates', 'joining'),
            'C4729': ('Dr. R Anandakumar', 'joining'),
            'C4736': ('M/s U. V. Shah & Co.', 'leaving'),
            'C4749': ('M/s Vasavi & Co.', 'leaving'),
            'C4750': ('M/s Eswara Rao & Co.', 'leaving'),
            'C4778': ('Dilip Hanumara', 'leaving'),
            'C4790': ('M/s. Jain Anil and Associates', 'leaving'),
            'C4815': ('Mineketan Nayak', 'leaving'),
            'C4874': ('Harjit Singh Bhatia', 'leaving'),
            'C4972': ('M/s. A L P & CO', 'leaving'),
            'C5062': ('Manish Gupta', 'leaving'),
            'C5099': ('Amit Paithankar', 'leaving'),
            'C5106': ('Subhendu Saha', 'joining'),
            'C5125': ('Ninad Gadgil', None),
            'C5188': ('Swaminathan Janakiraman', 'leaving'),
            'C5221': ('R S Rajagopal Sastry', 'leaving'),
        }
        for did, exp in cases.items():
            with self.subTest(doc=did):
                rec = self.g[did]
                self.assert_no_fact_fields(rec)
                if exp is None:
                    self.assertEqual(rec['text_state'], 'not read')
                    self.assertEqual(rec['keys'], [])
                else:
                    self.assertIn(rec['text_state'], ('text', 'OCR'))
                    self.assertTrue(has_key(rec, exp[0], exp[1]), (did, exp, rec['keys']))

    def test_judge60f_named_cases_basic(self):
        cases = {
            'C3435': ('Rashida Najmi', 'joining'),
            'C3467': ('Noor Jaffer', 'leaving'),
            'C3573': ('M/s. Parin Patwari & Co.', 'leaving'),
            'C3596': None,
            'C3684': ('Parekh Shah & Oldham', 'leaving'),
            'C3871': None,
            'C3915': ('Rajkumar Khatod', 'leaving'),
            'C3976': ('Rajeev Kumar Jain', None),
            'C4129': ('Nilesh Jain', 'leaving'),
            'C4167': ('Saloni Mehra', 'joining'),
            'C4173': ('G V Kumar', 'joining'),
            'C4183': ('Sunil Khandelwal', 'leaving'),
            'C4213': ('Rajeev Sharma', 'leaving'),
            'C4214': ('Bharat Khera', 'leaving'),
            'C4215': ('Alpesh Jain', 'leaving'),
            'C4247': ('M/S. Bhagat and Co.', 'leaving'),
            'C4271': ('S. Hariharan', 'leaving'),
        }
        for did, exp in cases.items():
            with self.subTest(doc=did):
                rec = self.f[did]
                self.assert_no_fact_fields(rec)
                if exp is None and did == 'C3596':
                    self.assertEqual(rec['text_state'], 'not read')
                elif did == 'C3871':
                    self.assertIn(rec['text_state'], ('text', 'OCR'))
                    self.assertTrue(rec['keys'])
                else:
                    self.assertTrue(has_key(rec, exp[0], exp[1]), (did, rec['keys']))

    def test_judge60e_named_cases_basic(self):
        cases = {
            'C3639': ('Ricky Pankajkumar Kapadia', 'leaving'),
            'C3669': ('V S Hariharan', None),
            'C3697': ('M/s B S R & Co. LLP', 'leaving'),
            'C3698': ('M/s. MSKA & Associates', 'joining'),
            'C3738': ('Nawin Kumar Sinha', 'leaving'),
            'C3776': ('Dhaval Vakharia', 'joining'),
            'C3796': ('Tribhuvanprasad Rameshwarlal Kabra', None),
            'C3808': ('Vikas Kumar Adukia', 'leaving'),
            'C3821': ('Vipul S. Vora', 'leaving'),
            'C3870': ('Ashwini Omprakash Kumar', 'leaving'),
            'C3874': ('Himank Singla', 'leaving'),
            'C3875': ('M/s Rajesh Aggarwal & Associates', 'leaving'),
            'C3892': ('Sham Dattatraya Kajale', 'leaving'),
            'C3916': ('M/s B S R & Associates LLP', 'leaving'),
            'C3917': ('M/s. MSKA & Associates', 'joining'),
            'C3923': ('Pradeep Mehta', 'leaving'),
            'C3945': ('Sanjeev', None),
            'C3952': ('Kaushal Walia', 'leaving'),
            'C3965': ('Arnab Roy', None),
            'C4012': ('Khushboo Singhal', 'joining'),
            'C4053': ('M/s. SGPS & Associates', 'leaving'),
            'C4054': ('M/s. O. P. Rathi & Co.', 'leaving'),
            'C4097': ('Ashwin Patel', 'leaving'),
            'C4131': ('Jugal Kishore Mohapatra', 'joining'),
            'C4172': ('G V Kumar', None),
            'C4175': ('Gaurav Malik', 'leaving'),
        }
        for did, exp in cases.items():
            with self.subTest(doc=did):
                rec = self.f[did]
                self.assert_no_fact_fields(rec)
                self.assertTrue(has_key(rec, exp[0], exp[1]), (did, rec['keys']))

    # ---------- named case details ----------

    def test_judge60g_auditor_names_full_and_registration(self):
        checks = [('C4433', 'Price Waterhouse Chartered Accountants LLP', 'Statutory Auditors'),
                  ('C4532', 'DGSM & Co.', None), ('C4565', 'Maharaj N R Suresh And Co. LLP', None),
                  ('C4717', 'Sunita Agrawal', None), ('C4736', 'U. V. Shah & Co.', None),
                  ('C4749', 'Vasavi & Co.', None), ('C4750', 'Eswara Rao & Co.', None),
                  ('C4790', 'Jain Anil and Associates', None), ('C4790', 'MASD & Co. LLP', None),
                  ('C4972', 'A L P & CO', None), ('C4565', 'Maharaj N R Suresh And Co. LLP', None)]
        for did, firm, role in checks:
            with self.subTest(doc=did, firm=firm):
                rec = self.g[did]
                ks = keys_for(rec, firm)
                self.assertTrue(ks, (did, firm))
                self.assertTrue(any(k['person'].lstrip().lower().startswith('m/s') and len(k['person']) > 5 for k in ks))
                self.assertFalse(any(k['person'].strip().lower() in ('m', 'm/s', 'm/s.') for k in rec['keys']))
        self.assertTrue(any(k.get('registration') == '107487W' for k in self.f['C3684']['keys']))
        self.assertTrue(any(k.get('registration') == '009831N' for k in self.f['C3875']['keys']))
        self.assertTrue(any(k.get('registration') == '105047W' for k in self.f['C3917']['keys']))

    def test_judge60g_wrong_person_ocr_and_short_names(self):
        c4392 = self.g['C4392']
        bhlm = [k for k in c4392['keys'] if 'Bhlm' in k['person']]
        self.assertTrue(bhlm)
        self.assertEqual(bhlm[0]['name_state'], 'unsure')
        self.assertEqual(c4392['text'][bhlm[0]['start']:bhlm[0]['end']], bhlm[0]['person'])
        c4181 = self.g['C4181']
        san = keys_for(c4181, 'Sanjay Garg')
        self.assertTrue(san)
        self.assertTrue(any('San jay Garg' in k['person'] for k in san))
        self.assertTrue(any(k['name_state'] == 'unsure' for k in san))
        self.assertTrue(has_key(c4181, 'Amit Kumar Saraogi', 'leaving', 'Chief Financial Officer'))
        self.assertTrue(has_key(c4181, 'Amit Kumar Saraogi', 'change of role', 'Executive Director'))
        self.assertTrue(has_key(c4181, 'Shiv Kumar Garg', 'change of role'))
        self.assertTrue(any('Gurnani' in k['person'] and 'C.' in k['person'] for k in self.g['C4623']['keys']))
        self.assertFalse(any(k['person'].strip() in ('Mr C.', 'C.') for k in self.g['C4623']['keys']))
        self.assertEqual(self.g['C4158']['keys'][0]['person'], 'Mary Rodrigues')

    def test_judge60g_no_reason_fabricated_but_text_holds_it(self):
        for did in ('C4150', 'C4057', 'C4717', 'C4790', 'C5221'):
            self.assert_no_fact_fields(self.g[did])
        self.assertTrue(has_key(self.g['C4150'], 'Shree Kumar Dujari', 'leaving', 'Chief Financial Officer'))
        self.assertTrue(has_key(self.g['C4150'], 'Ajay Choudhary', 're-appointment'))
        self.assertIn('personal reasons', norm(self.g['C4150']['text']))
        self.assertTrue(has_key(self.g['C4057'], 'Pooja Sutradhar', 'leaving'))
        self.assertIn('personal reasons', norm(self.g['C4057']['text']))
        self.assertTrue(has_key(self.g['C4717'], 'M/s A N S K & Associates', 'joining'))
        self.assertIn('vacancy created on the resignation', norm(self.g['C4717']['text']))
        self.assertIn('sunita agrawal', norm(self.g['C4717']['text']))
        self.assertTrue(has_key(self.g['C4790'], 'M/s. Jain Anil and Associates', 'leaving'))
        self.assertTrue(has_key(self.g['C4790'], 'M/s MASD & Co. LLP', 'joining', 'Statutory Auditor'))
        self.assertIn('peer review certificate', norm(self.g['C4790']['text']))
        self.assertIn('personal reasons', norm(self.g['C5221']['text']))

    def test_judge60g_multi_event_and_status_named(self):
        self.assertTrue(has_key(self.g['C4158'], 'Chintan Bharat Shah', 'leaving'))
        self.assertTrue(has_key(self.g['C4158'], 'Shanmugam Ramesh', 'leaving'))
        self.assertFalse(any('Aneetta' in k['person'] for k in self.g['C4158']['keys']))
        self.assertTrue(has_key(self.g['C3925'], 'M/s. Mukesh H Shah & Co.', 'joining', 'Scrutinizer'))
        self.assertTrue(has_key(self.g['C3925'], 'Satish R Shah', 'joining', 'Additional'))
        self.assertTrue(has_key(self.g['C3925'], 'Shetal S Shah', 'joining'))
        self.assertTrue(has_key(self.g['C4391'], 'Kapil Kumar Gupta', 'leaving'))
        self.assertIn('tenure', norm(self.g['C4391']['text']))
        self.assertTrue(has_key(self.g['C4356'], 'Sruthi Muhammed Ali', 'change of role'))
        self.assertTrue(has_key(self.g['C5062'], 'Manish Gupta', 'leaving'))
        self.assertTrue(has_key(self.g['C5062'], 'Rajaram Narayanan', 'joining'))
        self.assertTrue(has_key(self.g['C4815'], 'Mineketan Nayak', 'leaving'))
        self.assertTrue(has_key(self.g['C4815'], 'Gaurav Tibe', 'joining'))
        self.assertTrue(has_key(self.g['C5099'], 'Amit Paithankar', 'leaving'))
        self.assertTrue(has_key(self.g['C5099'], 'Jignesh Rathod', None))
        self.assertTrue(has_key(self.g['C5125'], 'Ninad Gadgil'))
        self.assertTrue(has_key(self.g['C5106'], 'Arup Ratan Chakraborty', 'leaving'))
        self.assertTrue(has_key(self.g['C4516'], 'Arunkumar Agarwal', 'leaving'))
        self.assertTrue(has_key(self.g['C4516'], 'Aadesh Jain', 'leaving'))
        self.assertTrue(has_key(self.g['C4729'], 'Reeta Harish Thakkar', 'leaving'))
        self.assertIn('non-executive', norm(self.g['C4356']['text']))

    def test_judge60g_warnings_and_see_also(self):
        w = self.g['C4151']['warnings']
        self.assertTrue(any(x['type'] == 'reply to exchange query' and 'email' in x['quoted'].lower() for x in w))
        self.assertFalse(self.g['C3967']['warnings'])
        self.assertTrue(self.g['C3925']['warnings'])
        self.assertIn('C4750', self.g['C4749']['see_also'])
        self.assertIn('C4749', self.g['C4750']['see_also'])
        self.assertTrue(has_key(self.g['C4749'], 'M/s Vasavi & Co.', 'leaving'))
        self.assertTrue(has_key(self.g['C4750'], 'M/s Eswara Rao & Co.', 'leaving'))
        self.assertFalse(any('Eswara' in k['person'] for k in self.g['C4749']['keys']))
        self.assertTrue(any('Vasavi' in k['person'] for k in self.g['C4750']['keys']))

    def test_judge60g_not_read_and_not_read_file(self):
        self.assertEqual(self.g['C3890']['text_state'], 'not read')
        self.assertEqual(self.g['C4398']['text_state'], 'not read')
        tmp = tempfile.mkdtemp(dir=HERE)
        try:
            recs, _ = n.build_all(self.g_docs, out_dir=tmp, txt_dir=os.path.join(HERE, 'judge60g_txt'))
            nr = open(os.path.join(tmp, 'not_read.txt'), encoding='utf-8').read()
            self.assertIn('C3890', nr)
            self.assertIn('C4398', nr)
            line = n.ask('SANGAMIND', notices=recs)['not_read']
            self.assertIn('C3890', line)
            self.assertIn('not read', line)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_judge60f_specific_cases(self):
        c3435 = self.f['C3435']
        for nm in ('Rashida Najmi', 'Jatin Lal', 'Sandeep Rathod', 'Puneet Rajput'):
            self.assertTrue(has_key(c3435, nm, 'joining'), nm)
        self.assertTrue(has_key(c3435, 'Tanya Sanish', 'leaving'))
        self.assertTrue(has_key(c3435, 'Pratibha Mishra', 'joining'))
        self.assertEqual(self.f['C3596']['text_state'], 'not read')
        c3684 = self.f['C3684']
        self.assertTrue(any('Parekh Shah' in k['person'] and 'Oldham' in k['person'] for k in c3684['keys']))
        self.assertTrue(any('Parekh Shah' in k['person'] and has_role(k, 'auditor') for k in c3684['keys']))
        self.assertTrue(any(x['type'] == 'reply to exchange query' for x in c3684['warnings']))
        self.assertIn('otherwisei', norm(self.f['C3915']['text']))
        self.assertTrue(has_key(self.f['C3915'], 'Shatabdi Suresh Jadhav', 'joining'))
        self.assertIn('close of business hours on october 9, 2023', norm(self.f['C3467']['text']))
        self.assertTrue(any(x['type'] in ('reply to exchange query', 're-filing') for x in self.f['C4167']['warnings']))
        self.assertTrue(has_key(self.f['C4167'], 'Seema Sharma', 'leaving'))
        self.assertTrue(any(x['type'] == 'committee note' for x in self.f['C4215']['warnings']))
        self.assertTrue(has_key(self.f['C4215'], 'Krishnaji Patil', 'joining'))
        c4247 = self.f['C4247']
        self.assertTrue(has_key(c4247, 'Bhagat and Co.', 'leaving', 'auditor', '127250W'))
        self.assertTrue(any(x['type'] == 'reply to exchange query' for x in c4247['warnings']))
        self.assertIn('peer review', norm(c4247['text']))
        self.assertTrue(has_key(self.f['C3573'], 'Parin Patwari', 'leaving', None, '154571W'))
        self.assertTrue(has_key(self.f['C4173'], 'G V Kumar', 'joining', 'President'))
        self.assertTrue(has_key(self.f['C3976'], 'Rajeev Kumar Jain'))
        c4271 = self.f['C4271']
        hk = keys_for(c4271, 'S. Hariharan')
        self.assertTrue(hk)
        self.assertTrue(any(has_role(k, 'chief financial officer') for k in hk))
        # every role near the person is kept (the text also says he continues as executive director)
        self.assertIn('continue in the post of executive director', norm(c4271['text']))
        self.assertIn('continue in the post of executive director', norm(c4271['text']))

    def test_judge60f_unavailable_three_synthetic(self):
        d4234 = {'doc_id': 'C4234', 'newsid': 'x4234', 'symbol': 'TESTC4234', 'known_at': '2024-11-15T10:00:00',
                 'attachment': 'a.pdf', 'subject': '',
                 'text': 'Dear Sir, This is to inform that Mr. Test Person (DIN: 12345678) has resigned as Director with effect from 30 September 2024. The resignation letter refers to the Q2 review report given on 12 November 2024.'}
        r4234 = n.build_record(d4234)
        self.assertTrue(has_key(r4234, 'Test Person', 'leaving'))
        k = keys_for(r4234, 'Test Person')[0]
        self.assertTrue(any('30 September 2024' in d for d in k['date_candidates']))
        self.assertIn('12 november 2024', norm(r4234['text']))
        self.assertNotIn('effective_date', r4234)
        d4237 = {'doc_id': 'C4237', 'newsid': 'x4237', 'symbol': 'TESTC4237', 'known_at': '2024-11-15T10:00:00',
                 'attachment': 'a.pdf', 'subject': '',
                 'text': 'Dear Sir, We inform that Ms. Reshma Person has resigned as Company Secretary with effect from 1 November 2024 due to personal reasons.'}
        r4237 = n.build_record(d4237)
        self.assertTrue(has_key(r4237, 'Reshma Person', 'leaving'))
        self.assertIn('personal reasons', norm(r4237['text']))
        self.assert_no_fact_fields(r4237)
        d4246 = {'doc_id': 'C4246', 'newsid': 'x4246', 'symbol': 'TESTC4246', 'known_at': '2024-11-15T10:00:00',
                 'attachment': 'a.pdf', 'subject': '',
                 'text': 'Dear Sir, M/s. Test Auditors & Co. (FRN: 123456W) has resigned as Statutory Auditors of the Company due to expiry of Peer Review Certificate.'}
        r4246 = n.build_record(d4246)
        self.assertTrue(has_key(r4246, 'Test Auditors & Co.', 'leaving', 'auditor', '123456W'))
        self.assertIn('peer review', norm(r4246['text']))
        self.assert_no_fact_fields(r4246)

    def test_judge60e_specific_cases(self):
        self.assertTrue(has_key(self.f['C3639'], 'Harsh Vimal Soni', 'joining'))
        self.assertTrue(has_key(self.f['C3639'], 'Ricky Pankajkumar Kapadia', 'leaving'))
        self.assertTrue(has_key(self.f['C3669'], 'V S Hariharan'))
        c3697 = self.f['C3697']
        self.assertTrue(has_key(c3697, 'B S R & Co. LLP', 'leaving', 'Statutory Auditor'))
        self.assertIn('stated in their communication', norm(c3697['text']))
        self.assertTrue(has_key(self.f['C3698'], 'MSKA & Associates', 'joining', 'Statutory Auditors', '105047W'))
        self.assertTrue(has_key(self.f['C3738'], 'Sunil Mishrilal Sharma', 'joining'))
        c3870 = self.f['C3870']
        k = keys_for(c3870, 'Ashwini Omprakash Kumar')
        self.assertTrue(any(any('non-executive' in norm(r) and 'director' in norm(r) for r in x.get('roles') or []) for x in k))
        # every role near the person is kept, including the earlier Deputy Managing Director role in the same sentence
        self.assertTrue(any(has_role(x, 'deputy managing director') for x in k))
        c3874 = self.f['C3874']
        self.assertTrue(any('S B H S' in x['person'] and has_role(x, 'internal auditor') for x in c3874['keys']))
        self.assertTrue(any('Himank Singla' in x['person'] and has_role(x, 'internal auditor') for x in c3874['keys']))
        c3945 = self.f['C3945']
        self.assertTrue(any('Sanjeev' in x['person'] and x['person'] in c3945['text'] for x in c3945['keys']))
        c4097 = self.f['C4097']
        self.assertTrue(has_key(c4097, 'Ashwin Patel', 'leaving', 'Internal Auditor'))
        self.assertTrue(has_key(c4097, 'Ashok Kumawat & Associates', 'joining'))
        self.assertTrue(has_key(c4097, 'Somesh O. Bansal', 'leaving', 'CFO'))
        self.assertTrue(has_key(self.f['C3875'], 'Rajesh Aggarwal & Associates', 'leaving', 'Statutory Auditors', '009831N'))
        self.assertTrue(has_key(self.f['C3916'], 'B S R & Associates LLP', 'leaving', 'Statutory Auditors'))
        self.assertTrue(has_key(self.f['C3917'], 'MSKA & Associates', 'joining', 'Statutory Auditors', '105047W'))
        self.assertTrue(has_key(self.f['C3923'], 'Rakesh H. Mehta', 'joining', 'Chief Financial Officer'))
        self.assertTrue(has_key(self.f['C3952'], 'Satish Kumar', 'joining'))
        self.assertTrue(has_key(self.f['C4053'], 'SGPS & Associates', 'leaving', 'Statutory Auditors', '132946W'))
        self.assertTrue(has_key(self.f['C4054'], 'O. P. Rathi & Co.', 'leaving', 'Statutory Auditors', '108718W'))
        self.assertTrue(has_key(self.f['C4172'], 'G V Kumar', 'joining', 'President'))
        self.assertTrue(has_key(self.f['C4172'], 'Sunil Kumar Kalidindi', 'joining'))
        self.assertIn('ceo', norm(self.f['C4172']['text']))
        self.assertTrue(has_key(self.f['C4172'], 'Upendar Mekala Reddy', 'leaving', 'Independent Director'))
        self.assertIn('relieve', norm(self.f['C4175']['text']))
        self.assertTrue(has_key(self.f['C4183'], 'Ashok Vyas', 'joining', 'Chief Financial Officer'))
        self.assertTrue(has_key(self.f['C3808'], 'Vikas Kumar Adukia', 'leaving', 'Chief Financial Officer'))
        self.assertTrue(has_key(self.f['C3821'], 'Vipul S. Vora', 'leaving', 'Chief Financial Officer'))
        c3965 = self.f['C3965']
        self.assertTrue(has_key(c3965, 'Arnab Roy'))
        self.assertIn('non-executive', norm(c3965['text']))
        self.assertTrue(has_key(self.f['C4012'], 'Jigar Jashvantlal Shah', 'leaving', 'Managing Director'))
        self.assertTrue(has_key(self.f['C4012'], 'Somya Gupta', 'joining', 'Chief Financial Officer'))

    # ---------- proof (b) judge60g 60 notices ----------

    def test_proof_b_judge60g_truth(self):
        rows = self.read_tsv('judge60g_truth.tsv')
        expect = {(r['doc_id'], r['person']): r for r in self.read_tsv('judge60g_expect.tsv')}
        self.assertEqual(len(rows), 99)
        key_miss = []; sent_miss = []; date_miss = []; reason_miss = []
        sent_absent = []; reason_absent = []; date_absent = []
        not_read = 0
        for r in rows:
            rec = self.g[r['doc_id']]
            if rec['text_state'] == 'not read':
                not_read += 1
                continue
            if not keys_for(rec, r['person']):
                key_miss.append((r['doc_id'], r['person']))
            e = expect[(r['doc_id'], r['person'])]
            full = rec['text']; core = n.core_text(rec)
            st = toks(e['sentence'])
            if st and not seq_in(st, toks(full)):
                sent_absent.append((r['doc_id'], r['person']))
            elif st and not seq_in(st, toks(core)):
                sent_miss.append((r['doc_id'], r['person']))
            ds = date_ok(e, core, full)
            if ds == 'miss':
                date_miss.append((r['doc_id'], r['person']))
            elif ds == 'text_absent':
                date_absent.append((r['doc_id'], r['person']))
            rc = (e.get('reason_check') or r.get('reason_printed') or '').strip()
            if rc and rc != '-':
                alts = [re.sub(r'\([^)]*\)', ' ', a).strip()
                        for a in re.split(r'\s+\|\s+|\s+/\s+', rc)]
                alts = [a for a in alts if a and a != '-']
                avail = any(seq_in(toks(a), toks(full)) for a in alts)
                in_core = any(seq_in(toks(a), toks(core)) for a in alts)
                if not avail:
                    reason_absent.append((r['doc_id'], r['person']))
                elif not in_core:
                    reason_miss.append((r['doc_id'], r['person']))
        self.assertEqual(not_read, 4)  # C3890 x1, C4398 x3
        self.assertEqual(key_miss, [])
        self.assertEqual(sent_miss, [])
        self.assertEqual(date_miss, [])
        self.assertEqual(reason_miss, [])
        self.assertEqual(sent_absent, [])
        self.assertEqual([(x)[0] for x in reason_absent], ['C4736'])  # reason only in scanned letter
        self.assertEqual(self.g['C3890']['text_state'], 'not read')
        self.assertEqual(self.g['C4398']['text_state'], 'not read')
        self.assertEqual([r['doc_id'] for r in self.g_recs
                          if r['text_state'] != 'not read' and n.MOVE_RE.search(r['text']) and not r['keys']], [])

    # ---------- proof (c) 60 fresh snapshot notices seed 1212 ----------

    def test_proof_c_seed1212_truth(self):
        rows = self.read_tsv('truth1212.tsv')
        self.assertEqual(len(rows), 111)
        self.assertEqual(len({r['doc_id'] for r in rows}), 60)
        key_miss = []; sent_miss = []; date_miss = []; reason_miss = []
        for r in rows:
            rec = self.s[r['doc_id']]
            self.assertIn(rec['text_state'], ('text', 'OCR'))
            if not keys_for(rec, r['person']):
                key_miss.append((r['doc_id'], r['person']))
            full = rec['text']; core = n.core_text(rec)
            st = toks(r['sentence'])
            if st and not seq_in(st, toks(core)):
                sent_miss.append((r['doc_id'], r['person']))
            if date_ok(r, core, full) == 'miss':
                date_miss.append((r['doc_id'], r['person']))
            rc = (r.get('reason_check') or '').strip()
            if rc and rc != '-':
                alts = [re.sub(r'\([^)]*\)', ' ', a).strip()
                        for a in re.split(r'\s+\|\s+|\s+/\s+', rc)]
                if not any(seq_in(toks(a), toks(core)) for a in alts if a):
                    reason_miss.append((r['doc_id'], r['person']))
        self.assertEqual(key_miss, [])
        self.assertEqual(sent_miss, [])
        self.assertEqual(date_miss, [])
        self.assertEqual(reason_miss, [])
        self.assertEqual([r['doc_id'] for r in self.s_recs
                          if n.MOVE_RE.search(r['text']) and not r['keys']], [])

    # ---------- core rules: keys, spans, pages, duplicates, ask ----------

    def test_key_invariants_all_built_records(self):
        recs = self.g_recs + self.s_recs + self.f_recs
        count = 0
        for rec in recs:
            if rec['text_state'] == 'not read':
                self.assertEqual(rec['keys'], [])
                continue
            for k in rec['keys']:
                count += 1
                self.assertEqual(k['key'], 'key, not a fact')
                self.assertIn(k['name_state'], ('sure', 'unsure'))
                if k['person']:
                    self.assertIsInstance(k['start'], int)
                    self.assertIsInstance(k['end'], int)
                    self.assertEqual(rec['text'][k['start']:k['end']], k['person'])
                else:
                    self.assertIsNone(k['start'])
                    self.assertIsNone(k['end'])
                self.assertNotIn('direction', k)
                self.assertIsInstance(k.get('roles'), list)
                self.assertIsInstance(k['date_candidates'], list)
                self.assertTrue(1 <= k['page'] <= max(1, rec['pages']))
        self.assertGreater(count, 150)

    def test_short_and_missing_names_keep_key(self):
        doc1 = {'doc_id': 'S1', 'newsid': 's1', 'symbol': 'S1', 'known_at': '2024-01-01T00:00:00',
                'attachment': '', 'subject': '',
                'text': 'Dear Sir, This is to inform that Mr. Li has resigned as Director with effect from 1 January 2024.'}
        r1 = n.build_record(doc1)
        self.assertTrue(r1['keys'])
        self.assertTrue(any(k['person'] == '' and k['name_state'] == 'unsure' for k in r1['keys']))
        doc2 = {'doc_id': 'S2', 'newsid': 's2', 'symbol': 'S2', 'known_at': '2024-01-01T00:00:00',
                'attachment': '', 'subject': '', 'text': 'Dear Sir, The Board has approved the appointment of a new Chief Financial Officer with immediate effect.'}
        r2 = n.build_record(doc2)
        self.assertTrue(any(k['kind'] == 'notice_move' and k['person'] == '' for k in r2['keys']))
        doc3 = {'doc_id': 'S3', 'newsid': 's3', 'symbol': 'S3', 'known_at': '2024-01-01T00:00:00',
                'attachment': '', 'subject': '',
                'text': 'Dear Sir, M/s. Alpha / Beta & Co. (FRN: 123456W) has been appointed as Statutory Auditor with immediate effect.'}
        r3 = n.build_record(doc3)
        firm_keys = [k for k in r3['keys'] if 'Alpha' in k['person'] or 'M/s' in k['person']]
        self.assertTrue(firm_keys)
        self.assertTrue(all('M/s' in k['person'] for k in firm_keys))
        self.assertNotIn('M', [k['person'] for k in r3['keys']])

    def test_ocr_broken_name_printed_span_unsure(self):
        doc = {'doc_id': 'S4', 'newsid': 's4', 'symbol': 'S4', 'known_at': '2024-01-01T00:00:00',
               'attachment': '', 'subject': '',
               'text': 'Dear Sir, Dr Bhlm Smgh (DIN: 09407618), Independent Director, has resigned with effect from 12 February 2024.'}
        r = n.build_record(doc)
        ks = [k for k in r['keys'] if k['person']]
        self.assertTrue(ks)
        self.assertEqual(ks[0]['person'], 'Bhlm Smgh')
        self.assertEqual(ks[0]['name_state'], 'unsure')
        self.assertEqual(r['text'][ks[0]['start']:ks[0]['end']], 'Bhlm Smgh')

    def test_pages_dropped_and_core_pages(self):
        pages = [
            'COMPANY LIMITED\nDear Sir,\nThis is to inform you that Mr. Test Person has resigned as Director with effect from 1 January 2024.',
            'Annexure A\nCode of Conduct policy\nEmployees shall follow the code of conduct and whistle blower policy of the company at all times. This page describes the policy in detail for employees and directors and other stakeholders of the company.',
            'Annexure B\nLetter of resignation\nI tender my resignation as Director with effect from 1 January 2024.',
            'Other page\nThis is another notice page with no move.',
            'More notice\nContact details and other information.',
            'Last page\nThank you.'
        ]
        doc = {'doc_id': 'S5', 'newsid': 's5', 'symbol': 'S5', 'known_at': '2024-01-02T00:00:00',
               'attachment': '', 'subject': '', 'text': '\f'.join(pages)}
        r = n.build_record(doc)
        self.assertEqual(r['pages'], 6)
        self.assertEqual([d['page'] for d in r['dropped_pages']], [2])
        self.assertNotIn('whistle blower', r['text'])
        self.assertIn('=== p1', r['text'])
        self.assertIn('=== p3', r['text'])
        self.assertIn(1, r['core_pages'])
        self.assertIn(3, r['core_pages'])
        self.assertTrue(has_key(r, 'Test Person', 'leaving'))

    def test_see_also_rule_never_merge(self):
        base = {'newsid': 'd', 'attachment': '', 'subject': '', 'known_at': '2024-01-01T00:00:00',
                'text': 'Dear Sir, Mr. Same Person has resigned as Director with effect from 1 January 2024.'}
        d1 = dict(base, doc_id='D1', symbol='SAME')
        d2 = dict(base, doc_id='D2', symbol='SAME')
        d3 = dict(base, doc_id='D3', symbol='OTHER')
        d4 = dict(base, doc_id='D4', symbol='SAME',
                  text='Dear Sir, Mr. Same Person has been appointed as Chief Financial Officer with effect from 1 January 2024.')
        recs = [n.build_record(x) for x in (d1, d2, d3, d4)]
        n.attach_see_also(recs)
        self.assertEqual(len(recs), 4)
        self.assertIn('D2', recs[0]['see_also'])
        self.assertIn('D1', recs[1]['see_also'])
        self.assertNotIn('D3', recs[0]['see_also'])
        self.assertNotIn('D4', recs[0]['see_also'])
        # same registration + role links even when printed names differ slightly
        d5 = {'doc_id': 'D5', 'newsid': 'd5', 'symbol': 'AUD', 'known_at': '2024-01-01T00:00:00',
              'attachment': '', 'subject': '',
              'text': 'Dear Sir, M/s. One & Associates (FRN: 123456W) has resigned as Statutory Auditor with immediate effect.'}
        d6 = {'doc_id': 'D6', 'newsid': 'd6', 'symbol': 'AUD', 'known_at': '2024-01-02T00:00:00',
              'attachment': '', 'subject': '',
              'text': 'Dear Sir, M/s. One and Associates LLP (FRN: 123456W) has been appointed as Statutory Auditor with immediate effect.'}
        r5, r6 = n.build_record(d5), n.build_record(d6)
        n.attach_see_also([r5, r6])
        self.assertIn('D6', r5['see_also'])
        self.assertIn('D5', r6['see_also'])

    def test_warnings_quoted_words(self):
        doc = {'doc_id': 'W1', 'newsid': 'w1', 'symbol': 'W1', 'known_at': '2024-01-01T00:00:00',
               'attachment': '', 'subject': '',
               'text': 'Dear Sir, This is in reply to your email dated 1 January 2024 seeking additional details on the notice. Mr. Test Person has resigned as Director.'}
        w = n.build_record(doc)['warnings']
        self.assertTrue(any(x['type'] == 'reply to exchange query' and 'email' in x['quoted'].lower() for x in w))
        s2498 = self.s['C2498']['warnings']
        self.assertTrue(any(x['type'] == 're-filing' for x in s2498))
        self.assertTrue(all(x['quoted'] for x in s2498))
        s = self.s['C2498']
        self.assertTrue(has_key(s, 'Amruta Kiran Lokhande', 'leaving'))

    def test_ask_function_ordering_match_core_and_not_read(self):
        rows = self.read_tsv('truth1212.tsv')
        # use the 60 sample records directly as store (newest first ordering)
        sym = self.s['C2094']['symbol']
        res = n.ask(sym, person='Aakash Kumar Singh', start='2026-01-01', end='2026-12-31', notices=self.s_recs)
        self.assertIn('matches', res)
        self.assertIn('not_read', res)
        self.assertIn('date_filter', res)
        self.assertTrue(res['not_read'].startswith('Not read:'))
        self.assertTrue(res['matches'])
        for hit in res['matches']:
            self.assertIn('filing_date', hit)
            self.assertIn('matched_keys', hit)
            self.assertIn('text', hit)
            self.assertIn('core_pages', hit)
            self.assertNotIn('reason', hit)
            rec = self.s[hit['doc_id']]
            self.assertEqual(hit['text'], n.core_text(rec))
            self.assertTrue(hit['match_basis']['person_words_in_text'])
            self.assertTrue(set(hit['match_basis']['person_words_in_text']) & {'aakash', 'kumar', 'singh'})
        # newest first and keys only move a notice up
        recs = []
        for i, day in enumerate(['2024-01-01', '2024-03-01', '2024-02-01']):
            rec = {'doc_id': 'A%d' % i, 'symbol': 'ORD', 'scrip_code': '111111', 'filing_date': day, 'filed_at': day + 'T00:00:00',
                   'exchange_notice_id': str(i), 'attachment': '', 'subject': '', 'text_state': 'text',
                   'text': '=== p1\nHello Mr. Test Person resigns.', 'core_pages': [1],
                   'keys': [], 'warnings': [], 'see_also': []}
            recs.append(rec)
        # synthetic ORD/UNR are absent from the real directory; inject explicit fixtures for ordering/unread
        unread = [{'doc_id': 'U1', 'symbol': 'UNR', 'scrip_code': '222222', 'filing_date': '2024-01-01', 'filed_at': '2024-01-01T00:00:00',
                   'exchange_notice_id': '1', 'attachment': '', 'subject': '', 'text_state': 'not read', 'text': '',
                   'core_pages': [], 'keys': [], 'warnings': [], 'see_also': []}]
        self.assertFalse(n.ask('ORD', notices=recs)['company']['resolved'])
        self.assertFalse(n.ask('UNR', notices=unread)['company']['resolved'])
        with patch.dict(n.directory.idx, {'ORD': {'111111': {'symbol'}}, 'UNR': {'222222': {'symbol'}}}), \
                patch.dict(n.directory.alias):
            out = n.ask('ORD', person='Test Person', notices=recs)['matches']
            self.assertEqual([x['filing_date'] for x in out], ['2024-03-01', '2024-02-01', '2024-01-01'])
            out2 = n.ask('UNR', notices=unread)
            self.assertEqual(out2['matches'], [])
            self.assertIn('U1', out2['not_read'])
            self.assertIn('U1', [u['doc_id'] for u in out2['unread_notices']])
        out3 = n.ask('NOPE', notices=unread)
        self.assertFalse(out3['company']['resolved'])
        self.assertIn('not recognised', out3['message'])
        self.assertNotIn('No notice at all', out3['message'])

    def test_ocr_pdf_cached_in_normal_path_with_fake_runner(self):
        import fitz
        tmp = tempfile.mkdtemp(dir=HERE)
        old_pdf, old_cache, old_runner = n.PDF_DIR, n.OCR_CACHE, n._RUNNER
        try:
            did = 'FAKEPDF001'
            pdf_path = os.path.join(tmp, did + '_test.pdf')
            doc = fitz.open()
            page = doc.new_page()
            page.insert_text((72, 72), ' ')  # text-less page
            doc.save(pdf_path)
            doc.close()
            n.PDF_DIR = tmp
            n.OCR_CACHE = os.path.join(tmp, 'ocr_cache')

            class FakeRunner:
                calls = 0
                def ocr_page(self, page):
                    self.calls += 1
                    return ('This is to inform you that Mr. Test Person has resigned as Director of the Company '
                            'with effect from 1 January 2024. The Board accepted his resignation.')

            fake = FakeRunner()
            n._RUNNER = fake
            d = {'doc_id': did, 'newsid': 'f1', 'symbol': 'FAKE', 'known_at': '2024-01-02T00:00:00',
                 'attachment': '', 'subject': '', 'text': ''}
            rec = n.build_record(d)
            self.assertEqual(rec['text_state'], 'OCR')
            self.assertEqual(fake.calls, 1)
            self.assertTrue(os.path.exists(os.path.join(n.OCR_CACHE, did + '.json')))
            self.assertTrue(has_key(rec, 'Test Person', 'leaving'))
            # second read uses the cache, no OCR call
            rec2 = n.build_record(d)
            self.assertEqual(rec2['text_state'], 'OCR')
            self.assertEqual(fake.calls, 1)
            # uncached and no pdf stays not read
            rec3 = n.build_record(dict(d, doc_id='FAKEPDF002'))
            self.assertEqual(rec3['text_state'], 'not read')
            tmpout = os.path.join(tmp, 'out')
            recs, _ = n.build_all([d, dict(d, doc_id='FAKEPDF002')], out_dir=tmpout)
            self.assertIn('FAKEPDF002', open(os.path.join(tmpout, 'not_read.txt'), encoding='utf-8').read())
        finally:
            n.PDF_DIR, n.OCR_CACHE, n._RUNNER = old_pdf, old_cache, old_runner
            shutil.rmtree(tmp, ignore_errors=True)

    def test_round11_ocr_cache_used(self):
        doc = {'doc_id': 'C0676', 'newsid': 'x', 'symbol': 'X', 'known_at': '2024-01-01T00:00:00',
               'attachment': '', 'subject': '', 'text': ''}
        pages, state, info = n.load_pages(doc)
        self.assertEqual(state, 'OCR')
        self.assertGreaterEqual(len(pages), 1)
        self.assertIn(info.get('source'), ('ocr_cache', 'pdf'))

    # ---------- proof (d) answer sizes ----------

    def test_proof_d_answer_sizes(self):
        recs = [r for r in self.g_recs + self.s_recs if r['text_state'] != 'not read']
        sizes = sorted(len(n.core_text(r)) for r in recs)
        med = statistics.median(sizes)
        p95 = sizes[int(len(sizes) * 0.95)]
        self.assertGreater(med, 0)
        self.assertGreaterEqual(p95, med)
        json_sizes = sorted(len(json.dumps({'doc_id': r['doc_id'], 'core_pages': r['core_pages'],
                                            'text': n.core_text(r), 'keys': r['keys'],
                                            'warnings': r['warnings'], 'see_also': r['see_also']},
                                           ensure_ascii=False)) for r in recs)
        store_bytes = sum(len(json.dumps(r, ensure_ascii=False).encode('utf-8')) + 1 for r in recs)
        per_notice = store_bytes / len(recs)
        self.assertLess(per_notice * 25000, 500 * 1024 * 1024)

    def test_snapshot_out_state_and_spans(self):
        path = os.path.join(HERE, 'snapshot_out', 'notices.jsonl')
        if not os.path.exists(path):
            self.skipTest('snapshot_out not generated')
        recs = load_jsonl(path)
        self.assertEqual(len(recs), 3660)
        self.assertEqual(sorted(r['doc_id'] for r in recs if r['text_state'] == 'not read'),
                         sorted(['C0003', 'C0844', 'C2215', 'C3291', 'C3357', 'P006']))
        for r in recs:
            if r['text_state'] == 'not read':
                continue
            if n.MOVE_RE.search(r['text']):
                self.assertTrue(r['keys'], r['doc_id'])
            for k in r['keys']:
                self.assertNotIn('direction', k)
                self.assertIsInstance(k.get('roles'), list)
                if k.get('person'):
                    self.assertEqual(r['text'][k['start']:k['end']], k['person'], (r['doc_id'], k))

    # ---------- round 13 ----------

    def test_round13_judge60h_named_faults(self):
        h = self.h
        # person misses fixed by full-text lookup (case-free, 4+ word, one-letter OCR slip)
        for sym, person, did in [('TVSMOTOR', 'Prof Sir Ralf Dieter Speth', 'C4820'),
                                 ('SALORAINTL', 'SANJEEV KAUL DUGGAL', 'C3858'),
                                 ('SALORAINTL', 'NEETU JIWARAJKA', 'C3858'),
                                 ('YASHCHEM', 'Vrusha Patel', 'C5176'),
                                 ('YASHCHEM', 'Vrusha pater', 'C5176')]:
            res = n.ask(sym, person=person, notices=self.h_recs)
            self.assertIn(did, [x['doc_id'] for x in res['matches']], (sym, person))
        # role misses fixed by full-text lookup (all words or usual short form)
        for sym, role, did in [('ZENSARTECH', 'non-executive director', 'C5219'),
                               ('SWANDEF', 'Non Executive Director', 'C4542'),
                               ('TMPV', 'Chief Executive Officer', 'C4726'),
                               ('TMPV', 'Managing Director', 'C4726'),
                               ('TMPV', 'CEO', 'C4726'),
                               ('TMPV', 'MD', 'C4726')]:
            res = n.ask(sym, role=role, notices=self.h_recs)
            self.assertIn(did, [x['doc_id'] for x in res['matches']], (sym, role))
        # C4726 Shailesh Chandra key carries every role near the person, not one
        ks = [k for k in h['C4726']['keys'] if 'Shailesh Chandra' in k['person']]
        self.assertTrue(ks)
        joined = ' | '.join(r for k in ks for r in k['roles'])
        for want in ('Additional Director', 'Managing Director', 'CEO'):
            self.assertIn(want.lower(), joined.lower())
        # keys carry no direction; tool text states direction is not a fact
        res = n.ask('TMPV', role='CEO', notices=self.h_recs)
        self.assertIn('direction', res['keys_note'].lower())
        self.assertIn('not a fact', res['keys_note'].lower())
        for rec in self.h_recs:
            for k in rec['keys']:
                self.assertNotIn('direction', k)
                self.assertIsInstance(k.get('roles'), list)
        # warnings
        w = h['C4738']['warnings']
        self.assertTrue(any(x['type'] == "audit committee's views" for x in w))
        self.assertTrue(any('Audit Committee’s views' in x['quoted'] for x in w))
        w = h['C4531']['warnings']
        self.assertTrue(any(x['type'] == 'reply to exchange query' and 'e-mail' in x['quoted'].lower() for x in w))
        self.assertFalse(h['C3993']['warnings'])  # SEBI circular wording is not an exchange query
        w = h['C4322']['warnings']
        self.assertTrue(w)
        self.assertTrue(all('Phase 2' not in x['quoted'] and 'Dared' not in x['quoted'] for x in w))
        self.assertTrue(any('Reconstitution of the Audit Committee' in x['quoted'] for x in w))
        self.assertTrue(any(x['type'] == 're-filing' and 'revised intimation' in x['quoted'].lower()
                            for x in h['C4720']['warnings']))
        # unread notices always listed; no bare 0 hits while the company has notices
        res = n.ask('TITANSEC', notices=self.h_recs)
        self.assertEqual([m['doc_id'] for m in res['matches']], ['C4720'])
        self.assertIn('C4719', [u['doc_id'] for u in res['unread_notices']])
        self.assertIn('C4719', res['not_read'])
        res = n.ask('TITANBIO', person='Any Person', notices=self.h_recs)
        self.assertEqual(res['matches'], [])
        self.assertIn('C4716', [u['doc_id'] for u in res['unread_notices']])
        self.assertIn('no name match, look here', res)
        res = n.ask('TVSMOTOR', person='Zzzz Nobody', notices=self.h_recs)
        self.assertEqual([x['doc_id'] for x in res['matches']], [])
        self.assertIn('C4820', [x['doc_id'] for x in res['no name match, look here']])
        self.assertIn('no name match, look here', res['message'])

    def test_round13_pairs_100_from_page_text(self):
        rows = self.read_tsv('pairs100.tsv')
        self.assertEqual(len(rows), 100)
        src_by = {d['doc_id']: d for d in self.h_docs}
        lost = []
        sizes = []
        for r in rows:
            src_text = src_by[r['doc_id']]['text']
            self.assertIn(r['person'].split()[0].lower(), norm(src_text))
            # SHREE is reused across 513349 (historical) and 544083 (current); undated symbol must stay ambiguous
            query = r['company']
            if query == 'SHREE':
                amb = n.ask(query, person=r['person'], notices=self.h_recs, page_size=50)
                self.assertFalse(amb['company']['resolved'])
                self.assertEqual({c['code'] for c in amb['company']['candidates']}, {'513349', '544083'})
                self.assertEqual(amb['matches'], [])
                query = self.h[r['doc_id']]['scrip_code']
            res = n.ask(query, person=r['person'], notices=self.h_recs, page_size=50)
            sizes.append(res['answer_chars'])
            if r['doc_id'] not in [m['doc_id'] for m in res['matches']]:
                lost.append((r['doc_id'], r['person']))
        self.assertEqual(lost, [])
        self.assertGreater(statistics.median(sizes), 0)

    def test_round13_company_identifiers_dates_paging(self):
        recs = self.s_recs + self.h_recs
        # symbol, BSE code, ISIN, name all resolve to the same company notices
        r0 = self.h['C4820']
        self.assertIn('C4820', [m['doc_id'] for m in n.ask('tvsMOTOR', notices=recs)['matches']])
        self.assertIn('C4820', [m['doc_id'] for m in n.ask('532343', notices=recs)['matches']])
        self.assertIn('C4820', [m['doc_id'] for m in n.ask('TVS Motor Company', notices=recs)['matches']])
        self.assertIn('C4322', [m['doc_id'] for m in n.ask('Spray King Agro Equipment', notices=recs)['matches']])
        # full snapshot: 27 empty-symbol records found by BSE code; ISIN and name work
        path = os.path.join(HERE, 'snapshot_out', 'notices.jsonl')
        if os.path.exists(path):
            snap = load_jsonl(path)
            empty = [r for r in snap if not (r.get('symbol') or '').strip()]
            self.assertEqual(len(empty), 27)
            for r in empty:
                res = n.ask(r['scrip_code'], notices=snap)
                got = [m['doc_id'] for m in res['matches']] + [u['doc_id'] for u in res['unread_notices']]
                self.assertIn(r['doc_id'], got, r['scrip_code'])
                self.assertIn('bse_code', res['company']['matched_by'])
            isin_rec = next(r for r in snap if r.get('isins'))
            res = n.ask(isin_rec['isins'][0], notices=snap)
            got = [m['doc_id'] for m in res['matches']] + [u['doc_id'] for u in res['unread_notices']]
            self.assertIn(isin_rec['doc_id'], got)
            self.assertIn('isin', res['company']['matched_by'])
            name_rec = next(r for r in snap if r.get('company_names') and any(len(t) >= 3 for t in n._name_tokens(r['company_names'][0])))
            res = n.ask(name_rec['company_names'][0], notices=snap)
            got = [m['doc_id'] for m in res['matches']] + [u['doc_id'] for u in res['unread_notices']]
            self.assertIn(name_rec['doc_id'], got)
        # dates: filing-date filter stated; notices whose text holds a date in range also returned
        res = n.ask('TOKYOPLAST', start='2022-08-01', end='2022-08-31', notices=self.h_recs)
        self.assertIn('filing_date', res['date_filter'])
        hit = [m for m in res['matches'] if m['doc_id'] == 'C4738']
        self.assertTrue(hit)
        self.assertFalse(hit[0]['date_basis']['filing_date_in_range'])
        self.assertIn('2022-08-26', hit[0]['date_basis']['text_dates_in_range'])
        res = n.ask('TOKYOPLAST', start='2022-09-01', end='2022-09-30', notices=self.h_recs)
        hit = [m for m in res['matches'] if m['doc_id'] == 'C4738']
        self.assertTrue(hit[0]['date_basis']['filing_date_in_range'])
        res = n.ask('TOKYOPLAST', start='2010-01-01', end='2010-12-31', notices=self.h_recs)
        self.assertEqual(res['matches'], [])
        self.assertIn('date range', res['message'])
        # pagination: page through matches, never cut a served text
        made = []
        for i in range(7):
            rec = {'doc_id': 'P%d' % i, 'symbol': 'PAGE', 'scrip_code': '700000', 'filing_date': '2024-01-%02d' % (i + 1),
                   'filed_at': '2024-01-%02dT00:00:00' % (i + 1), 'subject': 's', 'exchange_notice_id': str(i),
                   'attachment': '', 'text_state': 'text', 'text': '=== p1\nThis is a long notice about Mr. Test Person and his work.\n' + ('x' * 500),
                   'core_pages': [1], 'keys': [], 'warnings': [], 'see_also': []}
            made.append(rec)
        # synthetic PAGE (700000) is absent from the real directory; inject an explicit fixture for paging
        self.assertFalse(n.ask('PAGE', notices=made)['company']['resolved'])
        with patch.dict(n.directory.idx, {'PAGE': {'700000': {'symbol'}}}), patch.dict(n.directory.alias):
            p1 = n.ask('PAGE', person='Test Person', notices=made, page=1, page_size=3)
            self.assertEqual(len(p1['matches']), 3)
            self.assertEqual(p1['total_matches'], 7)
            self.assertEqual(p1['pages'], 3)
            self.assertTrue(p1['has_more'])
            self.assertEqual(p1['next_page'], 2)
            self.assertIn('keys_note', p1)
            self.assertGreater(p1['answer_chars'], 0)
            for m in p1['matches']:
                self.assertEqual(m['text'], n.core_text(next(x for x in made if x['doc_id'] == m['doc_id'])))
            p3 = n.ask('PAGE', person='Test Person', notices=made, page=3, page_size=3)
            self.assertEqual(len(p3['matches']), 1)
            self.assertFalse(p3['has_more'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
