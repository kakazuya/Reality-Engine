"""T-252: ``pilot3.ocr --device ov`` (OpenVINO CPU) reads the same words and numbers as onnxruntime CPU."""
import pytest

pytest.importorskip("rapidocr")
pytest.importorskip("openvino")
fitz = pytest.importorskip("pymupdf")

from reality_engine.pilot3 import ocr  # noqa: E402

LINES = ["Revenue from operations 12,345.67 9,965.00", "Profit before tax (1,234) 37th AGM 2025",
         "EBITDA margin 18.4% Order book Rs 4,520 crore"]


def _page():
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    for i, line in enumerate(LINES):
        page.insert_text((60, 120 + 40 * i), line, fontsize=16)
    return doc, page


def _read(device):
    ocr._ENG.clear()
    doc, page = _page()
    try:
        text, words, _conf, nboxes = ocr.ocr_page(page, 300, device)
    finally:
        doc.close()
        ocr._ENG.clear()
    return [w[4] for w in words], nboxes


def test_openvino_cpu_matches_onnxruntime_cpu():
    base, nb = _read("cpu")
    got, nb_ov = _read("ov")
    assert nb >= len(LINES)
    assert got == base and nb_ov == nb
    assert "9,965.00" in got


def test_unknown_device_refused():
    ocr._ENG.clear()
    with pytest.raises(ValueError):
        ocr.engine("npu")
    ocr._ENG.clear()
