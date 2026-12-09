"""F25: t260_v7 still 3,855 rows sector NULL (delisted/merged names)."""
from __future__ import annotations


def test_F25_panel_sector_complete(panel_con):
    r = panel_con.execute("""
        SELECT count(*), count(*) FILTER (WHERE sector IS NULL OR trim(CAST(sector AS VARCHAR))=''),
               count(DISTINCT entity_id) FILTER (WHERE sector IS NULL OR trim(CAST(sector AS VARCHAR))='')
        FROM panel""").fetchone()
    assert r[1] == 0, (f"F25: panel still has {r[1]} sector-NULL rows across {r[2]} entities of {r[0]} "
                       f"(audit t260_v7: 3855 rows, 2591 in Prove, e.g. HDFC/Mindtree delisted names; "
                       f"t260_v5/v6: 23680). Backfill historical sectors for delisted entities.")
