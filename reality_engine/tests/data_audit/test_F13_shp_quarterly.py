"""F13: shp_index_clean = calendar quarter-ends, ISIN resolved, pct<=100, with coverage."""
from __future__ import annotations


def _tables(snap):
    return {r[0] for r in snap.execute("SELECT table_name FROM information_schema.tables").fetchall()}


def test_F13_shp_clean_quarterly(snap):
    if "shp_index_clean" in _tables(snap):
        n, nonq, nullisin, over, nullpct, nullq = snap.execute("""
            SELECT count(*),
                   count(*) FILTER (WHERE extract(month FROM quarter_end) NOT IN (3,6,9,12)),
                   count(*) FILTER (WHERE isin IS NULL OR trim(isin)=''),
                   count(*) FILTER (WHERE promoter_pct > 100),
                   count(*) FILTER (WHERE promoter_pct IS NULL),
                   count(*) FILTER (WHERE quarter_end IS NULL)
            FROM shp_index_clean""").fetchone()
        assert n >= 30000, f"F13: only {n} clean rows (blanked output must fail; old quarterly subset ~49k)"
        # R5: blanked pct/quarter must fail (bad-counts alone are vacuous on NULL;
        # held quarterly rows carry 0 NULL promoter_pct among 49,230 quarterly rows).
        assert nullpct == 0, f"F13/R5: {nullpct} clean rows have NULL promoter_pct (blanked output must fail)"
        assert nullq == 0, f"F13/R5: {nullq} clean rows have NULL quarter_end (blanked output must fail)"
        assert nonq == 0, f"F13: {nonq} non-quarter rows in clean"
        assert nullisin == 0, f"F13: {nullisin} NULL-ISIN rows in clean (checker slice case: 22/181)"
        assert over == 0, f"F13: {over} promoter_pct>100 rows in clean"
        return
    bad = snap.execute("""
        SELECT (SELECT count(*) FROM shp_index WHERE TRY_CAST(quarter_end AS DATE) IS NOT NULL
                 AND extract(month FROM TRY_CAST(quarter_end AS DATE)) NOT IN (3,6,9,12)),
               (SELECT count(*) FROM shp_index WHERE isin IS NULL),
               (SELECT count(*) FROM shp_index WHERE promoter_pct > 100),
               (SELECT count(*) FROM shp_index)""").fetchone()
    raise AssertionError(
        f"F13: no shp_index_clean. Old shp_index: {bad[0]} non-quarter (audit 2443), {bad[1]} NULL ISIN (1654), "
        f"{bad[2]} pct>100 (1: 7405.0), of {bad[3]}. Expected quarter-ends only, ISIN resolved, events flagged.")
