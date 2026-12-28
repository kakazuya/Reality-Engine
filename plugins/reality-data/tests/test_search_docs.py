"""Fast fixture tests for plugins/reality-data/server/search_docs.py.

Run:  python plugins/reality-data/tests/test_search_docs.py
No production database, model download or GPU is touched.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

import search_docs  # noqa: E402


EQUITY_SCHEMA = """
CREATE TABLE raw_documents (
    doc_id INTEGER PRIMARY KEY, title TEXT, source_type TEXT,
    published_date TEXT, source_url TEXT
);
CREATE TABLE document_chunks (
    chunk_id INTEGER PRIMARY KEY, doc_id INTEGER, chunk_index INTEGER,
    content TEXT, published_date TEXT, symbol TEXT, isin TEXT
);
CREATE VIRTUAL TABLE intelligence_fts USING fts5(
    chunk_id UNINDEXED, symbol, isin, source_type UNINDEXED,
    document_date UNINDEXED, document_text, tokenize='porter unicode61'
);
CREATE TABLE master_companies (
    isin TEXT PRIMARY KEY, nse_symbol TEXT, bse_code TEXT, company_name TEXT
);
CREATE TABLE isin_rekey_log (
    db TEXT, table_name TEXT, symbol TEXT, old_isin TEXT, new_isin TEXT,
    n_rows INTEGER, ts TEXT
);
CREATE TABLE substrate_quarantine (
    rule_id TEXT, table_name TEXT, row_key TEXT, severity TEXT
);
CREATE TABLE corporate_documents (
    id INTEGER PRIMARY KEY, isin TEXT, symbol TEXT, doc_type TEXT,
    title TEXT, doc_date TEXT, source_url TEXT
);
"""

AR_SCHEMA = """
CREATE TABLE ar_docs (
    doc_id INTEGER PRIMARY KEY, isin TEXT, symbol TEXT, company TEXT,
    fiscal_year TEXT, filed_at TEXT
);
CREATE TABLE ar_facts (
    doc_id INTEGER, piece INTEGER, isin TEXT, symbol TEXT, fiscal_year TEXT,
    filed_at TEXT, page INTEGER, category TEXT, item TEXT, value_raw TEXT,
    value REAL, unit TEXT, period TEXT, basis TEXT, quote TEXT, model TEXT,
    value_check TEXT, prompt_version TEXT
);
CREATE INDEX ar_facts_doc ON ar_facts(doc_id, piece);
CREATE VIRTUAL TABLE ar_facts_fts USING fts5(
    item, category, content='ar_facts', content_rowid='rowid',
    tokenize='unicode61'
);
"""


def _connect(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    con.execute("PRAGMA journal_mode = WAL")
    return con


def _chunk(con, chunk_id, doc_id, text, symbol="", isin="", date=""):
    con.execute(
        "INSERT INTO document_chunks(chunk_id, doc_id, chunk_index, content, published_date, symbol, isin) "
        "VALUES (?,?,?,?,?,?,?)",
        (chunk_id, doc_id, 0, text, date, symbol, isin),
    )
    con.execute(
        "INSERT INTO intelligence_fts(chunk_id, symbol, isin, source_type, document_date, document_text) "
        "SELECT ?, ?, ?, source_type, ?, ? FROM raw_documents WHERE doc_id = ?",
        (str(chunk_id), symbol, isin, date, text, doc_id),
    )


FIXTURE = Path(__file__).resolve().parent / "fixtures"
KEEP = {".gitkeep", ".gitignore"}


class SearchDocsTest(unittest.TestCase):
    def setUp(self):
        # Fixture databases live in the checked-in fixtures/ directory (ignored
        # by git).  Creating the parent (instead of tempfile's per-test
        # subdirectory) also works under the agent's Windows file sandbox.
        FIXTURE.mkdir(exist_ok=True)
        for path in FIXTURE.iterdir():
            if path.is_dir():
                shutil.rmtree(path)
            elif path.name not in KEEP:
                path.unlink()
        self.root = FIXTURE
        self._old_env = {
            key: os.environ.get(key)
            for key in ("REALITY_DATA_ROOT", "REALITY_ENGINE_DATA_DIR")
        }
        os.environ["REALITY_DATA_ROOT"] = str(self.root)
        os.environ["REALITY_ENGINE_DATA_DIR"] = str(self.root / "engine-data")
        search_docs.close()
        self._build_fixture()

    def tearDown(self):
        search_docs.close()
        for path in self.root.iterdir():
            if path.is_dir():
                shutil.rmtree(path)
            elif path.name not in KEEP:
                path.unlink()
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _build_fixture(self):
        eq = _connect(self.root / "equity_intelligence.db")
        eq.executescript(EQUITY_SCHEMA)
        eq.executescript("""
            CREATE TABLE symbol_isin_history(exchange, symbol, isin, first_date, last_date);
            INSERT INTO symbol_isin_history VALUES
                ('NSE','ACME','INE999A01010','2020-01-01','2026-12-31'),
                ('NSE','CONCOR','INE111A01025','2020-01-01','2026-12-31'),
                ('NSE','RENEW','INE777R01011','2020-01-01','2023-12-31'),
                ('NSE','RENEW','INE777R01029','2024-01-01','2026-12-31'),
                ('NSE','RENEWNEW','INE777R01029','2025-01-01','2026-12-31'),
                ('NSE','REKEY','INE793K01011','2019-01-01','2020-12-31'),
                ('NSE','REKEY','INE799X01029','2022-01-01','2026-12-31'),
                ('NSE','REUSE','INE881A01011','2018-01-01','2020-12-31'),
                ('NSE','REUSE','INE882B01019','2022-01-01','2026-12-31'),
                ('NSE','AUGMONT','INE16W401027','2020-01-01','2026-12-31');
        """)
        docs = [
            (1, "CONCOR Annual Report 2025-26", "ANNUAL_REPORT", "2026-09-23", "https://example.com/concor-ar.pdf"),
            (2, "RBI Monetary Policy Statement", "RBI_Monetary_Policy", "2026-10-07", "https://example.com/rbi.pdf"),
            (3, "ACME Q4 FY25 Earnings Call", "CONCALL_TRANSCRIPT", "2025-05-05", "https://example.com/acme-call.pdf"),
            (4, "ACME Annual Report 2023-24", "ANNUAL_REPORT", "2024-01-01", "https://example.com/acme-ar.pdf"),
            (5, "RENEW old period fixture", "CONCALL_TRANSCRIPT", "2022-06-15", "https://example.com/renew-old.pdf"),
            (6, "RENEW new period fixture", "ANNUAL_REPORT", "2025-06-15", "https://example.com/renew-new.pdf"),
            (7, "REKEY old period fixture", "CONCALL_TRANSCRIPT", "2019-06-15", "https://example.com/rekey-old.pdf"),
            (8, "REKEY new period fixture", "ANNUAL_REPORT", "2024-06-15", "https://example.com/rekey-new.pdf"),
            (9, "REUSE legacy fixture", "CONCALL_TRANSCRIPT", "2019-05-05", "https://example.com/reuse-old.pdf"),
            (10, "REUSE modern fixture", "ANNUAL_REPORT", "2024-05-05", "https://example.com/reuse-new.pdf"),
            (11, "AUGMONT fixture", "ANNUAL_REPORT", "2026-08-27", "https://example.com/augmont.pdf"),
            (12, "RENEW late old fixture", "CONCALL_TRANSCRIPT", "2023-12-01", "https://example.com/renew-late.pdf"),
            (13, "REKEY rejected company fixture", "ANNUAL_REPORT", "2024-06-15", "https://example.com/rekey-other.pdf"),
        ]
        eq.executemany(
            "INSERT INTO raw_documents(doc_id, title, source_type, published_date, source_url) VALUES (?,?,?,?,?)",
            docs,
        )
        eq.executemany(
            "INSERT INTO master_companies VALUES (?,?,?,?)",
            [
                ("INE111A01025", "CONCOR", "531344", "Container Corporation of India Ltd"),
                ("INE050001010", "PPL", "542684", "Prakash Pipes Ltd"),
                ("INE999A01010", "ACME", "500001", "Acme Industries Ltd"),
                ("INE777R01029", "RENEWNEW", "570001", "Renew Holdings Ltd"),
                ("INE793K01029", "REKEY", "570002", "Rekey Holdings Ltd"),
                ("INE882B01019", "REUSE", "570003", "Reuse Modern Ltd"),
                ("INE16W401027", "AUGMONT", "544888", "Augmont Enterprises Ltd"),
            ],
        )
        eq.executemany(
            "INSERT INTO isin_rekey_log VALUES (?,?,?,?,?,?,?)",
            [
                ("equity_intelligence.db", "corporate_documents", "REKEY",
                 "INE793K01011", "INE793K01029", 1, "2026-01-01T00:00:00"),
                ("equity_intelligence.db", "corporate_documents", "REKEY",
                 "INE793K01011", "INE799X01029", 1, "2026-01-01T00:00:00"),
            ],
        )
        eq.execute(
            "INSERT INTO corporate_documents VALUES (900,?,?,?,?,?,?)",
            (
                "INE050001010",
                "PPL",
                "ANNUAL_REPORT",
                "Prakash Pipes Annual Report 2019-20",
                "2020-09-08",
                "https://example.com/ppl-ar-2020.pdf",
            ),
        )
        eq.executemany(
            "INSERT INTO substrate_quarantine VALUES (?,?,?,?)",
            [
                ("synthetic_isin_companies", "master_companies", "INE_AUTO_99999", "quarantine"),
                ("noise_fixture", "document_chunks", "400", "quarantine"),
                ("ar_wrong_company_pdf", "ar_facts", "901", "quarantine"),
            ],
        )
        _chunk(eq, 100, 1, "Container volumes grew 12% as the segment revenue improved.", "CONCOR", "INE111A01025", "2026-09-23")
        _chunk(eq, 200, 2, "The Monetary Policy Committee took the decision to keep the repo rate unchanged at 5.50%.", "", "", "2026-10-07")
        _chunk(eq, 300, 3, "ACME segment revenue and order book guidance for the year.", "ACME", "INE999A01010", "2025-05-05")
        _chunk(eq, 301, 4, "ACME annual report segment revenue split by division.", "ACME", "INE999A01010", "2024-01-01")
        _chunk(eq, 302, 3, "Synthetic backfill chunk mentioning segment revenue.", "542684", "INE_AUTO_99999", "2025-05-05")
        _chunk(eq, 400, 4, "Quarantined fixture chunk mentioning segment revenue.", "ACME", "INE999A01010", "2024-01-01")
        _chunk(eq, 500, 5, "RENEW solar order book grew strongly in the old period.", "RENEW", "INE777R01011", "2022-06-15")
        _chunk(eq, 501, 6, "RENEW solar order book grew strongly in the new period.", "RENEW", "INE777R01029", "2025-06-15")
        _chunk(eq, 502, 12, "RENEW solar order book late old period filing.", "RENEW", "INE777R01011", "2023-12-01")
        _chunk(eq, 503, 5, "RENEW solar order book rekeyed archive old date.", "RENEW", "INE777R01029", "2022-06-16")
        _chunk(eq, 510, 7, "REKEY turbine order book grew in the old period.", "REKEY", "INE793K01011", "2019-06-15")
        _chunk(eq, 511, 8, "REKEY turbine order book grew in the new period.", "REKEY", "INE793K01029", "2024-06-15")
        _chunk(eq, 512, 13, "REKEY turbine order book rejected company.", "REKEY", "INE799X01029", "2024-06-15")
        _chunk(eq, 520, 9, "REUSE legacy factory output expanded.", "REUSE", "INE881A01011", "2019-05-05")
        _chunk(eq, 521, 10, "REUSE modern factory output expanded.", "REUSE", "INE882B01019", "2024-05-05")
        _chunk(eq, 522, 10, "REUSE ambiguous factory output empty isin.", "REUSE", "", "2024-05-05")
        _chunk(eq, 530, 9, "shared phrase appears once in the old target filing with extra words padding.", "REUSE", "INE881A01011", "2019-05-05")
        for i in range(45):
            _chunk(eq, 700 + i, 10, "shared phrase shared phrase shared phrase", "REUSE", "INE882B01019", "2024-05-05")
        _chunk(eq, 810, 11, "AUGMONT empty isin chunk visible.", "AUGMONT", "", "2026-08-27")
        _chunk(eq, 811, 11, "AUGMONT filled isin chunk visible.", "AUGMONT", "INE16W401027", "2026-08-27")
        eq.commit()
        eq.close()

        ar = _connect(self.root / "ar_facts.db")
        ar.executescript(AR_SCHEMA)
        ar.executemany(
            "INSERT INTO ar_docs(doc_id, isin, symbol, company, fiscal_year, filed_at) VALUES (?,?,?,?,?,?)",
            [
                (900, "INE050001010", "PPL", "Prakash Pipes Ltd", "FY2020", "2020-09-08T12:00:00"),
                (901, "INE050001010", "PPL", "Prakash Pipes Ltd", "FY2020", "2020-09-08T12:00:00"),
            ],
        )
        facts = [
            (900, "INE050001010", "PPL", "2020-09-08T12:00:00", 68, "segment_info",
             "Segment Revenue: PVC Pipe and Fitting", "33296", "a)PVC Pipe and Fitting 33296"),
            (900, "INE050001010", "PPL", "2020-09-08T12:00:00", 68, "segment_info",
             "Total Segment Revenue", "34096", "Total 34096"),
            (901, "INE050001010", "PPL", "2020-09-08T12:00:00", 12, "segment_info",
             "Segment Revenue: quarantined fixture", "1", "quarantined segment revenue"),
        ]
        for doc_id, isin, symbol, filed_at, page, category, item, value, quote in facts:
            ar.execute(
                "INSERT INTO ar_facts(doc_id, isin, symbol, fiscal_year, filed_at, page, category, "
                "item, value_raw, quote, value_check) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (doc_id, isin, symbol, "FY2020", filed_at, page, category, item, value, quote, "found"),
            )
        ar.execute(
            "INSERT INTO ar_facts_fts(rowid, item, category) "
            "SELECT rowid, item, category FROM ar_facts"
        )
        ar.commit()
        ar.close()

    # ------------------------------------------------------------------
    def test_lexical_symbol_metadata(self):
        rows = search_docs.search_docs("container volumes", symbol="CONCOR")
        self.assertTrue(rows)
        top = rows[0]
        self.assertEqual(top["doc_type"], "annual_report")
        self.assertEqual(top["symbol"], "CONCOR")
        self.assertEqual(top["isin"], "INE111A01025")
        self.assertEqual(top["date"], "2026-09-23")
        self.assertEqual(top["url"], "https://example.com/concor-ar.pdf")
        self.assertEqual(top["source"], "fts")
        self.assertIsNone(top["page"])
        self.assertIn("Container volumes", top["text"])
        self.assertEqual(
            set(top),
            {"text", "doc_id", "doc_type", "symbol", "isin", "date",
             "page", "url", "score", "source"},
        )

    def test_doc_type_filter(self):
        rows = search_docs.search_docs("segment revenue", symbol="ACME", doc_types=["concall"])
        self.assertTrue(rows)
        self.assertTrue(all(r["doc_type"] == "concall" for r in rows))

        rows = search_docs.search_docs("segment revenue", symbol="ACME", doc_types=["annual_report"])
        self.assertTrue(rows)
        self.assertTrue(all(r["doc_type"] == "annual_report" for r in rows))

    def test_date_filter(self):
        rows = search_docs.search_docs("container volumes", symbol="CONCOR", date_from="2026")
        self.assertTrue(rows)
        rows = search_docs.search_docs("container volumes", symbol="CONCOR", date_to="2025")
        self.assertFalse(rows)

    def test_quarantine_filters(self):
        rows = search_docs.search_docs("segment revenue", symbol="ACME", top_k=20)
        self.assertTrue(rows)
        joined = " ".join(r["text"] for r in rows)
        self.assertNotIn("Synthetic backfill", joined)
        self.assertNotIn("Quarantined fixture", joined)
        self.assertNotIn("INE_AUTO", " ".join(r["isin"] for r in rows))

    def test_ppl_annual_report_facts(self):
        rows = search_docs.search_docs("segment revenue", symbol="PPL", include_model_read=True)
        self.assertTrue(rows)
        top = rows[0]
        self.assertEqual(top["doc_type"], "annual_report")
        self.assertEqual(top["symbol"], "PPL")
        self.assertEqual(top["date"], "2020-09-08")
        self.assertEqual(top["page"], 68)
        self.assertEqual(top["url"], "https://example.com/ppl-ar-2020.pdf")
        self.assertEqual(top["source"], "fts")
        self.assertEqual(top["extraction"], "model_read")
        self.assertTrue(any("33296" in row["text"] for row in rows))

    def test_model_read_quotes_withheld_unless_requested(self):
        # T-103: the ar_facts leg is model-read, so a default search drops it.
        rows = search_docs.search_docs("segment revenue", symbol="PPL")
        self.assertFalse([r for r in rows if r.get("extraction") == "model_read"])
        self.assertFalse([r for r in rows if r.get("page") == 68])
        flagged = search_docs.search_docs("segment revenue", symbol="PPL", include_model_read=True)
        ar_hits = [r for r in flagged if r.get("extraction") == "model_read"]
        self.assertTrue(ar_hits)
        self.assertEqual(ar_hits[0]["page"], 68)
        self.assertTrue(any("33296" in row["text"] for row in ar_hits))
        self.assertTrue(all(r["extraction"] == "model_read" for r in ar_hits))

    def test_rbi_policy_query(self):
        rows = search_docs.search_docs("repo rate decision", doc_types=["rbi"])
        self.assertTrue(rows)
        self.assertTrue(all(r["doc_type"] == "rbi" for r in rows))
        self.assertIn("repo rate", rows[0]["text"].lower())

    def test_fts_only_fallback_status(self):
        status = search_docs.warm()
        self.assertFalse(status["vector"])
        self.assertEqual(status["fallback"], "fts-only")
        rows = search_docs.search_docs("container volumes", symbol="CONCOR")
        self.assertTrue(rows)
        self.assertTrue(all(r["source"] == "fts" for r in rows))

    def test_vector_fusion_marks_both(self):
        index_dir = self.root / "vector_index"
        index_dir.mkdir(exist_ok=True)
        import numpy as np

        vectors = np.zeros((2, 384), dtype=np.float32)
        vectors[0, 0] = 1.0     # chunk 100
        vectors[1, 1] = 1.0     # chunk 200
        np.save(index_dir / "chunk_vectors.npy", vectors)
        np.save(index_dir / "chunk_ids.npy", np.array([100, 200], dtype=np.int64))
        (index_dir / "chunk_index_meta.json").write_text(
            json.dumps({"rows": 2, "dim": 384}), encoding="utf-8"
        )

        class FakeEmbedder:
            def embed(self, text, is_query=False):
                return [1.0] + [0.0] * 383

        with mock.patch.object(search_docs, "_embedder_hint", return_value=True), \
                mock.patch.object(search_docs, "_load_embedder", return_value=FakeEmbedder()):
            status = search_docs.warm(force=True)
            self.assertTrue(status["vector"])
            rows = search_docs.search_docs("container volumes", symbol="CONCOR")
        self.assertTrue(rows)
        self.assertEqual(rows[0]["source"], "fts+local_dense")

    def test_seed_dense_returns_fts_miss_without_paid_call(self):
        index_dir = self.root / "vector_index_nemotron8b"
        index_dir.mkdir(exist_ok=True)
        import numpy as np
        import query_embed

        vectors = np.zeros((2, 4096), dtype=np.float16)
        vectors[0, 0] = 1.0     # chunk 100, the only FTS hit
        vectors[1, 0] = 1.0     # chunk 200, a paraphrase FTS misses
        np.save(index_dir / "chunk_vectors.npy", vectors)
        np.save(index_dir / "chunk_ids.npy", np.array([100, 200], dtype=np.int64))
        (index_dir / "chunk_index_meta.json").write_text(
            json.dumps({"rows": 2, "dim": 4096}), encoding="utf-8"
        )
        old = os.environ.pop("REALITY_DATA_ALLOW_PAID_EMBED", None)
        try:
            with mock.patch.object(query_embed, "CACHE_DIR", self.root / ".qcache_compact"), \
                    mock.patch.object(search_docs.dense_free, "QCACHE_DIR",
                                      self.root / ".qcache_vectors"), \
                    mock.patch.object(query_embed, "_call",
                                      side_effect=AssertionError("paid embed called")), \
                    mock.patch.object(query_embed, "embed_query",
                                      side_effect=AssertionError("paid embed called")):
                query_embed.close()
                search_docs.warm(force=True)
                rows = search_docs.search_docs("container volumes", top_k=5)
        finally:
            search_docs.dense_free.clear()
            query_embed.close()
            if old is not None:
                os.environ["REALITY_DATA_ALLOW_PAID_EMBED"] = old
        self.assertTrue(rows)
        seed_hit = next(r for r in rows if "repo rate" in r["text"])
        self.assertIn("seed_dense", seed_hit["source"])
        self.assertEqual(rows[0]["source"], "fts+seed_dense")

    def test_as_of_drops_future_rows_and_counts_them(self):
        result = search_docs.search_docs(
            "segment revenue", symbol="ACME", top_k=20, as_of="2024-12-31"
        )
        self.assertIsInstance(result, dict)
        self.assertEqual(result["as_of"], "2024-12-31")
        self.assertGreaterEqual(result["hidden_after_as_of"], 1)
        self.assertTrue(result["results"])
        self.assertTrue(all(r["date"] <= "2024-12-31" for r in result["results"]))
        self.assertFalse(
            any("order book guidance" in r["text"] for r in result["results"])
        )
        # Without as_of the list contract is unchanged.
        self.assertIsInstance(
            search_docs.search_docs("segment revenue", symbol="ACME"), list
        )

    def test_date_from_before_isin_change_searches_all_company_isins(self):
        rows = search_docs.search_docs(
            "solar order book", symbol="RENEW", date_from="2021-01-01", top_k=20
        )
        texts = " ".join(r["text"] for r in rows)
        self.assertIn("old period", texts)
        self.assertIn("new period", texts)
        self.assertEqual(
            {r["isin"] for r in rows}, {"INE777R01011", "INE777R01029"}
        )
        archived = search_docs.search_docs(
            "rekeyed archive", symbol="RENEW",
            date_from="2022-01-01", date_to="2022-12-31", top_k=10,
        )
        self.assertTrue(archived)
        self.assertEqual({r["isin"] for r in archived}, {"INE777R01029"})

    def test_date_to_after_history_last_day_is_not_refused(self):
        rows = search_docs.search_docs(
            "solar order book", symbol="RENEW", date_to="2027-01-01", top_k=20
        )
        dates = {r["date"] for r in rows}
        self.assertIn("2022-06-15", dates)
        self.assertIn("2025-06-15", dates)

    def test_as_of_before_isin_change_hides_later_filings(self):
        result = search_docs.search_docs(
            "solar order book", symbol="RENEW", as_of="2023-06-30", top_k=20
        )
        self.assertIsInstance(result, dict)
        self.assertGreaterEqual(result["hidden_after_as_of"], 1)
        texts = " ".join(r["text"] for r in result["results"])
        self.assertIn("old period", texts)
        self.assertIn("rekeyed archive", texts)
        self.assertNotIn("new period", texts)
        self.assertTrue(all(r["date"] <= "2023-06-30" for r in result["results"]))

    def test_rekey_log_links_company_isins(self):
        rows = search_docs.search_docs(
            "turbine order book", symbol="REKEY", date_from="2019-01-01", top_k=20
        )
        texts = " ".join(r["text"] for r in rows)
        self.assertIn("old period", texts)
        self.assertIn("new period", texts)
        self.assertNotIn("rejected company", texts)
        self.assertEqual(
            {r["isin"] for r in rows}, {"INE793K01011", "INE793K01029"}
        )

    def test_rekey_log_rejects_different_issuer(self):
        rows = search_docs.search_docs(
            "turbine order book", symbol="REKEY", date_from="2019-01-01", top_k=20
        )
        self.assertFalse(any(r["isin"] == "INE799X01029" for r in rows))

    def test_as_of_caps_symbol_not_storage_chain(self):
        state = search_docs._state()
        aliases, isins = search_docs._resolve_symbol(
            state, "RENEW", "2023-06-30", date_from=None, date_to=None
        )
        self.assertEqual(isins, {"INE777R01011", "INE777R01029"})
        self.assertEqual(aliases, {"RENEW"})
        aliases, isins = search_docs._resolve_symbol(
            state, "RENEW", "2024-06-30", date_from=None, date_to=None
        )
        self.assertEqual(isins, {"INE777R01011", "INE777R01029"})
        self.assertEqual(aliases, {"RENEW"})

    def test_as_of_window_anchor_not_from_future_company(self):
        with self.assertRaises(ValueError):
            search_docs.search_docs(
                "factory output", symbol="REUSE",
                date_from="2023-01-01", date_to="2024-12-31",
                as_of="2020-06-30", top_k=10,
            )

    def test_symbol_reused_checks_all_aliases_and_isin(self):
        state = search_docs._state()
        self.assertTrue(search_docs._symbol_reused(state, {"INE881A01011"}))
        self.assertTrue(search_docs._symbol_reused(state, {"AUGMONT", "REUSE"}))
        self.assertFalse(search_docs._symbol_reused(state, {"INE16W401027"}))
        rows = search_docs.search_docs(
            "ambiguous factory output empty isin", symbol="INE882B01019", top_k=10
        )
        self.assertFalse(any(not r["isin"] for r in rows))

    def test_dated_search_does_not_fall_back_to_master(self):
        with self.assertRaises(ValueError):
            search_docs.search_docs(
                "segment revenue", symbol="PPL", date_from="2020-01-01"
            )

    def test_undated_keeps_empty_isin_chunks(self):
        rows = search_docs.search_docs(
            "empty isin chunk visible", symbol="AUGMONT", top_k=10
        )
        self.assertTrue(rows)
        self.assertTrue(
            any(r["isin"] == "" and "empty isin" in r["text"] for r in rows)
        )

    def test_reused_symbol_rows_filtered_before_pool_and_seed(self):
        rows = search_docs.search_docs(
            "shared phrase", symbol="REUSE",
            date_from="2018-01-01", date_to="2020-12-31", top_k=5,
        )
        self.assertTrue(rows)
        self.assertTrue(all(r["isin"] == "INE881A01011" for r in rows))
        self.assertTrue(any("old target filing" in r["text"] for r in rows))
        state = search_docs._state()
        allowed = search_docs._allowed_chunk_ids(
            state, {"REUSE"}, {"INE881A01011"}
        )
        self.assertIn(530, allowed)
        self.assertNotIn(521, allowed)
        self.assertNotIn(700, allowed)

    def test_reused_symbol_never_merges_different_companies(self):
        old = search_docs.search_docs(
            "factory output", symbol="REUSE", date_from="2018-01-01", top_k=20
        )
        old_text = " ".join(r["text"] for r in old)
        self.assertIn("legacy", old_text)
        self.assertNotIn("modern", old_text)
        self.assertEqual({r["isin"] for r in old}, {"INE881A01011"})

        new = search_docs.search_docs(
            "factory output", symbol="REUSE", date_from="2022-01-01", top_k=20
        )
        new_text = " ".join(r["text"] for r in new)
        self.assertIn("modern", new_text)
        self.assertNotIn("legacy", new_text)
        self.assertEqual({r["isin"] for r in new}, {"INE882B01019"})

        broad = search_docs.search_docs(
            "factory output", symbol="REUSE", date_to="2027-01-01", top_k=20
        )
        broad_text = " ".join(r["text"] for r in broad)
        self.assertNotIn("legacy", broad_text)
        self.assertIn("modern", broad_text)
        self.assertEqual({r["isin"] for r in broad}, {"INE882B01019"})

        as_of_old = search_docs.search_docs(
            "factory output", symbol="REUSE", as_of="2019-12-31", top_k=20
        )
        self.assertIsInstance(as_of_old, dict)
        as_of_text = " ".join(r["text"] for r in as_of_old["results"])
        self.assertIn("legacy", as_of_text)
        self.assertNotIn("modern", as_of_text)
        self.assertEqual(
            {r["isin"] for r in as_of_old["results"]}, {"INE881A01011"}
        )

        window_as_of = search_docs.search_docs(
            "factory output", symbol="REUSE",
            date_from="2019-01-01", date_to="2020-12-31",
            as_of="2024-06-30", top_k=20,
        )
        self.assertIsInstance(window_as_of, dict)
        window_text = " ".join(r["text"] for r in window_as_of["results"])
        self.assertIn("legacy", window_text)
        self.assertNotIn("modern", window_text)
        self.assertEqual(
            {r["isin"] for r in window_as_of["results"]}, {"INE881A01011"}
        )

        undated = search_docs.search_docs(
            "factory output", symbol="REUSE", top_k=20
        )
        undated_text = " ".join(r["text"] for r in undated)
        self.assertIn("modern", undated_text)
        self.assertNotIn("legacy", undated_text)
        self.assertNotIn("ambiguous", undated_text)
        self.assertEqual({r["isin"] for r in undated}, {"INE882B01019"})

    def test_invalid_date_rejected(self):
        with self.assertRaises(ValueError):
            search_docs.search_docs("revenue", date_from="2026-13-01")


if __name__ == "__main__":
    unittest.main(verbosity=2)
