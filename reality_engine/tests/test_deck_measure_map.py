from reality_engine.scripts import deck_measure_map as M


def test_same_measure_different_wording():
    assert M.map_name("Net Profit")[0] == M.map_name("Profit After Tax (Rs Crs)")[0] == "pat"
    assert M.map_name("EBITDA Margin %")[0] == "ebitda_margin"
    assert M.map_name("(a) Trade receivables")[0] == "trade_receivables"


def test_growth_margin_and_segment_stay_apart_from_the_base():
    assert M.map_name("Revenue growth")[0] != M.map_name("Revenue")[0]
    assert M.map_name("Cement revenue") == ("", "", "unmapped")
    assert M.map_name("Interest")[2] == "unmapped"
    assert all(M.map_name(n)[2] == "unmapped" for n in ("Collections", "Operating Margin", "GNPA", "Revenue Mix"))


def test_page_and_registration_numbers_are_not_measures():
    for name in ("Page Number", "Scrip Code", "CIN No", "Telephone", "SEBI Regulation number"):
        assert M.map_name(name)[2] == "not_a_measure"


def test_every_target_exists():
    assert {v for v in M.JUDGED.values() if v not in M.FAMILY} <= set(M.PROPOSED)
