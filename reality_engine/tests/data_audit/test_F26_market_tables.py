"""F26: corrected copies non-empty and clean; fix tables carry the legacy-row keys."""
from __future__ import annotations


def _tables(snap):
    return {r[0] for r in snap.execute("SELECT table_name FROM information_schema.tables").fetchall()}


def test_F26_equity_market_tables(snap, sqlite_ro):
    tabs = _tables(snap)
    need = {"mkt_nse_index_daily_clean", "mkt_nse_sme_daily_clean", "mkt_bse_eq_daily_isin_fix", "mkt_bse_delivery_daily_fix"}
    if need <= tabs:
        nidx, bad_dates = snap.execute("""
            SELECT count(*), count(*) FILTER (WHERE date_iso IS NULL) FROM mkt_nse_index_daily_clean""").fetchone()
        nsme = snap.execute("SELECT count(*) FROM mkt_nse_sme_daily_clean").fetchone()[0]
        hdr = snap.execute("""
            SELECT count(*) FROM mkt_nse_sme_daily_clean WHERE symbol IS NULL OR trim(symbol)=''""").fetchone()[0]
        neq = snap.execute("SELECT count(*) FROM mkt_bse_eq_daily_isin_fix WHERE isin IS NOT NULL").fetchone()[0]
        ndv = snap.execute("SELECT count(*) FROM mkt_bse_delivery_daily_fix").fetchone()[0]
        assert nidx >= 250000, f"F26: index clean has only {nidx} rows (blanked output must fail)"
        assert bad_dates == 0, f"F26: {bad_dates} index rows still lack ISO date"
        assert nsme >= 250000, f"F26: SME clean has only {nsme} rows"
        assert hdr == 0, f"F26: {hdr} SME header rows remain in clean"
        assert neq >= 10000, f"F26: eq ISIN fix has only {neq} codes"
        assert ndv >= 400, f"F26: delivery fix has only {ndv} rows (audit union ~434)"
        return
    ei = sqlite_ro("equity_intelligence.db")
    legacy_null = ei.execute("SELECT count(*) FROM mkt_bse_eq_daily WHERE file_format='legacy' AND isin IS NULL").fetchone()[0]
    noniso = ei.execute("SELECT count(*) FROM mkt_nse_index_daily WHERE date LIKE '%/%'").fetchone()[0]
    sme_hdr = ei.execute("SELECT count(*) FROM mkt_nse_sme_daily WHERE (symbol IS NULL OR trim(symbol)='') AND open IS NULL").fetchone()[0]
    bad_deliv = ei.execute("SELECT count(*) FROM mkt_bse_delivery_daily WHERE delivery_pct > 100").fetchone()[0]
    raise AssertionError(
        f"F26: no corrected copies. Old EI: legacy NULL ISIN={legacy_null} (audit 11509181), non-ISO index dates="
        f"{noniso} (2823), SME header rows={sme_hdr} (22), delivery>100={bad_deliv} (208 of ~434 union).")
