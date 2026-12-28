"""Digital/scanned document extraction and financial transcript chunking."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Callable, Iterable, Optional


@dataclass
class DocumentChunk:
    id: str
    text: str
    symbol: str = ""
    isin: str = ""
    fiscal_year: str = ""
    doc_type: str = "DOCUMENT"
    document_date: str = ""
    page_start: Optional[int] = None
    page_end: Optional[int] = None
    source_path: str = ""
    industry_id: Optional[int] = None
    # Text handed to the embedder. ``text`` keeps the metadata header for FTS and
    # provenance; the header is machine-generated and identical on nearly every
    # chunk, so embedding it costs ~4% of every forward pass and adds a
    # corpus-common direction that has to be removed downstream.
    embed_text: str = ""
    # Statutory / financial-statement material (balance sheets, restated
    # accounts, audit notes). Kept in the lexical index — searchable — but not
    # worth a dense vector: the numbers themselves live in the structured tables.
    is_boilerplate: bool = False
    # Slice of this chunk's body inside the cleaned text that was chunked
    # (-1 when unknown). Lets callers map a chunk back to source pages by
    # offset instead of searching for its (possibly repeated) body again.
    char_start: int = -1
    char_end: int = -1

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ConcallSectionPruner:
    """Remove low-value transcript boilerplate while retaining discussion sections."""

    _start = re.compile(r"\b(management\s+(?:remarks|commentary)|question\s*(?:and|&)\s*answer|analyst\s*q\s*&?\s*a)\b", re.I)
    _noise = re.compile(r"^\s*(?:safe harbor|forward[- ]looking statements?|operator:|good morning everyone|welcome to the conference call|thank you for joining)\b.*$", re.I)

    def prune(self, text: str) -> str:
        text = re.sub(r"\r\n?", "\n", text or "")
        lines = [line.strip() for line in text.splitlines()]
        lines = [line for line in lines if line and not self._noise.fullmatch(line)]
        cleaned = "\n".join(lines)
        # Drop opening boilerplate only up to the first useful transcript heading.
        match = self._start.search(cleaned)
        if match and match.start() > 0:
            cleaned = cleaned[match.start():]
        return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


# ---------------------------------------------------------------------------
# PUA-poison text-layer detector (Slice E, pre-registered threshold).
#
# Proven cause: a PDF whose embedded text layer is ~314k chars of U+F0xx PUA
# (299,549 PUA, 0 ASCII) from an unembedded custom font. prune() passes it
# through; the BPE tokenizer collapses it to 2 ids with empty decode -> 0
# chunks, surfacing as a generic ``no_chunks`` retry loop. PUA codepoints
# U+E000-U+F8FF are never legitimate body text in this corpus, so a layer
# dominated by them is a poison signal, not content.
# ---------------------------------------------------------------------------

#: Pre-registered PUA-poison threshold: fraction of chars in U+E000-U+F8FF
#: at or above which the text layer is distrusted in favour of OCR.
PUA_POISON_THRESHOLD = 0.5


def pua_rate(text: str) -> float:
    """Return the fraction of chars in the Unicode Private Use Area."""
    if not text:
        return 0.0
    return sum(1 for ch in text if 0xE000 <= ord(ch) <= 0xF8FF) / len(text)


def is_pua_poisoned(text: str, threshold: float = PUA_POISON_THRESHOLD) -> bool:
    """True when the PUA fraction meets/exceeds the poison threshold."""
    if not text:
        return False
    return pua_rate(text) >= threshold


class DocumentParser:
    def __init__(self, ocr_engine: Optional[Callable[[Any], dict[str, Any]]] = None, chunk_tokens: int = 512, overlap_tokens: int = 64):
        self.ocr_engine = ocr_engine
        self.chunk_tokens = chunk_tokens
        self.overlap_tokens = overlap_tokens
        self.pruner = ConcallSectionPruner()

    @staticmethod
    def _metadata_header(metadata: dict[str, Any]) -> str:
        return "[Metadata: Symbol: {symbol} | FY: {fy} | Doc: {doc} | Date: {date}]".format(
            symbol=metadata.get("symbol", ""), fy=metadata.get("fiscal_year", metadata.get("fy", "")),
            doc=metadata.get("doc_type", metadata.get("doc", "DOCUMENT")), date=metadata.get("document_date", metadata.get("date", "")),
        )

    # Statutory / financial-statement vocabulary. A chunk matching this is
    # lexically useful (someone may search "restated consolidated financial
    # statements") but semantically inert — the figures are read from the
    # structured financial tables, not from prose. Measured at 33.5% of all
    # corpus chunks (35% of offer documents).
    _BOILER_SECTION = re.compile(
        r"(restated\s+(consolidated\s+)?(financial|statement)|statement of assets and liabilities|"
        r"cash flow statement|cashflow statement|notes to the (restated )?(financial|consolidated)|"
        r"balance sheet as at|statement of profit and loss|related party transactions|"
        r"significant accounting policies|auditor'?s? (report|opinion)|"
        r"definitions and abbreviations|capital structure of the company|"
        r"statement of possible (special )?tax benefits|offer for sale|bid lot|price band|"
        r"book running lead manager|registrar to the offer)",
        re.I,
    )

    @staticmethod
    def _encode(tok, text: str):
        """Encode without special tokens ([CLS]/[SEP]) when the tokenizer allows it.

        Boundaries are computed over content tokens only; the specials the
        embedder adds are budgeted separately (see `_special_count`), so a
        512-token window holds 510 content tokens and encodes to exactly 512.
        """
        try:
            return tok.encode(text, add_special_tokens=False)
        except TypeError:
            return tok.encode(text)

    @staticmethod
    def _special_count(tok) -> int:
        """Special tokens ([CLS]/[SEP]) the embedder adds around each chunk."""
        try:
            with_s = len(DocumentParser._enc_ids(tok.encode("word")))
            without_s = len(DocumentParser._enc_ids(tok.encode("word", add_special_tokens=False)))
            return max(0, with_s - without_s)
        except Exception:  # noqa: BLE001 - a tokenizer without the kwarg adds none we can count
            return 0

    @staticmethod
    def _bpe_tokenize(text: str) -> Optional[list]:
        """Tokenise with the same tokenizer the embedder uses, when available.

        The chunker historically counted WORDS while the ONNX embedder truncates
        at 512 BPE tokens, so a 512-word chunk (~730 tokens) stored 30% more text
        than it ever embedded — text that was FTS-searchable but invisible to
        vector retrieval. Chunking in the model's own units removes that blind
        spot. Returns None when the tokenizer is unavailable (word fallback).
        """
        try:
            from reality_engine.ingestion.onnx_embedder import onnx_embedder
            onnx_embedder._ensure()
            tok = onnx_embedder._tokenizer
            if tok is None:
                return None
            return DocumentParser._enc_ids(DocumentParser._encode(tok, text))
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _enc_ids(enc) -> list:
        return list(getattr(enc, "ids", enc) or [])

    @staticmethod
    def _past_combining(text: str, i: int) -> int:
        """First index at or after `i` that is not a combining mark (Mn/Mc/Me)."""
        while i < len(text) and (unicodedata.combining(text[i]) or unicodedata.category(text[i]).startswith("M")):
            i += 1
        return i

    @classmethod
    def _char_boundaries(cls, text: str, tok, enc) -> Optional[list[int]]:
        """Char offset for each token boundary (len == tokens+1), in the ORIGINAL text.

        The tokenizer only counts window lengths here; chunk text is always sliced
        from ``text`` itself. Decoding token ids back is not an option: an uncased
        tokenizer lower-cases and re-spaces its decode, so stored chunks would no
        longer be slices of the source (T-258 part 4). Uses the encoding's offsets
        when present; otherwise finds each boundary by counting tokens over word
        prefixes of the original text (token counts grow monotonically there).
        """
        ids = cls._enc_ids(enc)
        offsets = getattr(enc, "offsets", None)
        if offsets is not None and len(offsets) == len(ids):
            bounds = [int(offsets[0][0]) if offsets else 0]
            for _, end in offsets:
                bounds.append(max(bounds[-1], int(end)))
            if len(bounds) == len(ids) + 1 and bounds[-1] <= len(text):
                # BGE offsets can end a token before its combining marks (Hindi
                # vowel signs, a Tamil pulli): extend every boundary past the
                # marks of the character it follows, and pin the last to the
                # true end of the text, so no suffix is ever sliced away.
                fixed = [bounds[0]]
                for k in range(1, len(bounds) - 1):
                    fixed.append(min(max(fixed[-1], cls._past_combining(text, bounds[k])), bounds[k + 1]))
                fixed.append(len(text))
                return fixed

        def count_upto(pos: int) -> int:
            return len(cls._enc_ids(cls._encode(tok, text[:pos])))

        def bisect_bounds(ends: list[int]) -> list[int]:
            out = [0]
            for k in range(1, len(ids) + 1):
                lo, hi = 0, len(ends) - 1
                while lo < hi:  # first end whose token count reaches k
                    mid = (lo + hi) // 2
                    if count_upto(ends[mid]) >= k:
                        hi = mid
                    else:
                        lo = mid + 1
                out.append(max(out[-1], ends[lo]))
            return out

        ends = [0] + [m.end() for m in re.finditer(r"\S+", text)] + [len(text)]
        bounds = bisect_bounds(ends)
        if len(set(bounds)) < len(bounds) and len(text) > 1:
            # Long text without spaces collapses word-end boundaries onto one
            # point; re-bisect over grapheme-cluster ends instead, so windows
            # still split inside the token budget instead of emitting one chunk.
            clusters = [0] + [i for i in range(1, len(text) + 1)
                              if i == len(text) or not (unicodedata.combining(text[i])
                                                       or unicodedata.category(text[i]).startswith("M"))]
            refined = bisect_bounds(clusters)
            if len(set(refined)) > len(set(bounds)):
                bounds = refined
        bounds[-1] = len(text)
        return bounds if len(bounds) == len(ids) + 1 else None

    def chunk_text(self, text: str, metadata: Optional[dict[str, Any]] = None, source_path: str = "",
                   tokenizer: Optional[Any] = None) -> list[DocumentChunk]:
        metadata = metadata or {}
        cleaned = re.sub(r"\s+", " ", self.pruner.prune(text) or "").strip()
        if not cleaned:
            return []
        words = cleaned.split(" ")
        header = self._metadata_header(metadata)
        chunk_meta = {k: metadata.get(k, "") for k in ("symbol", "isin", "fiscal_year", "doc_type", "document_date")}

        # The tokenizer only measures window lengths; bodies are slices of
        # ``cleaned`` itself, never a decode (which may lower-case/re-space).
        bounds: Optional[list[int]] = None
        total = len(words)
        specials = 0
        tok_for_check = None
        if tokenizer is not None:
            try:
                enc = self._encode(tokenizer, cleaned)
                ids = self._enc_ids(enc)
                if ids:
                    bounds = self._char_boundaries(cleaned, tokenizer, enc)
                    total = len(ids) if bounds else len(words)
                    specials = self._special_count(tokenizer) if bounds else 0
                    tok_for_check = tokenizer if bounds else None
            except Exception:  # noqa: BLE001 - a bad tokenizer falls back to words
                bounds, total = None, len(words)
        elif ids := self._bpe_tokenize(cleaned):
            try:
                from reality_engine.ingestion.onnx_embedder import onnx_embedder
                tok = onnx_embedder._tokenizer
                enced = self._encode(tok, cleaned)
                bounds = self._char_boundaries(cleaned, tok, enced)
                total = len(ids) if bounds else len(words)
                specials = self._special_count(tok) if bounds else 0
                tok_for_check = tok if bounds else None
            except Exception:  # noqa: BLE001
                bounds, total = None, len(words)
        # Every chunk must fit the embedder's limit WITH its special tokens:
        # content window = chunk_tokens - specials, overlap counted in content.
        window = max(1, self.chunk_tokens - specials) if bounds else self.chunk_tokens
        step = max(1, window - self.overlap_tokens)
        spans = [(s, min(s + window, total)) for s in range(0, total, step)]
        word_starts: list[int] = []
        pos0 = 0
        for w in words:
            word_starts.append(pos0)
            pos0 += len(w) + 1

        chunks: list[DocumentChunk] = []
        for idx, (start, end) in enumerate(spans):
            if bounds:
                raw = cleaned[bounds[start]:bounds[end]]
                body = raw.strip()
                char_start = bounds[start] + (len(raw) - len(raw.lstrip()))
                char_end = bounds[end] - (len(raw) - len(raw.rstrip()))
                # Boundary extension (combining marks) and re-encoding a slice can
                # cost one token over the budget; shrink whole tokens until the
                # body as the embedder will encode it (specials included) fits.
                while body and tok_for_check is not None and end > start \
                        and len(self._enc_ids(tok_for_check.encode(body))) > self.chunk_tokens:
                    end -= 1
                    raw = cleaned[bounds[start]:bounds[end]]
                    body = raw.strip()
                    char_end = bounds[end] - (len(raw) - len(raw.rstrip()))
            else:
                body = " ".join(words[start:end]).strip()
                char_start = word_starts[start] if start < len(word_starts) else -1
                char_end = (word_starts[end - 1] + len(words[end - 1])) if end > start else char_start
            if not body:
                continue
            chunks.append(DocumentChunk(
                id=f"{metadata.get('symbol', 'DOCUMENT')}-{idx}",
                text=f"{header}\n{body}",
                embed_text=body,
                char_start=char_start,
                char_end=char_end,
                is_boilerplate=bool(self._BOILER_SECTION.search(body)),
                source_path=source_path,
                **chunk_meta,
                industry_id=metadata.get("industry_id"),
            ))
            if end >= total:
                break
        return chunks

    def parse_text(self, text: str, metadata: Optional[dict[str, Any]] = None, source_path: str = "") -> list[DocumentChunk]:
        return self.chunk_text(text, metadata, source_path)

    def extract_pdf(self, path: str | Path, metadata: Optional[dict[str, Any]] = None) -> list[DocumentChunk]:
        path = Path(path)
        metadata = dict(metadata or {})
        pages: list[str] = []
        try:
            import fitz  # type: ignore
            with fitz.open(path) as pdf:
                pages = [page.get_text("text") for page in pdf]
                if sum(len(p) for p in pages) < 300 and self.ocr_engine:
                    pages = [self.ocr_engine(page.get_pixmap(matrix=fitz.Matrix(2, 2))) .get("raw_text", "") for page in pdf]
        except ImportError:
            try:
                import pdfplumber  # type: ignore
                with pdfplumber.open(path) as pdf:
                    pages = [(page.extract_text() or "") for page in pdf.pages]
            except ImportError as exc:
                raise RuntimeError("Install PyMuPDF or pdfplumber to parse PDFs") from exc
        metadata.setdefault("doc_type", "PDF")
        return self.chunk_text("\n\n".join(pages), metadata, str(path))

    def parse(self, path: str | Path, metadata: Optional[dict[str, Any]] = None) -> list[DocumentChunk]:
        path = Path(path)
        if path.suffix.lower() == ".pdf":
            return self.extract_pdf(path, metadata)
        return self.parse_text(path.read_text(encoding="utf-8", errors="replace"), metadata, str(path))

# ---------------------------------------------------------------------------
# Fiscal-period extraction (findings §11, FYAudit 5k-sample spec).
#
# BODY-ONLY: callers MUST pass body text (via chunk_body) — never raw content.
# Every stored chunk carries a machine-generated header containing a literal
# ``FY:`` (``[Metadata: Symbol: … | FY: … | …]``), empty 99.94% of the time, so
# a naive content regex is 100% noise. Patterns below run on the body only.
#
# Priority: P1 Q-FY > P2 FY-range > P3/P4 FY-short/year > P5 anchored YY-range
# > P6 quarter-end date (corroboration only, never overrides P1–P5 on the same
# chunk). Tie-breaks: specificity > rightmost match > multi-conflict → NULL.
# Confidence: 1.0 P1/P7, 0.9 P2/P4, 0.7 P3-anchored (else 0.5, still stored),
# 0.5 P5, 0.3 P6, 0.2 MULTI → NULL, 0.0 NONE. Backtest scope: confidence >= 0.5.
# ---------------------------------------------------------------------------

_METADATA_STRIP = re.compile(r"^\s*\[Metadata:.*?\]\s*")

_P1_QFY = re.compile(r"\bQ\s*([1-4])\s*FY\s*(\d{2}|\d{4})(?:\s*[-–]\s*(\d{2}|\d{4}))?\b", re.IGNORECASE)
_P2_FY_RANGE = re.compile(r"\bFY\s*(20\d{2})\s*[-–]\s*(\d{2}|\d{4})\b", re.IGNORECASE)
_P3_FY_SHORT = re.compile(r"\bFY\s*(\d{2})\b", re.IGNORECASE)
_P4_FY_YEAR = re.compile(r"\bFY\s*(20\d{2})\b", re.IGNORECASE)
_P5_YY_RANGE = re.compile(r"\b(20\d{2})\s*[-–/]\s*(\d{2})\b", re.IGNORECASE)
# Quarter-end date, day-first ("30 June 2024") or month-first ("December 31,
# 2023"); months restricted to Indian quarter-ends.
_P6_QTR_DATE = re.compile(
    r"\bquarter\s+ended\s+(?:(\d{1,2})(?:st|nd|rd|th)?\s+)?"
    r"(June|September|December|March)\s*,?\s*"
    r"(?:(\d{1,2})(?:st|nd|rd|th)?\s*,?\s*)?(20\d{2})\b",
    re.IGNORECASE,
)
_P7_HFY = re.compile(r"\bH\s*([12])\s*FY\s*(\d{2}|\d{4})\b", re.IGNORECASE)
_ANCHOR = re.compile(
    r"\b(?:FY|fiscal|financial\s+year|quarter|Q[1-4]|H[12]|annual\s+report|results)\b",
    re.IGNORECASE,
)
_URL = re.compile(r"https?://\S+")
_ANCHOR_WINDOW = 80

# Indian FY mapping for quarter-end months: (quarter, year offset to the March
# that ends the fiscal year). June 2024 → Q1 of FY ending Mar 2025 → Q1FY25.
_P6_QTR: dict[str, tuple[str, int]] = {
    "june": ("Q1", 1),
    "september": ("Q2", 1),
    "december": ("Q3", 1),
    "march": ("Q4", 0),
}


def chunk_body(content: str) -> str:
    """Return the body of a stored chunk: content after the first newline.

    The first line is the machine-generated ``[Metadata: …]`` header; a stray
    leading header (no newline) is stripped as well. All fiscal patterns run
    on this return value, never on raw ``content``.
    """
    text = content or ""
    if "\n" in text:
        text = text.split("\n", 1)[1]
    return _METADATA_STRIP.sub("", text).strip()


def _fy(tok: str) -> str:
    """Normalise a 2- or 4-digit year token to ``FY{YY}`` (range → end year)."""
    return f"FY{int(tok[-2:]):02d}"


def extract_fiscal_period(body: str) -> tuple[Optional[str], float, str]:
    """Label body text with (fiscal_period, confidence, source).

    ``body`` MUST already be header-stripped (see chunk_body). Returns
    ``(None, 0.2, "MULTI")`` on same-tier conflicting years, ``(None, 0.0,
    "NONE")`` when nothing body-genuine fires. Sources: QFY | FY_RANGE |
    FY_SHORT | FY_YEAR | YY_RANGE | QTR_DATE | H_FY | MULTI | NONE.
    """
    text = body or ""
    if not text.strip():
        return (None, 0.0, "NONE")
    url_spans = [(m.start(), m.end()) for m in _URL.finditer(text)]

    def _in_url(start: int) -> bool:
        return any(s <= start < e for s, e in url_spans)

    def _anchored(start: int, end: int) -> bool:
        before = text[max(0, start - _ANCHOR_WINDOW):start]
        after = text[end:end + _ANCHOR_WINDOW]
        return _ANCHOR.search(before) is not None or _ANCHOR.search(after) is not None

    # Tier 0: P1 quarter + P7 half-year (P1-level specificity).
    t0: list[tuple[int, str, float, str]] = []
    for m in _P1_QFY.finditer(text):
        yy_tok = m.group(3) if m.group(3) else m.group(2)
        t0.append((m.start(), f"Q{int(m.group(1))}{_fy(yy_tok)}", 1.0, "QFY"))
    for m in _P7_HFY.finditer(text):
        t0.append((m.start(), f"H{int(m.group(1))}{_fy(m.group(2))}", 1.0, "H_FY"))
    # Tier 1: P2 FY range.
    t1 = [(m.start(), _fy(m.group(2)), 0.9, "FY_RANGE") for m in _P2_FY_RANGE.finditer(text)]
    # Tier 2: P3 FY short + P4 FY year (URL-guarded).
    t2: list[tuple[int, str, float, str]] = []
    for m in _P3_FY_SHORT.finditer(text):
        if _in_url(m.start()):
            continue
        conf = 0.7 if _anchored(m.start(), m.end()) else 0.5
        t2.append((m.start(), _fy(m.group(1)), conf, "FY_SHORT"))
    for m in _P4_FY_YEAR.finditer(text):
        if _in_url(m.start()):
            continue
        t2.append((m.start(), _fy(m.group(1)), 0.9, "FY_YEAR"))
    # Tier 3: P5 YY range, anchored only (URL-guarded).
    t3: list[tuple[int, str, float, str]] = []
    for m in _P5_YY_RANGE.finditer(text):
        if _in_url(m.start()):
            continue
        if not _anchored(m.start(), m.end()):
            continue
        t3.append((m.start(), _fy(m.group(2)), 0.5, "YY_RANGE"))
    # Tier 4: P6 quarter-end date (corroboration only — evaluated last so it
    # never overrides P1–P5 on the same chunk).
    t4: list[tuple[int, str, float, str]] = []
    for m in _P6_QTR_DATE.finditer(text):
        quarter, offset = _P6_QTR[m.group(2).lower()]
        year = int(m.group(4)) + offset
        t4.append((m.start(), f"{quarter}FY{year % 100:02d}", 0.3, "QTR_DATE"))

    for tier in (t0, t1, t2, t3, t4):
        if not tier:
            continue
        # Same-tier matches sharing one year (all values end FY{YY}):
        # rightmost wins (results sections trail cover). Conflicting years
        # (e.g. P2 FY24 + P2 FY25) have no winner → NULL + MULTI + 0.2.
        if len({value[-2:] for _, value, _, _ in tier}) > 1:
            return (None, 0.2, "MULTI")
        start, value, conf, source = max(tier, key=lambda t: t[0])
        return (value, conf, source)
    return (None, 0.0, "NONE")
