"""F21: served corporate_action known_at is ALWAYS the ex-date fallback (C3_check_3
decision); tier-1 matcher is informational candidate_* only; bse_insider fully parsed."""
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
        assert n_ca >= 35000, f"F21: corporate_action_known_at has only {n_ca} rows (blanked output must fail; every held action = 35,654)"
        cols = {r[0] for r in snap.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name='corporate_action_known_at'").fetchall()}
        # C3_check_3 contract: served known_at_utc = ex_date 00:00 IST for EVERY action
        # (source ex_date_fallback, never after ex-date); announcement matcher informational
        # in candidate_* only ('unverified candidate, not for backtests'). Measured on
        # truth_2026-12-08: 35,654 served fallback rows; 2,682 tier-1 candidates.
        if "known_at_source" not in cols:
            raise AssertionError(
                f"F21/C3: corporate_action_known_at lacks known_at_source/candidate_* {sorted(cols)}; "
                f"served known_at must be the ex-date fallback for every action, with the "
                f"announcement matcher demoted to informational candidate columns.")
        bad_source, null_known = snap.execute("""
            SELECT count(*) FILTER (WHERE known_at_source IS NULL OR trim(known_at_source)=''
                                    OR known_at_source <> 'ex_date_fallback'),
                   count(*) FILTER (WHERE known_at_utc IS NULL)
            FROM corporate_action_known_at""").fetchone()
        assert bad_source == 0, \
            f"F21/C3: {bad_source} rows have known_at_source other than ex_date_fallback (announcement-derived served values must fail; blanked source must fail)"
        assert null_known == 0, f"F21/C3: {null_known} rows have NULL known_at_utc (fallback must fill every action)"
        not_exact = snap.execute("""
            SELECT count(*) FROM corporate_action_known_at
            WHERE known_at_utc <> CAST(ex_date AS TIMESTAMP) - INTERVAL 5 HOUR 30 MINUTE""").fetchone()[0]
        assert not_exact == 0, \
            f"F21/C3: {not_exact} rows have served known_at_utc != ex_date 00:00 IST (announcement-derived served leakage must fail)"
        assert {"candidate_announcement_id", "candidate_known_at_utc", "candidate_match_tier",
                "candidate_matched_text", "candidate_matched_text_hash"} <= cols, \
            f"F21/C3: corporate_action_known_at lacks candidate_* columns: {sorted(cols)}"
        n_cand, bad_tier = snap.execute("""
            SELECT count(*) FILTER (WHERE candidate_match_tier = 'tier1'),
                   count(*) FILTER (WHERE candidate_match_tier IS NOT NULL AND trim(CAST(candidate_match_tier AS VARCHAR)) <> ''
                                    AND candidate_match_tier <> 'tier1')
            FROM corporate_action_known_at""").fetchone()
        assert bad_tier == 0, f"F21/C3: {bad_tier} rows have an unknown candidate_match_tier"
        assert n_cand >= 2000, \
            f"F21/C3: only {n_cand} tier-1 candidates (measured 2,682; blanked candidate matcher must fail)"
        cand_no_hash = snap.execute("""
            SELECT count(*) FROM corporate_action_known_at
            WHERE candidate_match_tier = 'tier1'
              AND (candidate_matched_text_hash IS NULL OR trim(CAST(candidate_matched_text_hash AS VARCHAR))=''
                   OR candidate_announcement_id IS NULL OR candidate_known_at_utc IS NULL)""").fetchone()[0]
        assert cand_no_hash == 0, f"F21/C3: {cand_no_hash} candidate rows lack announcement id/hash/known_at"
        n_bi, bi_parsed = snap.execute("""
            SELECT count(*), count(*) FILTER (WHERE known_at_utc IS NOT NULL) FROM bse_insider_known_at""").fetchone()
        assert n_bi >= 150000, f"F21: bse_insider_known_at has only {n_bi} rows (full parse required; held rows = 179,679)"
        assert bi_parsed >= 150000, f"F21: only {bi_parsed} bse_insider rows parsed from raw JSON dates (measured 179,679/179,679)"
        bse2, n_bse = snap.execute("""
            SELECT min(CAST(first_date AS VARCHAR)), count(*) FROM symbol_isin_history WHERE exchange='BSE'""").fetchone()
        assert n_bse >= 10000, f"F21: only {n_bse} BSE history rows"
        assert bse2 is not None and bse2 < '2024-07-01', f"F21: BSE symbol history still starts {bse2}"
        return
    broadcast_nonnull = snap.execute("SELECT count(*) FROM corporate_actions WHERE broadcast_date IS NOT NULL").fetchone()[0]
    raise AssertionError(
        f"F21: corporate_actions known_at_utc NULL={ca_null} (audit 35654/35654, broadcast_date non-NULL={broadcast_nonnull}; "
        f"served known_at must be the ex-date 00:00 IST fallback for all 35,654 actions with the announcement "
        f"matcher informational only), bse_insider NULL={bi_null} "
        f"(179679/179679 in the old snapshot, depository dates in raw JSON parse to 179,679/179,679), "
        f"symbol_isin_history(BSE) starts {bse_min} (audit: 2024-07-01 only).")
