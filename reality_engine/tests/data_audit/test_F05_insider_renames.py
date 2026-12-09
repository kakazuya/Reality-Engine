"""F05: nse_insider.symbol overwritten on renames; window join drops 7,596 Buy/Sell rows."""
from __future__ import annotations


def _tables(snap):
    return {r[0] for r in snap.execute("SELECT table_name FROM information_schema.tables").fetchall()}


def test_F05_insider_rename_resolution(snap):
    if "insider_trades_v2" in _tables(snap):
        cols = {r[0] for r in snap.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name='insider_trades_v2'").fetchall()}
        assert {"isin", "entity_id", "known_at_utc"} <= cols, f"F05: canonical insider lacks {cols}"
        unresolved = snap.execute("""
            SELECT count(*) FROM insider_trades_v2
            WHERE known_at_utc IS NOT NULL AND (isin IS NULL OR trim(isin)='')""").fetchone()[0]
        assert unresolved == 0, f"F05: {unresolved} canonical insider rows still unresolved to an ISIN"
        return
    # Old data: replicate load_insider's windowed join drops (audit_02 method).
    dropped = snap.execute("""
        WITH w AS (
          SELECT symbol, isin, min(f) f, max(l) l FROM (
            SELECT symbol, isin, TRY_CAST(first_date AS DATE) f, TRY_CAST(last_date AS DATE) l FROM nse_symbol_isin
            UNION ALL SELECT symbol, isin, TRY_CAST(first_date AS DATE), TRY_CAST(last_date AS DATE)
                      FROM symbol_isin_history WHERE exchange='NSE') GROUP BY 1,2),
        ins AS (
          SELECT symbol, CAST(known_at_utc + INTERVAL 330 MINUTE AS DATE) day FROM nse_insider
          WHERE known_at_utc IS NOT NULL AND securities_value > 0 AND transaction_type IN ('Buy','Sell')
            AND TRY_CAST(intimation_date AS DATE) >= DATE '2018-10-01')
        SELECT count(*) FROM ins i WHERE NOT EXISTS
          (SELECT 1 FROM w WHERE w.symbol=i.symbol AND i.day BETWEEN w.f AND w.l)""").fetchone()[0]
    total = snap.execute("""
        SELECT count(*) FROM nse_insider WHERE known_at_utc IS NOT NULL AND securities_value > 0
          AND transaction_type IN ('Buy','Sell') AND TRY_CAST(intimation_date AS DATE) >= DATE '2018-10-01'""").fetchone()[0]
    raise AssertionError(
        f"F05: no canonical insider table; windowed symbol join drops {dropped} of {total} Buy/Sell rows "
        f"(audit: 7596 of 167274; renamed symbols LTM, 360ONE, LTF, SAMMAANCAP, UNOMINDA, CCAVENUE, EMBDL). "
        f"Resolve by issuer/ISIN; window only the reused symbols.")
