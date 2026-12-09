"""F21: corporate_action_known_at derived from announcement feeds (or labelled ex-date
fallback); bse_insider known_at fully parsed; BSE symbol history back to 2010 (R6)."""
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
        assert n_ca >= 20000, f"F21: corporate_action_known_at has only {n_ca} rows (blanked output must fail; in-scope actions = 22,967)"
        cols = {r[0] for r in snap.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name='corporate_action_known_at'").fetchall()}
        # R6+B1-B3+C3 contract: tier-1 ONLY (tier 2 removed, C3_check_2): stated record/ex
        # date within +-5d of ex_date in an outcome/declaration announcement; every held
        # date format parsed; IEPF/draft-LoO/pre-decision excluded before tiering; when in
        # doubt fall back to ex_date. Measured on truth_2026-12-08 + fetched feeds:
        # bse_announcement 2,495 (10.9%), nse_announcement 187 (0.8%), ex_date_fallback
        # 20,285 (88.3%) of 22,967 in-scope actions; broadcast_date is 100% NULL.
        # Full-population hunt (all 2,682 tier-1 matches): 0 excluded-family/pre-decision/
        # unparseable/wrong-cycle-only matches; 409 multi-date matches eyeball-clean
        # (book-closure ends/payment/AGM dates beside a +1/+2d record date).
        if "known_at_source" not in cols:
            raise AssertionError(
                f"F21/R6: corporate_action_known_at lacks known_at_source/matched_announcement_id {sorted(cols)}; "
                f"known_at must be derived by joining announcements (broadcast_date is 100% NULL in held data), "
                f"with ex_date_fallback only where no announcement matches in [ex-120d, ex].")
        assert "matched_announcement_id" in cols, f"F21/R6: corporate_action_known_at lacks matched_announcement_id: {sorted(cols)}"
        assert "known_at_parse" in cols, f"F21: corporate_action_known_at lacks known_at_parse flag: {sorted(cols)}"
        bad_source, null_known = snap.execute("""
            SELECT count(*) FILTER (WHERE known_at_source IS NULL OR trim(known_at_source)=''
                                    OR known_at_source NOT IN ('bse_announcement','nse_announcement','ex_date_fallback')),
                   count(*) FILTER (WHERE known_at_utc IS NULL)
            FROM corporate_action_known_at""").fetchone()
        assert bad_source == 0, \
            f"F21/R6: {bad_source} rows have a NULL/unknown known_at_source (allowed: bse_announcement, nse_announcement, ex_date_fallback; blanked source must fail)"
        assert null_known == 0, f"F21/R6: {null_known} rows have NULL known_at_utc (fallback must fill every unmatched row)"
        n_bse_src, n_nse_src, n_fb = snap.execute("""
            SELECT count(*) FILTER (WHERE known_at_source='bse_announcement'),
                   count(*) FILTER (WHERE known_at_source='nse_announcement'),
                   count(*) FILTER (WHERE known_at_source='ex_date_fallback')
            FROM corporate_action_known_at""").fetchone()
        assert n_bse_src >= 2000, f"F21/R6: only {n_bse_src} bse_announcement matches (measured 2,495 tier-1-only; announcement join must actually run)"
        assert n_nse_src >= 100, f"F21/R6: only {n_nse_src} nse_announcement matches (measured 187; NSE feed must be joined too)"
        assert n_bse_src + n_nse_src >= 2500, \
            f"F21/C3: only {n_bse_src + n_nse_src} announcement-sourced rows (measured 2,682 tier-1-only; blanked/all-fallback output must fail)"
        assert n_fb >= 15000, f"F21/R6: only {n_fb} ex_date_fallback rows (measured 20,285; conservative fallback must absorb ambiguous/wrong-cycle/pre-decision candidates, never dropped)"
        mismatch = snap.execute("""
            SELECT count(*) FROM corporate_action_known_at
            WHERE (known_at_source IN ('bse_announcement','nse_announcement')
                   AND (matched_announcement_id IS NULL OR trim(CAST(matched_announcement_id AS VARCHAR))=''))
               OR (known_at_source='ex_date_fallback' AND matched_announcement_id IS NOT NULL)""").fetchone()[0]
        assert mismatch == 0, f"F21/R6: {mismatch} rows have matched_announcement_id inconsistent with known_at_source"
        # B3: matched rows carry the full-text hash and a <=600-char centred window.
        if "matched_text_hash" in cols and "matched_text" in cols:
            bad_hash = snap.execute("""
                SELECT count(*) FROM corporate_action_known_at
                WHERE known_at_source IN ('bse_announcement','nse_announcement')
                  AND (matched_text_hash IS NULL OR trim(CAST(matched_text_hash AS VARCHAR))=''
                       OR matched_text IS NULL OR length(CAST(matched_text AS VARCHAR)) > 600)""").fetchone()[0]
            assert bad_hash == 0, f"F21/B3: {bad_hash} matched rows lack matched_text_hash or exceed the 600-char window"
        # Never later than the ex-date (UTC bound: known < ex_date + 1 day) and never earlier
        # than the 120-day window (known >= ex_date - 121 days, UTC slack for IST conversion).
        outside = snap.execute("""
            SELECT count(*) FROM corporate_action_known_at
            WHERE known_at_utc >= CAST(ex_date AS TIMESTAMP) + INTERVAL 1 DAY
               OR known_at_utc < CAST(ex_date AS TIMESTAMP) - INTERVAL 121 DAY""").fetchone()[0]
        assert outside == 0, f"F21/R6: {outside} rows have known_at_utc outside [ex_date-120d, ex_date] (IST window)"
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
        f"F21: corporate_actions known_at_utc NULL={ca_null} (audit 35654/35654, broadcast_date non-NULL={broadcast_nonnull} "
        f"so derivation must join announcement feeds with a labelled ex-date fallback), bse_insider NULL={bi_null} "
        f"(179679/179679 in the old snapshot, depository dates in raw JSON parse to 179,679/179,679), "
        f"symbol_isin_history(BSE) starts {bse_min} (audit: 2024-07-01 only).")
