"""Ready-to-say figure strings built only from the stored amount, unit and currency.

Faulty cases from the release exam are supplied as stored facts, never as answers.
Review cases: units carrying a currency, no invented percent/bps/x, per-share heading
scale, currency not stored, and double units once only.
"""

from reality_engine.scripts import deck_ask as da


def _fact(amount, unit=None, currency=None, metric="Revenue", **extra):
    f = {
        "metric": metric,
        "amount": amount,
        "unit": unit,
        "currency": currency,
        "figure_kind": "",
        "reader_status": "printed",
        "figure_seen": "text",
        "uncertainty": "",
    }
    f.update(extra)
    return da._fact_out(f)


def test_ten_exam_unit_missing_facts_carry_currency_in_say():
    cases = [
        ("VIYASH", "30,094", "Mn", "INR", "Revenue from Operations", "INR 30,094 Mn"),
        ("CYIENT", "1,317", "Mn", "INR", "PAT", "INR 1,317 Mn"),
        ("LTM", "32.75", "INR per share", "INR", "Basic earnings per share", "INR 32.75 per share"),
        ("BATAINDIA", "9,447", "Mn", "INR", "Revenue from Operations", "INR 9,447 Mn"),
        ("KEI", "1954.53", "Crore", "INR", "Net Sales", "INR 1954.53 Crore"),
        ("LTM", "107,810", "million", "INR", "Revenue from operations", "INR 107,810 million"),
        ("RKFORGE", "68,323.99", "Lakhs", "₹", "Revenue", "₹68,323.99 Lakhs"),
        ("CPPLUS", "919.6", "Crore", "INR", "Revenue from Operations", "INR 919.6 Crore"),
        ("POWERINDIA", "2,082.2", "Crs", "INR", "Revenue from operations", "INR 2,082.2 Crs"),
        ("CPPLUS", "4,221", "Crore", "INR", "Revenue", "INR 4,221 Crore"),
    ]
    for symbol, amount, unit, cur, metric, want in cases:
        got = _fact(amount, unit, cur, metric)
        assert got["say"] == want, (symbol, got["say"], want)
        assert got["say"].startswith(cur if cur in ("₹", "$", "€", "£", "US$") else cur + " ")


def test_review_units_carrying_a_currency_stay_whole():
    cases = [
        ("25,292", "$/MT", "USD", "Nickel price", "25,292 $/MT"),
        ("298", "$/MT", "$", "Price", "298 $/MT"),
        ("1,74,821", "Rs. per ton", "Rs.", "Sales realisation", "1,74,821 Rs. per ton"),
        ("27", "€/MWh", "€", "Natural Gas price", "27 €/MWh"),
        ("121", "INR/kg", "INR", "Tea price", "121 INR/kg"),
        ("133.0", "₹ per pcs", "INR", "Net sales realisation", "133.0 ₹ per pcs"),
        ("1.2", "$c/kg", "$", "Tea price", "1.2 $c/kg"),
        ("72.8", "Re/$", None, "Exchange rate", "72.8 Re/$"),
        ("83", "INR per US$", "INR", "US$ to INR exchange rate", "83 INR per US$"),
        ("107.12", "₹/€", "INR", "Exchange rate ₹/€", "107.12 ₹/€"),
        ("237.69", "GJ/ ₹ Cr", None, "Energy intensity", "237.69 GJ/ ₹ Cr"),
    ]
    for amount, unit, cur, metric, want in cases:
        got = _fact(amount, unit, cur, metric)["say"]
        assert got == want, (unit, got, want)
        assert unit in got, (unit, got)
    # a currency kept in the field beside a unit without a currency is never dropped
    got = _fact("298", "/MT", "$", "Q4 FY26 Avg. Price / Margin")["say"]
    assert got == "$298/MT"
    assert "$" in got and "/MT" in got


def test_example_rupee_per_share_and_scale_units():
    assert _fact("32.75", "₹ per share", "₹", "Basic EPS")["say"] == "₹32.75 per share"
    assert _fact("32.75", "INR per share", "INR", "Basic EPS")["say"] == "INR 32.75 per share"
    assert _fact("12.5", "Rs/share", "INR", "Diluted EPS")["say"] == "INR 12.5/share"
    assert _fact("12.5", "₹ / share", "₹", "EPS")["say"] == "₹12.5/share"
    assert _fact("1,317", "₹ Cr", None, "Revenue")["say"] == "₹1,317 Cr"
    assert _fact("4,221", "₹ in Crore", "INR", "Revenue")["say"] == "INR 4,221 Crore"
    assert _fact("68,323.99", "Rs. in Lakhs", "INR", "Revenue")["say"] == "INR 68,323.99 Lakhs"
    assert _fact("5", "Rs Million", "INR", "Revenue")["say"] == "INR 5 Million"
    # a unit storing only a currency has no invented per-share term
    assert _fact("12.5", "INR", "INR", "EPS")["say"] == "INR 12.5"


