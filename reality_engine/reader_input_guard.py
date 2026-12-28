"""Shared pre-inference guard that refuses empty or marker-only document inputs.

No model call may run on empty text, whitespace-only text, page headers/markers alone, or a blank
page picture.  Refusals return ``NO_TEXT_STATE`` ("no text on the page") or ``BLANK_IMAGE_STATE``
so callers record the refusal state (routing to the picture path or listing it) and never count
the page as read.

A page holding only a number or a short table MUST NOT be refused: any surviving digit-bearing
token after explicit page-marker stripping keeps the input eligible.
"""
from __future__ import annotations

import base64
import binascii
import re

NO_TEXT_STATE = "no text on the page"
BLANK_IMAGE_STATE = "blank picture"
MIN_WORDS = 3

# Prompt body markers used across our readers (checked in order; last occurrence wins so an
# instruction paragraph that quotes the word never hides the actual payload).
_BODY_MARKERS = (
    re.compile(r"\nPAGES \(first \d+\):\n"),
    re.compile(r"\nTRANSCRIPT:\n"),
    re.compile(r"\nTEXT:\n"),
)

# Explicit page headers / markers / separators stripped before counting real words or numbers.
_CONTEXT_BLOCK_RE = re.compile(
    r"===\s*PAGE\s+\d+\s*\([^)]*CONTEXT\s+ONLY[^)]*\)\s*===.*?(?====\s*PAGE\s+\d+\s*===|\Z)",
    re.IGNORECASE | re.DOTALL,
)
_PAGE_MARKER_LINE_RE = re.compile(
    r"^\s*(?:"
    r"={2,}\s*page\s+\d+(?:\s*\([^)]*\))?\s*={2,}"
    r"|-{2,}\s*page\s+\d+(?:\s*\([^)]*\))?\s*-{2,}"
    r"|\[\s*page\s+\d+(?:\s+of\s+\d+)?\s*\]"
    r"|page\s+\d+\s+of\s+\d+"
    r"|page\s+\d+"
    r"|\d+\s*/\s*\d+"
    r"|\[metadata:[^\]]*\]"
    r"|[-=*_~]{3,}"
    r")\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_INLINE_METADATA_RE = re.compile(r"\[metadata:[^\]]*\]", re.IGNORECASE)
_INLINE_PAGE_MARKER_RE = re.compile(
    r"(?:={2,}|-{2,})\s*page\s+\d+(?:\s*\([^)]*\))?\s*(?:={2,}|-{2,})",
    re.IGNORECASE,
)
_TOKEN_RE = re.compile(r"\S+")
_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?"
          r"|nov(?:ember)?|dec(?:ember)?)\b\.?")
_DATE_RE = re.compile(
    rf"\b\d{{1,2}}(?:st|nd|rd|th)?[\s\-]*{_MONTH}(?:[\s,\-]*(?:19|20)\d\d\b|\s*['’\-]\d\d\b)?"
    rf"|\b{_MONTH}\s*\d{{1,2}}(?:st|nd|rd|th)?\s*,\s*(?:19|20)\d\d\b"
    rf"|\b{_MONTH}(?:[\s,\-]*(?:19|20)\d\d\b|\s*['’\-]\s*\d\d\b)"
    r"|\b\d{1,2}[-./]\d{1,2}[-./](?:19|20)?\d\d\b"
    r"|\b(?:(?:Q[1-4]|H[12]|9M)\s*)?(?:FY|CY)\s*['’\-]?\s*(?:20)?\d\d(?:\s*-\s*\d\d)?[AE]?(?![\w%]|[.,]\d)"
    r"|\b(?:Q[1-4]|H[12]|9M)\b"
    r"|^\s*(?:19|20)\d\d(?:\s*-\s*\d\d)?\s*$",
    re.IGNORECASE | re.MULTILINE,
)


class EmptyInputError(ValueError):
    """Raised by gateway wrappers when refusing an empty or marker-only input."""

    def __init__(self, state: str = NO_TEXT_STATE) -> None:
        super().__init__(state)
        self.state = state


