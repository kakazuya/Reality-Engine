"""Tests for the identity + point-in-time side database (T-258 round 4).

Run after building:
    python -m reality_engine.scripts.identity_build
    python -m pytest reality_engine/tests/test_identity.py -q
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path

import duckdb

from reality_engine.identity_checks import run_sample_checks
from reality_engine.scripts import identity_build

FIXTURES = Path(__file__).resolve().parent / "fixtures/identity"
DB_PATH = Path(os.environ.get("REALITY_IDENTITY_DB", r"D:/RealityEngine/research/identity/identity.duckdb"))
REPO = Path(__file__).resolve().parents[2]
SOURCES = identity_build.DEFAULT_SOURCES


class IdentitySideDbTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not DB_PATH.exists():
            subprocess.run(
                [sys.executable, "-m", "reality_engine.scripts.identity_build", "--out", str(DB_PATH)],
                cwd=str(REPO), check=True)
        cls.con = duckdb.connect(str(DB_PATH), read_only=True)
        if identity_build.DEFAULT_SNAP.exists():
            cls.con.execute(f"ATTACH '{identity_build.DEFAULT_SNAP}' AS snap (READ_ONLY)")

    @classmethod
    def tearDownClass(cls):
        cls.con.close()

    def q(self, sql, params=None):
        return self.con.execute(sql, params or []).fetchall()

    def test_file_under_300mb(self):
        self.assertTrue(DB_PATH.exists())
        self.assertLessEqual(DB_PATH.stat().st_size / 1e6, 300.0)

    def test_required_objects(self):
        tables = {r[0] for r in self.q("SELECT table_name FROM duckdb_tables() WHERE NOT internal")}
        views = {r[0] for r in self.q("SELECT view_name FROM duckdb_views() WHERE NOT internal")}
        for t in ("security", "security_name", "security_isin_observed", "isin_change", "isin_change_audit",
                  "ended", "doubtful",
                  "source_fault", "placeholder_document_map", "trading_days", "source_files", "inventory",
                  "gap_report", "results_key_source", "results_key_usable", "results_key_public",
                  "results_facts_source", "results_date_quality", "check_results"):
            self.assertIn(t, tables)
        for v in ("results_key_known", "results_facts_known", "results_facts_public"):
            self.assertIn(v, views)
        self.q("SELECT * FROM results_key_on(DATE '2024-06-30') LIMIT 1")
        self.q("SELECT * FROM results_key_public_on(DATE '2024-06-30') LIMIT 1")
        self.q("SELECT * FROM results_facts_on(DATE '2024-06-30') LIMIT 1")
        self.q("SELECT * FROM results_facts_public_on(DATE '2024-06-30') LIMIT 1")

    def test_frozen_samples_unchanged(self):
        old = json.loads((FIXTURES / "samples_meta.json").read_text(encoding="utf-8"))
        r2 = json.loads((FIXTURES / "round2_meta.json").read_text(encoding="utf-8"))
        for name, digest in old["sha256"].items():
            self.assertEqual(hashlib.sha256((FIXTURES / name).read_bytes()).hexdigest(), digest, name)
        self.assertEqual(r2["restated_seed20270303"]["n"], 30)
        self.assertEqual(r2["restated_seed20270303"]["seed"], 20270303)
        self.assertEqual(r2["companies_seed20270304"]["counts"], {"changed_isin": 20, "reused": 20})
        self.assertEqual(r2["companies_seed20270304"]["seed"], 20270304)
        for name, digest in r2["restated_seed20270303"]["sha256"].items():
            self.assertEqual(hashlib.sha256((FIXTURES / name).read_bytes()).hexdigest(), digest, name)
        for name, digest in r2["companies_seed20270304"]["sha256"].items():
            self.assertEqual(hashlib.sha256((FIXTURES / name).read_bytes()).hexdigest(), digest, name)

    def test_frozen_sample_checks(self):
        rows = run_sample_checks(self.con, FIXTURES)
        by = {r[0]: r for r in rows}
        self.assertEqual(by["sample60_right"][1], 60)
        self.assertEqual(by["sample60_wrongly_joined"][1], 0)
        self.assertEqual(by["restated_seed20270303_public_key"][1], 30)
        self.assertEqual(by["restated_seed20270303_public_facts"][1], 30)
        self.assertEqual(by["restated_seed20270303_usable_after"][1], 30)
        self.assertGreaterEqual(by["restated_seed20270303_usable_before"][1], 29)
        self.assertEqual(by["period_start_in_key"][1], 1)
        for k in ("results_key_usable_visible_before_filing_date", "results_key_public_visible_before_filing_date",
                  "results_facts_usable_visible_before_filing_date", "results_facts_public_visible_before_filing_date"):
            self.assertEqual(by[k][1], 0, k)
        self.assertEqual(by["usable_from_rule_all_rows"][1], 0)
        self.assertEqual(by["usable_and_public_macros_distinct"][1], 1)
        self.assertEqual(by["seed20270304_changed_isin"][1], 20)
        self.assertEqual(by["seed20270304_reused_symbols_names"][1], 20)
        self.assertEqual(by["wrong_isin_blocks_swept"][1], 1)
        self.assertEqual(by["reviewer_isin_date_examples"][1], 4)
        self.assertEqual(by["isin_unsettled_counted"][1], 1)
        self.assertEqual(by["old_symbols_attached"][1], 1)
        self.assertEqual(by["placeholder_docs_mapped"][1], 1)
        self.assertEqual(by["r3_isin_named_cases"][1], 6)
        self.assertEqual(by["r3_isin_audit_whole_table"][1], 1)
        self.assertEqual(by["r3_in9_lines"][1], 1)
        self.assertEqual(by["r3_ended_excludes_listed_not_trading"][1], 1)
        self.assertEqual(by["r3_symbolchange_chains_closed"][1], 1)
        self.assertEqual(by["r4_date_meaning"][1], 1)
        self.assertEqual(by["r4_directed_intervals"][1], 22)
        self.assertEqual(by["r4_chain_terminal_every_security"][1], by["r4_chain_terminal_every_security"][2])
        self.assertEqual(by["r4_price_step_open_evidence"][1], by["r4_price_step_open_evidence"][2])
        self.assertIn("snapshot_attached=True", by["r4_chain_terminal_every_security"][3])
        self.assertEqual(by["alive_jan_2019_plausible"][1], 1)
        stored = {r[0]: (r[1], r[2]) for r in self.q("SELECT check_name, passed, total FROM check_results")}
        for name in by:
            if name in stored:
                self.assertEqual(stored[name], (by[name][1], by[name][2]), name)

    def test_fix1_wrong_isin_blocks(self):
        fault = self.q("SELECT table_name, symbol, date_from, date_to, wrong_isin, right_security_id, right_company "
                       "FROM source_fault ORDER BY table_name, symbol")
        nse = [r for r in fault if r[0] == "px_nse"]
        self.assertEqual(len(nse), 4)
        self.assertEqual({r[1] for r in nse}, {"CREATIVE", "FOCUS", "HSIL", "WORTH"})
        self.assertEqual({r[0] for r in fault}, {"px_nse", "px_daily"})
        for tbl, sym, d1, d2, wrong, right_sid, right_company in nse:
            self.assertIsNotNone(d1)
            self.assertLessEqual(d1, d2)
            self.assertTrue(right_company)
            sec = self.q("SELECT issuer_prefix, first_trade_nse FROM security WHERE security_id=?", [right_sid])[0]
            self.assertIsNotNone(sec[1], f"{sym}: right company must have NSE prices")
            # the wrong-ISIN company must not own the NSE symbol and has no NSE price rows from the bad block
            sym_owners = {r[0] for r in self.q(
                "SELECT DISTINCT security_id FROM security_name WHERE attr='nse_symbol' AND value=?", [sym])}
            self.assertEqual(sym_owners, {right_sid}, f"{sym} nse_symbol owners")
            wrong_sid = self.q("SELECT security_id FROM security WHERE issuer_prefix=?", [wrong[:7]])[0][0]
            self.assertNotEqual(wrong_sid, right_sid)
            self.assertEqual(self.q("SELECT first_trade_nse FROM security WHERE security_id=?", [wrong_sid])[0][0], None,
                             f"{sym}: wrong-ISIN company must have no NSE rows")
            # rows are kept with the symbol's company and listed in doubtful
            d = self.q("SELECT security_id, other_security_id FROM doubtful "
                       "WHERE issue='wrong_isin_in_nse_price_rows' AND identifier LIKE ?", [f"{sym}|%"])
            self.assertEqual(len(d), 1)
            self.assertEqual(d[0], (right_sid, wrong_sid))
            # source_fault covers raw NSE rows
            self.assertGreater(self.q(
                "SELECT n_rows FROM source_fault WHERE table_name='px_nse' AND symbol=? AND wrong_isin=?",
                [sym, wrong])[0][0], 0)

    def test_fix2_isin_effective_dates(self):
        for pref, old, new, exp in [
            ("INE081A", "INE081A01012", "INE081A01020", "2022-07-28"),
            ("INE797F", "INE797F01012", "INE797F01020", "2022-04-19"),
            ("INE040A", "INE040A01018", "INE040A01026", "2011-07-14"),
            ("INE040A", "INE040A01026", "INE040A01034", "2019-09-19"),
        ]:
            r = self.q("""
                SELECT CAST(i.change_date AS VARCHAR), i.evidence FROM isin_change i
                JOIN security s USING(security_id) WHERE s.issuer_prefix=? AND i.old_isin=? AND i.new_isin=?
            """, [pref, old, new])
            self.assertEqual(r, [(exp, "corporate_action")], f"{pref} {old}->{new}")
        # TATASTEEL must not carry the false source-switch date 2021-10-27
        bad = self.q("""SELECT count(*) FROM isin_change i JOIN security s USING(security_id)
                        WHERE s.issuer_prefix='INE081A' AND CAST(i.change_date AS VARCHAR)='2021-10-27'""")[0][0]
        self.assertEqual(bad, 0)
        # round-3 named ISIN repairs: BSE back-fill order, proximity/step matching, early switch
        named = {
            "INE927D": ["2014-10-08", "2022-02-21", "2025-01-31"],
            "INE914G": [None],
            "INE802C": ["2021-11-18"],
            "INE920A": ["2023-08-21"],
            "INE235C": ["2025-06-19", "2025-10-03"],
            "INE0138": ["2022-10-27"],
        }
        for pref, exp in named.items():
            got = [r[0] for r in self.q("""
                SELECT CAST(change_date AS VARCHAR) FROM isin_change i JOIN security s USING(security_id)
                WHERE s.issuer_prefix=? ORDER BY i.old_isin
            """, [pref])]
            self.assertEqual(got, exp, pref)
        self.assertEqual(self.q("SELECT reason FROM isin_change i JOIN security s USING(security_id) "
                                "WHERE s.issuer_prefix='INE914G'"), [("no_action_or_step_near_switch",)])
        # whole-table audit: flagged rows >5 days from both first day of new ISIN and every price step
        total_aud, dated_aud, flagged = self.q("""
            SELECT count(*), count(*) FILTER (WHERE change_date IS NOT NULL), count(*) FILTER (WHERE audit_flagged)
            FROM isin_change_audit
        """)[0]
        self.assertEqual(total_aud, self.q("SELECT count(*) FROM isin_change")[0][0])
        self.assertEqual(flagged, 0)
        self.assertGreater(dated_aud, 0)
        # unsettled transitions are NULL, carry a reason and are counted
        unsettled = self.q("""SELECT count(*), count(change_date), count(*) FILTER (WHERE reason IS NULL OR reason='')
                              FROM isin_change WHERE evidence NOT IN ('corporate_action','price_step','observed_switch')""")
        self.assertGreater(unsettled[0][0], 0)
        self.assertEqual(unsettled[0][1], 0)
        self.assertEqual(unsettled[0][2], 0)
        # every ISIN row with a settled adjacent date has consistent valid_from/valid_to
        rows = self.q("""SELECT security_id, value, CAST(valid_from AS VARCHAR), CAST(valid_to AS VARCHAR),
                                observed_from, observed_to, source
                         FROM security_name WHERE attr='isin'""")
        self.assertGreater(len(rows), 7000)
        for sid, isin, vf, vt, of, ot, src in rows:
            if vf and vt:
                self.assertLessEqual(vf, vt)

    def test_fix3_period_start_key_and_restatements(self):
        # same company/period_end/basis with two different period_start values stays two rows, both visible
        oil = self.q("""
            SELECT period_start, filing_date, RevenueFromOperations FROM results_key_on(DATE '2025-12-15')
            WHERE symbol='OIL' AND period_end='2025-09-30' AND basis='standalone' ORDER BY period_start
        """)
        self.assertEqual([r[0] for r in oil], ["2025-04-01", "2025-07-01"])
        self.assertNotEqual(oil[0][2], oil[1][2])
        # no duplicate version inside a usable day for the full key
        dup = self.q("""
            SELECT count(*) FROM (
                SELECT security_id, period_start, period_end, basis, usable_from, count(*) c
                FROM results_key_usable GROUP BY 1,2,3,4,5 HAVING c > 1)
        """)[0][0]
        self.assertEqual(dup, 0)

    def test_fix4_usable_from_and_public_names(self):
        # rule verified over all rows by check; here explicit spot checks
        row = self.q("""SELECT file, filing_date, usable_from, CAST(filed_at_local AS TIME)
                        FROM results_key_usable
                        WHERE CAST(filed_at_local AS TIME) > TIME '15:30:00' ORDER BY file LIMIT 1""")[0]
        self.assertGreater(row[2], row[1])
        self.assertEqual(self.q("SELECT count(*) FROM results_key_usable WHERE usable_from < filing_date")[0][0], 0)
        self.assertEqual(self.q("SELECT count(*) FROM results_key_public WHERE public_from < filing_date")[0][0], 0)
        # a before-15:30 trading-day filing is usable the same day
        row2 = self.q("""SELECT r.file, r.filing_date, r.usable_from FROM results_key_usable r
                         JOIN trading_days d ON d.day = r.filing_date
                         WHERE CAST(r.filed_at_local AS TIME) <= TIME '15:30:00'
                           AND r.usable_from = r.filing_date LIMIT 1""")
        self.assertEqual(len(row2), 1)
        # public view is clearly named: public_on sees filing-date row; on uses usable_from
        r = list(csv.DictReader(open(FIXTURES / "sample_restated_results_seed20270303.csv", encoding="utf-8")))[0]
        arow = self.q("SELECT usable_from, filing_date FROM results_key_usable WHERE file=?", [r["after_file"]])
        self.assertEqual(len(arow), 1)
        pub = self.q("SELECT count(*) FROM results_key_public_on(CAST(? AS DATE)) WHERE file=?", [r["after_date"], r["after_file"]])[0][0]
        self.assertEqual(pub, 1)
        if arow[0][0] > arow[0][1]:
            self.assertEqual(self.q("SELECT count(*) FROM results_key_on(CAST(? AS DATE)) WHERE file=?",
                                    [r["after_date"], r["after_file"]])[0][0], 0)
            self.assertEqual(self.q("SELECT count(*) FROM results_key_on(CAST(? AS DATE)) WHERE file=?",
                                    [arow[0][0], r["after_file"]])[0][0], 1)

    def test_fix5_lasting_ids(self):
        rows = self.q("SELECT security_id, issuer_prefix, kind, isin_current FROM security")
        for sid, pref, kind, isin in rows:
            if kind == "ordinary":
                self.assertEqual(sid, f"SEC_{pref}")
            elif kind == "equity_separate":
                self.assertEqual(sid, f"SEC_{isin}")
        proof = FIXTURES / "id_stability_proof.json"
        if proof.exists():
            data = json.loads(proof.read_text(encoding="utf-8"))
            self.assertEqual(data["existing_ids_changed"], 0)
            self.assertEqual(data["extra_companies"], 5)
            self.assertEqual(data["existing_securities"], len(rows))

    def test_fix6_sources_durable_hashes(self):
        manifest = json.loads((SOURCES / "manifest.json").read_text(encoding="utf-8"))
        src_rows = {r[0]: (r[1], r[2], r[3]) for r in self.q("SELECT filename, sha256, bytes, rows FROM source_files")}
        self.assertEqual(set(src_rows), {"namechange.csv", "symbolchange.csv"})
        for fn, meta in manifest["files"].items():
            p = SOURCES / fn
            self.assertTrue(p.exists(), fn)
            self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(), meta["sha256"])
            self.assertEqual(src_rows[fn][0], meta["sha256"])
            self.assertEqual(src_rows[fn][2], meta["rows"])
        # missing or altered exchange list stops the build
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            with self.assertRaises(FileNotFoundError):
                identity_build._load_exchange_csv(tdp, "namechange.csv", manifest)
            (tdp / "namechange.csv").write_text("altered", encoding="utf-8")
            with self.assertRaises(ValueError):
                identity_build._load_exchange_csv(tdp, "namechange.csv", manifest)

    def test_fix7_old_symbols(self):
        metric = self.q("SELECT value FROM gap_report WHERE metric='security_name_old_symbols_attached'")[0][0]
        self.assertGreaterEqual(metric, 286)
        self.assertGreaterEqual(self.q(
            "SELECT value FROM gap_report WHERE metric='symbolchange_chain_resolved'")[0][0], 17)
        for old_sym, new_sym in [("DHARAMSI", "DMCC"), ("JACPL", "JUBLCPL")]:
            old = {r[0] for r in self.q(
                "SELECT DISTINCT security_id FROM security_name WHERE attr='nse_symbol' AND value=?", [old_sym])}
            new = {r[0] for r in self.q(
                "SELECT DISTINCT security_id FROM security_name WHERE attr='nse_symbol' AND value=?", [new_sym])}
            self.assertTrue(old and new and old <= new, f"{old_sym}->{new_sym}")
        # pre-2010 chain resolved forward
        self.assertTrue(self.q("SELECT DISTINCT security_id FROM security_name "
                               "WHERE attr='nse_symbol' AND value='ABANLOYD'"))
        # new symbol rows of an earlier step close at the next change date
        closed = {
            sym: self.q("SELECT CAST(min(valid_to) AS VARCHAR) FROM security_name "
                        "WHERE attr='nse_symbol' AND value=? AND source='NSE symbolchange.csv'", [sym])[0][0]
            for sym in ("DPTL", "DPL", "DVL")
        }
        self.assertEqual(closed, {"DPTL": "2014-11-11", "DPL": "2019-01-01", "DVL": None})

    def test_r3_in9_lines(self):
        dvr = self.q("""
            SELECT security_id, issuer_prefix, linked_security_id, kind, nse_symbol_current, isin_current
            FROM security WHERE security_id LIKE 'SEC_IN9%' ORDER BY security_id
        """)
        self.assertEqual(len(dvr), 4)
        self.assertEqual({r[0] for r in dvr},
                         {"SEC_IN9110D01011", "SEC_IN9155A01020", "SEC_IN9175A01010", "SEC_IN9623B01058"})
        links = {r[0]: r[2] for r in dvr}
        self.assertEqual(links, {"SEC_IN9110D01011": "SEC_INE110D", "SEC_IN9155A01020": "SEC_INE155A",
                                 "SEC_IN9175A01010": "SEC_INE175A", "SEC_IN9623B01058": "SEC_INE623B"})
        for sid, pref, link, kind, sym, isin in dvr:
            self.assertEqual(kind, "equity_separate")
            self.assertTrue(self.q("SELECT 1 FROM security WHERE security_id=?", [link]))
            self.assertTrue(self.q("SELECT 1 FROM security_name WHERE security_id=? AND attr='isin' AND value=?", [sid, isin]))
            self.assertTrue(self.q("SELECT 1 FROM security_name WHERE security_id=? AND attr='nse_symbol' AND value=?", [sid, sym]))
        # all 179 IN9 ISINs are represented: 5 DVR ISINs in security, 174 in other_instrument
        self.assertEqual(self.q("SELECT count(*) FROM other_instrument WHERE isin LIKE 'IN9%'")[0][0], 174)
        self.assertEqual(self.q("SELECT count(*) FROM other_instrument WHERE isin NOT LIKE 'IN9%'")[0][0], 139)
        self.assertEqual(self.q("""SELECT count(DISTINCT x) FROM (
            SELECT value x FROM security_name WHERE attr='isin' AND value LIKE 'IN9%'
            UNION SELECT isin FROM other_instrument WHERE isin LIKE 'IN9%')""")[0][0], 179)
        # source from exchange price tables and master lists (not px_daily): some IN9 partly-paid rows are master-only
        self.assertGreater(self.q("SELECT count(*) FROM other_instrument WHERE isin LIKE 'IN9%' AND n_price_rows=0")[0][0], 0)
        self.assertGreater(self.q("SELECT count(*) FROM other_instrument WHERE isin LIKE 'IN9%' AND n_price_rows>0")[0][0], 0)
        # IN9 DVR documents matched in coverage
        self.assertGreaterEqual(self.q("SELECT count(*) FROM security WHERE security_id='SEC_IN9155A01020' AND n_ar_docs=3")[0][0], 1)

    def test_r4_directed_intervals_date_meaning_and_empties(self):
        # date_meaning must be present on both tables and say what the date is
        icols = {r[0] for r in self.q("DESCRIBE isin_change")}
        acols = {r[0] for r in self.q("DESCRIBE isin_change_audit")}
        self.assertIn("date_meaning", icols)
        self.assertIn("date_meaning", acols)
        self.assertEqual(self.q(
            "SELECT count(*) FROM isin_change WHERE date_meaning IS DISTINCT FROM ?",
            [identity_build.DATE_MEANING])[0][0], 0)
        self.assertEqual(self.q(
            "SELECT count(*) FROM isin_change_audit WHERE date_meaning IS DISTINCT FROM ?",
            [identity_build.DATE_MEANING])[0][0], 0)
        docs = " ".join((REPO / "docs/IDENTITY.md").read_text(encoding="utf-8").split())
        self.assertIn("first day the new ISIN trades", docs)
        self.assertIn("not the legal date", docs)
        expected = [
            ("INE528G", "INE528G01019", "INE528G01027", "2017-09-21", "corporate_action"),
            ("INE528G", "INE528G01027", "INE528G01035", "2020-03-16", "observed_switch"),
            ("INE572A", "INE572A01028", "INE572A01036", "2023-09-18", "corporate_action"),
            ("INE149A", "INE149A01025", "INE149A01033", "2017-09-25", "price_step"),
            ("INE220J", "INE220J01017", "INE220J01025", "2013-07-04", "price_step"),
            ("INE237A", "INE237A01028", "INE237A01036", "2026-01-14", "price_step"),
            ("INE268L", "INE268L01020", "INE268L01046", "2024-09-10", "price_step"),
            ("INE309M", "INE309M01012", "INE309M01020", "2024-11-05", "price_step"),
            ("INE483S", "INE483S01020", "INE483S01038", "2026-10-19", "price_step"),
        ]
        for pref, old, new, exp_d, exp_ev in expected:
            r = self.q("""
                SELECT CAST(i.change_date AS VARCHAR), i.evidence FROM isin_change i
                JOIN security s USING(security_id)
                WHERE s.issuer_prefix=? AND i.old_isin=? AND i.new_isin=?
            """, [pref, old, new])
            self.assertEqual(r, [(exp_d, exp_ev)], f"{pref} {old}->{new}")
        for pref, old, new in [
            ("INE149A", "INE149A01025", "INE149A01033"),
            ("INE220J", "INE220J01017", "INE220J01025"),
            ("INE237A", "INE237A01028", "INE237A01036"),
            ("INE268L", "INE268L01020", "INE268L01046"),
            ("INE309M", "INE309M01012", "INE309M01020"),
            ("INE483S", "INE483S01020", "INE483S01038"),
        ]:
            detail = self.q("""
                SELECT i.detail FROM isin_change i JOIN security s USING(security_id)
                WHERE s.issuer_prefix=? AND i.old_isin=? AND i.new_isin=?
            """, [pref, old, new])[0][0]
            self.assertIn("strict_both_exchange=True", detail, pref)
        b = self.q("""
            SELECT CAST(i.change_date AS VARCHAR), i.evidence, i.reason FROM isin_change i
            JOIN security s USING(security_id)
            WHERE s.issuer_prefix='INE655I' AND i.old_isin='INE655I01024' AND i.new_isin='INE655I01032'
        """)
        self.assertEqual(b, [(None, "unsettled", "no_common_exchange_switch_and_no_step")])
        for pref, old, new in [
            ("INE087J", "INE087J01010", "INE087J01028"),
            ("INE672K", "INE672K01017", "INE672K01025"),
            ("INE105A", "INE105A01027", "INE105A01035"),
            ("INE817H", "INE817H01014", "INE817H01022"),
            ("INE458B", "INE458B01028", "INE458B01036"),
            ("INE914G", "INE914G01011", "INE914G01029"),
        ]:
            r = self.q("""
                SELECT CAST(i.change_date AS VARCHAR) FROM isin_change i JOIN security s USING(security_id)
                WHERE s.issuer_prefix=? AND i.old_isin=? AND i.new_isin=?
            """, [pref, old, new])
            self.assertEqual(r, [(None,)], f"{pref} must remain empty")
        dated, empty = self.q("""
            SELECT count(change_date), count(*) FILTER (WHERE change_date IS NULL) FROM isin_change
        """)[0]
        self.assertEqual((dated, empty), (682, 63))

    def test_r4_chain_terminal_every_security_and_reversed_pair(self):
        row = self.q("""
            SELECT i.old_isin, i.new_isin, CAST(i.change_date AS VARCHAR), i.evidence
            FROM isin_change i JOIN security s USING(security_id) WHERE s.issuer_prefix='INE572A'
        """)
        self.assertEqual(row, [("INE572A01028", "INE572A01036", "2023-09-18", "corporate_action")])
        self.assertEqual(self.q(
            "SELECT count(*) FROM isin_change WHERE old_isin='INE572A01036' AND new_isin='INE572A01028'"
        )[0][0], 0)
        vals = dict(self.q("""
            SELECT value, coalesce(CAST(valid_from AS VARCHAR), 'None') || '|' ||
                   coalesce(CAST(valid_to AS VARCHAR), 'None')
            FROM security_name WHERE security_id='SEC_INE572A' AND attr='isin'
        """))
        self.assertEqual(vals["INE572A01028"], "None|2023-09-17")
        self.assertEqual(vals["INE572A01036"], "2023-09-18|None")
        secs = dict(self.q("SELECT security_id, isin_current FROM security"))
        isets = defaultdict(set)
        for sid, val in self.q("SELECT security_id, value FROM security_name WHERE attr='isin'"):
            isets[sid].add(val)
        edges = defaultdict(list)
        for sid, old, new in self.q("SELECT security_id, old_isin, new_isin FROM isin_change"):
            edges[sid].append((old, new))
        for sid, cur in secs.items():
            ed = edges.get(sid, [])
            if ed:
                succ, pred, nodes = defaultdict(list), defaultdict(list), set()
                for old, new in ed:
                    succ[old].append(new)
                    pred[new].append(old)
                    nodes.update([old, new])
                terms = [x for x in nodes if not succ[x]]
                self.assertEqual(terms, [cur], f"{sid} terminal {terms} != {cur}")
                self.assertEqual(len(nodes), len(ed) + 1, sid)
                self.assertFalse(any(len(v) > 1 for v in succ.values()), sid)
                self.assertFalse(any(len(v) > 1 for v in pred.values()), sid)
            else:
                self.assertIn(cur, isets.get(sid, set()), sid)
        atom = {v: sid for sid, vs in isets.items() for v in vs}
        masters = defaultdict(set)
        for (isin,) in self.q("""
            SELECT isin FROM snap.security_master WHERE isin LIKE 'INE%' OR isin LIKE 'IN9%'
            UNION SELECT isin FROM snap.nse_master WHERE isin LIKE 'INE%' OR isin LIKE 'IN9%'
            UNION SELECT isin FROM snap.bse_master WHERE isin LIKE 'INE%' OR isin LIKE 'IN9%'
        """):
            if isin in atom:
                masters[atom[isin]].add(isin)
        master_checked = 0
        for sid, cur in secs.items():
            if edges.get(sid) and masters.get(sid):
                master_checked += 1
                self.assertIn(cur, masters[sid], sid)
        self.assertEqual(master_checked, 692)
        self.assertEqual(len(secs), 7939)

    def test_r4_price_step_open_vs_prior_close_and_one_tick(self):
        self.assertFalse(identity_build.is_open_adjustment(0.10, 0.10))
        self.assertFalse(identity_build.is_open_adjustment(0.10, 0.11))
        self.assertTrue(identity_build.is_open_adjustment(0.10, 0.12))
        self.assertFalse(identity_build.plausible_open_ratio(1.10))
        self.assertTrue(identity_build.plausible_open_ratio(0.50))
        self.assertTrue(identity_build.strict_both_exchange_step(0.50, 0.52))
        self.assertFalse(identity_build.strict_both_exchange_step(0.50, 0.70))
        yb = self.q("""
            SELECT CAST(i.change_date AS VARCHAR), i.evidence, i.detail FROM isin_change i
            JOIN security s USING(security_id)
            WHERE s.issuer_prefix='INE528G' AND i.old_isin='INE528G01027' AND i.new_isin='INE528G01035'
        """)[0]
        self.assertEqual(yb[0], "2020-03-16")
        self.assertEqual(yb[1], "observed_switch")
        self.assertIn("NSE(open=26.7 prev_close=25.55 ratio=1.0450)", yb[2])
        self.assertIn("BSE(open=23.15 prev_close=25.55 ratio=0.9061)", yb[2])
        self.q("""
            CREATE OR REPLACE TEMP TABLE _r4t_ps AS
            SELECT security_id, change_date FROM isin_change
            WHERE evidence='price_step' AND change_date IS NOT NULL
        """)
        n_ps = self.q("SELECT count(*) FROM _r4t_ps")[0][0]
        self.assertEqual(n_ps, 217)
        self.q("""
            CREATE OR REPLACE TEMP TABLE _r4t_isins AS
            SELECT DISTINCT security_id, value AS isin FROM security_name
            WHERE attr='isin' AND security_id IN (SELECT security_id FROM _r4t_ps)
        """)
        self.q("""
            CREATE OR REPLACE TEMP TABLE _r4t_px AS
            WITH raw AS (
                SELECT a.security_id, 'NSE' AS exch, p.date, p.isin, p.open, p.close
                FROM snap.px_nse p JOIN _r4t_isins a ON a.isin = p.isin
                UNION ALL
                SELECT a.security_id, 'BSE', p.date, p.isin, p.open, p.close
                FROM snap.px_bse p JOIN _r4t_isins a ON a.isin = p.isin
            ),
            dedup AS (
                SELECT * FROM raw
                QUALIFY row_number() OVER (PARTITION BY security_id, exch, date ORDER BY open) = 1
            )
            SELECT security_id, exch, date, open,
                   lag(close) OVER (PARTITION BY security_id, exch ORDER BY date) AS prev_close
            FROM dedup
        """)
        rows = self.q("""
            SELECT p.security_id, p.change_date, x.exch, x.open, x.prev_close
            FROM _r4t_ps p JOIN _r4t_px x ON x.security_id = p.security_id AND x.date = p.change_date
        """)
        by = defaultdict(list)
        for sid, d, ex, o, pc in rows:
            by[(sid, d)].append((ex, o, pc))
        bad = []
        for sid, d in self.q("SELECT security_id, change_date FROM _r4t_ps"):
            vals = by.get((sid, d), [])
            if not any(identity_build.is_open_adjustment(o, pc) and pc and
                       identity_build.plausible_open_ratio(o / pc) for ex, o, pc in vals):
                bad.append((sid, str(d), vals))
        self.assertEqual(bad, [])
        for t in ("_r4t_ps", "_r4t_isins", "_r4t_px"):
            self.q(f"DROP TABLE IF EXISTS {t}")

    def test_r4_recomputed_diff_against_f4a7a1a8(self):
        paths = [
            "reality_engine/__init__.py", "reality_engine/db/__init__.py",
            "reality_engine/db/readonly.py", "reality_engine/scripts/identity_build.py",
            "reality_engine/identity_checks.py", "reality_engine/tests/fixtures/identity",
        ]
        arc = subprocess.run(["git", "archive", "f4a7a1a8", "--", *paths], cwd=str(REPO),
                             check=True, stdout=subprocess.PIPE).stdout
        con = self.con
        with tempfile.TemporaryDirectory(prefix="identity_f4_") as td:
            with tarfile.open(fileobj=io.BytesIO(arc)) as tf:
                tf.extractall(td)
            old_out = Path(td) / "f4.duckdb"
            subprocess.run(
                [sys.executable, "-m", "reality_engine.scripts.identity_build", "--out", str(old_out)],
                cwd=td, check=True, capture_output=True, text=True, timeout=150)
            con.execute(f"ATTACH '{old_out}' AS old4 (READ_ONLY)")
            try:
                def diff_count(cols, tbl):
                    o = f"SELECT {cols} FROM old4.{tbl}"
                    n = f"SELECT {cols} FROM {tbl}"
                    old_only = con.execute(f"SELECT count(*) FROM ({o} EXCEPT {n})").fetchone()[0]
                    new_only = con.execute(f"SELECT count(*) FROM ({n} EXCEPT {o})").fetchone()[0]
                    in9 = con.execute(
                        f"SELECT count(*) FROM ({n} EXCEPT {o}) WHERE security_id LIKE 'SEC_IN9%'").fetchone()[0]
                    return int(old_only), int(new_only), int(in9)

                old_cols = [r[0] for r in con.execute("DESCRIBE old4.security").fetchall()]
                cols = ",".join(old_cols)
                o, nn, in9 = diff_count(cols, "security")
                self.assertEqual((o, nn, in9), (0, 4, 4))
                ocols = "security_id,isin,exchange,observed_from,observed_to,n_rows,source"
                o, nn, in9 = diff_count(ocols, "security_isin_observed")
                self.assertEqual((o, nn, in9), (0, 9, 9))
                scols = "security_id,attr,value,valid_from,valid_to,observed_from,observed_to,exchange,source"
                sn_old = con.execute(f"""
                    SELECT attr, source, count(*) FROM (SELECT {scols} FROM old4.security_name
                    EXCEPT SELECT {scols} FROM security_name) GROUP BY 1,2
                """).fetchall()
                sn_new = con.execute(f"""
                    SELECT attr, source, count(*) FROM (SELECT {scols} FROM security_name
                    EXCEPT SELECT {scols} FROM old4.security_name)
                    WHERE security_id NOT LIKE 'SEC_IN9%' GROUP BY 1,2
                """).fetchall()
                for attr, src, _c in sn_old + sn_new:
                    self.assertTrue(attr == "isin" or src == "NSE symbolchange.csv",
                                    f"unrelated security_name change {attr} {src}")
                rcols = ("file,security_id,trading_isin,symbol,period_start,period_end,basis,filing_date,"
                         "usable_from,usable_to")
                o, nn, in9 = diff_count(rcols, "results_key_usable")
                self.assertEqual(o, 0)
                self.assertEqual(nn, in9)
                pcols = "file,security_id,period_start,period_end,basis,filing_date,public_from,public_to"
                o, nn, in9 = diff_count(pcols, "results_key_public")
                self.assertEqual(o, 0)
                self.assertEqual(nn, in9)
                self.assertEqual(con.execute("""
                    SELECT CAST(i.change_date AS VARCHAR) FROM isin_change i JOIN security s USING(security_id)
                    WHERE s.issuer_prefix='INE528G' AND i.new_isin='INE528G01035'
                """).fetchone()[0], "2020-03-16")
                self.assertEqual(con.execute("""
                    SELECT count(*) FROM isin_change
                    WHERE old_isin='INE572A01036' AND new_isin='INE572A01028'
                """).fetchone()[0], 0)
                self.assertEqual(con.execute("""
                    SELECT count(*) FROM isin_change i JOIN security s USING(security_id)
                    WHERE s.issuer_prefix='INE655I' AND i.change_date IS NULL
                """).fetchone()[0], 1)
            finally:
                con.execute("DETACH old4")

    def test_r3_small_gaps(self):
        self.assertEqual(self.q("""
            SELECT count(*) FROM ended e JOIN security s USING(security_id)
            WHERE e.exchange='ALL' AND s.status_today='listed_not_trading'
        """)[0][0], 0)
        # DVR lines with fresh prices excluded/kept as expected by status
        self.assertEqual(self.q("SELECT count(*) FROM security WHERE security_id LIKE 'SEC_IN9%' AND status_today='listed_not_trading'")[0][0], 2)

    def test_fix8_placeholder_docs(self):
        rows = self.q("SELECT isin, symbol, security_id, n_rows FROM placeholder_document_map")
        self.assertEqual(len(rows), 4)
        self.assertEqual({r[0] for r in rows},
                         {"INE_AUTO_PEL", "INE_AUTO_ALPSINDUS", "INE_AUTO_PRESSMN", "INE_AUTO_QUINTEGRA"})
        for isin, sym, sid, n in rows:
            self.assertIsNotNone(sid)
            self.assertGreater(n, 0)
            self.assertGreaterEqual(self.q(
                "SELECT n_ar_docs FROM security WHERE security_id=?", [sid])[0][0], 1)
        self.assertEqual(self.q(
            "SELECT count(*) FROM placeholder_document_map WHERE security_id IS NULL")[0][0], 0)
        self.assertEqual(self.q(
            "SELECT value FROM gap_report WHERE metric='placeholder_docs_mapped'")[0][0], 4)

    def test_inventory_and_quality(self):
        inv = {r[0]: r[1] for r in self.q("SELECT table_name, max(rows) FROM inventory GROUP BY 1")}
        for t in ("security_master", "entity", "symbol_isin_history", "isin_rekey_log", "master_companies",
                  "px_daily", "px_bse", "px_nse"):
            self.assertIn(t, inv)
            self.assertGreater(inv[t], 0)
        self.assertEqual(inv["px_daily"], 13895853)
        self.assertEqual(inv["px_bse"], 13410397)
        self.assertEqual(inv["px_nse"], 7790544)
        q = {r[0]: r[1] for r in self.q("SELECT metric, value FROM results_date_quality")}
        self.assertEqual(q["results_key_unknown_date_excluded"], 325)
        self.assertEqual(q["results_key_total"],
                         q["results_key_usable_rows_in_view"] + q["results_key_unknown_date_excluded"]
                         + q["results_key_no_period_end_excluded"] + q["results_key_no_period_start_excluded"]
                         + q["results_key_no_security_excluded"] + q["results_key_no_usable_from_excluded"]
                         + q["results_key_same_usable_day_superseded"])
        self.assertEqual(q["results_facts_rows"],
                         q["results_facts_rows_in_usable_view"] + q["results_facts_rows_unknown_date_excluded"]
                         + q["results_facts_rows_no_security_excluded"] + q["results_facts_rows_no_period_end_excluded"]
                         + q["results_facts_rows_no_period_start_excluded"] + q["results_facts_rows_no_usable_from_excluded"]
                         + q["results_facts_rows_superseded_same_usable_day_excluded"])
        for k in ("results_key_usable_visible_before_filing_date", "results_key_public_visible_before_filing_date",
                  "results_facts_usable_visible_before_filing_date", "results_facts_public_visible_before_filing_date"):
            self.assertEqual(q[k], 0, k)
        g = {r[0]: r[1] for r in self.q("SELECT metric, value FROM gap_report")}
        self.assertGreater(g["companies_traded_since_2019"], g["companies_active_today"])
        self.assertEqual(g["no_longer_trading_has_prices"], g["companies_no_longer_trading"])
        self.assertGreater(g["source_fault_rows"], 0)
        self.assertTrue(3500 <= g["alive_jan_2019_span"] <= 5500)

    def test_security_and_doubtful(self):
        self.assertEqual(self.q("SELECT count(*) FROM security WHERE status_today='active'")[0][0] > 4000, True)
        self.assertEqual(self.q("""
            SELECT count(*) FROM security s WHERE NOT EXISTS
            (SELECT 1 FROM security_name n WHERE n.security_id=s.security_id AND n.attr='isin')
        """)[0][0], 0)
        rows = self.q("SELECT issue, security_id, other_security_id, identifier, detail FROM doubtful")
        self.assertTrue(any(r[0] == "overlapping_ordinary_isins_same_issuer" for r in rows))
        for issue, sid, other, ident, detail in rows:
            self.assertTrue(detail)
            self.assertTrue(ident)
            if sid and other:
                self.assertNotEqual(sid, other)
        full = self.q("SELECT count(*), count(*) FILTER (WHERE day IS NULL OR last_price IS NULL) "
                      "FROM ended WHERE exchange='ALL'")[0]
        self.assertGreater(full[0], 0)
        self.assertEqual(full[1], 0)
        self.assertGreater(self.q("SELECT count(*) FROM ended WHERE reason='moved_exchange'")[0][0], 0)


if __name__ == "__main__":
    unittest.main()
