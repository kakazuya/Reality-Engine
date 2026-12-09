"""F05: renamed symbols resolve by issuer; canonical insider has no unresolved live rows."""
from __future__ import annotations


def _tables(snap):
    return {r[0] for r in snap.execute("SELECT table_name FROM information_schema.tables").fetchall()}


def test_F05_insider_rename_resolution(snap):
    if "insider_trades_v2" in _tables(snap):
        n, unresolved, live = snap.execute("""
            SELECT count(*),
                   count(*) FILTER (WHERE isin IS NULL OR trim(isin)=''),
                   count(*) FILTER (WHERE NOT is_superseded)
            FROM insider_trades_v2 WHERE known_at_utc IS NOT NULL""").fetchone()
        assert live >= 200000, f"F05: only {live} live canonical rows (blanked output must fail)"
        assert unresolved == 0, f"F05: {unresolved} canonical rows still unresolved to an ISIN (no exemption)"
        # R3: unresolved rows live in insider_unresolved (reason per row), <= 0.1% of rows.
        assert "insider_unresolved" in _tables(snap), \
            "F05/R3: no insider_unresolved table — unresolved rows must move there, not stay NULL in canonical"
        n_unres, n_noreason = snap.execute("""
            SELECT count(*), count(*) FILTER (WHERE unresolved_reason IS NULL OR trim(unresolved_reason)='')
            FROM insider_unresolved""").fetchone()
        assert n_noreason == 0, f"F05/R3: {n_noreason} insider_unresolved rows lack a reason"
        assert n_unres <= 0.001 * max(1, n + n_unres), \
            f"F05/R3: insider_unresolved rows {n_unres} exceed 0.1% of {n + n_unres} canonical+unresolved rows"
        out_win = snap.execute("""
            SELECT count(*) FROM insider_trades_v2 WHERE resolve_rule = 'reused_nearest'""").fetchone()[0]
        assert out_win == 0, f"F05: {out_win} rows carry the removed reused_nearest guess (D6)"
        return
    dropped = snap.execute("""
        WITH w AS (
          SELECT symbol, isin, min(f) f, max(l) l FROM (
            SELECT symbol, isin, TRY_CAST(first_date AS DATE) f, TRY_CAST(last_date AS DATE) l FROM nse_symbol_isin
            UNION ALL SELECT symbol, isin, TRY_CAST(first_date AS DATE), TRY_CAST(last_date AS DATE)
                      FROM symbol_isin_history WHERE exchange='NSE') GROUP BY 1,2),
        ins AS (
          SELECT symbol, CAST(known_at_utc + INTERVAL 330 MINUTE AS DATE) AS trade_day FROM nse_insider
          WHERE known_at_utc IS NOT NULL AND securities_value > 0 AND transaction_type IN ('Buy','Sell')
            AND TRY_CAST(intimation_date AS DATE) >= DATE '2018-10-01')
        SELECT count(*) FROM ins i WHERE NOT EXISTS
          (SELECT 1 FROM w WHERE w.symbol=i.symbol AND i.trade_day BETWEEN w.f AND w.l)""").fetchone()[0]
    total = snap.execute("""
        SELECT count(*) FROM nse_insider WHERE known_at_utc IS NOT NULL AND securities_value > 0
          AND transaction_type IN ('Buy','Sell') AND TRY_CAST(intimation_date AS DATE) >= DATE '2018-10-01'""").fetchone()[0]
    raise AssertionError(
        f"F05: no canonical insider table; windowed join drops {dropped} of {total} Buy/Sell rows "
        f"(checker recomputation: 7609 dropped; audit: 7596 of 167274; LTM/360ONE/LTF/SAMMAANCAP/UNOMINDA/CCAVENUE/EMBDL). "
        f"Resolve by issuer/ISIN; window only reused symbols; outside-window reused rows stay unresolved.")
