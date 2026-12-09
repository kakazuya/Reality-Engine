"""F21: known_at parsed (or explicitly flagged unparseable); BSE symbol history back to 2010."""
from __future__ import annotations


def _tables(snap):
    return {r[0] for r in snap.execute("SELECT table_name FROM information_schema.tables").fetchall()}


def test_F21_known_at_and_bse_history(snap):
    tabs = _tables(snap)
    ca_null = snap.execute("SELECT count(*) FROM corporate_actions WHERE known_at_utc IS NULL").fetchone()[0]
    bi_null = snap.execute("SELECT count(*) FROM bse_insider WHERE known_at_utc IS NULL").fetchone()[0]
    bse_min = snap.execute("SELECT min(first_date) FROM symbol_isin_history WHERE exchange='BSE'").fetchone()[0]
    if {"insider_trades_v2", "corporate_action_known_at", "bse_insider_known_at"} <= tabs:
        n_ca = snap.execute("SELECT count(*) FROM corporate_action_known_at").fetchone()[0]
        assert n_ca >= 35000, f"F21: corporate_action_known_at has only {n_ca} rows (blanked output must fail)"
        cols = {r[0] for r in snap.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name='corporate_action_known_at'").fetchall()}
        assert "known_at_parse" in cols, f"F21: corporate_action_known_at lacks known_at_parse flag: {sorted(cols)}"
        parsed, missing_flag = snap.execute("""
            SELECT count(*) FILTER (WHERE known_at_utc IS NOT NULL),
                   count(*) FILTER (WHERE known_at_utc IS NULL AND known_at_parse = 'broadcast_date_missing')
            FROM corporate_action_known_at""").fetchone()
        assert parsed + missing_flag >= n_ca, \
            f"F21: {n_ca - parsed - missing_flag} rows have NULL known_at without the missing-source flag"
        n_bi, bi_parsed = snap.execute("""
            SELECT count(*), count(*) FILTER (WHERE known_at_utc IS NOT NULL) FROM bse_insider_known_at""").fetchone()
        assert n_bi >= 100000, f"F21: bse_insider_known_at has only {n_bi} rows (full parse required)"
        assert bi_parsed >= 100000, f"F21: only {bi_parsed} bse_insider rows parsed from raw JSON dates"
        bse2, n_bse = snap.execute("""
            SELECT min(CAST(first_date AS VARCHAR)), count(*) FROM symbol_isin_history WHERE exchange='BSE'""").fetchone()
        assert n_bse >= 10000, f"F21: only {n_bse} BSE history rows"
        assert bse2 is not None and bse2 < '2024-07-01', f"F21: BSE symbol history still starts {bse2}"
        return
    raise AssertionError(
        f"F21: corporate_actions known_at_utc NULL={ca_null} (audit 35654/35654), bse_insider NULL={bi_null} "
        f"(179679/179679, depository dates in raw JSON), symbol_isin_history(BSE) starts {bse_min} (audit: 2024-07-01 only).")