def test_review_per_share_takes_no_scale_word_from_table_heading():
    for amount in ("8.65", "7.2", "5.3", "3.0"):
        got = _fact(amount, "INR Crs", "INR", "EPS")["say"]
        assert got == f"INR {amount} (scale of the table heading not applied)"
        assert "Crs" not in got and "per share" not in got
    # face value of share capital in millions is not a per-share amount
    got = _fact(
        "1,724.51", "₹ in millions", "INR",
        "Paid up equity share capital - Face value of ₹ 10 per share",
    )["say"]
    assert got == "INR 1,724.51 millions"
    assert "scale of the table heading" not in got


def test_figure_without_stored_currency_says_currency_not_stored():
    got = _fact("1,317", "Mn", None, "PAT")
    assert got["say"] == "1,317 Mn (currency not stored)"
    got = _fact("100", "Crore", "", "Revenue")
    assert got["say"] == "100 Crore (currency not stored)"
    got = _fact("45.79", "per share", None, "EPS")
    assert got["say"] == "45.79 per share (currency not stored)"
    # never invented from a slide heading or another fact
    assert "INR" not in got["say"] and "₹" not in got["say"]
    assert "currency not printed" not in got["say"]


def test_no_unit_is_bare_amount_plus_unit_not_stored():
    for amount, metric in (
        ("500", "Revenue"),
        ("1.20", "Current Ratio"),
        ("0.08", "Debt-Equity"),
        ("17.69", "Fixed Asset Turnover"),
        ("0.86", "Quick Ratio"),
        ("12.5", "Diluted EPS"),
        ("45.79", "EPS"),
    ):
        got = _fact(amount, None, None, metric)["say"]
        assert got == f"{amount} (unit not stored)", (metric, got)
        assert "%" not in got and "currency" not in got.lower()
    # a stored currency is still kept when only the unit is missing
    assert _fact("100", None, "INR", "Revenue")["say"] == "INR 100 (unit not stored)"
    # a unit printed inside the amount is not called missing
    assert _fact("15.1%", None, None, "EBITDA Margin")["say"] == "15.1%"
    assert _fact("~2.3 Mn", None, None, "Unbranded hospitality rooms")["say"] == "~2.3 Mn"


def test_percent_bps_and_x_appear_only_when_stored():
    assert _fact("15.1", "%", None, "EBITDA Margin", figure_kind="percent")["say"] == "15.1%"
    assert _fact("15.1%", "%", None, "EBITDA Margin", figure_kind="percent")["say"] == "15.1%"
    assert _fact("15", "%", None, "Revenue growth", figure_kind="growth")["say"] == "15%"
    assert _fact("25", "bps", None, "Margin change")["say"] == "25 bps"
    assert _fact("14", "bps", None, "Margin change")["say"] == "14 bps"
    assert _fact("14 bps", "bps", None, "Margin change")["say"] == "14 bps"
    assert _fact("1.5", "x", None, "Net debt to EBITDA ratio")["say"] == "1.5x"
    assert _fact("0.02x", "x", None, "Debt/Equity (A/C)")["say"] == "0.02x"
    assert _fact("1.5", "x times", None, "Current Ratio")["say"] == "1.5 x times"
    # unitless ratios and margins never gain a percent sign
    for amount, metric in (
        ("1.20", "Current Ratio"),
        ("0.08", "Debt-Equity"),
        ("17.69", "Fixed Asset Turnover"),
        ("0.86", "Quick Ratio"),
        ("15.1", "EBITDA Margin"),
        ("15", "Revenue growth"),
    ):
        got = _fact(amount, None, None, metric)["say"]
        assert "%" not in got and "bps" not in got and "x" not in got, (metric, got)


def test_double_units_appear_once():
    cases = [
        ("-85 bps", "bps", None, "Margin change", "-85 bps"),
        ("~2.3 Mn", "Mn rooms", None, "Unbranded hospitality rooms in India", "~2.3 Mn rooms"),
        ("2.5 Mn", "Mn rooms", None, "Total rooms in India", "2.5 Mn rooms"),
        ("~13 mn", "mn (millions)", None, "# registered users", "~13 mn (millions)"),
        ("4.5 lakh", "lakh young girls", None, "Young girls already reached", "4.5 lakh young girls"),
    ]
    for amount, unit, cur, metric, prefix in cases:
        got = _fact(amount, unit, cur, metric)["say"]
        assert got.startswith(prefix), (amount, unit, got)
        assert "bps%" not in got and "Mn Mn" not in got and "mn mn" not in got and "lakh lakh" not in got


