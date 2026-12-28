"""Chunk bodies are slices of the original text, whatever the tokenizer does (T-258 part 4).

The real local tokenizer is uncased: its decode lower-cases and re-spaces text.
Chunking must use it only to count window lengths. A fake tokenizer with the same
bad decode (and no offsets) proves the slice path without the local model files.
"""
from __future__ import annotations

import re
import unicodedata
import unittest
from types import SimpleNamespace

from reality_engine.processing.document_parser import DocumentParser


class LowercasingTokenizer:
    """Word tokenizer whose decode lower-cases and re-spaces, like an uncased BPE."""

    def __init__(self, with_offsets: bool = False):
        self.with_offsets = with_offsets
        self.vocab: dict[str, int] = {}

    def encode(self, text: str):
        ids, offsets = [], []
        for m in re.finditer(r"\S+", text):
            word = m.group(0).lower()
            if word not in self.vocab:
                self.vocab[word] = len(self.vocab) + 1
            ids.append(self.vocab[word])
            offsets.append((m.start(), m.end()))
        enc = SimpleNamespace(ids=ids)
        if self.with_offsets:
            enc.offsets = offsets
        return enc

    def decode(self, ids) -> str:
        inv = {v: k for k, v in self.vocab.items()}
        return "  ".join(inv[i] for i in ids)  # lower-cased, double-spaced


TEXT = ("ACME Limited Q1 FY27 Revenue 1,000 Crore EBITDA 200 Crore Margin 20% "
        "Order Book 5,000 Crore Capex Plan 750 Crore Capacity Addition Expected Soon")


