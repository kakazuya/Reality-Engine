"""F09: power-of-10 unit slips and swapped fields in XBRL results.

Audit (audit_05): PaidUpValue 1,014 adjacent jumps >=2.5 decades (743 in 2020-2025),
1,177 rows > Rs 1 lakh crore; FaceValue 212 jumps, 296 rows >1000 in the results_key
pivot (max 134,123,705), 1,424 non-positive; Revenue 113 jumps >=2.5 decades, PAT 375,
EPS 236 (1 row = 22.7M); OCF 249 jumps, Equity 13; PercentageOfGrossNpa stored as
0-1 fraction on 1,526 rows. In the raw results_facts EAV store the FaceValue defects
are larger than the pivot counts (B_check defect 2 recompute: >1000 = 476 rows,
<=0 = 2,320 rows, 0<value<0.5 = 22 rows; PaidUp<=0 = 1,180; |EPS|>10000 = 43).

Clean state (round 7, serve-by-construction): the STANDARD results_key columns
hold the SERVED value (filed value, or NULL when quarantined) and the filed
value lives in ``<Concept>_raw``; ``unit_quarantine`` + ``revision_reason``
mark unit-suspect filings and accepted-value revision rows ('<file>#v1');
``quarantine_log`` / ``value_accept_log`` record every verdict. There are no
``*_clean`` / ``*_valid_from_utc`` side columns for a consumer to forget.
results_facts carries the same split: served ``value`` (+ ``value_clean``
alias), filed ``value_raw``, per-fact ``suspect``. No served row has
FaceValue>1000, FaceValue<=0 or |EPS|>10000; no served value is rescaled
(served == filed or NULL, bank revenue filled from judged InterestEarned
excepted); cleaned Revenue has at most a small stated number of
non-persistent adjacent jumps >=2.5 decades within (entity, basis) from an
established base (|prev| >= Rs 1 crore); and a stated minimum count/share of
good values survives -- flagging or blanking everything cannot pass.
Causal-cleaner evidence on trial extracts (rounds 5-6, carried into round 7):
rev rescaled 0, quarantined 203 (unit-slip 3 + expired 160 + unconfirmed 40),
confirmed 172; pat rescaled 0, quarantined 212 (13 + 177 + 22), confirmed 61.
"""
from __future__ import annotations

MIN_GOOD_REV_ROWS = 10000
MIN_GOOD_SHARE = 0.9  # of raw non-NULL values; quarantine blanks slips, not the series
MIN_GOOD_FACT_ROWS = 10000


