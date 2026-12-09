"""F16: bse_reg30_vetoes cannot map 155 panel entities (NSE-only); bse_announcements.db stale."""
from __future__ import annotations


def _tables(snap):
    return {r[0] for r in snap.execute("SELECT table_name FROM information_schema.tables").fetchall()}


def test_F16_reg30_entity_coverage(snap, panel_con):
    panel_ents = {r[0] for r in panel_con.execute("SELECT DISTINCT entity_id FROM panel").fetchall()}
    if "reg30_entity_map" in _tables(snap):
        mapped = {r[0] for r in snap.execute("SELECT entity_id FROM reg30_entity_map").fetchall()}
        missing = panel_ents - mapped
        assert not missing, f"F16: {len(missing)} panel entities still absent from reg30_entity_map: {sorted(missing)[:5]}"
        return
    bse_ents = {r[0][:7] for r in snap.execute("SELECT DISTINCT isin FROM bse_code_isin WHERE isin IS NOT NULL").fetchall()}
    sm_ents = {r[0][:7] for r in snap.execute(
        "SELECT DISTINCT isin FROM security_master WHERE isin IS NOT NULL AND bse_code IS NOT NULL").fetchall()}
    unmapped = panel_ents - bse_ents - sm_ents
    bse_max = snap.execute("SELECT max(CAST(DissemDT AS VARCHAR)) FROM bse_ann").fetchone()[0]
    raise AssertionError(
        f"F16: no reg30_entity_map; {len(unmapped)} of {len(panel_ents)} panel entities have no BSE scrip mapping "
        f"(audit: 155 entities, 1795 panel rows, incl. NSE-only BSE Ltd/CDSL). bse_ann max DissemDT={bse_max} "
        f"(audit: stops 2026-11-16). Expected BSE+nse_symbol mapping for every panel entity, NSE path flagged.")
