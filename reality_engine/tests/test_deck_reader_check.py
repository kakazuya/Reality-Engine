"""The second look must rescue complete replies and still catch incomplete ones."""

import pymupdf
import pytest

from reality_engine.scripts import deck_reader_check as K


def row(amount, metric="Revenue"):
    r = [None] * 15
    r[0], r[1], r[3], r[11] = "1", metric, amount, "printed"
    return r


def page(items, hidden=False):
    p = pymupdf.open().new_page(width=800, height=600)
    for x, y, t in items:
        p.insert_text((x, y), t, fontsize=10, render_mode=3 if hidden else 0)
    return p


VALUES = ["1,204.5", "1,377.2", "988.1", "412.6", "355.9", "120.4", "96.3", "2,981.7"]
TABLE = [(60, 60 + 30 * i, v) for i, v in enumerate(VALUES)]


def test_letter_spaced_footer_is_not_a_set_of_figures():
    assert K.figures("Q 1 F Y 2 4 results 512.5") == {"512.5"}
    assert K.figures("1 2 3 4 5") == {"1", "2", "3", "4", "5"}
    assert K.figures("300+ stores, 1,204.50 cr") == {"300", "1204.50"}


def test_axis_scale_is_not_asked_for_but_bar_values_are():
    ticks = [(20, 500 - 80 * i, str(100 * i)) for i in range(6)]
    bars = [(200 + 90 * i, 300 - 20 * i, v) for i, v in enumerate(["137", "245", "318", "472"])]
    p = page(ticks + bars)
    assert K.axis_ticks(p.get_text("words")) >= {"100", "200", "300", "400", "500"}
    assert K.check([row(v) for _, _, v in bars], p)["ok"]
    assert K.check([], p)["missing"] == ["137", "245", "318", "472"]


@pytest.mark.parametrize("hidden", [False, True])
def test_complete_reply_passes_and_cut_reply_fails(hidden):
    p = page(TABLE, hidden)
    assert K.check([row(v) for v in VALUES], p)["ok"]
    assert not K.check([row(v) for v in VALUES[:4]], p)["ok"]
    assert not K.check([], p)["ok"]


def test_one_digit_slip_fails_on_slide_text_and_is_doubtful_on_a_scan():
    read = ["1,204.5", "1,377.2", "988.1", "412.6", "355.9", "120.4", "96.3", "2,981.9"]
    slide, scan = K.check([row(v) for v in read], page(TABLE)), K.check([row(v) for v in read], page(TABLE, True))
    assert not slide["ok"]
    assert scan["ok"] and scan["ocr_layer"] and scan["doubtful"] == [("2981.9", "2981.7")]


def test_ocr_text_without_decimal_points_or_torn_figures_still_matches():
    torn = [(60, 60, "12045"), (60, 90, "13772"), (60, 120, "9881"), (60, 150, "4126"), (60, 180, "349"), (60, 210, "030.62")]
    assert K.check([row(v) for v in VALUES[:4] + ["349,030.62"]], page(torn, True))["ok"]


@pytest.mark.parametrize("metric, amount, why", [
    ("Slide number", "21", "page furniture"), ("RoE Y-axis tick", "5.00%", "axis tick"),
    ("Telephone number", "+91 22 4100 2455", "contact detail"), ("CIN line", "CIN:L51909DL1984PLC288239", "registration or code"),
    ("Customer logo text", "CARS 24", "picture text"), ("Presentation period", "FY 24-25", "title or date label"),
    ("Facility name", "Kichha", "no figure"),
])
def test_rows_that_are_not_facts_are_named(metric, amount, why):
    assert K.not_a_fact(metric, amount) == why


@pytest.mark.parametrize("metric", [
    "Revenue", "CNG stations PAN-India", "TAM (Target Addressable Market)", "Cities with Feet-on-street", "Number of branches",
    "Share of alarms addressed from remote monitoring center", "Year of incorporation", "Employees", "Stock price",
])
def test_real_measures_are_kept(metric):
    assert K.not_a_fact(metric, "80") == ""


@pytest.mark.parametrize("name", ["Pin code coverage", "Postal code reach", "Mobile lines", "Fixed telephone lines", "Active mobile",
                                  "Orders via phone", "Direct sales contact", "Plot no. sold", "New logo additions", "Enterprise logo count",
                                  "Logo retention rate", "Revenue per logo", "Digital signage count", "Signage revenue",
                                  "Consumer price index number", "Tick size", "Number of stores", "Page views"])
def test_measures_that_only_sound_like_labels_are_kept(name):
    assert K.not_a_fact(name, "80") == ""


@pytest.mark.parametrize("name,amount", [("Pin code", "400055"), ("New plant phone number", "+91 22 4100 2455"), ("Client logo", "f5"),
                                         ("Revenue y-axis tick per year", "500"), ("Page number", "7"), ("Scrip code", "543931"),
                                         ("Address line 1", "Plot 12, Sector 5"), ("ACS membership line", "ACS 42925"),
                                         ("New branch code", "042"), ("Sales office address", "135 Udyog Vihar, Gurugram- 122016")])
def test_labels_are_still_set_aside(name, amount):
    assert K.not_a_fact(name, amount) != ""


def test_a_decimal_point_is_not_a_misread_digit():
    assert not K.one_digit_off("12.3", "1253")
    assert K.one_digit_off("2,629.77", "2,619.77")


def test_an_empty_or_thin_reply_never_passes_on_a_small_slide():
    import pymupdf
    page = pymupdf.open().new_page()
    page.insert_text((50, 100), "Revenue 1,250   Stores 320")
    assert not K.check([], page)["ok"]
    assert not K.check([["1", "", "Revenue", "1,250"] + [""] * 11], page)["ok"]


@pytest.mark.parametrize("name", ["Mobile lines", "Revenue per logo", "Signage revenue"])
def test_a_large_plain_number_is_still_a_measure(name):
    assert K.not_a_fact(name, "1500000") == ""
    assert K.not_a_fact("Mobile lines", "+91 98200 12345") != ""


def test_a_scan_that_loses_most_of_its_small_figures_fails():
    seen = ["2021", "2022", "2023", "2024", "12%", "18%", "24%", "31%", "42%"]
    scan = page([(60, 60 + 30 * i, v) for i, v in enumerate(seen)], True)
    assert not K.check([row(v) for v in seen[:5]], scan)["ok"]
    assert K.check([row(v) for v in seen], scan)["ok"]


@pytest.mark.parametrize("big, small", [(["2021", "2022", "2023", "2024"], ["20%", "21%", "22%", "23%", "24%"]),
                                        (["1,234.56", "1,500", "2,000", "2,500"], ["12%", "23%", "34%", "45%", "56%"])])
def test_a_small_figure_inside_a_longer_one_is_not_excused(big, small):
    scan = page([(60, 60 + 30 * i, v) for i, v in enumerate(big + small)], True)
    assert not K.check([row(v) for v in big], scan)["ok"]


def test_torn_two_digit_pieces_are_excused():
    scan = page([(60, 60 + 30 * i, v) for i, v in enumerate(["16", "063", "27", "041", "62", "115"])], True)
    assert K.check([row(v) for v in ["16,063", "27,041", "62,115"]], scan)["ok"]
