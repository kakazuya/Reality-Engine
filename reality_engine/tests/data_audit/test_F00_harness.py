"""Smoke test for the harness itself (T-268): the snapshot and panel open read-only. Passes on old and new data."""
def test_F00_snapshot_and_panel_open(snap, panel_con):
    assert snap.execute("select count(*) from px_daily").fetchone()[0] > 1_000_000
    assert panel_con.execute("select count(*) from panel").fetchone()[0] > 10_000
