"""F17: results_filings identity/label defects.

Audit (audit_06/audit_08): 404 same_issuer=0 (363 different-company mappings),
188 trading_isin NULL, 98 ISINs absent from isin_entity; 325 known_at_utc NULL
(319 in 2026); audited splits Un-Audited 81,083 vs Unaudited 1,234; consolidated
splits Non-Consolidated 44,773 vs Standalone 20,841; taxonomy 'IF' 9 rows and
INTEGRATED 35,332 not distinguishing banking/NBFC (financials missed);
reporting_quarter 'Fifth quarter' 3, 'Q3' 1; 1,990 NULL period_start.

Clean state (silo B columns): audited_norm / consolidated_norm /
reporting_quarter_norm single canonical value per meaning; trading_isin_clean
resolves every filing via symbol windows so same_issuer_clean=0 on zero rows;
known_at_utc backfilled from the XBRL filename timestamp where all source
timestamps are NULL (<=5 residual NULLs allowed for digit-less filenames).
"""
from __future__ import annotations


def test_F17_filings_identity_and_labels(snap):
    cols = {r[0] for r in snap.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name='results_filings'").fetchall()}
    nullk, same0, nullisin = snap.execute("""
        SELECT count(*) FILTER (WHERE known_at_utc IS NULL),
               count(*) FILTER (WHERE same_issuer = 0),
               count(*) FILTER (WHERE trading_isin IS NULL)
        FROM results_filings""").fetchone()
    need = {"audited_norm", "consolidated_norm", "reporting_quarter_norm", "trading_isin_clean", "same_issuer_clean"}
    if not need <= cols:
        raise AssertionError(
            f"F17: results_filings lacks silo columns {sorted(need - cols)}. Raw defects: "
            f"same_issuer=0 rows={same0} (audit 404), known_at_utc NULL={nullk} (audit 325), "
            f"trading_isin NULL={nullisin} (audit 188); audited label split Un-Audited/Unaudited, "
            f"consolidated split Non-Consolidated/Standalone, 'Fifth quarter'/'Q3' reporting quarters.")
    bad_same = snap.execute("SELECT count(*) FROM results_filings WHERE same_issuer_clean = 0").fetchone()[0]
    assert bad_same == 0, f"F17: {bad_same} filings still map to a different issuer after clean resolution (audit 404)"
    nullk2 = snap.execute("SELECT count(*) FROM results_filings WHERE known_at_utc IS NULL").fetchone()[0]
    assert nullk2 <= 5, f"F17: {nullk2} filings still have NULL known_at_utc after filename backfill (audit 325)"
    frag = snap.execute("""
        SELECT (SELECT count(DISTINCT audited_norm) FROM results_filings
                 WHERE audited IN ('Un-Audited','Unaudited')) AS aud_variants,
               (SELECT count(DISTINCT consolidated_norm) FROM results_filings
                 WHERE consolidated IN ('Non-Consolidated','Standalone')) AS con_variants,
               (SELECT count(*) FROM results_filings WHERE reporting_quarter_norm IN ('Fifth quarter','Q3'))
    """).fetchone()
    assert frag[0] == 1, f"F17: unaudited filings still split into {frag[0]} audited_norm values"
    assert frag[1] == 1, f"F17: standalone filings still split into {frag[1]} consolidated_norm values"
    assert frag[2] == 0, f"F17: {frag[2]} rows keep Fifth quarter/Q3 reporting_quarter_norm"