def test_F09_unit_quarantine_clean_series(snap):
    tables = {r[0] for r in snap.execute(
        "SELECT table_name FROM information_schema.tables").fetchall()}
    cols = {r[0] for r in snap.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name='results_key'").fetchall()}
    fact_cols = {r[0] for r in snap.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name='results_facts'").fetchall()}
    fv_bad, fv_nonpos, eps_bad = snap.execute("""
        SELECT count(*) FILTER (WHERE FaceValueOfEquityShareCapital_raw > 1000),
               count(*) FILTER (WHERE FaceValueOfEquityShareCapital_raw <= 0),
               count(*) FILTER (WHERE abs(BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations_raw) > 10000)
        FROM results_key""").fetchall()[0] if "FaceValueOfEquityShareCapital_raw" in cols else snap.execute("""
        SELECT count(*) FILTER (WHERE FaceValueOfEquityShareCapital > 1000),
               count(*) FILTER (WHERE FaceValueOfEquityShareCapital <= 0),
               count(*) FILTER (WHERE abs(BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations) > 10000)
        FROM results_key""").fetchone()
    served_bad = snap.execute("""
        SELECT count(*) FILTER (WHERE FaceValueOfEquityShareCapital > 1000
                                 OR (FaceValueOfEquityShareCapital IS NOT NULL AND FaceValueOfEquityShareCapital <= 0)
                                 OR (FaceValueOfEquityShareCapital > 0 AND FaceValueOfEquityShareCapital < 0.5)),
               count(*) FILTER (WHERE abs(BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations) > 10000)
        FROM results_key""").fetchone()
    fact_bad = snap.execute("""
        SELECT count(*) FILTER (WHERE concept='FaceValueOfEquityShareCapital' AND value_raw>1000),
               count(*) FILTER (WHERE concept='FaceValueOfEquityShareCapital' AND value_raw<=0),
               count(*) FILTER (WHERE concept='FaceValueOfEquityShareCapital' AND value_raw>0 AND value_raw<0.5)
        FROM results_facts""").fetchall()[0] if "value_raw" in fact_cols else (0, 0, 0)
    required = {"unit_quarantine", "revision_reason", "ProfitLossRecurring",
                "RevenueFromOperations_raw", "ProfitLossForPeriod_raw",
                "FaceValueOfEquityShareCapital_raw"}
    if not required <= cols or not {"quarantine_log", "value_accept_log"} <= tables:
        raise AssertionError(
            f"F09: results_key is not serve-by-construction (missing {sorted(required - cols)}; "
            f"audit tables present: {sorted(tables & {'quarantine_log', 'value_accept_log'})}). "
            f"Raw defects: FaceValue>1000 rows={fv_bad} (audit 296 pivot), "
            f"FaceValue<=0 rows={fv_nonpos} (audit 1424 pivot), |EPS|>10000 rows={eps_bad} "
            f"(audit 7, max |EPS| 22.7M); audit jumps>=2.5 decades: PaidUp 1014, Revenue 113, "
            f"PAT 375, EPS 236, OCF 249. In raw results_facts: FaceValue>1000={fact_bad[0]} "
            f"(audit recompute 476), FaceValue<=0={fact_bad[1]} (2320), 0<value<0.5={fact_bad[2]} (22).")
    assert not any(c.endswith("_clean") or c.endswith("_valid_from_utc") for c in cols), (
        "F09: round-7 silo must carry no *_clean/*_valid_from_utc side columns; "
        "the standard columns are the served values")
    assert served_bad == (0, 0), (
        f"F09: served FaceValue/EPS defects remain (bad FaceValue={served_bad[0]}, bad EPS={served_bad[1]}); "
        f"a quarantined line must serve NULL, never the filed slip")
    # No rescale by construction: a served value is the filed value or NULL
    # (bank revenue filled from InterestEarned has Revenue*_raw NULL).
    rescaled = snap.execute("""
        SELECT count(*) FILTER (WHERE RevenueFromOperations IS NOT NULL
                                 AND RevenueFromOperations_raw IS NOT NULL
                                 AND RevenueFromOperations <> RevenueFromOperations_raw),
               count(*) FILTER (WHERE ProfitLossForPeriod IS NOT NULL
                                 AND ProfitLossForPeriod_raw IS NOT NULL
                                 AND ProfitLossForPeriod <> ProfitLossForPeriod_raw)
        FROM results_key""").fetchone()
    assert rescaled == (0, 0), (
        f"F09: {rescaled} served Revenue/PAT values differ from the filed value; "
        f"the cleaner must never rescale (quarantine NULL + *_raw audit instead)")
    # Accepted-value revision rows: own '<file>#v<N>' name, src_row = original.
    rev_rows, rev_bad = snap.execute("""
        SELECT count(*) FILTER (WHERE revision_reason = 'value_accepted'),
               count(*) FILTER (WHERE revision_reason = 'value_accepted'
                                AND (file NOT LIKE '%#v%' OR src_row IS NULL OR CAST(src_row AS VARCHAR) = file))
        FROM results_key""").fetchone()
    assert rev_rows > 0 and rev_bad == 0, (
        f"F09: {rev_rows} value_accepted revision rows, {rev_bad} without a '#v<N>' file / src_row trail")
    quar_log, acc_log = snap.execute(
        "SELECT (SELECT count(*) FROM quarantine_log), (SELECT count(*) FROM value_accept_log)").fetchone()
    assert quar_log > 0 and acc_log > 0, (
        f"F09: quarantine_log={quar_log} rows, value_accept_log={acc_log} rows; "
        f"every verdict must be recorded (round-5 trial: rev quarantined 203 / confirmed 172)")
    if "suspect" not in fact_cols or "value_raw" not in fact_cols:
        raise AssertionError(
            f"F09: results_facts has no suspect/value_raw columns. Raw bad FaceValue rows: "
            f">1000={fact_bad[0]}, <=0={fact_bad[1]}, 0<value<0.5={fact_bad[2]} (audit recompute 476/2320/22) "
            f"are unflagged at fact level; file-level quarantine alone misses them.")
    fact_served_bad, fact_good, fact_raw_nn = snap.execute("""
        SELECT count(*) FILTER (WHERE concept='FaceValueOfEquityShareCapital' AND value IS NOT NULL
                   AND (value>1000 OR value<=0 OR (value>0 AND value<0.5))),
               count(*) FILTER (WHERE concept='FaceValueOfEquityShareCapital' AND value IS NOT NULL),
               count(*) FILTER (WHERE concept='FaceValueOfEquityShareCapital' AND value_raw IS NOT NULL)
        FROM results_facts""").fetchone()
    assert fact_served_bad == 0, (
        f"F09: {fact_served_bad} bad FaceValue rows are SERVED in results_facts.value; "
        f"audit recompute: 476 rows >1000, 2320 rows <=0, 22 rows in (0,0.5) in value_raw")
    assert fact_good >= MIN_GOOD_FACT_ROWS and fact_raw_nn > 0 and fact_good >= MIN_GOOD_SHARE * fact_raw_nn, (
        f"F09: only {fact_good} of {fact_raw_nn} FaceValue facts survive served "
        f"(minimum {MIN_GOOD_FACT_ROWS} rows and {MIN_GOOD_SHARE:.0%} of raw); blanking everything cannot pass")
    rev_good, rev_raw_nn = snap.execute("""
        SELECT count(RevenueFromOperations), count(RevenueFromOperations_raw) FROM results_key""").fetchone()
    assert rev_good >= MIN_GOOD_REV_ROWS and rev_raw_nn > 0 and rev_good >= MIN_GOOD_SHARE * rev_raw_nn, (
        f"F09: only {rev_good} of {rev_raw_nn} Revenue values survive served "
        f"(minimum {MIN_GOOD_REV_ROWS} rows and {MIN_GOOD_SHARE:.0%} of raw); blanking everything cannot pass")
    # Series = latest revision per (entity, period, basis) as consumers serve
    # it; adjacent = next reported quarter (gap <= 200d); a persistent level
    # shift (next two values within 10x of the new level, or the last value)
    # is genuine, counted apart. A SLIP is a non-persistent jump from an
    # ESTABLISHED base (|prev| >= Rs 1 crore); jumps from a tiny base are
    # startup/shutdown, counted apart with a ceiling.
    def _jump_counts(col):
        return snap.execute(f"""
            WITH s0 AS (
              SELECT *, row_number() OVER (PARTITION BY entity_id, CAST(period_end AS DATE), basis_family
                                           ORDER BY known_at_utc DESC NULLS LAST, file DESC) rn
              FROM results_key WHERE {col} IS NOT NULL AND {col}<>0
                AND entity_id IS NOT NULL AND period_end IS NOT NULL
            ), s AS (SELECT entity_id, basis_family, CAST(period_end AS DATE) pe, {col} v FROM s0 WHERE rn=1),
            l AS (SELECT *, lag(v) OVER w pv, lag(pe) OVER w ppe,
                         lead(v) OVER w n1, lead(v, 2) OVER w n2
                  FROM s WINDOW w AS (PARTITION BY entity_id, basis_family ORDER BY pe))
            SELECT count(*) FILTER (WHERE persistent AND established),
                   count(*) FILTER (WHERE NOT persistent AND established),
                   count(*) FILTER (WHERE NOT established)
            FROM (SELECT *, (n1 IS NULL OR (abs(log10(abs(n1/v))) < 1
                           AND (n2 IS NULL OR abs(log10(abs(n2/v))) < 1))) AS persistent,
                         abs(pv) >= 10000000 AS established
                  FROM l WHERE pv IS NOT NULL AND abs(log10(abs(v/pv))) >= 2.5
                         AND date_diff('day', ppe, pe) <= 200)
        """).fetchone()

    persistent, slips, startup = _jump_counts("RevenueFromOperations")
    # Round-5 bound (25 -> 17 = measured 14 + margin 3), carried into round 7:
    # under serve-by-construction a served value is right or empty, never
    # rescaled; pending suspects expire (2 later-known values / 200 days),
    # leaving prompt 2-quarter dip eras that confirm within the window plus
    # never-suspect-vs-median values. Trial extracts: raw 47 -> cleaned 14.
    assert slips <= 17, (
        f"F09: {slips} non-persistent served-Revenue jumps >=2.5 decades remain at <=200d adjacency "
        f"from an established base (>= Rs 1 crore prev) (trial extracts raw 47 -> round-5 cleaned 14; "
        f"persistent shifts {persistent}, startup jumps {startup} counted apart)")
    assert persistent <= 25, (
        f"F09: {persistent} persistent established Revenue level shifts at <=200d adjacency "
        f"(trial extracts raw 19 -> round-4 cleaned 10); a count this large means slips are being kept as shifts")
    assert startup <= 60, (
        f"F09: {startup} jumps from a tiny (< Rs 1 crore) base at <=200d adjacency "
        f"(trial extracts raw 55 -> round-5 cleaned 35; genuine startups like INE065J live here, "
        f"but wholesale acceptance of tiny-base slips cannot pass)")
    # EPS/PaidUp are deliberately not snapped (EPS genuine volatility; PaidUp jumps are
    # real bonus/split capital changes): residual jump counts are regression ceilings.
    eps_counts = _jump_counts("BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations")
    pu_counts = _jump_counts("PaidUpValueOfEquityShareCapital")
    assert sum(eps_counts) <= 300, (
        f"F09: EPS served jumps {sum(eps_counts)} exceed the 300 regression ceiling "
        f"(trial residual 239; audit raw 236)")
    assert sum(pu_counts) <= 1500, (
        f"F09: PaidUp served jumps {sum(pu_counts)} exceed the 1500 regression ceiling "
        f"(trial residual 1139; audit raw 1014) -- most are real capital actions, not slips")
