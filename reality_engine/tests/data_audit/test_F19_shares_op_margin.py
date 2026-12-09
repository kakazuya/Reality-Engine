"""F19: shares fallback when PaidUp/FaceValue fails, and op_margin scale gate.

Audit (audit_10/audit_15): 942 panel rows (793 Prove; v7: 973/792) have ttm_rev but
shares/mcap NULL; 14 rows negative ttm_rev (1 Prove); 197 rows op_margin >1 or <-5
(151 Prove, down to -364 on near-zero revenue).

Clean state: shares fall back to the last verified count (shp_index carries no share
count column), so ttm_rev-without-shares drops by at least 80% vs the audit count;
no op_margin is served on ttm_rev < Rs 1 crore (MIN_SCALE_REV); no negative ttm_rev.
Blanking shares everywhere cannot pass (B_check defect 6): at least 90% of Prove
ttm_rev rows must carry shares.
"""

from __future__ import annotations

MIN_SHARES_COVERAGE = 0.9  # share of Prove ttm_rev rows that must carry a share count

PROVE = "date >= DATE '2021-01-01' AND date <= DATE '2025-12-31'"


def test_F19_shares_fallback_and_op_margin_gate(panel_con):
    rev_no_shares_prove = panel_con.execute(
        f"SELECT count(*) FROM panel WHERE shares IS NULL AND ttm_rev IS NOT NULL AND {PROVE}").fetchone()[0]
    small_rev_margin = panel_con.execute(
        "SELECT count(*) FROM panel WHERE op_margin IS NOT NULL AND (ttm_rev IS NULL OR ttm_rev < 10000000)").fetchone()[0]
    neg_rev = panel_con.execute("SELECT count(*) FROM panel WHERE ttm_rev < 0").fetchone()[0]
    bad_margin_prove = panel_con.execute(
        f"SELECT count(*) FROM panel WHERE (op_margin>1 OR op_margin<-5) AND {PROVE}").fetchone()[0]
    assert rev_no_shares_prove <= 160, (
        f"F19: {rev_no_shares_prove} Prove rows have ttm_rev but no shares "
        f"(audit v6 793 Prove / 942 all; v7 still 792 Prove). Last-verified share-count fallback required.")
    assert small_rev_margin == 0, (
        f"F19: {small_rev_margin} rows serve op_margin on ttm_rev < MIN_SCALE_REV (Rs 1 cr); "
        f"audit: 197 rows op_margin>1 or <-5 (151 Prove).")
    assert neg_rev == 0, f"F19: {neg_rev} rows have negative ttm_rev (audit 14 all / 1 Prove)"
    assert bad_margin_prove == 0, f"F19: {bad_margin_prove} Prove rows op_margin>1 or <-5 (audit 151)"
    rev_rows_prove, rev_shares_prove = panel_con.execute(
        f"SELECT count(*) FILTER (WHERE ttm_rev IS NOT NULL), "
        f"count(*) FILTER (WHERE ttm_rev IS NOT NULL AND shares IS NOT NULL) FROM panel WHERE {PROVE}").fetchone()
    assert rev_rows_prove > 0 and rev_shares_prove >= MIN_SHARES_COVERAGE * rev_rows_prove, (
        f"F19: only {rev_shares_prove} of {rev_rows_prove} Prove ttm_rev rows carry shares "
        f"(minimum {MIN_SHARES_COVERAGE:.0%}); blanking shares everywhere cannot pass")
