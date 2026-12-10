"""T-313 round 3: layout-aware statement-page text (ar_layout_text)
and its wiring into the Ember runner. Synthetic words/PDFs only."""
import pytest

from reality_engine.ingestion.ar_layout_text import (
    LAYOUT_METHOD, words_to_row_lines)
from reality_engine.ingestion.ar_extract_ember import _layout_rebuilt_doc


def W(x, y, text, h=10.0):
    return (x, y, x + 10 * len(text), y + h, text, 0, 0, 0)


def test_rows_group_by_y_and_sort_by_x():
    words = [W(200, 100, "1,234"), W(50, 102, "Revenue"), W(300, 101, "987"),
             W(50, 130, "Profit"), W(200, 131, "42")]
    assert words_to_row_lines(words) == ["Revenue 1,234 987", "Profit 42"]


def test_overprinted_copies_drop_but_far_repeats_survive():
    # REGAL-style: same word drawn 3x within a few pt on one row.
    words = [W(50, 100, "Revenue"), W(53, 100, "Revenue"), W(56, 101, "Revenue"),
             W(200, 100, "2,214,174"), W(280, 100, "2,214,174"),  # current vs previous col (far)
             W(360, 100, "841,992")]
    assert words_to_row_lines(words) == ["Revenue 2,214,174 2,214,174 841,992"]


def test_empty_and_blank_words():
    assert words_to_row_lines([]) == []
    assert words_to_row_lines([W(0, 0, "  ")]) == []


def test_layout_rebuilt_doc_swaps_pages_and_stamps_method(tmp_path):
    pymupdf = pytest.importorskip("pymupdf")
    pdf = tmp_path / "1234560311.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((50, 100), "Revenue from operations 1,234 987")
    page.insert_text((50, 130), "Profit after tax 42 40")
    doc.save(pdf)
    doc.close()
    original = {"doc_id": "x", "file_key": "1234560311",
                "pages": {1: "scrambled stored text"},
                "page_methods": {1: "text_layer"}}
    out = _layout_rebuilt_doc(original, tmp_path)
    assert "Revenue from operations" in out["pages"][1]
    assert out["page_methods"][1] == LAYOUT_METHOD
    # stored doc untouched
    assert original["pages"][1] == "scrambled stored text"


def test_layout_rebuilt_doc_missing_pdf_keeps_stored(tmp_path):
    original = {"doc_id": "x", "file_key": "nope", "pages": {1: "stored"}}
    out = _layout_rebuilt_doc(original, tmp_path)
    assert out["pages"] == {1: "stored"}
