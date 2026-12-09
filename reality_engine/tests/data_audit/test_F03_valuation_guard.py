"""F03: the forward valuation guard must also blank trailing price-scaled ratios.

Audit (audit_10 on v6, audit_15 on v7): v5/v6 have 187 rows |earnings_yield|>1.5
(111 Prove), 123 |earnings_yield_recurring|>1.5 (77 Prove), 113 |ocf_yield|>3 (99 Prove);
92 of 101 guarded Prove rows still carry earnings_yield_recurring. v7 already blanks
them in its parquet; the fix must live in derive_forward_valuation.

Clean state: zero trailing outliers and zero guarded rows carrying
earnings_yield / earnings_yield_recurring / ocf_yield / pe_ratio / ps_ratio.
"""
from __future__ import annotations

PROVE = "date >= DATE '2021-01-01' AND date <= DATE '2025-12-31'"


def _n(panel_con, where):
    return panel_con.execute(f"SELECT count(*) FROM panel WHERE {where}").fetchone()[0]


def test_F03_guard_blanks_trailing_ratios(panel_con):
    checks = {
        "earnings_yield>1.5 prove": _n(panel_con, f"abs(earnings_yield)>1.5 AND {PROVE}"),
        "ey_recurring>1.5 prove": _n(panel_con, f"abs(earnings_yield_recurring)>1.5 AND {PROVE}"),
        "ocf_yield>3 prove": _n(panel_con, f"abs(ocf_yield)>3 AND {PROVE}"),
        "guarded with ey_recurring": _n(panel_con, "coalesce(fwd_valuation_guard,false) AND earnings_yield_recurring IS NOT NULL"),
        "guarded with earnings_yield": _n(panel_con, "coalesce(fwd_valuation_guard,false) AND earnings_yield IS NOT NULL"),
        "guarded with ocf_yield": _n(panel_con, "coalesce(fwd_valuation_guard,false) AND ocf_yield IS NOT NULL"),
        "guarded with pe_ratio": _n(panel_con, "coalesce(fwd_valuation_guard,false) AND pe_ratio IS NOT NULL"),
        "guarded with ps_ratio": _n(panel_con, "coalesce(fwd_valuation_guard,false) AND ps_ratio IS NOT NULL"),
    }
    bad = {k: v for k, v in checks.items() if v}
    assert not bad, (f"F03: trailing ratios survive the guard: {bad} "
                     f"(audit v6: ey>1.5 187/111 prove, ey_rec 123/77, ocf_yield>3 113/99, "
                     f"92 of 101 guarded Prove rows carried earnings_yield_recurring)")
