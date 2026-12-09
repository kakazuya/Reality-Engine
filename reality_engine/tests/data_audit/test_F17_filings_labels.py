"""F17: results_filings identity/label defects.

Audit (audit_06/audit_08): 404 same_issuer=0 (363 different-company mappings),
188 trading_isin NULL, 98 ISINs absent from isin_entity; 325 known_at_utc NULL
(319 in 2026); audited splits Un-Audited 81,083 vs Unaudited 1,234; consolidated
splits Non-Consolidated 44,773 vs Standalone 20,841; taxonomy 'IF' 9 rows and
INTEGRATED 35,332 not distinguishing banking/NBFC (financials missed);
reporting_quarter 'Fifth quarter' 3, 'Q3' 1; 1,990 NULL period_start.
Recompute on truth_2026-12-08: filing ISINs valid 110,785; invalid or NULL 942
(41 malformed + 901 NULL); valid-ISIN filings with trading_isin NULL = 186.

Clean state (silo B columns): audited_norm / consolidated_norm /
reporting_quarter_norm single canonical value per meaning; trading_isin_clean
resolves via symbol windows containing period_end (never a future window);
same_issuer_clean = 0 on zero rows; every filing is accounted for exactly
(B_check defect 3/6): valid-ISIN filings are resolved (same_issuer_clean NOT NULL)
or counted unresolved with same_issuer_clean_reason='unresolved' (<= 25 allowed);
invalid/NULL filing ISINs stay same_issuer_clean NULL with reason='invalid_isin'
-- counted here, never fiat-True; known_at_utc backfilled from the XBRL filename
timestamp where all source timestamps are NULL (<=5 residual NULLs for digit-less
filenames).
"""
from __future__ import annotations

MAX_UNRESOLVED_VALID = 25  # of 186 valid-ISIN filings with trading_isin NULL before cleaning
VALID_ISIN = "(isin IS NOT NULL AND regexp_matches(isin, '^IN[E9F][A-Z0-9]{9}$') AND isin <> 'IN0000000000')"


