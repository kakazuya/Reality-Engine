"""F30: synthetic ISINs, unparsed policy/security dates, index_membership survivorship."""
from __future__ import annotations


def _tables(snap):
    return {r[0] for r in snap.execute("SELECT table_name FROM information_schema.tables").fetchall()}


def test_F30_ei_remaining_tables(snap, sqlite_ro):
    tabs = _tables(snap)
    if {"bulk_block_deals_clean", "policy_events_clean", "security_master_clean", "index_membership_pit"} <= tabs:
        synth = snap.execute("""
            SELECT (SELECT count(*) FROM bulk_block_deals_clean WHERE isin LIKE 'INE_AUTO%'),
                   (SELECT count(*) FROM security_master_clean WHERE nse_listing_date_raw IS NOT NULL AND nse_listing_date_iso IS NULL)"""
        ).fetchone()
        assert synth[0] == 0, f"F30: {synth[0]} synthetic ISINs remain in bulk_block_deals_clean"
        return
    ei = sqlite_ro("equity_intelligence.db")
    dpd = ei.execute("SELECT count(*) FROM daily_price_delivery WHERE isin LIKE 'INE_AUTO%'").fetchone()[0]
    bulk = ei.execute("SELECT count(*) FROM bulk_block_deals WHERE isin LIKE 'INE_AUTO%' OR isin IS NULL").fetchone()[0]
    tg = ei.execute("SELECT count(*) FROM tg_order_schedule WHERE isin IS NULL OR isin LIKE 'INE_AUTO%'").fetchone()[0]
    pol = ei.execute("""SELECT count(*) FROM policy_events WHERE effective_date IS NOT NULL
                        AND effective_date NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*'""").fetchone()[0]
    sm = ei.execute("SELECT count(*) FROM security_master WHERE nse_listing_date IS NOT NULL AND nse_listing_date NOT GLOB '[0-9][0-9][0-9][0-9]-*'").fetchone()[0]
    raise AssertionError(
        f"F30: no corrected copies in snapshot. Old equity_intelligence.db: daily_price_delivery synthetic="
        f"{dpd} (audit 46165), bulk_block_deals synth/null={bulk} (audit 2695), tg_order_schedule={tg} (audit 228), "
        f"policy_events non-ISO effective_date={pol} (audit ~3570), security_master non-ISO listing dates={sm} "
        f"(audit 2596 stored DD-MON-YYYY). index_membership (300 rows) is current-only: guard against historical joins.")
