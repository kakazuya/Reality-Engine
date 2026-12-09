"""F08: results_key revisions must form a true bitemporal chain, not global keep='last'.

Audit (audit_03/audit_06): 4,680 duplicate (trading_isin, period_end, consolidated) rows;
on the chosen basis 2,788 entity-periods have >1 filing, 1,073 with revision lag >30d
(627 in Prove), 395 >90d, 255 late-and-changed.

Clean state: every (entity_id, period_end, basis_family) group has revision_no 1..k in
known_at order, superseded_at_utc equal to the next revision's known_at (NULL on the
latest), so an as-of TTM at date t can take the latest revision with known_at <= t.
Revisions are kept as separate bitemporal rows (B_check defect 6): the test asserts a
stated minimum number of multi-revision groups and that total rows exceed distinct
groups, so a dedup-to-one-row rebuild (history erased) cannot pass.
"""
from __future__ import annotations

MIN_MULTI_REVISION_GROUPS = 1000  # audit: 2,788 chosen-basis entity-periods with >1 filing


def test_F08_bitemporal_revision_chain(snap):
    cols = {r[0] for r in snap.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name='results_key'").fetchall()}
    if "superseded_at_utc" not in cols or "revision_no" not in cols:
        dup, late = snap.execute("""
            SELECT count(*) - count(DISTINCT (trading_isin, period_end, consolidated)),
                   (SELECT count(*) FROM (
                      SELECT trading_isin, period_end, consolidated,
                             date_diff('day', min(known_at_utc), max(known_at_utc)) lag
                      FROM results_key WHERE known_at_utc IS NOT NULL GROUP BY ALL) WHERE lag > 30 AND lag < 9000)
            FROM results_key WHERE trading_isin IS NOT NULL AND period_end IS NOT NULL
              AND known_at_utc IS NOT NULL AND known_at_utc < TIMESTAMP '2026-09-01'
        """).fetchone()
        raise AssertionError(
            f"F08: results_key has no revision_no/superseded_at_utc bitemporal columns. "
            f"Duplicate (trading_isin,period,basis) rows={dup} (audit 4680); "
            f"(entity,period,basis) groups with revision lag>30d={late} (audit 1073 chosen-basis, 627 Prove). "
            f"Global keep='last' leaks restatements; build as-of TTM instead.")
    bad_groups, bad_links, multi_groups, n_groups, n_rows = snap.execute("""
        WITH g AS (
          SELECT entity_id, CAST(period_end AS DATE) pe, basis_family,
                 count(*) n, count(*) FILTER (WHERE superseded_at_utc IS NULL) n_open,
                 max(revision_no) max_rev
          FROM results_key WHERE entity_id IS NOT NULL AND period_end IS NOT NULL GROUP BY ALL)
        SELECT count(*) FILTER (WHERE n_open <> 1 OR max_rev <> n),
               (SELECT count(*) FROM results_key r JOIN results_key nxt
                 ON nxt.entity_id=r.entity_id AND CAST(nxt.period_end AS DATE)=CAST(r.period_end AS DATE)
                AND nxt.basis_family=r.basis_family AND nxt.revision_no=r.revision_no+1
                WHERE r.superseded_at_utc IS NOT NULL AND r.superseded_at_utc <> nxt.known_at_utc),
               count(*) FILTER (WHERE n > 1),
               count(*),
               coalesce(sum(n), 0)
        FROM g
    """).fetchone()
    assert bad_groups == 0, f"F08: {bad_groups} groups without exactly one open (latest) revision"
    assert bad_links == 0, f"F08: {bad_links} superseded_at_utc links not equal to next revision known_at"
    assert multi_groups >= MIN_MULTI_REVISION_GROUPS, (
        f"F08: only {multi_groups} groups keep >1 bitemporal revision row "
        f"(minimum {MIN_MULTI_REVISION_GROUPS}; audit 2788 chosen-basis entity-periods with >1 filing). "
        f"Revisions must be kept as separate rows, not deduplicated to one")
    assert n_rows > n_groups, f"F08: {n_rows} rows over {n_groups} groups -- revision history was erased"
