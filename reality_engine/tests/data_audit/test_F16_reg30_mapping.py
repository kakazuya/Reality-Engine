"""F16: reg30_entity_map covers panel entities with valid scrip/symbol; NSE-only flagged."""
from __future__ import annotations


def _tables(snap):
    return {r[0] for r in snap.execute("SELECT table_name FROM information_schema.tables").fetchall()}


def test_F16_reg30_entity_coverage(snap, panel_con):
    panel_ents = {r[0] for r in panel_con.execute("SELECT DISTINCT entity_id FROM panel").fetchall()}
    assert len(panel_ents) >= 1000, f"F16: panel has only {len(panel_ents)} entities (empty panel must fail)"
    if "reg30_entity_map" in _tables(snap):
        cols = {r[0] for r in snap.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name='reg30_entity_map'").fetchall()}
        assert {"entity_id", "bse_scrip_cd", "nse_symbol", "announcement_source"} <= cols, \
            f"F16: reg30_entity_map lacks columns {sorted(cols)}"
        mapped = {r[0] for r in snap.execute("SELECT entity_id FROM reg30_entity_map").fetchall()}
        missing = panel_ents - mapped
        assert not missing, f"F16: {len(missing)} panel entities absent from reg30_entity_map"
        junk = snap.execute("""
            SELECT count(*) FROM reg30_entity_map
            WHERE (bse_scrip_cd IS NULL OR trim(bse_scrip_cd)='') AND (nse_symbol IS NULL OR trim(nse_symbol)='')
            """).fetchone()[0]
        assert junk == 0, f"F16: {junk} map rows have neither scrip nor symbol (junk rows must fail)"
        # R5: a blanked scrip alone must fail unless the row is flagged NSE-only, and a
        # scrip that exists in no held master (fake scrip) must fail.
        blank_not_flagged = snap.execute("""
            SELECT count(*) FROM reg30_entity_map
            WHERE (bse_scrip_cd IS NULL OR trim(CAST(bse_scrip_cd AS VARCHAR))='')
              AND coalesce(announcement_source,'') <> 'nse_missing'""").fetchone()[0]
        assert blank_not_flagged == 0, \
            f"F16/R5: {blank_not_flagged} rows have blank scrip but are not flagged nse_missing (blanked scrip must fail)"
        valid_scrips: set[str] = set()
        for q in ("SELECT CAST(sc_code AS VARCHAR) FROM bse_code_isin WHERE sc_code IS NOT NULL",
                  "SELECT CAST(bse_code AS VARCHAR) FROM security_master WHERE bse_code IS NOT NULL",
                  "SELECT CAST(symbol AS VARCHAR) FROM symbol_isin_history WHERE exchange='BSE'"):
            try:
                valid_scrips |= {str(r[0]).strip().lstrip("0") for r in snap.execute(q).fetchall() if r[0] is not None}
            except Exception:
                pass
        if valid_scrips:
            fake = 0
            for (sc,) in snap.execute(
                    "SELECT DISTINCT CAST(bse_scrip_cd AS VARCHAR) FROM reg30_entity_map WHERE bse_scrip_cd IS NOT NULL").fetchall():
                if sc is not None and str(sc).strip() != "" and str(sc).strip().lstrip("0") not in valid_scrips:
                    fake += 1
            assert fake == 0, f"F16/R5: {fake} distinct scrip codes in reg30_entity_map exist in no held master (fake scrip must fail)"
        nse_only = snap.execute("SELECT count(*) FROM reg30_entity_map WHERE announcement_source='nse_missing'").fetchone()[0]
        assert nse_only >= 100, f"F16: only {nse_only} NSE-only rows flagged (audit: 155 panel entities)"
        return
    bse_ents = {r[0][:7] for r in snap.execute("SELECT DISTINCT isin FROM bse_code_isin WHERE isin IS NOT NULL").fetchall()}
    sm_ents = {r[0][:7] for r in snap.execute(
        "SELECT DISTINCT isin FROM security_master WHERE isin IS NOT NULL AND bse_code IS NOT NULL").fetchall()}
    unmapped = panel_ents - bse_ents - sm_ents
    bse_max = snap.execute("SELECT max(CAST(DissemDT AS VARCHAR)) FROM bse_ann").fetchone()[0]
    raise AssertionError(
        f"F16: no reg30_entity_map; {len(unmapped)} of {len(panel_ents)} panel entities have no BSE scrip "
        f"(audit 155; checker recomputed 151 on t260_v5). bse_ann max DissemDT={bse_max} (audit stops 2026-11-16). "
        f"Expected every panel entity mapped, NSE-only flagged nse_missing.")
