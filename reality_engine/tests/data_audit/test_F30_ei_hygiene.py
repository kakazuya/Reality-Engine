"""F30: corrected EI copies non-empty/clean; policy dates parsed or explicitly rejected."""
from __future__ import annotations


def _tables(snap):
    return {r[0] for r in snap.execute("SELECT table_name FROM information_schema.tables").fetchall()}


def test_F30_ei_remaining_tables(snap, sqlite_ro):
    tabs = _tables(snap)
    need = {"bulk_block_deals_clean", "policy_events_clean", "security_master_clean",
            "index_membership_pit", "tg_order_schedule_clean", "policy_events_reject"}
    if need <= tabs:
        nbulk, synth = snap.execute("""
            SELECT count(*), count(*) FILTER (WHERE isin LIKE 'INE_AUTO%' OR isin IS NULL)
            FROM bulk_block_deals_clean""").fetchone()
        assert nbulk >= 200000, f"F30: bulk clean has only {nbulk} rows (blanked output must fail)"
        assert synth == 0, f"F30: {synth} synthetic/NULL ISINs remain in bulk clean"
        sm_bad = snap.execute("""
            SELECT count(*) FROM security_master_clean
            WHERE nse_listing_date_raw IS NOT NULL AND nse_listing_date_iso IS NULL""").fetchone()[0]
        assert sm_bad == 0, f"F30: {sm_bad} security_master listing dates still unparsed"
        nsm = snap.execute("SELECT count(*) FROM security_master_clean").fetchone()[0]
        assert nsm >= 8000, f"F30: security_master_clean has only {nsm} rows"
        npol, pol_iso, nrej = snap.execute("""
            SELECT (SELECT count(*) FROM policy_events_clean),
                   (SELECT count(*) FROM policy_events_clean WHERE effective_date_iso IS NOT NULL),
                   (SELECT count(*) FROM policy_events_reject)""").fetchone()
        assert npol >= 20000, f"F30: policy clean has only {npol} rows"
        assert pol_iso + nrej >= 8000, f"F30: policy dates parsed={pol_iso} + rejected={nrej} too low (non-blank raw ~8.5k)"
        ntg = snap.execute("SELECT count(*) FROM tg_order_schedule_clean WHERE isin IS NOT NULL").fetchone()[0]
        assert ntg >= 800, f"F30: tg clean has only {ntg} rows with ISIN"
        nim = snap.execute("""
            SELECT count(*) FROM index_membership_pit WHERE pit_guard = 'current_only_not_historical'""").fetchone()[0]
        assert nim >= 290, f"F30: index_membership_pit guarded rows={nim} (expected 300)"
        return
    ei = sqlite_ro("equity_intelligence.db")
    dpd = ei.execute("SELECT count(*) FROM daily_price_delivery WHERE isin LIKE 'INE_AUTO%'").fetchone()[0]
    bulk = ei.execute("SELECT count(*) FROM bulk_block_deals WHERE isin LIKE 'INE_AUTO%' OR isin IS NULL").fetchone()[0]
    tg = ei.execute("SELECT count(*) FROM tg_order_schedule WHERE isin IS NULL OR isin LIKE 'INE_AUTO%'").fetchone()[0]
    pol = ei.execute("""SELECT count(*) FROM policy_events WHERE effective_date IS NOT NULL
                        AND effective_date NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*'""").fetchone()[0]
    sm = ei.execute("SELECT count(*) FROM security_master WHERE nse_listing_date IS NOT NULL AND nse_listing_date NOT GLOB '[0-9][0-9][0-9][0-9]-*'").fetchone()[0]
    raise AssertionError(
        f"F30: no corrected copies. Old EI: daily_price_delivery synth={dpd} (46165), bulk={bulk} (2695), "
        f"tg={tg} (228), policy non-ISO={pol} (audit ~3570 strict-ISO; checker: 3570 stay NULL under ISO-only parse), "
        f"security_master non-ISO={sm} (2596). index_membership 300 rows current-only.")
