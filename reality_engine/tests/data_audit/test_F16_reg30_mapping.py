"""F16: reg30_entity_map covers panel entities; NSE-only entities mapped to the NSE feed
with classified reg30_announcements rows (R6, T-271 round 3)."""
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
        # T-307 (F40): assembly segment rows with announcement_source='none_in_window' are priced
        # entities with no code for their own ISINs in any held master -- explicitly covered, not
        # blanked-map junk. Every other both-blank row still fails.
        junk = snap.execute("""
            SELECT count(*) FROM reg30_entity_map
            WHERE (bse_scrip_cd IS NULL OR trim(bse_scrip_cd)='') AND (nse_symbol IS NULL OR trim(nse_symbol)='')
              AND coalesce(announcement_source,'') <> 'none_in_window'
            """).fetchone()[0]
        assert junk == 0, f"F16: {junk} map rows have neither scrip nor symbol (junk rows must fail)"
        # R5/R6: a blanked scrip alone must fail unless the row is flagged NSE-only
        # (nse_missing before the feed landed, nse_announcements from R6 on), and a scrip
        # that exists in no held master (fake scrip) must fail. T-307: 'none_in_window'
        # (assembly segment row, no code held for the segment ISINs) is an explicit flag too.
        blank_not_flagged = snap.execute("""
            SELECT count(*) FROM reg30_entity_map
            WHERE (bse_scrip_cd IS NULL OR trim(CAST(bse_scrip_cd AS VARCHAR))='')
              AND coalesce(announcement_source,'') NOT IN ('nse_missing', 'nse_announcements', 'none_in_window')""").fetchone()[0]
        assert blank_not_flagged == 0, \
            f"F16/R5: {blank_not_flagged} rows have blank scrip but are not flagged nse_missing/nse_announcements (blanked scrip must fail)"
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
        # R6: the NSE announcement feed must be consumed into reg30_announcements.
        # Measured on the fetched files: 38,420 items over 150 entities (GODHA has an empty
        # file), ALL 151 formerly unmapped panel entities flagged nse_announcements.
        _tabs = _tables(snap)
        _bse_tab = "bse_code_isin" if "bse_code_isin" in _tabs else "mkt_bse_eq_daily_isin_fix"
        _sm_tab = "security_master" if "security_master" in _tabs else "security_master_clean"
        bse_ents = {r[0][:7] for r in snap.execute(
            f"SELECT DISTINCT isin FROM {_bse_tab} WHERE isin IS NOT NULL").fetchall()}
        sm_ents = {r[0][:7] for r in snap.execute(
            f"SELECT DISTINCT isin FROM {_sm_tab} WHERE isin IS NOT NULL AND bse_code IS NOT NULL").fetchall()}
        formerly_unmapped = panel_ents - bse_ents - sm_ents
        # T-307 (F40): formerly-unmapped is segment-aware (own ISINs via isin_entity): a segment
        # entity whose own ISINs carry a BSE code IS BSE-mapped (bse_ann), even though its
        # full-ISIN entity_id never matches the prefix sets above.
        _bse_isins = {r[0] for r in snap.execute(
            f"SELECT DISTINCT isin FROM {_bse_tab} WHERE isin IS NOT NULL").fetchall()}
        _sm_isins = {r[0] for r in snap.execute(
            f"SELECT DISTINCT isin FROM {_sm_tab} WHERE isin IS NOT NULL AND bse_code IS NOT NULL").fetchall()}
        _own_mapped = {r[1] for r in snap.execute(
            "SELECT DISTINCT isin, entity_id FROM isin_entity").fetchall()
            if r[0] in _bse_isins or r[0] in _sm_isins}
        formerly_unmapped -= _own_mapped
        if "reg30_announcements" not in _tables(snap):
            raise AssertionError(
                f"F16/R6: no reg30_announcements table; {len(formerly_unmapped)} formerly unmapped panel entities "
                f"have no NSE announcement rows (fetched files hold 38,420 items for 151 entities). "
                f"Expected entity-level reg30_announcements from the NSE JSON feed, classified with the BSE rule table.")
        ann_cols = {r[0] for r in snap.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name='reg30_announcements'").fetchall()}
        assert {"entity_id", "known_at_utc", "source_feed", "src_row", "run_id"} <= ann_cols, \
            f"F16/R6: reg30_announcements lacks columns {sorted(ann_cols)}"
        n_ann = snap.execute("SELECT count(*) FROM reg30_announcements").fetchone()[0]
        assert n_ann >= 30000, \
            f"F16/R6: reg30_announcements has only {n_ann} rows (blanked/empty NSE feed must fail; fetched items = 38,420)"
        no_src = snap.execute("""
            SELECT count(*) FROM reg30_announcements WHERE src_row IS NULL OR trim(CAST(src_row AS VARCHAR))=''""").fetchone()[0]
        assert no_src == 0, f"F16/R6: {no_src} reg30_announcements rows lack src_row (file+item index audit trail)"
        ann_ents = {r[0] for r in snap.execute("SELECT DISTINCT entity_id FROM reg30_announcements").fetchall()}
        nse_flagged = {r[0] for r in snap.execute(
            "SELECT entity_id FROM reg30_entity_map WHERE announcement_source='nse_announcements'").fetchall()}
        # T-307: formerly-unmapped panel entities partition by flag. Fetched-feed entities are
        # flagged nse_announcements and must have rows (below). Panelled NSE-only entities with
        # NO fetched file held (shapes: INE0JOO/CLOUD segment, INE411Y/DIL) are flagged
        # nse_missing -- explicitly covered, never fake-flagged as feed entities. Any other
        # flag (or none) on a formerly-unmapped entity still fails. Feed consumption is still
        # proven by the row-volume asserts above (>=30,000 rows, src_row on every row).
        missing_flagged = {r[0] for r in snap.execute(
            "SELECT entity_id FROM reg30_entity_map WHERE announcement_source='nse_missing'").fetchall()}
        not_flagged = formerly_unmapped - nse_flagged - missing_flagged
        # Orchestrator bound (11 Dec): the nse_missing escape is for the few NSE-only panel entities
        # with no feed file held (INE0JOO, INE411Y on truth_2026-12-12); more than 3 means the feed
        # fetch regressed, not an honest gap.
        assert len(formerly_unmapped & missing_flagged) <= 3, \
            f"F16/R6: {len(formerly_unmapped & missing_flagged)} formerly unmapped panel entities flagged nse_missing " \
            f"(> 3: NSE announcement feed coverage regressed): {sorted(formerly_unmapped & missing_flagged)[:10]}"
        assert not not_flagged, \
            f"F16/R6: {len(not_flagged)} formerly unmapped panel entities are flagged neither " \
            f"nse_announcements (fetched feed) nor nse_missing (no feed held) in reg30_entity_map"
        no_rows = (formerly_unmapped & nse_flagged) - ann_ents
        assert len(no_rows) <= 1, \
            f"F16/R6: {len(no_rows)} formerly unmapped feed-flagged panel entities have no reg30_announcements row at all " \
            f"(every entity with any fetched announcement must have >= 1 row; only the empty GODHA file may have none)"
        n_nse_rows_flagged = snap.execute(
            "SELECT count(*) FROM reg30_entity_map WHERE announcement_source IN ('nse_missing', 'nse_announcements')").fetchone()[0]
        assert n_nse_rows_flagged >= 100, f"F16: only {n_nse_rows_flagged} NSE-only rows flagged (audit: 155 panel entities)"
        return
    _tabs = _tables(snap)
    _bse_tab = "bse_code_isin" if "bse_code_isin" in _tabs else "mkt_bse_eq_daily_isin_fix"
    _sm_tab = "security_master" if "security_master" in _tabs else "security_master_clean"
    bse_ents = {r[0][:7] for r in snap.execute(f"SELECT DISTINCT isin FROM {_bse_tab} WHERE isin IS NOT NULL").fetchall()}
    sm_ents = {r[0][:7] for r in snap.execute(
        f"SELECT DISTINCT isin FROM {_sm_tab} WHERE isin IS NOT NULL AND bse_code IS NOT NULL").fetchall()}
    unmapped = panel_ents - bse_ents - sm_ents
    bse_max = snap.execute("SELECT max(CAST(DissemDT AS VARCHAR)) FROM bse_ann").fetchone()[0]
    raise AssertionError(
        f"F16: no reg30_entity_map; {len(unmapped)} of {len(panel_ents)} panel entities have no BSE scrip "
        f"(audit 155 on the audit panel; checker recomputed 151 on t260_v5, all 151 now fetched as NSE JSON). "
        f"bse_ann max DissemDT={bse_max} (audit stops 2026-11-16). "
        f"Expected every panel entity mapped, NSE-only flagged nse_announcements with classified rows.")