def test_counts_of_shops_and_people_stay_plain_but_stored_currency_is_never_dropped():
    cases = [
        ("1,250", "shops", None, "Number of shops", "1,250 shops"),
        ("3,500", "people", None, "Employees", "3,500 people"),
        ("120", "employees", None, "Headcount", "120 employees"),
        ("2,000", "Nos", None, "Number of dealers", "2,000 Nos"),
        ("42", "years", None, "Years of experience", "42 years"),
    ]
    for amount, unit, cur, metric, want in cases:
        got = _fact(amount, unit, cur, metric)["say"]
        assert got == want, (metric, got, want)
        assert "currency" not in got.lower()
    # a stored currency on a count row is still printed (never decides from kind of measure)
    assert _fact("1,250", "shops", "INR", "Number of shops")["say"] == "INR 1,250 shops"
    assert _fact("3,500", "people", "₹", "Employees")["say"] == "₹3,500 people"


def test_eps_wording_and_missing_currency():
    assert _fact("32.75", "INR per share", "INR", "Basic EPS")["say"] == "INR 32.75 per share"
    assert _fact("12.5", None, "INR", "EPS")["say"] == "INR 12.5 (unit not stored)"
    assert _fact("12.5", None, None, "Diluted EPS")["say"] == "12.5 (unit not stored)"
    assert _fact("12.5", "Per Share", "INR", "EPS")["say"] == "INR 12.5 per share"
    assert _fact("0.20", "Per Share", "₹", "Final Dividend per share")["say"] == "₹0.20 per share"


def test_negative_numbers_in_brackets_stay_as_printed():
    assert _fact("(165)", "Mn", "INR", "PAT")["say"] == "INR (165) Mn"
    assert _fact("(1,029)", "Mn", "INR", "Exceptional Items")["say"] == "INR (1,029) Mn"
    assert _fact("(58)", "Mn", None, "Exceptional Items")["say"] == "(58) Mn (currency not stored)"
    assert _fact("(0.20)", "Per Share", "₹", "Dividend per share")["say"] == "₹(0.20) per share"
    got = _fact("(165)", "Mn", "INR", "PAT")["say"]
    assert "-165" not in got and got.count("(") == 1


def test_foreign_currency_keeps_stored_currency_only():
    assert _fact("157.9", "Mn", "$", "Revenue")["say"] == "$157.9 Mn"
    assert _fact("100", "million", "USD", "Revenue")["say"] == "USD 100 million"
    assert _fact("75", "Mn", "EUR", "Revenue")["say"] == "EUR 75 Mn"
    assert _fact("75", "Mn", "€", "Revenue")["say"] == "€75 Mn"
    assert _fact("100", "Million", "USD ($)", "Revenue")["say"] == "USD 100 Million"
    assert _fact("157.9", "$ Mn", None, "Revenue")["say"] == "$157.9 Mn"
    # missing currency on a foreign-looking slide is still not guessed
    assert _fact("157.9", "Mn", None, "Revenue")["say"] == "157.9 Mn (currency not stored)"
    got = _fact("1.2", "$c/kg", "$", "Price")["say"]
    assert got == "1.2 $c/kg" and "INR" not in got


def test_junk_and_text_amounts_do_not_get_fake_notes():
    got = _fact("Footer text", None, None, "Footer text")
    assert got["say"] == "Footer text"
    assert "currency" not in got["say"].lower()
    got = _fact("PAT rose to ₹12 Cr, a growth", None, None, "Bullet text")
    assert got["say"].startswith("PAT rose to ₹12 Cr")
    assert "currency not stored" not in got["say"]
    # stored currency on a dash or NIL row is never silently removed
    assert _fact("–", "₹ Crore", "INR", "Investments")["say"] == "– ₹ Crore"
    assert _fact("-", "Cr", "INR", "Exceptional item")["say"] == "- INR Cr"
    assert _fact("NIL", "₹ crore", "INR", "Cash and Bank")["say"] == "NIL ₹ crore"
    # an empty amount still keeps stored currency context
    assert "INR" in _fact("", None, "INR", "Outfit price")["say"]


def test_worded_amounts_keep_their_stored_unit():
    for amount, unit, currency, want in [
        ("almost 200", "mn", None, "almost 200 mn"),
        ("Σ1.3", "%", None, "Σ1.3%"),
        ("40x2500", "kVA", None, "40x2500 kVA"),
        ("almost ₹200", "₹ Cr", "INR", "almost ₹200 Cr"),
        ("about 126", "basis points", None, "about 126 basis points"),
        ("over 30", "m", None, "over 30 m"),
    ]:
        assert _fact(amount, unit, currency)["say"] == want


def test_worded_amounts_do_not_repeat_a_unit_or_take_a_label():
    for amount, unit, want in [
        ("over 5 mn", "mn", "over 5 mn"),
        ("Others 4%", "percentage", "Others 4%"),
        ("31 December 2025", "date", "31 December 2025"),
        ("1st", "ranking", "1st"),
        ("Strong", "%", "Strong"),
    ]:
        assert _fact(amount, unit)["say"] == want
