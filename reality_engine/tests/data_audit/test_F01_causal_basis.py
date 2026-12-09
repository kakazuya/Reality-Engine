"""F01: pick_basis must decide Consolidated vs Standalone causally, not from 2016-2026 history.

Audit (audit_03): 527 entities change served basis between the causal preference at
2020-2025 year-ends and the full-history preference; 14,346 Prove panel rows belong to
switched entities; 914 entities added Consolidated >90d after Standalone.

Clean state: results_key carries causal_basis_at_known / served_basis from the silo
build, and an independent recomputation of the causal rule from raw filings --
Consolidated iff no Standalone filing is public yet, or >=4 distinct Consolidated
periods are public and Consolidated filings >= Standalone filings public -- matches
causal_basis_at_known on every row.
"""
from __future__ import annotations

import pandas as pd


def _cols(snap, table):
    return {r[0] for r in snap.execute(
        f"SELECT column_name FROM information_schema.columns WHERE table_name='{table}'").fetchall()}


def _recompute_causal(snap):
    """(entity, known_at, basis_family) -> causal basis, recomputed from raw filings."""
    df = snap.execute("""
        SELECT substr(trading_isin,1,7) AS ent, CAST(known_at_utc AS TIMESTAMP) AS known,
               consolidated, CAST(period_end AS DATE) AS pe
        FROM results_key
        WHERE trading_isin IS NOT NULL AND known_at_utc IS NOT NULL AND period_end IS NOT NULL
          AND known_at_utc < TIMESTAMP '2026-01-01'
    """).df()
    df["is_c"] = df["consolidated"] == "Consolidated"
    df["known"] = pd.to_datetime(df["known"], utc=True)
    out = {}
    for ent, g in df.groupby("ent", sort=False):
        g = g.sort_values("known")
        for known, grp in g.groupby("known", sort=True):
            sub = g[g["known"] <= known]
            nc, ns = int(sub["is_c"].sum()), int((~sub["is_c"]).sum())
            nc_periods = sub.loc[sub["is_c"], "pe"].nunique()
            basis = "C" if (ns == 0 or (nc_periods >= 4 and nc >= ns)) else "S"
            for b in grp["consolidated"]:
                out[(ent, known, "C" if b == "Consolidated" else "S")] = basis
    return out


def test_F01_causal_basis_no_lookahead(snap):
    cols = _cols(snap, "results_key")
    if "causal_basis_at_known" not in cols:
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
            f"F01: results_key has no causal_basis_at_known column (silo B must add it). "
            f"Full-history vs causal-at-2022 basis differs for {n} entities "
            f"(audit: 527 switched 2020-2025, 14346 Prove panel rows, 914 late Consolidated adopters).")
    expected = _recompute_causal(snap)
    rows = snap.execute("""
        SELECT substr(trading_isin,1,7) AS ent, CAST(known_at_utc AS TIMESTAMP) AS known,
               basis_family, causal_basis_at_known
        FROM results_key WHERE trading_isin IS NOT NULL AND known_at_utc IS NOT NULL
          AND known_at_utc < TIMESTAMP '2026-01-01' LIMIT 200000
    """).df()
    rows["known"] = pd.to_datetime(rows["known"], utc=True)
    bad = 0
    for r in rows.itertuples(index=False):
        want = expected.get((r.ent, r.known, r.basis_family))
        if want is not None and want != r.causal_basis_at_known:
            bad += 1
    assert bad == 0, f"F01: causal_basis_at_known disagrees with independent recomputation on {bad} rows (to 2025)"
