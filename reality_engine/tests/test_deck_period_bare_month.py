"""A bare month-end column ("Sep-25") never gets a length, in a flow table or a balance sheet (25 Dec, Jain)."""
import pytest

from reality_engine.tests.test_deck_period_round5 import row, run_pages


def _draw(title):
    return lambda pg: pg.insert_text((40, 40), title, fontsize=20)


@pytest.mark.parametrize("title", ["Cashflow statement - September 2025", "Consolidated Profit & Loss Statement"])
def test_bare_month_column_of_a_flow_table_has_no_length(tmp_path, title):
    cols = (("Sep-25", "211.4"), ("Mar-25", "304.6"), ("Sep-24", "152.5"))
    got = run_pages(tmp_path, [_draw(title)],
                    [row(1, "Net Profit Before Tax", amount, period, region=f"{title} table") for period, amount in cols])
    for period, amount in cols:
        f = got[("Net Profit Before Tax", amount, "")]
        assert (f["period_type"], f["period_start"]) == (None, None), (period, f)
        assert f["period_reason"] == "point or unknown", f
    assert got[("Net Profit Before Tax", "211.4", "")]["period_end"] == "2025-09-30"


def test_bare_month_column_of_a_balance_sheet_is_an_instant(tmp_path):
    got = run_pages(tmp_path, [_draw("Consolidated Balance Sheet")],
                    [row(1, "Trade receivables", "90", "Sep-25", region="Consolidated Balance Sheet table")])
    f = got[("Trade receivables", "90", "")]
    assert (f["period_type"], f["period_end"]) == ("point", "2025-09-30"), f
