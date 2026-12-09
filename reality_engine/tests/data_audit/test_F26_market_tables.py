"""F26: legacy mkt_bse_eq_daily NULL ISINs, non-ISO index dates, SME header rows, BSE delivery."""
from __future__ import annotations


def _tables(snap):
    return {r[0] for r in snap.execute("SELECT table_name FROM information_schema.tables").fetchall()}


def test_F26_equity_market_tables(snap, sqlite_ro):
    tabs = _tables(snap)
    if {"mkt_nse_index_daily_clean", "mkt_bse_eq_daily_isin_fix", "mkt_bse_delivery_daily_fix"} <= tabs:
        bad_dates = snap.execute("""
            SELECT count(*) FROM mkt_nse_index_daily_clean WHERE date_iso IS NULL""").fetchone()[0]
        assert bad_dates == 0, f"F26: {bad_dates} clean index rows still lack ISO date"
        return
    ei = sqlite_ro("equity_intelligence.db")
    legacy_null = ei.execute("SELECT count(*) FROM mkt_bse_eq_daily WHERE file_format='legacy' AND isin IS NULL").fetchone()[0]
    noniso = ei.execute("SELECT count(*) FROM mkt_nse_index_daily WHERE date LIKE '%/%'").fetchone()[0]
    sme_hdr = ei.execute("SELECT count(*) FROM mkt_nse_sme_daily WHERE (symbol IS NULL OR trim(symbol)='') AND open IS NULL").fetchone()[0]
    bad_deliv = ei.execute("SELECT count(*) FROM mkt_bse_delivery_daily WHERE delivery_pct > 100").fetchone()[0]
    raise AssertionError(
        f"F26: no corrected copies in snapshot. Old equity_intelligence.db: legacy mkt_bse_eq_daily NULL ISIN="
        f"{legacy_null} (audit 11509181), mkt_nse_index_daily DD/MM/YYYY={noniso} (audit 2823), blank-symbol SME "
        f"header rows={sme_hdr} (audit 22), BSE delivery_pct>100={bad_deliv} (audit 208). "
        f"Expected small corrected copies / keyed fix tables in the silo output.")
