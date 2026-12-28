"""Every dividend of a day counts once, and all of them (T-266)."""

from datetime import date

import pandas as pd
import pytest

from reality_engine.scripts import build_truth_snapshot as bts


@pytest.mark.parametrize(
    "text,amount",
    [
        ("Interim Dividend Rs 26 Per Share/Special Dividend Rs 10", 36.0),
        ("Dividend - Rs 0.50 Per Share/Special Dividend - Rs 0.50 Per Share", 1.0),
        ("Dividend - Rs 125 Per Share Special Dividend 240 Per Share", 365.0),
        ("Annual General Meeting/Dividend - Final Rs 3 + Special Rs 2.50 Per Share", 5.5),
        ("Agm/Spl Div- Rs.5/- Div-7.5/-", 12.5),
        ("Div-Int Re 2.5+Spl Re 2.5purpose Revised", 5.0),
        ("Int Div-Rs.2/- Per Share Purpose Revised", 2.0),
        ("Interim Divdend - Rs 7.60 Per Share", 7.6),
        ("Interim Div. Of Rs.5/- Per Share Of Rs. 10/- Each.", 5.0),
        ("Dividend Rs 5 Per Rs 10 Share", 5.0),
        ("Dividend-Rs.8.50 Per Share (Including Special Dividend Of Rs.2/- Per Share).", 8.5),
        ("Annual General Meetingdividend - Rs  1.20 Per Share", 1.2),
        ("Fv Spl-Rs10tore1/Div-1.50", 1.5),
        ("Interim Dividend - Rs 09 Per Share / Special Dividend - Rs 13 Per Share", 22.0),
        ("Annual General Meeting/Dividend - Rs.0125 Per Share", 0.125),
        ("Annual General Meeting / Dividend - Rs 7/- Per Share (70%)", 7.0),
        ("Distribution - Rs 3 Per Unit Consist Of Rs 1.69 Per Unit As Interest/ Re 0.62 Per Unit As Dividend", 3.0),
    ],
)
def test_text_amounts(text, amount):
    kind, params = bts.parse_action(text)
    assert kind == "dividend"
    assert params["amount"] == pytest.approx(amount)


def _raw(*rows):
    return pd.DataFrame(
        [{"entity_id": "INE000A", "isin": "INE000A01010", "ex_date": d, "text": t, "source": s} for d, t, s in rows]
    )


def _days(raw, nse=()):
    div, same = bts.dividend_days(raw, {("INE000A", d) for d in nse})
    assert div.ex_date.is_unique, "one dividend row per day"
    return {r.ex_date: (bts.json.loads(r.params), r.status) for r in div.itertuples()}, same


def test_two_dividends_of_one_day_add_and_exchanges_agree():
    d = date(2024, 5, 22)
    out, _ = _days(_raw((d, "Interim Dividend - Rs. - 26.0000", "bse"), (d, "Special Dividend - Rs. - 10.0000", "bse"),
                        (d, "Interim Dividend Rs 26 Per Share/Special Dividend Rs 10", "nse")))
    assert out[d][0]["amount"] == 36.0 and pd.isna(out[d][1])


def test_part_sum_takes_the_larger_else_nse_and_flags():
    d1, d2 = date(2024, 1, 1), date(2024, 3, 1)
    out, _ = _days(_raw((d1, "Dividend - Rs 10 Per Share", "nse"),
                        (d1, "Final Dividend - Rs. - 10.0000", "bse"), (d1, "Special Dividend - Rs. - 5.0000", "bse"),
                        (d2, "Dividend - Rs 4 Per Share", "nse"), (d2, "Dividend - Rs. - 7.0000", "bse")))
    assert out[d1][0]["amount"] == 15.0 and pd.isna(out[d1][1])
    assert out[d2][0]["amount"] == 4.0 and out[d2][1] == "exchanges_disagree"


def test_one_dividend_on_two_near_dates_from_two_exchanges():
    a, b = date(2025, 8, 25), date(2025, 9, 4)
    raw = _raw((a, "Final Dividend - Rs. - 2.0000", "bse"), (b, "Dividend - Rs 2 Per Share", "nse"))
    assert list(_days(raw, nse=[b])[0]) == [b]
    assert list(_days(raw)[0]) == [a]


def test_same_exchange_near_dates_both_stay_and_are_listed():
    a, b = date(2025, 1, 1), date(2025, 1, 6)
    out, same = _days(_raw((a, "Interim Dividend - Rs 2 Per Share", "nse"), (b, "Interim Dividend - Rs 2 Per Share", "nse")))
    assert list(out) == [a, b] and len(same) == 1


def test_dividend_inside_a_bonus_text_and_amountless_row():
    a, b = date(2024, 1, 1), date(2024, 6, 1)
    out, _ = _days(_raw((a, "Dividend Rs.5.50 Per Share And Bonus 1:1", "nse"), (b, "Interim Dividend", "nse")))
    assert out[a][0]["amount"] == 5.5
    assert out[b][0] == {}


def test_one_listing_is_matched_once_and_the_repeat_is_reported():
    a, b, c = date(2025, 1, 1), date(2025, 1, 2), date(2025, 1, 3)
    out, same = _days(_raw((a, "Final Dividend - Rs. - 2.0000", "bse"), (b, "Dividend - Rs 2 Per Share", "nse"),
                           (c, "Final Dividend - Rs. - 2.0000", "bse")), nse=[b])
    assert sorted(out) == [b, c] and sum(v[0]["amount"] for v in out.values()) == 4.0
    assert [(x[1], x[2], x[3]) for x in same] == [(a, c, "BSE")]


def test_a_small_part_still_counts():
    d = date(2024, 1, 1)
    out, _ = _days(_raw((d, "Dividend - Rs 1 Per Share", "nse"), (d, "Final Dividend - Rs. - 1.0000", "bse"),
                        (d, "Special Dividend - Rs. - 0.0040", "bse")))
    assert out[d][0]["amount"] == pytest.approx(1.004) and pd.isna(out[d][1])


def test_text_and_source_come_from_the_exchange_whose_amounts_were_taken():
    d = date(2024, 1, 1)
    raw = _raw((d, "Dividend - Rs 10 Per Share", "nse"), (d, "Final Dividend - Rs. - 10.0000", "bse"),
               (d, "Special Dividend - Rs. - 5.0000", "bse"))
    row = bts.dividend_days(raw, set())[0].iloc[0]
    assert row.source == "bse" and "0000" in row.text


def test_forms_not_handled_are_counted():
    texts = ["Dividend Rs 36 (Including Special Dividend Of Rs 10)", "Dividend Rs 5 / Rights 1:2",
             "Dividend Rs 1,250 Per Share", "Div Rs 5 Per Share Of Rs 10/-", "Dividend Rs 5 Per Share",
             "Right Issue of Equity Shares"]
    assert bts.unhandled_dividend_texts(texts) == sorted(texts[:4])


def test_bse_code_is_read_on_the_date():
    windows = [(date(2025, 3, 6), date(2026, 1, 1), "INEB"), (date(2023, 1, 1), date(2025, 3, 5), "INEA")]
    assert bts.code_isin_on(windows, date(2023, 6, 1)) == "INEA"
    assert bts.code_isin_on(windows, date(2025, 6, 1)) == "INEB"
    assert bts.code_isin_on(windows, date(2019, 1, 1)) == "INEA"
    assert bts.code_isin_on(windows, date(2027, 1, 1)) == "INEB"
    assert bts.code_isin_on([], date(2024, 1, 1)) is None
