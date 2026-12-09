"""F09: power-of-10 unit slips and swapped fields in XBRL results.

Audit (audit_05): PaidUpValue 1,014 adjacent jumps >=2.5 decades (743 in 2020-2025),
1,177 rows > Rs 1 lakh crore; FaceValue 212 jumps, 296 rows >1000 (max 134,123,705),
1,424 non-positive, 2,243 non-standard; Revenue 113 jumps >=2.5 decades, PAT 375,
EPS 236 (1 row = 22.7M); OCF 249 jumps, Equity 13; PercentageOfGrossNpa stored as
0-1 fraction on 1,526 rows. wf08 surprise_events read raw pu/fv (102 Prove rows bad fv).

Clean state: results_key carries unit_quarantine + *_clean columns from the silo build;
no unflagged row has FaceValue>1000 or |EPS|>10000, and cleaned Revenue/Pat series have
zero adjacent jumps >=2.5 decades within (entity, basis).
"""
from __future__ import annotations

CLEAN = "RevenueFromOperations_clean AS rev_clean"


def test_F09_unit_quarantine_clean_series(snap):
    cols = {r[0] for r in snap.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name='results_key'").fetchall()}
    fv_bad, fv_nonpos, eps_bad = snap.execute("""
        SELECT count(*) FILTER (WHERE FaceValueOfEquityShareCapital > 1000),
               count(*) FILTER (WHERE FaceValueOfEquityShareCapital <= 0),
               count(*) FILTER (WHERE abs(BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations) > 10000)
        FROM results_key""").fetchone()
    if "unit_quarantine" not in cols or "RevenueFromOperations_clean" not in cols:
        raise AssertionError(
            f"F09: results_key has no unit_quarantine/*_clean columns. Raw defects: "
            f"FaceValue>1000 rows={fv_bad} (audit 296), FaceValue<=0 rows={fv_nonpos} (audit 1424), "
            f"|EPS|>10000 rows={eps_bad} (audit 7, max |EPS| 22.7M); audit jumps>=2.5 decades: "
            f"PaidUp 1014, Revenue 113, PAT 375, EPS 236, OCF 249.")
    unflagged = snap.execute("""
        SELECT count(*) FROM results_key WHERE NOT coalesce(unit_quarantine,false) AND (
                 FaceValueOfEquityShareCapital > 1000
              OR (FaceValueOfEquityShareCapital IS NOT NULL AND FaceValueOfEquityShareCapital <= 0)
              OR abs(BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations) > 10000)
    """).fetchone()[0]
    assert unflagged == 0, f"F09: {unflagged} unit-slip rows served unflagged"
    jumps = snap.execute("""
        WITH s AS (
          SELECT entity_id, basis_family, CAST(period_end AS DATE) pe, RevenueFromOperations_clean v
          FROM results_key WHERE RevenueFromOperations_clean IS NOT NULL AND RevenueFromOperations_clean<>0
            AND entity_id IS NOT NULL AND period_end IS NOT NULL
        ), l AS (SELECT *, lag(v) OVER (PARTITION BY entity_id, basis_family ORDER BY pe) pv FROM s)
        SELECT count(*) FROM l WHERE pv IS NOT NULL AND abs(log10(abs(v/pv))) >= 2.5
    """).fetchone()[0]
    assert jumps == 0, f"F09: {jumps} cleaned-Revenue adjacent jumps >=2.5 decades remain (audit raw 113)"
