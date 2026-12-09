"""F12 (results part): info_speed.pick_results must be causal per entity.

Audit (audit_03): pick_results prefers Consolidated whenever ANY Consolidated filing
exists for (isin, period_end), overriding an earlier Standalone on 36,164 period-filings
(1,029 where Consolidated arrived >1 day later), and groups by raw isin, not entity_id.

Clean state: every served_basis row's basis equals the entity causal basis at its
known_at under independent recomputation from raw filings (Consolidated iff no
Standalone public yet, or >=4 distinct Consolidated periods public and Consolidated
filings >= Standalone filings public; else Standalone). Grouping is by the full
entity_id column over the whole pre-2024 history in deterministic order (B_check
defect 6: no ISIN-prefix grouping, no unordered LIMIT), and the test asserts stated
minimum served/checked counts and both served bases, so an all-false or empty
served_basis column cannot pass vacuously.
"""
from __future__ import annotations

import pandas as pd

MIN_SERVED = 20000  # served rows to 2023 in truth_2026-12-08 are an order of magnitude more
MIN_SERVED_PER_BASIS = 1000


def test_F12_pick_results_causal_per_entity(snap):
    cols = {r[0] for r in snap.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name='results_key'").fetchall()}
    if "served_basis" not in cols or "causal_basis_at_known" not in cols or "entity_id" not in cols:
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
            f"F12: results_key has no served_basis/causal_basis_at_known/entity_id columns; old pick_results "
            f"look-ahead affects {n} (isin,period) pairs where Standalone was public >1d before "
            f"Consolidated (audit 1029; 36164 period-filings overridden). "
            f"Make pick_results causal per entity_id; group by entity, not raw isin.")
    rev_col = "revision_reason," if "revision_reason" in cols else "CAST(NULL AS VARCHAR) AS revision_reason,"
    df = snap.execute(f"""
        SELECT entity_id, CAST(known_at_utc AS TIMESTAMP) AS known,
               {rev_col} consolidated, CAST(period_end AS DATE) AS pe
        FROM results_key WHERE entity_id IS NOT NULL AND known_at_utc IS NOT NULL AND period_end IS NOT NULL
          AND known_at_utc < TIMESTAMP '2024-01-01'
        ORDER BY entity_id, known_at_utc
    """).df()
    df["is_c"] = df["consolidated"] == "Consolidated"
    # A value_accepted revision row is not a filing and must not count toward
    # nc/ns/c_periods (mirrors test_F01 _recompute_causal and causal_basis_series).
    df["acc"] = df["revision_reason"].eq("value_accepted")
    df["known"] = pd.to_datetime(df["known"], utc=True)
    want_at = {}
    for ent, g in df.groupby("entity_id", sort=False):
        g = g.sort_values("known", kind="mergesort")
        c_periods = {}
        nc = ns = 0
        i = 0
        knowns = g["known"].to_numpy()
        while i < len(g):
            j = i
            while j < len(g) and knowns[j] == knowns[i]:
                row = g.iloc[j]
                if not row["acc"]:
                    if row["is_c"]:
                        nc += 1
                        c_periods[row["pe"]] = True
                    else:
                        ns += 1
                j += 1
            # basis_family stores the full words (factor_weights.basis_family).
            want_at[(ent, g["known"].iloc[i])] = "Consolidated" if (ns == 0 or (len(c_periods) >= 4 and nc >= ns)) else "Standalone"
            i = j
    rows = snap.execute("""
        SELECT entity_id, CAST(known_at_utc AS TIMESTAMP) AS known,
               basis_family, served_basis
        FROM results_key WHERE entity_id IS NOT NULL AND known_at_utc IS NOT NULL
          AND known_at_utc < TIMESTAMP '2024-01-01'
        ORDER BY entity_id, known_at_utc
    """).df()
    rows["known"] = pd.to_datetime(rows["known"], utc=True)
    served = rows[rows["served_basis"].fillna(False).astype(bool)]
    assert len(served) >= MIN_SERVED, (
        f"F12: only {len(served)} served_basis rows to 2023 (minimum {MIN_SERVED}); "
        f"refusing a vacuous pass when served_basis is empty or all-false")
    per_basis = served["basis_family"].value_counts().to_dict()
    for b in ("Consolidated", "Standalone"):
        assert per_basis.get(b, 0) >= MIN_SERVED_PER_BASIS, (
            f"F12: only {per_basis.get(b, 0)} served {b} rows to 2023 (minimum {MIN_SERVED_PER_BASIS} per basis); "
            f"served_basis must be true for a stated minimum of each causal basis, not vacuously true")
    bad = checked = 0
    for r in served.itertuples(index=False):
        want = want_at.get((r.entity_id, r.known))
        if want is not None:
            checked += 1
            if want != r.basis_family:
                bad += 1
    assert checked >= MIN_SERVED, f"F12: only {checked} served rows could be checked against the causal recomputation"
    assert bad == 0, f"F12: {bad} of {checked} served rows (to 2023) whose basis was not causal at known_at"
