"""F23 (low): corrupt delivery values and unflagged pre-2021 OHLC inversions in px_daily.

Audit (audit_07_prices.py on truth_2026-12-08): 206 rows with delivery_pct > 100
(up to 227,450% on BSE 2010-2012), 1,294 rows with deliverable_qty > volume, and
202 OHLC inversions (90 close>high, 80 close<low, 15 open>high, 17 open<low),
all pre-2021. Fix: NULL the impossible delivery values and flag inversions in a
quality_flag column; rows are kept, never deleted.
"""
from __future__ import annotations


def test_F23_no_impossible_delivery_values(snap):
    pct, qty = snap.execute("""
        SELECT count(*) FILTER (WHERE delivery_pct > 100.01 OR delivery_pct < 0),
               count(*) FILTER (WHERE deliverable_qty IS NOT NULL AND volume IS NOT NULL
                                AND deliverable_qty > volume * 1.001)
        FROM px_daily
    """).fetchone()
    assert pct == 0 and qty == 0, (
        f"F23: px_daily still has delivery_pct outside [0,100] on {pct} rows (audit 206) "
        f"and deliverable_qty > volume on {qty} rows (audit 1294)"
    )


def test_F23_ohlc_inversions_flagged_not_deleted(snap):
    cols = {r[0] for r in snap.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'px_daily'"
    ).fetchall()}
    assert "quality_flag" in cols, (
        "F23: px_daily has no quality_flag column "
        "(audit: 202 pre-2021 OHLC inversions are unflagged)"
    )
    flagged, inversions = snap.execute("""
        SELECT count(*) FILTER (WHERE quality_flag IS NOT NULL AND quality_flag <> ''),
               count(*) FILTER (WHERE close > high + 1e-6 OR close < low - 1e-6
                                OR open > high + 1e-6 OR open < low - 1e-6 OR low > high + 1e-6)
        FROM px_daily
    """).fetchone()
    assert inversions >= 150 and flagged >= inversions, (
        f"F23: {inversions} OHLC inversions present but only {flagged} rows flagged "
        "(audit found 202 inversions: 90 close>high, 80 close<low, 15 open>high, 17 open<low)"
    )