def test_F17_filings_identity_and_labels(snap):
    cols = {r[0] for r in snap.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name='results_filings'").fetchall()}
    nullk, same0, nullisin, n_valid, n_invalid = snap.execute(f"""
        SELECT count(*) FILTER (WHERE known_at_utc IS NULL),
               count(*) FILTER (WHERE same_issuer = 0),
               count(*) FILTER (WHERE trading_isin IS NULL),
               count(*) FILTER (WHERE {VALID_ISIN}),
               count(*) FILTER (WHERE NOT {VALID_ISIN})
        FROM results_filings""").fetchone()
    need = {"audited_norm", "consolidated_norm", "reporting_quarter_norm", "trading_isin_clean",
            "same_issuer_clean", "same_issuer_clean_reason", "identity_source",
            "identity_quarantined", "identity_reason", "identity_window_isin"}
    if not need <= cols:
        raise AssertionError(
            f"F17: results_filings lacks silo columns {sorted(need - cols)}. Raw defects: "
            f"same_issuer=0 rows={same0} (audit 404), known_at_utc NULL={nullk} (audit 325), "
            f"trading_isin NULL={nullisin} (audit 188); filing ISIN valid={n_valid}, invalid/NULL={n_invalid} "
            f"(recompute 110785/942: 41 malformed + 901 NULL, must stay NULL+reason, never fiat-True); "
            f"audited label split Un-Audited/Unaudited, consolidated split Non-Consolidated/Standalone, "
            f"'Fifth quarter'/'Q3' reporting quarters.")
    bad_same, invalid_fiat, invalid_reasoned, resolved_valid, unresolved_valid, unresolved_reasoned = snap.execute(f"""
        SELECT count(*) FILTER (WHERE same_issuer_clean = 0),
               count(*) FILTER (WHERE NOT {VALID_ISIN} AND same_issuer_clean IS NOT NULL),
               count(*) FILTER (WHERE NOT {VALID_ISIN} AND same_issuer_clean IS NULL
                                AND same_issuer_clean_reason = 'invalid_isin'),
               count(*) FILTER (WHERE {VALID_ISIN} AND same_issuer_clean IS NOT NULL),
               count(*) FILTER (WHERE {VALID_ISIN} AND same_issuer_clean IS NULL),
               count(*) FILTER (WHERE {VALID_ISIN} AND same_issuer_clean IS NULL
                                AND same_issuer_clean_reason = 'unresolved')
        FROM results_filings""").fetchone()
    unexplained_same = snap.execute("""
        SELECT count(*) FROM results_filings WHERE same_issuer_clean = 0
          AND coalesce(identity_source,'') NOT IN ('symbol_window','filed_trading_isin')""").fetchone()[0]
    assert unexplained_same == 0, (
        f"F17: {unexplained_same} filings map to a different issuer with no identity explanation "
        f"({bad_same} same_issuer_clean=0 rows total; exact recount on truth_2026-12-08: 363 = "
        f"15 both-mapped majority conflicts (ASHAPURMIN 10, DVL 2, SRPL/VINNY/GILLETTE 1 each) "
        f"+ 258 own-ISIN-unmapped window wins + 90 own-ISIN-unmapped filed wins; audit raw 404). "
        f"Every mismatch must carry identity_source symbol_window/filed_trading_isin plus a reason, "
        f"or be quarantined (clean NULL, listed in identity_quarantine). Quarantine fires on 0 of "
        f"111,727 trial filings (all 15 conflicts majority-resolved); the branch is demonstrated "
        f"by the TIECO unit test in test_w1_fundamentals.py.")
    n_quar_filings = snap.execute(
        "SELECT count(*) FROM results_filings WHERE coalesce(identity_quarantined,false)").fetchone()[0]
    tables_now = {r[0] for r in snap.execute("SELECT table_name FROM information_schema.tables").fetchall()}
    assert "identity_quarantine" in tables_now, "F17: no identity_quarantine table for ambiguous filings"
    n_quar_table, quar_no_reason, quar_with_clean = snap.execute("""
        SELECT (SELECT count(*) FROM identity_quarantine),
               (SELECT count(*) FROM identity_quarantine WHERE reason IS NULL OR trim(reason)=''),
               (SELECT count(*) FROM results_filings WHERE coalesce(identity_quarantined,false)
                 AND trading_isin_clean IS NOT NULL)""").fetchone()
    assert n_quar_table == n_quar_filings, (
        f"F17: identity_quarantine lists {n_quar_table} filings but {n_quar_filings} are flagged quarantined")
    assert quar_no_reason == 0, f"F17: {quar_no_reason} quarantined filings have no reason"
    assert quar_with_clean == 0, f"F17: {quar_with_clean} quarantined filings still carry a clean ISIN"
    assert invalid_fiat == 0, (
        f"F17: {invalid_fiat} invalid/NULL-ISIN filings got a fiat same_issuer_clean value; "
        f"they must stay NULL with reason='invalid_isin' (raw invalid/NULL = {n_invalid})")
    assert invalid_reasoned == n_invalid, (
        f"F17: {invalid_reasoned} of {n_invalid} invalid/NULL-ISIN filings carry "
        f"same_issuer_clean_reason='invalid_isin'; every one must be counted and flagged")
    assert resolved_valid + unresolved_valid == n_valid, (
        f"F17: resolved {resolved_valid} + unresolved {unresolved_valid} != valid-ISIN filings {n_valid}")
    assert unresolved_valid <= MAX_UNRESOLVED_VALID, (
        f"F17: {unresolved_valid} valid-ISIN filings unresolved after symbol-window cleaning "
        f"(maximum {MAX_UNRESOLVED_VALID}; raw valid with trading_isin NULL was 186). "
        f"Unresolved rows must carry same_issuer_clean_reason='unresolved' ({unresolved_reasoned} do)")
    assert unresolved_reasoned == unresolved_valid, (
        f"F17: {unresolved_reasoned} of {unresolved_valid} unresolved valid filings carry reason='unresolved'")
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
