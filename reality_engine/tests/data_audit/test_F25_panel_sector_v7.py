"""F25: panel sector complete — no NULL, no 'unknown' blanket, non-empty panel."""
from __future__ import annotations


def test_F25_panel_sector_complete(panel_con):
    r = panel_con.execute("""
        SELECT count(*),
               count(*) FILTER (WHERE sector IS NULL OR trim(CAST(sector AS VARCHAR))=''),
               count(*) FILTER (WHERE lower(trim(CAST(sector AS VARCHAR)))='unknown'),
               count(DISTINCT entity_id) FILTER (WHERE sector IS NULL OR trim(CAST(sector AS VARCHAR))=''
                                                  OR lower(trim(CAST(sector AS VARCHAR)))='unknown')
        FROM panel""").fetchone()
    assert r[0] >= 50000, f"F25: panel has only {r[0]} rows (empty panel must fail)"
    tol_rows = max(5, r[0] // 100)
    assert r[1] == 0, (f"F25: {r[1]} NULL-sector rows (audit t260_v7: 3855; v5/v6: 23680). "
                       f"Backfill delisted entities.")
    assert r[2] <= tol_rows, (f"F25: {r[2]} rows sector='unknown' exceeds 1% tolerance ({tol_rows}); "
                              f"{r[3]} entities unlabelled. Blanket 'unknown' must fail.")
    # R5: a single-sector-for-everyone panel must fail (distribution checks).
    n_sectors, max_ent, n_ents = panel_con.execute("""
        SELECT (SELECT count(DISTINCT sector) FROM panel),
               (SELECT max(cnt) FROM (SELECT count(DISTINCT entity_id) cnt FROM panel GROUP BY sector)),
               (SELECT count(DISTINCT entity_id) FROM panel)""").fetchone()
    assert n_sectors >= 20, f"F25/R5: panel has only {n_sectors} distinct sectors (degenerate single-sector output must fail; canonical taxonomy has 21)"
    assert max_ent <= 0.40 * n_ents, \
        f"F25/R5: largest sector holds {max_ent}/{n_ents} entities ({max_ent / max(1, n_ents):.0%} > 40% cap; degenerate output must fail)"
