"""F40 segment-aware ISIN map in the assembled snapshot (T-307 assembly prep, 10 Dec 2026).

Silo A (prices_2026-12-12) assigns relisting segments their own entity (DHFL
``INE202B``/``INE202B01012`` ends 2021-06-11; Piramal Finance ``INE202B01038`` from
2025-11-07). The old assembly took Silo C's issuer-prefix map (substr(isin,1,7)), which
maps the far segment's ISIN back to the delisted predecessor's entity.

Brief wording note: the literal assertion "no ISIN maps to two entities" cannot hold --
Silo A itself assigns 11 reused ISINs to two segment entities with disjoint px windows
(e.g. INE117B01020: old entity to 2021-12-13, new entity from 2025-03-24). The passable
form asserted here: every px_daily (entity_id, isin) pair is present in isin_entity,
every px_daily entity has >= 1 isin_entity row, and reused-ISIN segment windows never
overlap. Must FAIL on truth_2026-12-11 and PASS on the assembled truth_2026-12-12.
"""
from __future__ import annotations


def test_F40_px_pairs_present_in_isin_entity(snap):
    # Segment rows = px rows whose entity is not the bare issuer prefix (F40 relisting
    # joins). On truth_2026-12-11 there are none (px_daily itself is prefix-collapsed),
    # so this first fails there; on the rebuilt snapshot every segment pair must also be
    # mapped by isin_entity to its own segment entity, not the prefix entity.
    seg_rows, seg_entities = snap.execute(
        "SELECT count(*), count(DISTINCT entity_id) FROM px_daily "
        "WHERE entity_id <> substr(isin, 1, 7)").fetchone()
    assert seg_rows > 0, (
        f"F40: 0 segment px rows (entity_id <> substr(isin,1,7)) -- relisting segments "
        f"collapsed onto issuer-prefix entities, e.g. INE202B01038 should be its own entity")
    pairs = snap.execute(
        "SELECT count(*) FROM (SELECT DISTINCT entity_id, isin FROM px_daily "
        "WHERE entity_id <> substr(isin, 1, 7))").fetchone()[0]
    missing = snap.execute(
        "SELECT count(*) FROM (SELECT DISTINCT entity_id, isin FROM px_daily "
        "WHERE entity_id <> substr(isin, 1, 7)) p "
        "WHERE NOT EXISTS (SELECT 1 FROM isin_entity i WHERE i.isin = p.isin AND i.entity_id = p.entity_id)"
    ).fetchone()[0]
    assert missing == 0, (
        f"F40: {missing} of {pairs} segment px_daily (entity_id, isin) pairs ({seg_rows:,} rows, "
        f"{seg_entities} entities) missing from isin_entity -- segment entities collapsed onto "
        f"the issuer-prefix entity in the ISIN map (DHFL/Piramal case)")


def test_F40_every_px_entity_has_isin_entity_row(snap):
    entities = snap.execute("SELECT count(DISTINCT entity_id) FROM px_daily").fetchone()[0]
    missing = snap.execute(
        "SELECT count(*) FROM (SELECT DISTINCT entity_id FROM px_daily) e "
        "WHERE NOT EXISTS (SELECT 1 FROM isin_entity i WHERE i.entity_id = e.entity_id)").fetchone()[0]
    assert missing == 0, f"F40: {missing} of {entities} px_daily entities have no isin_entity row"


def test_F40_reused_isin_segment_windows_disjoint(snap):
    overlap = snap.execute("""
        WITH w AS (SELECT isin, entity_id, min(date) lo, max(date) hi FROM px_daily GROUP BY ALL)
        SELECT count(*) FROM w a JOIN w b ON a.isin = b.isin AND a.entity_id < b.entity_id
        WHERE a.lo <= b.hi AND b.lo <= a.hi""").fetchone()[0]
    reused = snap.execute(
        "SELECT count(*) FROM (SELECT isin FROM isin_entity GROUP BY isin HAVING count(DISTINCT entity_id) > 1)"
    ).fetchone()[0]
    assert overlap == 0, (
        f"F40: {overlap} reused-ISIN segment pairs share px windows "
        f"({reused} ISINs map to 2 entities -- allowed only with disjoint windows)")
