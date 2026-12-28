"""Layout rules of the local deck reader, on made-up pages (no model, no OCR)."""
import pymupdf

from reality_engine.scripts.deck_local_read import read, std_period


def deck(tmp_path, texts):
    doc = pymupdf.open()
    page = doc.new_page(width=960, height=540)
    for x, y, t, size in texts:
        page.insert_text((x, y), t, fontsize=size)
    f = tmp_path / "d.pdf"
    doc.save(f)
    return {r["v"]: r for r in read(str(f), None, 1, ocr=False)["rows"] if r["k"] == "num"}


def test_periods():
    assert std_period("H1 FY27") == "H1FY27"
    assert std_period("Q2 FY26") == "Q2FY26"


def test_table_takes_row_label_column_period_and_scale(tmp_path):
    rows = deck(tmp_path, [(40, 60, "Financial summary (Rs Cr)", 24), (300, 150, "H1 FY27", 12), (450, 150, "H1 FY26", 12),
                           (40, 190, "Revenue", 12), (305, 190, "1,234", 12), (455, 190, "987", 12)])
    assert rows["1,234"]["metric"] == "Revenue"
    assert rows["1,234"]["pstd"] == "H1FY27"
    assert rows["987"]["pstd"] == "H1FY26"


def test_duration_is_not_money(tmp_path):
    rows = deck(tmp_path, [(40, 60, "Order book (Rs Crore)", 24), (40, 200, "Execution period 4-6 years", 12)])
    assert rows["4-6"]["unit"] == "years"


def test_no_figure_is_dropped_without_a_model(tmp_path):
    rows = deck(tmp_path, [(40, 60, "Plants", 24), (40, 200, "Capacity raised to 77 MMTPA from 35 plants", 12)])
    assert {"77", "35"} <= {v.split()[0] for v in rows}
