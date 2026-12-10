"""Layout-aware page text for AR statement pages (T-313 round 3).

The stored ``page_texts`` text layer (Colab extraction, content-stream
order) scrambles statement tables: labels and values come out in separate
blocks, some label lines vanish, and a few PDFs carry the same words
drawn five times at slightly offset positions (REGAL 2015). The Ember
reader then emits nothing from those pages (round-2 recall 22.8%),
because it cannot pair a label with its value (measured in
``checks/T313_selector_ember.md`` round 3).

This module rebuilds one page's text from word coordinates instead:
PyMuPDF ``words`` -> rows grouped by y, words sorted by x, near-identical
overprinted copies dropped (same word within a small x band on the same
row). The result reads as ``Label value_current value_previous`` lines,
which is what the reader prompt and the verbatim-snippet gate expect.

Scripts first (Shivam): this is a deterministic rebuild from the PDF
(sha256-matched to the stored text's source). Where the PDF text layer
itself lacks the labels (PAISALO 2013 balance sheet: 107 words on the
page), the rebuild stays sparse and the page needs the image path
instead; callers keep the stored text when no PDF is available.
"""
from __future__ import annotations

import statistics
import urllib.request
from pathlib import Path

__all__ = [
    "LAYOUT_METHOD", "words_to_row_lines", "rebuild_page_text",
    "rebuild_pdf_pages", "render_page_png", "fetch_pdf",
]

# Stamped as page method / text_source for rebuilt pages so every row
# traces to the layout rebuild (read-provenance: which text was read).
LAYOUT_METHOD = "text_layer_layout"

# Same word re-occurring within this x-distance (pt) on the same row is
# an overprinted copy (REGAL draws each word ~5 times within a few pt),
# not a second printing. Legitimate repeats (current vs previous column
# values are ~80pt apart) survive.
DEDUP_BAND_PT = 10.0


def words_to_row_lines(words) -> list[str]:
    """PyMuPDF-style words -> row lines.

    ``words`` items are ``(x0, y0, x1, y1, word, ...)`` sequences.
    Rows group by y with a tolerance of half the median word height;
    within a row words sort by x and overprinted copies (same word
    within ``DEDUP_BAND_PT``) drop. Pure function (no PDF needed)."""
    ws = [w for w in words if w and str(w[4]).strip()]
    if not ws:
        return []
    heights = [float(w[3]) - float(w[1]) for w in ws if float(w[3]) > float(w[1])]
    tol = max(2.0, 0.5 * statistics.median(heights)) if heights else 3.0
    ws.sort(key=lambda w: (float(w[1]), float(w[0])))
    rows: list[list] = []
    anchors: list[float] = []
    for w in ws:
        y = float(w[1])
        if rows and abs(y - anchors[-1]) <= tol:
            rows[-1].append(w)
        else:
            rows.append([w])
            anchors.append(y)
    lines: list[str] = []
    for row in rows:
        row.sort(key=lambda w: float(w[0]))
        kept: list[tuple[float, str]] = []
        for w in row:
            x0 = float(w[0])
            text = str(w[4])
            if any(t == text and abs(x0 - kx) <= DEDUP_BAND_PT for kx, t in kept):
                continue
            kept.append((x0, text))
        lines.append(" ".join(t for _, t in kept))
    return lines


def rebuild_page_text(pdf_path: str | Path, page_no: int) -> str:
    """Layout-rebuilt text of one 1-based PDF page (``""`` when the page
    has no words). Raises FileNotFoundError for a missing PDF."""
    import pymupdf

    path = Path(pdf_path)
    if not path.is_file():
        raise FileNotFoundError(f"PDF not found: {path}")
    doc = pymupdf.open(path)
    try:
        page = doc[int(page_no) - 1]
        return "\n".join(words_to_row_lines(page.get_text("words")))
    finally:
        doc.close()


def rebuild_pdf_pages(pdf_path: str | Path,
                      page_numbers) -> dict[int, str]:
    """Layout-rebuilt texts for the given 1-based pages, one PDF open."""
    import pymupdf

    path = Path(pdf_path)
    if not path.is_file():
        raise FileNotFoundError(f"PDF not found: {path}")
    doc = pymupdf.open(path)
    try:
        out: dict[int, str] = {}
        for p in page_numbers:
            p = int(p)
            out[p] = "\n".join(words_to_row_lines(doc[p - 1].get_text("words")))
        return out
    finally:
        doc.close()


def render_page_png(pdf_path: str | Path, page_no: int, *,
                    dpi: int = 170) -> bytes:
    """Render one 1-based page to PNG bytes (the image reading path for
    pages whose text layer lacks the labels)."""
    import pymupdf

    path = Path(pdf_path)
    if not path.is_file():
        raise FileNotFoundError(f"PDF not found: {path}")
    doc = pymupdf.open(path)
    try:
        zoom = float(dpi) / 72.0
        pix = doc[int(page_no) - 1].get_pixmap(
            matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        return pix.tobytes("png")
    finally:
        doc.close()


def fetch_pdf(url: str, dest: str | Path, *, timeout_s: int = 120,
              overwrite: bool = False) -> Path:
    """Download one annual-report PDF (BSE ``pdf_url`` pattern) to
    ``dest``; returns the path. Existing non-empty files are kept
    unless ``overwrite``. This is the raw-gather step the layout
    rebuild needs; bulk fetching stays a separate raw job."""
    dest = Path(dest)
    if dest.is_file() and dest.stat().st_size > 10000 and not overwrite:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(
        str(url),
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                               "RealityEngine-research"})
    with urllib.request.urlopen(req, timeout=int(timeout_s)) as resp:
        data = resp.read()
    if not data.startswith(b"%PDF-"):
        raise ValueError(f"not a PDF from {url}: {len(data)} bytes")
    dest.write_bytes(data)
    return dest
