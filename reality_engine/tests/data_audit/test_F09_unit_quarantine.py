"""F09: power-of-10 unit slips and swapped fields in XBRL results.

Audit (audit_05): PaidUpValue 1,014 adjacent jumps >=2.5 decades (743 in 2020-2025),
1,177 rows > Rs 1 lakh crore; FaceValue 212 jumps, 296 rows >1000 in the results_key
pivot (max 134,123,705), 1,424 non-positive; Revenue 113 jumps >=2.5 decades, PAT 375,
EPS 236 (1 row = 22.7M); OCF 249 jumps, Equity 13; PercentageOfGrossNpa stored as
0-1 fraction on 1,526 rows. In the raw results_facts EAV store the FaceValue defects
are larger than the pivot counts (B_check defect 2 recompute: >1000 = 476 rows,
<=0 = 2,320 rows, 0<value<0.5 = 22 rows; PaidUp<=0 = 1,180; |EPS|>10000 = 43).

Clean state: results_key carries unit_quarantine + *_clean columns and results_facts
carries a per-fact suspect flag + value_clean (NULL when suspect) from the silo build;
no unflagged row has FaceValue>1000 or |EPS|>10000 in either store, cleaned Revenue
has zero adjacent jumps >=2.5 decades within (entity, basis), and a stated minimum
count/share of good values survives -- flagging or blanking everything cannot pass
(B_check defect 6).
"""
from __future__ import annotations

MIN_GOOD_REV_ROWS = 10000
MIN_GOOD_SHARE = 0.9  # of raw non-NULL values; quarantine blanks slips, not the series
MIN_GOOD_FACT_ROWS = 10000


def test_F09_unit_quarantine_clean_series(snap):
    cols = {r[0] for r in snap.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name='results_key'").fetchall()}
    fact_cols = {r[0] for r in snap.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name='results_facts'").fetchall()}
    fv_bad, fv_nonpos, eps_bad = snap.execute("""
        SELECT count(*) FILTER (WHERE FaceValueOfEquityShareCapital > 1000),
               count(*) FILTER (WHERE FaceValueOfEquityShareCapital <= 0),
               count(*) FILTER (WHERE abs(BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations) > 10000)
        FROM results_key""").fetchone()
    fact_bad = snap.execute("""
        SELECT count(*) FILTER (WHERE concept='FaceValueOfEquityShareCapital' AND value>1000),
               count(*) FILTER (WHERE concept='FaceValueOfEquityShareCapital' AND value<=0),
               count(*) FILTER (WHERE concept='FaceValueOfEquityShareCapital' AND value>0 AND value<0.5)
        FROM results_facts""").fetchone()
    if "unit_quarantine" not in cols or "RevenueFromOperations_clean" not in cols:
        raise AssertionError(
            f"F09: results_key has no unit_quarantine/*_clean columns. Raw defects: "
            f"FaceValue>1000 rows={fv_bad} (audit 296 pivot), FaceValue<=0 rows={fv_nonpos} (audit 1424 pivot), "
            f"|EPS|>10000 rows={eps_bad} (audit 7, max |EPS| 22.7M); audit jumps>=2.5 decades: "
            f"PaidUp 1014, Revenue 113, PAT 375, EPS 236, OCF 249. "
            f"In raw results_facts: FaceValue>1000={fact_bad[0]} (audit recompute 476), "
            f"FaceValue<=0={fact_bad[1]} (2320), 0<FaceValue<0.5={fact_bad[2]} (22) -- "
            f"the silo must flag suspect at the results_facts level too (suspect/value_clean).")
    unflagged = snap.execute("""
        SELECT count(*) FROM results_key WHERE NOT coalesce(unit_quarantine,false) AND (
                 FaceValueOfEquityShareCapital > 1000
              OR (FaceValueOfEquityShareCapital IS NOT NULL AND FaceValueOfEquityShareCapital <= 0)
              OR abs(BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations) > 10000)
    """).fetchone()[0]
    assert unflagged == 0, f"F09: {unflagged} results_key unit-slip rows served unflagged"
    if "suspect" not in fact_cols or "value_clean" not in fact_cols:
        raise AssertionError(
            f"F09: results_facts has no suspect/value_clean columns. Raw bad FaceValue rows: "
            f">1000={fact_bad[0]}, <=0={fact_bad[1]}, 0<v<0.5={fact_bad[2]} (audit recompute 476/2320/22) "
            f"are unflagged at fact level; file-level quarantine alone misses them.")
    fact_unflagged, fact_good, fact_raw_nn = snap.execute("""
        SELECT count(*) FILTER (WHERE concept='FaceValueOfEquityShareCapital' AND value IS NOT NULL
                   AND (value>1000 OR value<=0 OR (value>0 AND value<0.5)) AND coalesce(suspect,0)=0),
               count(*) FILTER (WHERE concept='FaceValueOfEquityShareCapital' AND value_clean IS NOT NULL),
               count(*) FILTER (WHERE concept='FaceValueOfEquityShareCapital' AND value IS NOT NULL)
        FROM results_facts""").fetchone()
    assert fact_unflagged == 0, (
        f"F09: {fact_unflagged} bad FaceValue rows in results_facts are unflagged (suspect=0/none); "
        f"audit recompute: 476 rows >1000, 2320 rows <=0, 22 rows in (0,0.5)")
    assert fact_good >= MIN_GOOD_FACT_ROWS and fact_raw_nn > 0 and fact_good >= MIN_GOOD_SHARE * fact_raw_nn, (
        f"F09: only {fact_good} of {fact_raw_nn} FaceValue facts survive in value_clean "
        f"(minimum {MIN_GOOD_FACT_ROWS} rows and {MIN_GOOD_SHARE:.0%} of raw); blanking everything cannot pass")
    rev_good, rev_raw_nn = snap.execute("""
        SELECT count(RevenueFromOperations_clean), count(RevenueFromOperations) FROM results_key""").fetchone()
    assert rev_good >= MIN_GOOD_REV_ROWS and rev_raw_nn > 0 and rev_good >= MIN_GOOD_SHARE * rev_raw_nn, (
        f"F09: only {rev_good} of {rev_raw_nn} Revenue values survive in RevenueFromOperations_clean "
        f"(minimum {MIN_GOOD_REV_ROWS} rows and {MIN_GOOD_SHARE:.0%} of raw); blanking everything cannot pass")
    jumps = snap.execute("""
        WITH s AS (
          SELECT entity_id, basis_family, CAST(period_end AS DATE) pe, RevenueFromOperations_clean v
          FROM results_key WHERE RevenueFromOperations_clean IS NOT NULL AND RevenueFromOperations_clean<>0
            AND entity_id IS NOT NULL AND period_end IS NOT NULL
        ), l AS (SELECT *, lag(v) OVER (PARTITION BY entity_id, basis_family ORDER BY pe) pv FROM s)
        SELECT count(*) FROM l WHERE pv IS NOT NULL AND abs(log10(abs(v/pv))) >= 2.5
    """).fetchone()[0]
    assert jumps == 0, f"F09: {jumps} cleaned-Revenue adjacent jumps >=2.5 decades remain (audit raw 113)"
