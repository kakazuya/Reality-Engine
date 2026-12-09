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
