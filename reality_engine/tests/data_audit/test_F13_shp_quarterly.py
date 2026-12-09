"""F13: shp_index mixes 2,443 mid-quarter event filings, 1,654 NULL ISINs, promoter_pct>100."""
from __future__ import annotations


def _tables(snap):
    return {r[0] for r in snap.execute("SELECT table_name FROM information_schema.tables").fetchall()}


def test_F13_shp_clean_quarterly(snap):
    if "shp_index_clean" in _tables(snap):
        bad = snap.execute("""
            SELECT (SELECT count(*) FROM shp_index_clean
                     WHERE extract(month FROM quarter_end) NOT IN (3,6,9,12)),
                   (SELECT count(*) FROM shp_index_clean WHERE isin IS NULL OR trim(isin)=''),
                   (SELECT count(*) FROM shp_index_clean WHERE promoter_pct > 100)""").fetchone()
        assert bad == (0, 0, 0), f"F13: shp_index_clean still has non-quarter/null-isin/>100 rows: {bad}"
        return
    bad = snap.execute("""
        SELECT (SELECT count(*) FROM shp_index WHERE TRY_CAST(quarter_end AS DATE) IS NOT NULL
                 AND extract(month FROM TRY_CAST(quarter_end AS DATE)) NOT IN (3,6,9,12)),
               (SELECT count(*) FROM shp_index WHERE isin IS NULL),
               (SELECT count(*) FROM shp_index WHERE promoter_pct > 100),
               (SELECT count(*) FROM shp_index)""").fetchone()
    raise AssertionError(
        f"F13: no shp_index_clean. Old shp_index: {bad[0]} non-quarter rows (audit 2443), {bad[1]} NULL ISIN "
        f"(audit 1654), {bad[2]} promoter_pct>100 (audit 1: 7405.0), of {bad[3]} rows. "
        f"Expected calendar quarter-ends only, ISIN resolved via symbol, events in shp_index_events.")
