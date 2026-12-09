"""F02 (critical): demergers, unparsed rights and missed splits leave fake 1-day jumps in adj_close.

Audit (audit_07_prices.py on truth_2026-12-08): 309 restructure and 374 rights actions have
factor_status='n/a'; 788 unexplained jumps have no clean ratio; 31 liquid 1-week drops >45% and
2 jumps >80% survive in adj_close. Of those 33 liquid jumps, 29 sit exactly on an un-factored
restructure/rights ex-date with observed_ratio ~= the jump ratio. The other 4 are genuine
(Jet Airways 2019-06-20, Yes Bank 2020-03-06, WORTH 2025-10-10) or a missed split the inferred
step should catch (CCAVENUE 2026-10-19). Tolerance is therefore 10 liquid jumps: the 3 genuine
crashes plus headroom, far below the audit's 33.
"""
from __future__ import annotations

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


def test_F02_no_unfactored_demerger_or_rights_drops(snap):
    n = snap.execute("""
        SELECT count(*) FROM corp_action
        WHERE kind IN ('rights', 'restructure') AND factor_status = 'n/a'
          AND observed_ratio IS NOT NULL AND observed_ratio < 0.90
    """).fetchone()[0]
    assert n == 0, (
        f"F02: {n} demerger/rights actions with observed ex-drop <0.90 still have no price factor "
        "(audit on truth_2026-12-08: 309 restructure + 374 rights factor_status='n/a', "
        "122 restructure and 204 rights with observed_ratio < 0.90)"
    )


def test_F02_liquid_unexplained_jumps_below_tolerance(snap):
    n = snap.execute(LIQUID_JUMPS_SQL).fetchone()[0]
    assert n <= 10, (
        f"F02: {n} liquid 1-week adj_close jumps (ratio <=0.55 or >=1.80, value >= Rs 1 Cr) remain; "
        "audit found 33 on truth_2026-12-08 (31 drops + 2 jumps), tolerance 10 = 3 genuine crashes "
        "(JETAIRWAYS 2019, YESBANK 2020, WORTH 2025) plus headroom"
    )
