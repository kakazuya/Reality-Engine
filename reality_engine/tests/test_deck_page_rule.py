import json
import sqlite3

from reality_engine.scripts import deck_page_rule as R


def row(v, metric="revenue", per="FY24", unit="cr", sure_metric=0.2, sure_unit=0.2):
    return {"v": v, "metric": metric, "per": per, "unit": unit, "sure_metric": sure_metric, "sure_unit": sure_unit}


def test_open_counts_unsure_figures_the_old_store_does_not_confirm():
    rows = [row("120"), row("45", metric="margin"), row("77", sure_metric=0.9)]
    old = {"120": [("Revenue", "FY24", "Cr")], "45": [("Order book", "FY24", "Cr")]}
    assert R.open_figures(rows, old) == 1
    assert R.open_figures(rows, {}) == 2


def test_repeated_number_is_not_matched():
    rows = [row("120"), row("120")]
    assert R.open_figures(rows, {"120": [("Revenue", "FY24", "Cr")]}) == 2
    assert R.open_figures([row("120")], {"120": [("Revenue", "", "")] * 2}) == 1


def test_fill_takes_old_labels_only_where_measured_better():
    old = {"120": [("Order book", "FY23", "Mn")]}
    unsure = R.fill([row("120")], old)[0]
    assert (unsure["metric"], unsure["per"], unsure["unit"], unsure["from_old"]) == ("Order book", "FY23", "Mn", ["metric", "per", "unit"])
    sure = R.fill([row("120", sure_metric=0.9, sure_unit=0.9)], old)[0]
    assert (sure["metric"], sure["per"], sure["unit"], sure["from_old"]) == ("revenue", "FY23", "cr", ["per"])


def test_plan_reads_both_forms_and_ocr_replaces_picture_pages(tmp_path):
    db = sqlite3.connect(":memory:")
    db.execute("create table facts(sha256, page_no, metric, period, raw_number, unit, is_final)")
    cpu, ocr = tmp_path / "cpu", tmp_path / "ocr"
    cpu.mkdir(), ocr.mkdir()
    rows = [{"p": 1, **row(str(n))} for n in (11, 12, 13)] + [{"p": 2, **row("14")}]
    (cpu / "abc.json").write_text(json.dumps({"pages": 3, "rows": rows}))
    (ocr / "abc.json").write_text(json.dumps({"pages": [{"page": 3, "rows": [row(str(n)) for n in (21, 22, 23)]}, {"page": 4, "rows": []}]}))
    assert R.plan(cpu, ocr, check=0) == {"abc": [1, 3]}
    assert R.plan(cpu, ocr, min_open=1, check=0) == {"abc": [1, 2, 3]}
    db.executemany("insert into facts values('abc', 1, 'Revenue', 'FY24', ?, 'Cr', 1)", [("11",), ("12",), ("13",)])
    assert R.plan(cpu, ocr, check=0, conn=db) == {"abc": [3]}
