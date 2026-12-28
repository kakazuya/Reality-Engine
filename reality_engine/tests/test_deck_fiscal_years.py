"""Which filed financial years are believed."""

from reality_engine.scripts import deck_fiscal_years as F


def _years(*spans):
    return {(a, b): n for a, b, n in spans}


def test_quarter_entered_as_the_year_is_dropped():
    march = _years(("2021-04-01", "2022-03-31", 4), ("2022-04-01", "2022-06-30", 2),
                   ("2022-04-01", "2022-12-31", 2), ("2022-01-01", "2022-12-31", 1),
                   ("2022-04-01", "2023-03-31", 4), ("2022-04-01", "2023-12-31", 2))
    assert F.accepted(march) == [("2021-04-01", "2022-03-31"), ("2022-04-01", "2023-03-31")]


def test_changed_year_end_keeps_the_short_year_and_the_march_years():
    years = [("I1", "X", "2023-07-01", "2024-06-30", 4, "a"),
             ("I1", "X", "2024-07-01", "2025-03-31", 2, "b"),
             ("I1", "X", "2025-04-01", "2026-03-31", 4, "c"),
             ("I2", "Y", "2023-04-01", "2024-03-31", 4, "d")]
    got = F.rows_from(years)
    assert [(r["isin"], r["fy_start"]) for r in got] == [
        ("I1", "2023-07-01"), ("I1", "2024-07-01"), ("I1", "2025-04-01")]


def test_a_lone_year_needs_two_filings():
    assert F.accepted(_years(("2026-01-01", "2026-12-31", 1))) == []
    assert F.accepted(_years(("2026-01-01", "2026-12-31", 3))) == [("2026-01-01", "2026-12-31")]
