"""The CPU label chooser on small made-up slides: candidates, minus sign, and a train/read round trip."""

import pymupdf
import pytest

pytest.importorskip("sklearn")

from reality_engine.scripts import deck_label_chooser as C


def slide(path, names, values, periods=("H1 FY27", "H1 FY26", "FY26", "FY25"), width=960):
    doc = pymupdf.open()
    page = doc.new_page(width=width, height=540)
    page.insert_text((40, 60), "Financial summary (INR Cr)", fontsize=24)
    for j, p in enumerate(periods):
        page.insert_text((300 + j * 160, 120), p, fontsize=12)
    for i, name in enumerate(names):
        page.insert_text((40, 160 + 30 * i), name, fontsize=12)
        for j in range(len(periods)):
            page.insert_text((300 + j * 160, 160 + 30 * i), values[i][j], fontsize=12)
    doc.save(path)
    return str(path)


def numbers(k, rows, cols=4):
    return [[f"{(k + 3) * 1000 + i * 37 + j * 411:,}" for j in range(cols)] for i in range(rows)]


def test_row_name_is_offered_in_the_last_column_of_a_wide_table(tmp_path):
    pdf = slide(tmp_path / "w.pdf", ["Revenue from operations", "Employee cost"], numbers(1, 2, 6), ("H1 FY27", "H1 FY26", "FY26", "FY25", "FY24", "FY23"), 1300)
    ((_, figs),) = C.deck(pdf)
    last = [f for f in figs if f[0]["v"] == numbers(1, 2, 6)[1][5]]
    assert "Employee cost" in [s for s, _ in last[0][2] if isinstance(s, str)]


@pytest.mark.parametrize("dash", ["-", "\u2013", "\u2212"])
def test_minus_sign_with_a_space_is_kept(dash):
    assert C.L.NUM.search(f"{dash} 14%").group().startswith(dash)


def test_train_then_read(tmp_path):
    names = ["Revenue", "EBITDA", "Employee cost", "Finance cost", "Net worth", "Inventory"]
    per = ("H1 FY27", "H1 FY26", "FY26", "FY25")
    src = []
    for k in range(8):
        order = names[k % 6 :] + names[: k % 6]
        v = numbers(k, 6)
        src.append({"pdf": slide(tmp_path / f"{k}.pdf", order, v), "company": "X", "rows": [[1, v[i][j], order[i], "INR Cr", per[j]] for i in range(6) for j in range(4)]})
    model = C.train(src[:7], iters=30)
    ((_, figs),) = C.deck(src[7]["pdf"])
    want = {r[1]: r for r in src[7]["rows"]}
    got = C.label(model, figs)
    assert len(got) == 24
    assert sum(r["metric"] == want[r["v"]][2] and r["per"] == want[r["v"]][4] for r in got) >= 22