class ChunkSliceTest(unittest.TestCase):
    def _chunks(self, tok) -> list[str]:
        parser = DocumentParser(chunk_tokens=5, overlap_tokens=1)
        return [c.embed_text for c in parser.chunk_text(TEXT, {"symbol": "ACME"}, tokenizer=tok)]

    def test_bodies_are_slices_of_original_without_offsets(self):
        cleaned = re.sub(r"\s+", " ", TEXT).strip()
        bodies = self._chunks(LowercasingTokenizer())
        self.assertGreater(len(bodies), 1)
        for body in bodies:
            self.assertIn(body, cleaned)                 # a literal slice
            self.assertEqual(body, body.strip())
        self.assertTrue(bodies[0].startswith("ACME Limited Q1 FY27"))
        self.assertIn("EBITDA", " ".join(bodies))        # case kept, not decoded
        self.assertNotIn("  ", " ".join(bodies))

    def test_bodies_are_slices_of_original_with_offsets(self):
        cleaned = re.sub(r"\s+", " ", TEXT).strip()
        bodies = self._chunks(LowercasingTokenizer(with_offsets=True))
        for body in bodies:
            self.assertIn(body, cleaned)
        self.assertTrue(bodies[0].startswith("ACME Limited Q1 FY27"))

    def test_overlap_windows_keep_original_case(self):
        bodies = self._chunks(LowercasingTokenizer())
        first, second = bodies[0].split(), bodies[1].split()
        self.assertEqual(first[-1:], second[:1])         # 1-token overlap, real words

    def test_combining_marks_are_not_sliced_away(self):
        # BGE offsets can end a token before its combining marks (Hindi vowel
        # signs, Tamil pulli); boundaries must extend past them (review, 23 Dec).
        class MarkTruncating(LowercasingTokenizer):
            def encode(self, text):
                enc = super().encode(text)
                offsets = []
                for start, end in [(m.start(), m.end()) for m in re.finditer(r"\S+", text)]:
                    while end > start and (unicodedata.combining(text[end - 1])
                                           or unicodedata.category(text[end - 1]).startswith("M")):
                        end -= 1
                    offsets.append((start, end))
                return SimpleNamespace(ids=enc.ids, offsets=offsets)

        text = "वित्तीय परिणाम हैं தமிழ் revenue grew strongly this quarter"
        parser = DocumentParser(chunk_tokens=50, overlap_tokens=0)
        bodies = [c.embed_text for c in parser.chunk_text(text, {"symbol": "ACME"}, tokenizer=MarkTruncating(True))]
        cleaned = re.sub(r"\s+", " ", text).strip()
        self.assertEqual(bodies, [cleaned])
        self.assertIn("हैं", bodies[0])
        self.assertIn("தமிழ்", bodies[0])

    def test_long_unspaced_text_splits_within_budget(self):
        class CharTokenizer:
            def encode(self, text):
                return SimpleNamespace(ids=[ord(ch) for ch in text])

        text = "營業收入" * 40                       # 160 chars, no spaces at all
        parser = DocumentParser(chunk_tokens=8, overlap_tokens=1)
        chunks = parser.chunk_text(text, {"symbol": "ACME"}, tokenizer=CharTokenizer())
        self.assertGreater(len(chunks), 1)
        for c in chunks:
            self.assertLessEqual(len(c.embed_text), 8)
            self.assertEqual(text[c.char_start:c.char_end], c.embed_text)

    def test_special_tokens_are_budgeted_inside_the_window(self):
        class WithSpecials(LowercasingTokenizer):
            def encode(self, text, add_special_tokens=True):
                enc = super().encode(text)
                if add_special_tokens:
                    return SimpleNamespace(ids=[0] + enc.ids + [0],
                                           offsets=[(0, 0)] + [(m.start(), m.end()) for m in re.finditer(r"\S+", text)] + [(len(text), len(text))])
                return SimpleNamespace(ids=enc.ids,
                                       offsets=[(m.start(), m.end()) for m in re.finditer(r"\S+", text)])

        bodies = self._chunks(WithSpecials(True))
        # 5-token budget minus the 2 specials the embedder adds: 3 content words,
        # so the encoded chunk (with specials) is exactly 5 ids, never over.
        self.assertEqual(len(bodies[0].split()), 3)

    def test_real_tokenizer_chunks_fit_the_embedder_limit(self):
        # The reviewer's pages, synthetically: long English, Devanagari and an
        # unspaced URL run. Every chunk must encode (WITH specials) to <= 512 ids,
        # be an exact slice, and together cover the text with no gaps or doubling
        # beyond the intended overlap.
        import pathlib

        import pytest

        pytest.importorskip("tokenizers")
        from tokenizers import Tokenizer

        root = pathlib.Path(__file__).resolve().parents[2]
        candidates = [root / "reality_engine/data/models/bge-small-en-v1.5/tokenizer.json",
                      root.parents[1] / "Info_Diffusion_Model/reality_engine/data/models/bge-small-en-v1.5/tokenizer.json"]
        path = next((c for c in candidates if c.exists()), None)
        if path is None:
            pytest.skip("no local BGE tokenizer on this machine")
        tok = Tokenizer.from_file(str(path))
        texts = ["Revenue from operations grew strongly across every segment this quarter " * 120,
                 "वित्तीय परिणाम हैं राजस्व बढ़ा है " * 120,
                 "https://example.com/" + "a" * 3000 + " revenue report " * 400]
        parser = DocumentParser(chunk_tokens=512, overlap_tokens=64)
        for text in texts:
            cleaned = re.sub(r"\s+", " ", text).strip()     # chunk offsets are into the cleaned text
            chunks = parser.chunk_text(text, {"symbol": "ACME"}, tokenizer=tok)
            self.assertGreater(len(chunks), 1)
            covered = 0
            for c in chunks:
                self.assertLessEqual(len(tok.encode(c.embed_text).ids), 512)
                self.assertEqual(cleaned[c.char_start:c.char_end], c.embed_text)
                self.assertLessEqual(c.char_start, covered)          # no gap
                covered = max(covered, c.char_end)
            self.assertEqual(covered, len(cleaned))                  # nothing lost at the end

    def test_bad_tokenizer_falls_back_to_words(self):
        class Boom:
            def encode(self, text):
                raise RuntimeError("nope")

        parser = DocumentParser(chunk_tokens=5, overlap_tokens=1)
        bodies = [c.embed_text for c in parser.chunk_text(TEXT, {"symbol": "ACME"}, tokenizer=Boom())]
        self.assertTrue(bodies[0].startswith("ACME Limited"))


if __name__ == "__main__":
    unittest.main()
