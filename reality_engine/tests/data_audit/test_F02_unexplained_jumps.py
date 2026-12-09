"""F02 (critical): demergers, unparsed rights and missed splits leave fake 1-day jumps in adj_close.

Audit (audit_07_prices.py on truth_2026-12-08): 309 restructure and 374 rights actions have
factor_status='n/a'; 788 unexplained jumps have no clean ratio; 31 liquid 1-week drops >45% and
2 jumps >80% survive in adj_close. Of those 33 liquid jumps, 29 sit exactly on an un-factored
restructure/rights ex-date with observed_ratio ~= the jump ratio. The other 4 are genuine
(Jet Airways 2019-06-20, Yes Bank 2020-03-06, WORTH 2025-10-10) or a missed split the inferred
step should catch (CCAVENUE 2026-10-19). Tolerance is therefore 10 liquid jumps: the 3 genuine
crashes plus headroom, far below the audit's 33.

Checker defect 1 (9 Dec 2026): exactly one residual survives any correct rebuild - INE919I
2023-01-13 "Scheme Of Arrangement - Bonus Ncrps 1:10" (non-equity bonus instrument, no equity
factor by policy, observed_ratio 0.8015). So the count test is: unexplained (equity type-'01'
actions with observed_ratio < 0.90 and no factor) minus explicit corp_action_exceptions rows
must be 0, AND exceptions must number at most 5 (stated bound). Non-equity ISINs (sec_type
!= '01') are excluded from the unexplained count. Guards (defect 4) require minimum good row
counts so a blanked/NULL-observed rebuild cannot pass.
"""
from __future__ import annotations

EXCEPTIONS_MAX = 5

LIQUID_JUMPS_SQL = """
WITH prim AS (
  SELECT entity_id, date, adj_close, value_inr
  FROM px_daily WHERE date >= DATE '2019-01-01' AND adj_close > 0
  QUALIFY row_number() OVER (PARTITION BY entity_id, date ORDER BY (exch = 'NSE') DESC) = 1
), r AS (
  SELECT date, adj_close / lag(adj_close) OVER w AS ratio,
         date_diff('day', lag(date) OVER w, date) AS gap_days, value_inr
  FROM prim WINDOW w AS (PARTITION BY entity_id ORDER BY date)
)
SELECT count(*) FROM r
WHERE gap_days <= 7 AND value_inr >= 1e7 AND (ratio <= 0.55 OR ratio >= 1.80)
"""


def _unexplained_sql() -> str:
    return """
        SELECT count(*) FROM corp_action
        WHERE kind IN ('rights', 'restructure') AND factor_status = 'n/a'
          AND observed_ratio IS NOT NULL AND observed_ratio < 0.90
          AND substr(isin, 8, 2) = '01'
    """


def test_F02_no_unfactored_demerger_or_rights_drops(snap):
    cols = {r[0] for r in snap.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'corp_action'").fetchall()}
    if "isin" not in cols:  # truth_2026-12-08 shape: cannot scope to equity ISINs yet
        n_old = snap.execute("""
            SELECT count(*) FROM corp_action
            WHERE kind IN ('rights', 'restructure') AND factor_status = 'n/a'
              AND observed_ratio IS NOT NULL AND observed_ratio < 0.90
        """).fetchone()[0]
        assert False, (
            f"F02: corp_action has no isin column and {n_old} demerger/rights actions with "
            "observed_ratio < 0.90 have no price factor (audit on truth_2026-12-08: 357; "
            "153 restructure + 204 rights)"
        )
    unexplained = snap.execute(_unexplained_sql()).fetchone()[0]
    have_exc = snap.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_name = 'corp_action_exceptions'"
    ).fetchone()
    assert have_exc, (
        f"F02: no corp_action_exceptions table; {unexplained} equity demerger/rights actions with "
        "observed_ratio < 0.90 still have no price factor (audit on truth_2026-12-08: 309 "
        "restructure + 374 rights factor_status='n/a', 357 with observed_ratio < 0.90)"
    )
    exceptions, matched = snap.execute("""
        SELECT (SELECT count(*) FROM corp_action_exceptions),
               (SELECT count(*) FROM corp_action c
                 JOIN corp_action_exceptions e
                   ON e.entity_id = c.entity_id AND CAST(e.ex_date AS DATE) = CAST(c.ex_date AS DATE)
                  AND e.kind = c.kind
                WHERE c.kind IN ('rights', 'restructure') AND c.factor_status = 'n/a'
                  AND c.observed_ratio IS NOT NULL AND c.observed_ratio < 0.90
                  AND substr(c.isin, 8, 2) = '01')
    """).fetchone()
    residual = unexplained - matched
    assert residual == 0 and exceptions <= EXCEPTIONS_MAX, (
        f"F02: unexplained equity drops={unexplained}, matched exceptions={matched}, "
        f"residual={residual} (must be 0), exceptions={exceptions} (bound {EXCEPTIONS_MAX}); "
        "audit on truth_2026-12-08: 357 actions with observed_ratio < 0.90 unfactored; the one "
        "accepted policy exception is INE919I non-equity Bonus Ncrps 2023-01-13 (observed 0.8015)"
    )


def test_F02_liquid_unexplained_jumps_below_tolerance(snap):
    good_px, good_obs, good_actions = snap.execute("""
        SELECT (SELECT count(*) FROM px_daily WHERE adj_close > 0),
               (SELECT count(*) FROM corp_action
                 WHERE kind IN ('rights', 'restructure') AND observed_ratio IS NOT NULL),
               (SELECT count(*) FROM corp_action WHERE price_factor IS NOT NULL)
    """).fetchone()
    assert good_px >= 12_000_000 and good_obs >= 500 and good_actions >= 2000, (
        f"F02: rebuild looks blanked/degenerate: adj_close rows={good_px} (truth_2026-12-08 "
        f"13,895,736), rights/restructure rows with observed_ratio={good_obs} (audit 947), "
        f"factored actions={good_actions} (audit 2,941)"
    )
    n = snap.execute(LIQUID_JUMPS_SQL).fetchone()[0]
    assert n <= 10, (
        f"F02: {n} liquid 1-week adj_close jumps (ratio <=0.55 or >=1.80, value >= Rs 1 Cr) remain; "
        "audit found 33 on truth_2026-12-08 (31 drops + 2 jumps), tolerance 10 = 3 genuine crashes "
        "(JETAIRWAYS 2019, YESBANK 2020, WORTH 2025) plus headroom"
    )
