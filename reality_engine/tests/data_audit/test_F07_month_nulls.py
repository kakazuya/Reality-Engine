"""F07: whole Prove months with 100% NULL core columns.

Audit (audit_10 v6 / audit_15 v7): equity and roe 100% NULL for 7 Prove months
(2021-01..04, 2022-01..03); est_ocf_1y/fwd_ocf_yield_1y 16 months; net_debt/ev and
fwd EV/EBITDA 18 months; promoter_chg 12 months of 2021. Balance-sheet XBRL tags are
absent from held results XMLs before 2022-09 (probe: Equity facts in <50 files/month
before, 3,015 files in 2022-09), so net_debt/ev/promoter cannot be fully repaired from
raw folders on this machine; equity/roe can via annual-report equity served to 420d.

Clean state asserted here: equity/roe whole-month Prove nulls <= 3 (from 7).
Other columns are reported in the failure message for the rebuild log.
"""
from __future__ import annotations

CORE = ["equity", "roe", "est_ocf_1y", "fwd_ocf_yield_1y", "net_debt", "ev", "promoter_chg_1q", "promoter_chg_4q"]


def test_F07_no_whole_month_prove_nulls_equity_roe(panel_con):
    counts = {}
    for c in CORE:
        counts[c] = panel_con.execute(f"""
            SELECT count(*) FROM (
              SELECT date FROM panel WHERE date >= DATE '2021-01-01' AND date <= DATE '2025-12-31'
              GROUP BY date HAVING count({c}) = 0)
        """).fetchone()[0]
    assert counts["equity"] <= 3 and counts["roe"] <= 3, (
        f"F07: whole-month Prove nulls equity={counts['equity']} roe={counts['roe']} (audit 7 each); "
        f"all core columns: {counts}. AR equity staleness 420d + relaxed AR basis gate required; "
        f"net_debt/ev need pre-2022-09 balance-sheet tags absent from held XBRL (see REBUILD doc).")
