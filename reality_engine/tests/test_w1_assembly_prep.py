"""T-307 assembly prep: forward panel entity derivation follows the segment-aware map."""
import duckdb

from reality_engine.research import forward_fundamentals_store as ffs


def test_px_close_query_uses_segment_entity_not_issuer_prefix(tmp_path):
    """DHFL-like: two segments share the INE202B issuer prefix but are different entities.

    The share-sanitise close lookup must key on px_daily.entity_id; substr(isin,1,7)
    collapses the relisted segment onto the delisted predecessor.
    """
    db = tmp_path / "mini.duckdb"
    con = duckdb.connect(str(db))
    try:
        con.execute("CREATE TABLE px_daily (entity_id VARCHAR, date DATE, isin VARCHAR, close DOUBLE)")
        con.executemany("INSERT INTO px_daily VALUES (?, ?, ?, ?)", [
            ("INE202B", "2021-06-11", "INE202B01012", 16.6),        # delisted DHFL segment
            ("INE202B01038", "2025-11-07", "INE202B01038", 1323.0),  # Piramal Finance segment
        ])
        rows = con.execute(ffs._px_close_query()).fetchall()
    finally:
        con.close()
    assert {(r[0], str(r[1])[:10]) for r in rows} == {
        ("INE202B", "2021-06-11"), ("INE202B01038", "2025-11-07")}
