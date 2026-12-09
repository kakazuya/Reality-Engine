"""F10: four dedup defects across old + XBRL insider feeds; build_ownership drops person/side."""
from __future__ import annotations


def _tables(snap):
    return {r[0] for r in snap.execute("SELECT table_name FROM information_schema.tables").fetchall()}


def test_F10_canonical_insider_dedup(snap):
    if "insider_trades_v2" in _tables(snap):
        cols = {r[0] for r in snap.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name='insider_trades_v2'").fetchall()}
        need = {"person_norm", "transaction_type", "known_at_utc", "is_superseded"}
        assert need <= cols, f"F10: canonical insider lacks {sorted(need - cols)}"
        dups = snap.execute("""
            SELECT count(*) FROM (SELECT isin, person_norm, transaction_type,
                    CAST(known_at_utc AS DATE) d, securities_value_clean v
                  FROM insider_trades_v2 WHERE NOT is_superseded AND securities_value_clean > 0
                  GROUP BY 1,2,3,4,5 HAVING count(*) > 1)""").fetchone()[0]
        assert dups == 0, f"F10: {dups} exact person+side+date+value dup groups remain live"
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
        f"(audit: 2362 groups, 2709 excess; 9015 multi-person groups collapsed by build_ownership dedup without "
        f"person/side, 7188 valid rows dropped, 148 sign flips). Expected one table: normalized person, "
        f"cross-feed dedup on person+side+date+value, revisions superseded by prev_app_id.")
