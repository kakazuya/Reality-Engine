"""F07: whole Prove months with 100% NULL core columns.

Audit (audit_10 v6 / audit_15 v7): equity and roe 100% NULL for 7 Prove months
(2021-01..04, 2022-01..03); est_ocf_1y/fwd_ocf_yield_1y 16 months; net_debt/ev and
fwd EV/EBITDA 18 months; promoter_chg 12 months of 2021. Balance-sheet XBRL tags are
absent from held results XMLs before 2022-09 (probe: Equity facts in <50 files/month
before, 3,015 files in 2022-09), so net_debt/ev/promoter cannot be fully repaired from
raw folders on this machine; equity/roe can via annual-report equity served to 420d.

Counting (B_check defect 6): a value of 0 counts as missing alongside NULL (equity 0
is already treated as absent by the loaders). Clean state: equity and roe -- the
columns that can be filled from held raw (annual-report equity to 420d) -- have ZERO
whole-missing Prove months. The remaining columns are explicit allowed exceptions
with reasons, asserted only to be no worse than their audit whole-month counts:
- est_ocf_1y / fwd_ocf_yield_1y (audit 16): the estimator needs 1-year-ahead OCF
  targets already public; FY2019/FY2020 OCF coverage in held XBRL is 51-2,389
  files/month shape, so early-Prove training targets cannot be manufactured.
- net_debt / ev (audit 18): borrowings/cash balance-sheet XBRL tags are absent
  from held results XMLs before 2022-09 (probe above); annual reports hold only
  equity reliably, not a full debt/cash bridge at scale.
- promoter_chg_1q / promoter_chg_4q (audit 12): pre-2022 shareholding known_at
  history is absent from held shp_index (F13 worker owns the fixed table; this
  silo only consumes it).
"""
from __future__ import annotations

MUST_BE_ZERO = ["equity", "roe"]
# column -> (audit whole-month count, why it cannot be filled from held raw)
ALLOWED_EXCEPTIONS = {
    "est_ocf_1y": (16, "estimator warm-up: 1y-ahead OCF targets not yet public in early Prove; FY19/20 OCF coverage thin"),
    "fwd_ocf_yield_1y": (16, "same estimator warm-up as est_ocf_1y"),
    "net_debt": (18, "borrowings/cash XBRL tags absent from held results XMLs before 2022-09"),
    "ev": (18, "needs net_debt (above) plus market cap; same pre-2022-09 tag gap"),
    "promoter_chg_1q": (12, "pre-2022 shp_index known_at history absent; F13 owns the fixed table"),
    "promoter_chg_4q": (12, "pre-2022 shp_index known_at history absent; F13 owns the fixed table"),
}


def _whole_missing_months(panel_con, col):
    """Prove months where every row is NULL or 0 for col (0 counts as missing)."""
    return panel_con.execute(f"""
        SELECT count(*) FROM (
          SELECT date FROM panel WHERE date >= DATE '2021-01-01' AND date <= DATE '2025-12-31'
          GROUP BY date HAVING count(*) FILTER (WHERE {col} IS NOT NULL AND {col} <> 0) = 0)
    """).fetchone()[0]


def test_F07_no_whole_month_prove_nulls_equity_roe(panel_con):
    counts = {c: _whole_missing_months(panel_con, c) for c in [*MUST_BE_ZERO, *ALLOWED_EXCEPTIONS]}
    for c in MUST_BE_ZERO:
        assert counts[c] == 0, (
            f"F07: {c} has {counts[c]} whole-missing Prove months (audit 7 each; 0 and NULL both count as missing); "
            f"all core columns (whole-missing months): {counts}. equity/roe must reach 0 via AR equity "
            f"served to 420d. Allowed exceptions (cannot be filled from held raw): "
            + "; ".join(f"{k} <= {v[0]} -- {v[1]}" for k, v in ALLOWED_EXCEPTIONS.items()))
    for c, (ceiling, reason) in ALLOWED_EXCEPTIONS.items():
        assert counts[c] <= ceiling, (
            f"F07: exception column {c} has {counts[c]} whole-missing Prove months, worse than audit {ceiling}; "
            f"allowed only because: {reason}. All core columns: {counts}.")
