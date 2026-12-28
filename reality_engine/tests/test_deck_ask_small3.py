"""Round-3 flag tests kept after round 4 (T-258): both_bases_in_presentation flag on
the slide when a returned figure has no settled basis. (other_values was removed.)"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from reality_engine.scripts import deck_ask as da
from test_deck_ask_small import _build, _row








def test_r3_both_bases_flag_once_on_slide_when_basis_unsettled(tmp_path):
    sha = "d" * 64
    pages = [
        ("Standalone financial performance", "Standalone EBITDA was 100 crore with enough words on this slide."),
        ("Consolidated financial performance", "Consolidated EBITDA was 120 crore with enough words on this slide."),
    ]
    rows = [
        _row(1, "EBITDA", "100", "CY24", basis="", region="Financial performance"),
        _row(2, "EBITDA", "120", "CY24", basis="", region="Financial performance"),
    ]
    db = _build(tmp_path, [{"sha": sha, "pdf": "a.pdf", "pages": pages, "rows": rows, "known_at": "2026-08-01T12:00:00",
                            "isin": "INE999Z01901", "symbol": "ZZFLAG", "company_name": "Flag Test Limited"}],
                ["INE999Z01901,ZZFLAG,501901,Flag Test Limited,"])
    rd = da.read_slides(sha, [1], db=db)
    assert rd["slides"][0].get("both_bases_in_presentation") is True, rd["slides"][0]
    assert "both_bases_in_presentation" not in rd["slides"][0]["facts"][0]


def test_r3_no_flag_when_basis_settled_or_only_one_basis(tmp_path):
    sha = "e" * 64
    pages = [
        ("Consolidated financial performance", "Consolidated EBITDA was 100 crore with enough words on this slide."),
        ("Standalone financial performance", "Standalone EBITDA was 120 crore with enough words on this slide."),
    ]
    rows = [
        _row(1, "EBITDA", "100", "CY24", basis="Consolidated", region="Consolidated financial performance"),
        _row(2, "EBITDA", "120", "CY24", basis="", region="Financial performance"),
    ]
    db = _build(tmp_path, [{"sha": sha, "pdf": "a.pdf", "pages": pages, "rows": rows, "known_at": "2026-08-01T12:00:00",
                            "isin": "INE999Z01902", "symbol": "ZZFLAG2", "company_name": "Flag Two Limited"}],
                ["INE999Z01902,ZZFLAG2,501902,Flag Two Limited,"])
    rd = da.read_slides(sha, [1], db=db)
    assert not rd["slides"][0].get("both_bases_in_presentation"), rd["slides"][0]


def test_r3_igil_like_and_mstc_like_slides_show_at_least_the_flag(tmp_path):
    igil = "f" * 64
    pages_i = [(f"Filler heading {i}", f"Filler words on slide {i} with enough words here for text.") for i in range(1, 14)]
    pages_i[9] = ("CY24 financial performance - Standalone", "Standalone EBITDA 100 crore for CY24 with enough words on this slide.")
    pages_i[12] = ("CY24 financial performance - Consolidated", "Consolidated EBITDA 120 crore for CY24 with enough words on this slide.")
    rows_i = [
        _row(10, "EBITDA", "100", "CY24", basis="", region="Financial performance"),
        _row(13, "EBITDA", "120", "CY24", basis="", region="Financial performance"),
    ]
    mstc = "0" * 64
    pages_m = [(f"MSTC filler heading {i}", f"MSTC filler words on slide {i} with enough words here.") for i in range(1, 12)]
    pages_m[8] = ("Standalone results", "Standalone Revenue 500 crore with enough words on this slide here.")
    pages_m[10] = ("Consolidated results", "Consolidated Revenue 640 crore with enough words on this slide here.")
    rows_m = [
        _row(9, "Revenue", "500", "Q1 FY27", basis="", region="Results"),
        _row(11, "Revenue", "640", "Q1 FY27", basis="", region="Results"),
    ]
    db = _build(tmp_path, [
        {"sha": igil, "pdf": "i.pdf", "pages": pages_i, "rows": rows_i, "known_at": "2026-08-01T12:00:00",
         "isin": "INE999Z01903", "symbol": "ZZIGILR", "company_name": "Igil Like R3 Limited"},
        {"sha": mstc, "pdf": "m.pdf", "pages": pages_m, "rows": rows_m, "known_at": "2026-08-01T12:00:00",
         "isin": "INE999Z01904", "symbol": "ZZMSTCR", "company_name": "Mstc Like R3 Limited"},
    ], ["INE999Z01903,ZZIGILR,501903,Igil Like R3 Limited,", "INE999Z01904,ZZMSTCR,501904,Mstc Like R3 Limited,"])
    for sha, slide in ((igil, 10), (igil, 13), (mstc, 9), (mstc, 11)):
        rd = da.read_slides(sha, [slide], db=db)
        assert rd["found"] is True, (sha[:4], slide, rd.get("message"))
        assert rd["slides"][0].get("both_bases_in_presentation") is True, (sha[:4], slide, rd["slides"][0])
