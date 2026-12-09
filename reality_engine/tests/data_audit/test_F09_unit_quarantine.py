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
has at most a small stated number of non-persistent adjacent jumps >=2.5 decades
within (entity, basis) from an established base (|prev| >= Rs 1 crore, mirroring
the cleaner's GLITCH_MIN_REF; jumps from a tiny base are startup/shutdown,
counted apart), no valid_from precedes its own known_at, nothing is rescaled,
rev/pat_valid_from_utc bitemporal acceptance columns exist, and a stated minimum
count/share of good values survives -- flagging or blanking everything cannot
pass (B_check defect 6).
Causal-cleaner evidence on trial extracts (B_check_5 round 5, no-rescale +
pending expiry): rev rescaled 0, quarantined 203 (unit-slip 3 + expired 160 +
unconfirmed 40), confirmed 172; pat rescaled 0, quarantined 212 (13 + 177 + 22; B_check_6 silo-latest input),
confirmed 61; cleaned-Revenue jumps at <=200d: established slips 14 (raw 47),
established persistent 10 (raw 19), startup 35 (raw 55); EPS residual jumps 238,
PaidUp 1,003 (paths unchanged).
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
    # Round 3 definitions (causal cleaner, B_check_3): series = latest revision
    # per (entity, period, basis) as consumers serve it; adjacent = next reported
    # quarter (gap <= 200d); a persistent level shift (next two values within 10x
    # of the new level, or the last value) is a genuine shift, counted apart.
    # A SLIP is a non-persistent jump from an ESTABLISHED base (|prev| >= Rs 1
    # crore, the cleaner's GLITCH_MIN_REF): jumps from a tiny base are
    # startup/shutdown (e.g. INE065J 2.5e5 -> 2.6e8), counted apart with a ceiling.
    # Trial extracts through the round-5 production cleaner: established slips
    # 47 raw -> 14, established persistent 19 raw -> 10, startup 55 raw -> 35.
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

    persistent, slips, startup = _jump_counts("RevenueFromOperations_clean")
    # Round-5 bound (25 -> 17 = measured 14 + margin 3): under the no-rescale
    # design a rebuilt value is right or empty, never multiplied back. Pending
    # suspects now expire (2 later-known values / 200 days -- the 365-443d
    # confirmations that kept round-4 slips alive are rejected), leaving the
    # measured 14: prompt 2-quarter dip eras that confirm within the window
    # (indistinguishable from genuine 2-quarter shifts without rescaling) plus
    # 4 never-suspect-vs-median values. Trial extracts: raw 47 -> round-5
    # cleaned 14.
    assert slips <= 17, (
        f"F09: {slips} non-persistent cleaned-Revenue jumps >=2.5 decades remain at <=200d adjacency "
        f"from an established base (>= Rs 1 crore prev) (trial extracts raw 47 -> round-5 cleaned 14; "
        f"persistent shifts {persistent}, startup jumps {startup} counted apart)")
    assert persistent <= 25, (
        f"F09: {persistent} persistent established Revenue level shifts at <=200d adjacency "
        f"(trial extracts raw 19 -> round-4 cleaned 10); a count this large means slips are being kept as shifts")
    assert startup <= 60, (
        f"F09: {startup} jumps from a tiny (< Rs 1 crore) base at <=200d adjacency "
        f"(trial extracts raw 55 -> round-5 cleaned 35; genuine startups like INE065J live here, "
        f"but wholesale acceptance of tiny-base slips cannot pass)")
    assert {"rev_valid_from_utc", "pat_valid_from_utc", "rev_suspect_reason"} <= cols, (
        f"F09: results_key lacks bitemporal acceptance columns rev/pat_valid_from_utc + "
        f"suspect reasons (round-4 causal cleaner); confirmed shifts must carry valid_from")
    # Bitemporal correctness (B_check_4 defect 2): no served value may carry
    # a valid_from earlier than its own known_at. Quarantined rows have NULL
    # valid_from and are excluded by the IS NOT NULL filters.
    vf_bad = snap.execute("""
        SELECT count(*) FROM results_key WHERE (
          (rev_valid_from_utc IS NOT NULL AND known_at_utc IS NOT NULL AND rev_valid_from_utc < known_at_utc)
          OR (pat_valid_from_utc IS NOT NULL AND known_at_utc IS NOT NULL AND pat_valid_from_utc < known_at_utc))
    """).fetchone()[0]
    assert vf_bad == 0, (
        f"F09: {vf_bad} rows carry rev/pat_valid_from_utc earlier than their own known_at_utc; "
        f"a value must never be served before it was public (round-4 cleaner: 0 on trial extracts)")
    if "rev_scale_fix" in cols:
        # Round-4 no-rescale design: the legacy column must be NULL everywhere
        # (was >=20 rescaled under round 3, B_check_4 defect 1). Suspect
        # decade ratios live in rev_suspect_factor, originals stay raw.
        rescaled = snap.execute("SELECT count(*) FROM results_key WHERE rev_scale_fix <> 0").fetchone()[0]
        assert rescaled == 0, (
            f"F09: {rescaled} Revenue values carry rev_scale_fix<>0; the cleaner must never rescale "
            f"(round-4 design: quarantined NULL + suspect_factor instead, 0 on trial extracts)")
    # EPS/PaidUp are deliberately not snapped (EPS genuine volatility; PaidUp jumps are
    # real bonus/split capital changes): residual jump counts are regression ceilings.
    eps_counts = _jump_counts("BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations_clean")
    pu_counts = _jump_counts("PaidUpValueOfEquityShareCapital_clean")
    assert sum(eps_counts) <= 300, (
        f"F09: EPS clean jumps {sum(eps_counts)} exceed the 300 regression ceiling "
        f"(trial residual 239; audit raw 236)")
    assert sum(pu_counts) <= 1500, (
        f"F09: PaidUp clean jumps {sum(pu_counts)} exceed the 1500 regression ceiling "
        f"(trial residual 1139; audit raw 1014) -- most are real capital actions, not slips")
