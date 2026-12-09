"""F23 (low): corrupt delivery values and unflagged pre-2021 OHLC inversions in px_daily.

Audit (audit_07_prices.py on truth_2026-12-08): 206 rows with delivery_pct > 100
(up to 227,450% on BSE 2010-2012), 1,294 rows with deliverable_qty > volume, and
202 OHLC inversions (90 close>high, 80 close<low, 15 open>high, 17 open<low),
all pre-2021. Fix: NULL the impossible delivery values and flag inversions in a
quality_flag column; rows are kept, never deleted. A rebuild that instead corrects
the OHLC values also passes: what must be zero is unflagged inversions (checker
defect 4), and blanking the delivery columns fails the non-NULL minimum.
"""
from __future__ import annotations

DELIVERY_NONNULL_MIN = 10_000_000
PX_ROWS_MIN = 12_000_000

INVERSION = ("close > high + 1e-6 OR close < low - 1e-6 OR open > high + 1e-6 "
             "OR open < low - 1e-6 OR low > high + 1e-6")


def test_F23_no_impossible_delivery_values(snap):
    have = snap.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_name = 'px_daily'").fetchone()
    assert have, "F23: px_daily is missing from the snapshot (dropping tables must not pass)"
    pct, qty, nonnull, rows = snap.execute(f"""
        SELECT count(*) FILTER (WHERE delivery_pct > 100.01 OR delivery_pct < 0),
               count(*) FILTER (WHERE deliverable_qty IS NOT NULL AND volume IS NOT NULL
                                AND deliverable_qty > volume * 1.001),
               count(delivery_pct),
               count(*)
        FROM px_daily
    """).fetchone()
    assert pct == 0 and qty == 0 and nonnull >= DELIVERY_NONNULL_MIN and rows >= PX_ROWS_MIN, (
        f"F23: px_daily still has delivery_pct outside [0,100] on {pct} rows (audit 206) "
        f"and deliverable_qty > volume on {qty} rows (audit 1294); delivery_pct non-NULL rows="
        f"{nonnull} (truth_2026-12-08: 13,271,198; blanking the column must not pass), "
        f"px_daily rows={rows} (audit 13,895,736)"
    )


def test_F23_ohlc_inversions_flagged_not_deleted(snap):
    cols = {r[0] for r in snap.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'px_daily'"
    ).fetchall()}
    assert "quality_flag" in cols, (
        "F23: px_daily has no quality_flag column "
        "(audit: 202 pre-2021 OHLC inversions are unflagged)"
    )
    unflagged, inversions = snap.execute(f"""
        SELECT count(*) FILTER (WHERE quality_flag IS NULL AND ({INVERSION})),
               count(*) FILTER (WHERE {INVERSION})
        FROM px_daily
    """).fetchone()
    # quality_flag '' (concat_ws of no hits) also counts as unflagged.
    unflagged_empty = snap.execute(f"""
        SELECT count(*) FROM px_daily
        WHERE coalesce(quality_flag, '') = '' AND ({INVERSION})
    """).fetchone()[0]
    assert unflagged == 0 and unflagged_empty == 0, (
        f"F23: {unflagged_empty} OHLC inversions remain unflagged (audit found 202 inversions: "
        "90 close>high, 80 close<low, 15 open>high, 17 open<low, all pre-2021); "
        f"inversions present={inversions} - rows must be flagged in quality_flag or corrected, "
        "never silently left or deleted"
    )
