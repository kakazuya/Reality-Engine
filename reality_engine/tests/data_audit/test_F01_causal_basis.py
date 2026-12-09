"""F01: pick_basis must decide Consolidated vs Standalone causally, not from 2016-2026 history.

Audit (audit_03): 527 entities change served basis between the causal preference at
2020-2025 year-ends and the full-history preference; 14,346 Prove panel rows belong to
switched entities; 914 entities added Consolidated >90d after Standalone.

Clean state: results_key carries causal_basis_at_known / served_basis from the silo
build, and an independent recomputation of the causal rule from raw filings --
Consolidated iff no Standalone filing is public yet, or >=4 distinct Consolidated
periods are public and Consolidated filings >= Standalone filings public -- matches
causal_basis_at_known on every checked row. Grouping is by the full entity_id column
(B_check defect 6: no ISIN-prefix grouping, no unordered LIMIT sample); the check
covers the whole pre-2026 history and asserts a stated minimum checked count so an
empty or tiny sample cannot pass vacuously.
"""
from __future__ import annotations

import pandas as pd

MIN_CHECKED_ROWS = 90000  # pre-2026 rows with period_end: 89,509 in truth_2026-12-08 (111,727 total), 91,397 in the R7 silo
MIN_CHECKED_ENTITIES = 1000


def _cols(snap, table):
    return {r[0] for r in snap.execute(
        f"SELECT column_name FROM information_schema.columns WHERE table_name='{table}'").fetchall()}


def _recompute_causal(snap):
    """(entity_id, known_at, basis_family) -> causal basis, recomputed from raw filings."""
    df = snap.execute("""
        SELECT entity_id, CAST(known_at_utc AS TIMESTAMP) AS known,
               consolidated, CAST(period_end AS DATE) AS pe, revision_reason
        FROM results_key
        WHERE entity_id IS NOT NULL AND known_at_utc IS NOT NULL AND period_end IS NOT NULL
          AND known_at_utc < TIMESTAMP '2026-01-01'
        ORDER BY entity_id, known_at_utc
    """).df()
    df["is_c"] = df["consolidated"] == "Consolidated"
    # Round 7: a value_accepted revision row is not a filing and must not count
    # toward the Consolidated/Standalone comparison (mirrors causal_basis_series).
    df["acc"] = df["revision_reason"].eq("value_accepted")
    df["known"] = pd.to_datetime(df["known"], utc=True)
    out = {}
    for ent, g in df.groupby("entity_id", sort=False):
        g = g.sort_values("known", kind="mergesort")
        for known, grp in g.groupby("known", sort=True):
            sub = g[(g["known"] <= known) & ~g["acc"]]
            nc, ns = int(sub["is_c"].sum()), int((~sub["is_c"]).sum())
            nc_periods = sub.loc[sub["is_c"], "pe"].nunique()
            basis = "C" if (ns == 0 or (nc_periods >= 4 and nc >= ns)) else "S"
            for b in grp["consolidated"]:
                out[(ent, known, "C" if b == "Consolidated" else "S")] = basis
    return out


def test_F01_causal_basis_no_lookahead(snap):
    cols = _cols(snap, "results_key")
    if "causal_basis_at_known" not in cols or "entity_id" not in cols:
        n = snap.execute("""
            WITH f AS (
              SELECT substr(trading_isin,1,7) ent,
                     count(*) FILTER (WHERE consolidated='Consolidated') c_all,
                     count(*) FILTER (WHERE consolidated<>'Consolidated') s_all,
                     count(*) FILTER (WHERE consolidated='Consolidated' AND known_at_utc <= TIMESTAMP '2022-12-31 23:59:59') c22,
                     count(*) FILTER (WHERE consolidated<>'Consolidated' AND known_at_utc <= TIMESTAMP '2022-12-31 23:59:59') s22
              FROM results_key WHERE trading_isin IS NOT NULL AND known_at_utc IS NOT NULL GROUP BY 1),
            p AS (SELECT ent,
                     CASE WHEN c_all>=s_all THEN 'Consolidated' ELSE 'Standalone' END pref_all,
                     CASE WHEN s22=0 THEN 'Consolidated' WHEN c22>=4 AND c22>=s22 THEN 'Consolidated' ELSE 'Standalone' END pref22
                  FROM f WHERE s22+c22>0)
            SELECT count(*) FROM p WHERE pref_all<>pref22
        """).fetchone()[0]
        raise AssertionError(
            f"F01: results_key has no causal_basis_at_known/entity_id columns (silo B must add them). "
            f"Full-history vs causal-at-2022 basis differs for {n} entities "
            f"(audit: 527 switched 2020-2025, 14346 Prove panel rows, 914 late Consolidated adopters).")
    expected = _recompute_causal(snap)
    rows = snap.execute("""
        SELECT entity_id, CAST(known_at_utc AS TIMESTAMP) AS known,
               basis_family, causal_basis_at_known
        FROM results_key WHERE entity_id IS NOT NULL AND known_at_utc IS NOT NULL
          AND period_end IS NOT NULL
          AND known_at_utc < TIMESTAMP '2026-01-01'
        ORDER BY entity_id, known_at_utc
    """).df()
    rows["known"] = pd.to_datetime(rows["known"], utc=True)
    bad, checked = 0, 0
    for r in rows.itertuples(index=False):
        # basis_family holds full words; the recomputation keys single letters.
        bf = "C" if r.basis_family == "Consolidated" else "S"
        want = expected.get((r.entity_id, r.known, bf))
        if want is not None:
            checked += 1
            if want != str(r.causal_basis_at_known)[:1]:
                bad += 1
    n_entities = rows["entity_id"].nunique()
    assert checked >= MIN_CHECKED_ROWS and n_entities >= MIN_CHECKED_ENTITIES, (
        f"F01: only {checked} rows / {n_entities} entities checked (minimum {MIN_CHECKED_ROWS} / "
        f"{MIN_CHECKED_ENTITIES}); refusing a vacuous pass on a short sample")
    assert bad == 0, f"F01: causal_basis_at_known disagrees with independent recomputation on {bad} of {checked} rows (to 2025)"
