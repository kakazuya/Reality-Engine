"""F12 (results part): info_speed.pick_results must be causal per entity.

Audit (audit_03): pick_results prefers Consolidated whenever ANY Consolidated filing
exists for (isin, period_end), overriding an earlier Standalone on 36,164 period-filings
(1,029 where Consolidated arrived >1 day later), and groups by raw isin, not entity_id.

Clean state: every served_basis row's basis equals the entity causal basis at its
known_at under independent recomputation from raw filings (Consolidated iff no
Standalone public yet, or >=4 distinct Consolidated periods public and Consolidated
filings >= Standalone filings public; else Standalone).
"""
from __future__ import annotations

import bisect

import pandas as pd


def test_F12_pick_results_causal_per_entity(snap):
    cols = {r[0] for r in snap.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name='results_key'").fetchall()}
    if "served_basis" not in cols or "causal_basis_at_known" not in cols:
        n = snap.execute("""
            WITH g AS (
              SELECT trading_isin, CAST(period_end AS DATE) pe,
                     min(known_at_utc) FILTER (WHERE consolidated<>'Consolidated') s_first,
                     min(known_at_utc) FILTER (WHERE consolidated='Consolidated') c_first
              FROM results_key WHERE trading_isin IS NOT NULL AND period_end IS NOT NULL AND known_at_utc IS NOT NULL
              GROUP BY 1,2)
            SELECT count(*) FROM g WHERE s_first IS NOT NULL AND c_first IS NOT NULL
                   AND date_diff('second', s_first, c_first) > 86400
        """).fetchone()[0]
        raise AssertionError(
            f"F12: results_key has no served_basis/causal_basis_at_known columns; old pick_results "
            f"look-ahead affects {n} (isin,period) pairs where Standalone was public >1d before "
            f"Consolidated (audit 1029; 36164 period-filings overridden). "
            f"Make pick_results causal per entity_id; group by entity, not raw isin.")
    df = snap.execute("""
        SELECT substr(trading_isin,1,7) AS ent, CAST(known_at_utc AS TIMESTAMP) AS known,
               consolidated, CAST(period_end AS DATE) AS pe
        FROM results_key WHERE trading_isin IS NOT NULL AND known_at_utc IS NOT NULL AND period_end IS NOT NULL
          AND known_at_utc < TIMESTAMP '2024-01-01' LIMIT 200000
    """).df()
    df["is_c"] = df["consolidated"] == "Consolidated"
    df["known"] = pd.to_datetime(df["known"], utc=True)
    want_at = {}
    for ent, g in df.groupby("ent", sort=False):
        g = g.sort_values("known")
        c_periods = {}
        nc = ns = 0
        i = 0
        knowns = g["known"].to_numpy()
        while i < len(g):
            j = i
            while j < len(g) and knowns[j] == knowns[i]:
                row = g.iloc[j]
                if row["is_c"]:
                    nc += 1
                    c_periods[row["pe"]] = True
                else:
                    ns += 1
                j += 1
            want_at[(ent, g["known"].iloc[i])] = "C" if (ns == 0 or (len(c_periods) >= 4 and nc >= ns)) else "S"
            i = j
    rows = snap.execute("""
        SELECT substr(trading_isin,1,7) AS ent, CAST(known_at_utc AS TIMESTAMP) AS known,
               basis_family, served_basis
        FROM results_key WHERE served_basis AND trading_isin IS NOT NULL AND known_at_utc IS NOT NULL
          AND known_at_utc < TIMESTAMP '2024-01-01' LIMIT 200000
    """).df()
    rows["known"] = pd.to_datetime(rows["known"], utc=True)
    bad = sum(want_at.get((r.ent, r.known)) not in (None, r.basis_family[0]) for r in rows.itertuples(index=False))
    assert bad == 0, f"F12: {bad} served rows (to 2023) whose basis was not causal at known_at"
