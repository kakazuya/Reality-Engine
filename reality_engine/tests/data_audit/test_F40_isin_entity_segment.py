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


def test_F40_isin_entity_carries_px_segment_windows(snap):
    """T-307 r2: isin_entity carries valid_from/valid_to = each pair's px window.

    Fails on truth_2026-12-08/11 (no window columns, no reused ISINs -- px collapsed).
    """
    cols = {r[0] for r in snap.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'isin_entity'").fetchall()}
    reused = snap.execute(
        "SELECT count(*) FROM (SELECT isin FROM isin_entity GROUP BY isin HAVING count(DISTINCT entity_id) > 1)"
    ).fetchone()[0]
    has_windows = {"valid_from", "valid_to"} <= cols
    assert has_windows and reused > 0, (
        f"F40 r2: isin_entity window columns present={has_windows}, "
        f"reused ISINs={reused} -- want both (windows let panel merges pick one segment per filing)")
    mismatch = snap.execute("""
        SELECT count(*) FROM isin_entity i JOIN (
            SELECT isin, entity_id, min(CAST(date AS DATE)) lo, max(CAST(date AS DATE)) hi
            FROM px_daily GROUP BY ALL) w ON w.isin = i.isin AND w.entity_id = i.entity_id
        WHERE i.valid_from <> w.lo OR i.valid_to <> w.hi""").fetchone()[0]
    assert mismatch == 0, f"F40 r2: {mismatch} isin_entity windows disagree with their px window"


def test_F40_timed_map_no_filing_maps_to_two_entities(snap):
    """T-307 r2: under the time-aware pick every results filing lands on exactly one segment.

    Independent SQL pick (greatest valid_from <= IST filing date, else first segment);
    the date-blind join on the same filings fans out to >1 row per filing. Fails on the
    old snapshot (no window columns / no reused ISINs).
    """
    cols = {r[0] for r in snap.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'isin_entity'").fetchall()}
    assert {"valid_from", "valid_to"} <= cols, (
        "F40 r2: isin_entity has no valid_from/valid_to -- panel merges cannot pick a segment")
    reused = snap.execute(
        "SELECT count(*) FROM (SELECT isin FROM isin_entity GROUP BY isin HAVING count(DISTINCT entity_id) > 1)"
    ).fetchone()[0]
    assert reused > 0, f"F40 r2: {reused} reused ISINs -- timed-map audit needs the segment snapshot"
    filings, blind, timed = snap.execute("""
        WITH reused AS (SELECT isin FROM isin_entity GROUP BY isin HAVING count(DISTINCT entity_id) > 1),
        f AS (SELECT row_number() OVER () AS rid, r.trading_isin,
                     CAST(r.known_at_utc + INTERVAL 330 MINUTE AS DATE) AS d
              FROM results_key r JOIN reused u ON u.isin = r.trading_isin
              WHERE r.known_at_utc IS NOT NULL),
        ranked AS (SELECT f.rid, w.entity_id,
                   row_number() OVER (PARTITION BY f.rid ORDER BY
                     (w.valid_from IS NULL OR w.valid_from <= f.d) DESC,
                     CASE WHEN w.valid_from IS NULL OR w.valid_from <= f.d THEN w.valid_from END
                       DESC NULLS LAST,
                     w.valid_from ASC NULLS LAST, w.entity_id ASC) AS rn
                   FROM f JOIN isin_entity w ON w.isin = f.trading_isin)
        SELECT (SELECT count(*) FROM f),
               (SELECT count(*) FROM f JOIN isin_entity w ON w.isin = f.trading_isin),
               (SELECT count(*) FROM ranked WHERE rn = 1)""").fetchone()
    wrong = snap.execute("""
        WITH reused AS (SELECT isin FROM isin_entity GROUP BY isin HAVING count(DISTINCT entity_id) > 1),
        f AS (SELECT r.trading_isin AS isin, CAST(r.known_at_utc + INTERVAL 330 MINUTE AS DATE) AS d
              FROM results_key r JOIN reused u ON u.isin = r.trading_isin
              WHERE r.known_at_utc IS NOT NULL),
        ranked AS (SELECT f.isin, f.d, w.entity_id, w.valid_from,
                   row_number() OVER (PARTITION BY f.isin, f.d ORDER BY
                     (w.valid_from IS NULL OR w.valid_from <= f.d) DESC,
                     CASE WHEN w.valid_from IS NULL OR w.valid_from <= f.d THEN w.valid_from END
                       DESC NULLS LAST,
                     w.valid_from ASC NULLS LAST, w.entity_id ASC) AS rn
                   FROM f JOIN isin_entity w ON w.isin = f.isin)
        SELECT count(*) FROM ranked p WHERE p.rn = 1 AND EXISTS (
            SELECT 1 FROM isin_entity w2
            WHERE w2.isin = p.isin AND w2.entity_id <> p.entity_id
              AND ((w2.valid_from <= p.d AND (p.valid_from IS NULL OR w2.valid_from > p.valid_from))
                   OR (p.valid_from > p.d AND w2.valid_from < p.valid_from)))""").fetchone()[0]
    assert blind > filings, f"F40 r2: date-blind join gives {blind} rows for {filings} filings (want fan-out shown)"
    assert timed == filings, f"F40 r2: timed pick gives {timed} rows for {filings} filings (want exactly one each)"
    assert wrong == 0, f"F40 r2: {wrong} filings picked a segment the window rule rejects"


def test_F40_r3_shared_pick_never_fans_out_on_snapshot_filings(snap):
    """T-307 r3 guard: the shared identity pick maps each reused-ISIN filing to
    exactly one segment (row count unchanged) on the assembled snapshot.

    Uses the production pick (identity.entity_for_isin over fw._isin_windows), so
    every migrated consumer is covered by construction; per-consumer fan-out is
    guarded by the fixture tests in test_w1_assembly_prep.py. Fails on the old
    snapshot (no window columns / no reused ISINs), passes on truth_2026-12-12+.
    """
    import pandas as pd

    from reality_engine.identity import entity_for_isin
    from reality_engine.research import factor_weights as fw

    cols = {r[0] for r in snap.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'isin_entity'").fetchall()}
    assert {"valid_from", "valid_to"} <= cols, (
        "F40 r3: isin_entity has no valid_from/valid_to -- shared pick cannot run")
    windows = fw._isin_windows(snap)
    reused = {isin for isin, segs in windows.items() if len(segs) > 1}
    assert reused, "F40 r3: no reused ISINs in snapshot windows -- guard needs the segment snapshot"
    filings = snap.execute(
        "SELECT trading_isin, known_at_utc FROM results_key "
        "WHERE trading_isin IN (SELECT isin FROM isin_entity "
        "GROUP BY isin HAVING count(DISTINCT entity_id) > 1) AND known_at_utc IS NOT NULL").df()
    days = fw.ist_date(filings["known_at_utc"])
    picked = [entity_for_isin(windows, isin, day) for isin, day in zip(filings["trading_isin"], days)]
    blind = snap.execute(
        "SELECT count(*) FROM results_key r JOIN isin_entity w ON w.isin = r.trading_isin "
        "WHERE r.trading_isin IN (SELECT isin FROM isin_entity "
        "GROUP BY isin HAVING count(DISTINCT entity_id) > 1) AND r.known_at_utc IS NOT NULL").fetchone()[0]
    assert all(p is not None for p in picked), "F40 r3: a reused-ISIN filing picked no segment"
    assert len(picked) == len(filings), (
        f"F40 r3: shared pick gave {len(picked)} rows for {len(filings)} filings (fan-out)")
    assert blind > len(filings), f"F40 r3: date-blind join gives {blind} rows for {len(filings)} (want fan-out shown)"
    assert len(set(picked)) >= 2, "F40 r3: reused filings land on one segment only -- windows not disjoint in data"
