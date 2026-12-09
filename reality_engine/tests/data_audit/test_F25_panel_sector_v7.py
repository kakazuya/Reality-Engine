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
