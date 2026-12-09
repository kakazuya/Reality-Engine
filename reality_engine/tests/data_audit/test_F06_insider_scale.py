"""F06: unit-scale errors vs qty x close. True recomputed numbers (checker C_check_1):
>10x or <0.1x implied price vs same-day close: 290 rows entity-based (262 symbol-based),
>=100x: 89 entity-based; audit's 371 not reproduced either way. Open-market outside
0.2x..5x: 1,610 entity-based. Clean state: quarantined rows carry clean=qty x close and
no live open-market row sits outside the band on its clean value."""
from __future__ import annotations


def _tables(snap):
    return {r[0] for r in snap.execute("SELECT table_name FROM information_schema.tables").fetchall()}


def test_F06_insider_value_scale(snap):
    if "insider_trades_v2" in _tables(snap):
        cols = {r[0] for r in snap.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name='insider_trades_v2'").fetchall()}
        assert {"securities_value_clean", "value_quarantined", "securities_qty", "close_used"} <= cols, \
            f"F06: canonical insider lacks value columns: {sorted(cols)}"
        nq, mismatch, null_clean_q, null_clean_live, outside = snap.execute("""
            SELECT (SELECT count(*) FROM insider_trades_v2 WHERE value_quarantined),
                   (SELECT count(*) FROM insider_trades_v2 WHERE value_quarantined AND close_used > 0
                     AND securities_qty > 0 AND (securities_value_clean IS NULL
                       OR abs(securities_value_clean - securities_qty*close_used) > 1)),
                   (SELECT count(*) FROM insider_trades_v2 WHERE value_quarantined AND close_used > 0
                     AND securities_qty > 0 AND securities_value_clean IS NULL),
                   (SELECT count(*) FROM insider_trades_v2 WHERE NOT is_superseded
                     AND securities_value > 0 AND securities_value_clean IS NULL),
                   (SELECT count(*) FROM insider_trades_v2 WHERE NOT is_superseded AND NOT value_quarantined
                     AND close_used > 0 AND securities_qty > 0 AND securities_value_clean > 0
                     AND upper(coalesce(acquisition_mode,'')) IN ('MARKET PURCHASE','MARKET SALE')
                     AND ((securities_value_clean/securities_qty)/close_used > 5
                       OR (securities_value_clean/securities_qty)/close_used < 0.2))""").fetchone()
        assert nq >= 100, f"F06: only {nq} quarantined rows (expected ~1.5k open-market outside 0.2x..5x; blanked output must fail)"
        # R5: blanked clean values must fail (previously mismatch/outside were vacuous on NULL).
        assert null_clean_q == 0, f"F06/R5: {null_clean_q} quarantined rows have NULL clean value (blanked output must fail)"
        assert null_clean_live == 0, f"F06/R5: {null_clean_live} live rows with raw value > 0 have NULL clean value"
        assert mismatch == 0, f"F06: {mismatch} quarantined rows whose clean value != qty x close"
        assert outside == 0, f"F06: {outside} live open-market rows still outside 0.2x..5x on clean value"
        return
    gt10, lt01, ge100 = snap.execute("""
        WITH ins AS (
          SELECT i.symbol, i.securities_qty qty, i.securities_value val,
                 CAST(i.known_at_utc + INTERVAL 330 MINUTE AS DATE) AS trade_day
          FROM nse_insider i
          WHERE i.known_at_utc IS NOT NULL AND i.securities_qty > 0 AND i.securities_value > 0
            AND i.transaction_type IN ('Buy','Sell')),
        px AS (SELECT symbol, date, any_value(close) c FROM px_daily WHERE exch='NSE' GROUP BY 1,2),
        j AS (SELECT ins.val/ins.qty/px.c AS ratio FROM ins JOIN px ON px.symbol=ins.symbol AND px.date=ins.trade_day WHERE px.c > 0)
        SELECT count(*) FILTER (WHERE ratio > 10), count(*) FILTER (WHERE ratio < 0.1),
               count(*) FILTER (WHERE ratio >= 100) FROM j""").fetchone()
    raise AssertionError(
        f"F06: implied price vs same-day close (symbol join): >10x={gt10} (checker entity-based 290, symbol 262; "
        f"audit claimed 371 — not reproduced, see C_check_1), <0.1x={lt01}, >=100x={ge100} (checker 89 entity). "
        f"Expected quarantine/replace outside 0.2x..5x with qty x close, raw kept flagged.")