def strip_page_markers(text: str | None) -> str:
    """Remove page headers, context-only blocks, metadata tags, form feeds and divider lines."""
    if not text:
        return ""
    s = str(text).replace("\f", "\n").replace("\r\n", "\n").replace("\r", "\n")
    s = _CONTEXT_BLOCK_RE.sub("\n", s)
    s = _INLINE_METADATA_RE.sub(" ", s)
    s = _INLINE_PAGE_MARKER_RE.sub("\n", s)
    s = _PAGE_MARKER_LINE_RE.sub("", s)
    return s


def extract_body_after_marker(prompt: str | None) -> str:
    """Return the payload after a reader prompt's body marker, or the whole string if none."""
    if not prompt:
        return ""
    s = str(prompt).replace("\r\n", "\n").replace("\r", "\n")
    best_end = -1
    for rx in _BODY_MARKERS:
        for m in rx.finditer(s):
            if m.end() > best_end:
                best_end = m.end()
    return s[best_end:] if best_end >= 0 else s


def check_text_input(text: str | None, *, min_words: int = MIN_WORDS) -> tuple[bool, str | None]:
    """Return ``(True, None)`` when readable text or any number survives marker stripping.

    Refuses empty, whitespace-only, marker-only, or fewer than ``min_words`` real words with no
    numeric token, returning ``(False, NO_TEXT_STATE)``.
    """
    cleaned = strip_page_markers(text)
    if not cleaned.strip():
        return False, NO_TEXT_STATE
    words = 0
    for tok in _TOKEN_RE.findall(cleaned):
        if any(ch.isdigit() for ch in tok):
            return True, None
        if sum(ch.isalpha() for ch in tok) >= 2:
            words += 1
            if words >= min_words:
                return True, None
    return False, NO_TEXT_STATE


def has_figure(text: str | None, page: int | None = None) -> bool:
    """Does a number survive once page markers, the page's own bare number and dates are taken out?"""
    cleaned = strip_page_markers(text)
    if page is not None:
        cleaned = "\n".join(x for x in cleaned.split("\n") if x.strip() != str(page))
    return any(ch.isdigit() for ch in _DATE_RE.sub(" ", cleaned))


def check_prompt_input(prompt: str | None, *, min_words: int = MIN_WORDS) -> tuple[bool, str | None]:
    """Check the document payload inside a full reader prompt (after ``TEXT:``/``TRANSCRIPT:``/``PAGES:``)."""
    return check_text_input(extract_body_after_marker(prompt), min_words=min_words)


def check_image_input(
    image_bytes: bytes | None = None,
    *,
    base64_str: str | None = None,
    max_span: int = 2,
) -> tuple[bool, str | None]:
    """Return ``(False, BLANK_IMAGE_STATE)`` for empty or flat blank images.

    Uses ``pymupdf`` lazily when installed to detect single-colour (white/black/solid) rendered
    pages.  Non-image placeholder strings/bytes used in offline mocks are accepted unless empty.
    """
    raw = image_bytes
    if raw is None:
        if not base64_str or not str(base64_str).strip():
            return False, BLANK_IMAGE_STATE
        try:
            raw = base64.b64decode(base64_str, validate=False)
        except (binascii.Error, ValueError):
            # Non-image test fixture placeholder (e.g. "b64") is not proven blank.
            return True, None
    if not raw:
        return False, BLANK_IMAGE_STATE
    try:
        import numpy as np
        import pymupdf
    except ImportError:
        return True, None
    try:
        pix = pymupdf.Pixmap(raw)
    except Exception:
        # Non-image test fixture bytes (e.g. mocked JPEG payload) are not proven blank.
        return True, None
    arr = np.frombuffer(pix.samples, dtype=np.uint8)
    if arr.size == 0:
        return False, BLANK_IMAGE_STATE
    if int(arr.max()) - int(arr.min()) <= max_span:
        return False, BLANK_IMAGE_STATE
    return True, None
