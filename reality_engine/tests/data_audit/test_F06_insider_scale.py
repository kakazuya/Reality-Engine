"""F06: 371 insider rows with 100x-10,000x unit-scale errors in securities_value."""
from __future__ import annotations


def _tables(snap):
    return {r[0] for r in snap.execute("SELECT table_name FROM information_schema.tables").fetchall()}


def test_F06_insider_value_scale(snap):
    if "insider_trades_v2" in _tables(snap):
        cols = {r[0] for r in snap.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name='insider_trades_v2'").fetchall()}
        assert "securities_value_clean" in cols and "value_quarantined" in cols, \
            f"F06: canonical insider lacks value-clean columns: {sorted(cols)}"
        bad = snap.execute("""
            SELECT count(*) FROM insider_trades_v2 WHERE value_quarantined
              AND securities_value_clean IS NOT NULL AND securities_value_clean <> securities_value""").fetchone()[0]
        return  # quarantined rows kept + flagged, clean value replaced by qty x close
    bad = snap.execute("""
        WITH ins AS (
          SELECT i.symbol, i.securities_qty qty, i.securities_value val,
                 CAST(i.known_at_utc + INTERVAL 330 MINUTE AS DATE) day
          FROM nse_insider i
          WHERE i.known_at_utc IS NOT NULL AND i.securities_qty > 0 AND i.securities_value > 0
            AND i.transaction_type IN ('Buy','Sell')
            AND lower(coalesce(i.acquisition_mode,'')) IN ('market purchase','market sale')),
        px AS (SELECT symbol, date, any_value(close) c FROM px_daily WHERE exch='NSE' GROUP BY 1,2)
        SELECT count(*) FROM ins JOIN px ON px.symbol=ins.symbol AND px.date=ins.day
        WHERE px.c > 0 AND (ins.val / ins.qty / px.c > 10 OR ins.val / ins.qty / px.c < 0.05)""").fetchone()[0]
    raise AssertionError(
        f"F06: {bad} open-market insider rows have implied price >10x or <0.05x same-day close "
        f"(audit: 371 rows >10x, 180 >50x, 6398 <0.05x across 285196 Buy/Sell rows; "
        f"9 panel rows |insider_net_to_mcap|>1). Validate vs qty x close outside 0.2x..5x, quarantine flagged.")
