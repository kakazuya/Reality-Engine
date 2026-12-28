"""The four faults of the fourth Step 5 check. Made-up data only."""
from datetime import date

import duckdb
import pytest

from reality_engine.harness import signals
from reality_engine.harness.book import run_book
from reality_engine.harness.data import Calendar
from reality_engine.tests.step5_support import weekdays
from reality_engine.tests.test_harness_h01 import rules


def test_a_fully_invested_book_survives_a_worthless_exit():
    days = weekdays(date(2021, 1, 1), date(2021, 1, 29))
    quotes = {("A", d): {"open": 100.0, "close": 100.0} for d in days}
    quotes["A", days[10]] = {"open": float("nan"), "close": 1e-9}
    out = run_book([{"entry": days[3], "exit": days[10], "isin": "A"}], Calendar(days), quotes,
                   {k: 1e12 for k in quotes}, rules(), {d: 1.0 for d in days}, allocation_fraction=1.0,
                   issuer_fraction=1.0, first_day=days[0], last_day=days[-1])
    last = out["nav"][-1]
    assert last["positions"] == 0 and 0 <= last["cash"] < 100


def table(*rows, series=True):
    con = duckdb.connect()
    con.execute(f"CREATE TABLE price_bands(date DATE, symbol VARCHAR, band VARCHAR{', series VARCHAR' if series else ''})")
    for r in rows:
        con.execute(f"INSERT INTO price_bands VALUES ({','.join('?' * len(r))})", list(r))
    con.execute("CREATE TABLE symbol_isin_history AS SELECT 'NSE' AS exchange, 'A' AS symbol, 'i' AS isin, "
                "'2020-01-01' AS first_date, '2025-12-31' AS last_date")
    con.execute("CREATE TABLE security_master AS SELECT 'i' AS isin, 'A' AS issuer")
    return con


def test_the_equity_band_wins_over_another_series_of_the_day():
    con = table((date(2024, 1, 1), "A", "20", "EQ"), (date(2024, 1, 1), "A", "5", "BE"))
    assert signals.band_map(con, signals.H07_SERIES) == {("A", date(2024, 1, 1)): "20"}


def test_a_table_without_series_is_refused():
    with pytest.raises(ValueError, match="no series column"):
        signals.band_map(table((date(2024, 1, 1), "A", "20"), series=False), signals.H07_SERIES)


def test_only_the_registered_bands_are_usable():
    assert [signals._band_percent(b) in signals.H07_BANDS for b in ("10", "20", "40", "No Band", "15", "5", "x")] == [
        True, True, True, True, False, False, False]
