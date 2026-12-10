"""F10: one canonical PIT insider table; person+side dedup; prev_app_id/revision supersession."""
from __future__ import annotations


def _tables(snap):
    return {r[0] for r in snap.execute("SELECT table_name FROM information_schema.tables").fetchall()}


def test_F10_canonical_insider_dedup(snap):
    if "insider_trades_v2" in _tables(snap):
        cols = {r[0] for r in snap.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name='insider_trades_v2'").fetchall()}
        need = {"person_norm", "transaction_type", "known_at_utc", "is_superseded", "app_id", "prev_app_id"}
        assert need <= cols, f"F10: canonical insider lacks {sorted(need - cols)}"
        live, dups, blank_person, null_clean_live, n_sup = snap.execute("""
            SELECT (SELECT count(*) FROM insider_trades_v2 WHERE NOT is_superseded),
                   (SELECT count(*) FROM (SELECT isin, person_norm, transaction_type,
                            CAST(trade_from AS DATE) d, securities_value_clean v
                          FROM insider_trades_v2 WHERE NOT is_superseded AND securities_value_clean > 0
                          GROUP BY 1,2,3,4,5 HAVING count(*) > 1)),
                   (SELECT count(*) FROM insider_trades_v2 WHERE NOT is_superseded
                     AND (person_norm IS NULL OR trim(person_norm)='')),
                   (SELECT count(*) FROM insider_trades_v2 WHERE NOT is_superseded
                     AND securities_value > 0 AND securities_value_clean IS NULL),
                   (SELECT count(*) FROM insider_trades_v2 WHERE is_superseded)""").fetchone()
        assert live >= 200000, f"F10: only {live} live canonical rows (blanked output must fail)"
        # R5: blanked clean values must fail (dup query alone is vacuous on NULL cleans);
        # a build with no supersession at all (dedup/revision path dead) must also fail.
        assert null_clean_live == 0, f"F10/R5: {null_clean_live} live rows with raw value > 0 have NULL clean value (blanked output must fail)"
        assert n_sup >= 100, f"F10/R5: only {n_sup} superseded rows (dedup/revision path appears dead; slice alone had 465)"
        assert dups == 0, f"F10: {dups} live person+side+date+value dup groups remain"
        assert blank_person == 0, f"F10: {blank_person} live rows lack normalized person"
        # C3_check_5: BSE-feed rows must carry real trade dates. The builder once ran
        # DuckDB-style CASTs in SQLite, where CAST('2019-01-31' AS DATE) = integer 2019,
        # which pd.to_datetime turned into 1970 for all 150,006 BSE rows.
        if "source_feed" in cols:
            bse_n, bse_1970, bse_ge2019 = snap.execute("""
                SELECT count(*) FILTER (WHERE source_feed='insider_trades_v2_bse'),
                       count(*) FILTER (WHERE source_feed='insider_trades_v2_bse'
                                        AND EXTRACT(YEAR FROM trade_from) = 1970),
                       count(*) FILTER (WHERE source_feed='insider_trades_v2_bse'
                                        AND EXTRACT(YEAR FROM trade_from) >= 2019)
                FROM insider_trades_v2""").fetchone()
            if bse_n > 0:
                assert bse_1970 == 0, f"F10/C3_check_5: {bse_1970} BSE-feed rows have trade_from in 1970 (SQLite CAST defect)"
                assert bse_ge2019 >= 100000, f"F10/C3_check_5: only {bse_ge2019} BSE-feed rows have trade_from >= 2019 (of {bse_n})"
                # audit_02 HIGH (truth_2026-12-10): BSE rows carried NULL
                # known_at_utc (bse_insider_known_at never carried into v2) and
                # upper-case BUY/SELL sides, so load_insider dropped BSE whole
                # and BSE BUY value_signed_clean was negative. Scoped to the
                # buy/sell sides: PLEDGE/REVOKE/OTHER BSE sides legitimately
                # remain (they are not Buy/Sell trades).
                if {"value_signed_clean", "securities_value_clean"} <= cols:
                    bse_null_known, bse_side_unnorm, bse_buy_bad, bse_buysell_n = snap.execute("""
                        SELECT count(*) FILTER (WHERE known_at_utc IS NULL),
                               count(*) FILTER (WHERE upper(transaction_type) IN ('BUY','SELL')
                                                AND transaction_type NOT IN ('Buy','Sell')),
                               count(*) FILTER (WHERE transaction_type = 'Buy'
                                                AND securities_value_clean > 0
                                                AND (value_signed_clean IS NULL OR value_signed_clean <= 0)),
                               count(*) FILTER (WHERE upper(transaction_type) IN ('BUY','SELL'))
                        FROM insider_trades_v2 WHERE source_feed='insider_trades_v2_bse'""").fetchone()
                    assert bse_null_known == 0, f"F10/audit_02: {bse_null_known} BSE-feed rows have NULL known_at_utc (bse_insider_known_at not carried into insider_trades_v2)"
                    assert bse_side_unnorm == 0, f"F10/audit_02: {bse_side_unnorm} BSE buy/sell rows have transaction_type outside ('Buy','Sell') (upper-case BUY/SELL not normalised)"
                    assert bse_buysell_n >= 10000, f"F10/audit_02: only {bse_buysell_n} BSE buy/sell rows (of {bse_n}); side assert would be vacuous"
                    assert bse_buy_bad == 0, f"F10/audit_02: {bse_buy_bad} BSE Buy rows with securities_value_clean > 0 have non-positive value_signed_clean"
        return
    refiled = snap.execute("""
        WITH x AS (
          SELECT symbol, upper(trim(regexp_replace(coalesce(acquirer_name,''), '\\s+', ' ', 'g'))) person,
                 transaction_type, securities_value val, TRY_CAST(intimation_date AS DATE) intim, acquisition_mode,
                 count(*) n_rows, count(DISTINCT known_at_utc) n_ts
          FROM nse_insider WHERE known_at_utc IS NOT NULL AND securities_value > 0
            AND transaction_type IN ('Buy','Sell') GROUP BY 1,2,3,4,5,6)
        SELECT count(*) FILTER (WHERE n_ts > 1), coalesce(sum(n_rows-1) FILTER (WHERE n_ts > 1),0) FROM x""").fetchone()
    raise AssertionError(
        f"F10: no canonical PIT insider table. Old feed: {refiled[0]} re-filed groups / {refiled[1]} excess rows "
        f"(audit: 2362 groups, 2709 excess; build_ownership without person/side dropped 7188 valid rows, 148 flips). "
        f"Expected normalized person, cross-feed dedup, prev_app_id/revision supersession by numeric app_id.")
