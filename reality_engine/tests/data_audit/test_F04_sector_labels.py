"""F04: canonical labels — dated (PIT), equity-only, no 'unknown', unlabelled explicit."""
from __future__ import annotations


def _tables(snap):
    return {r[0] for r in snap.execute("SELECT table_name FROM information_schema.tables").fetchall()}


def _cols(snap, t):
    return {r[0] for r in snap.execute(
        f"SELECT column_name FROM information_schema.columns WHERE table_name='{t}'").fetchall()}


def test_F04_canonical_sector_labels(snap, panel_con):
    cols = _cols(snap, "company_industry")
    panel_ents = panel_con.execute("SELECT count(DISTINCT entity_id) FROM panel").fetchone()[0]
    if "unlabelled_entities" not in _tables(snap) or not {"label_pit", "known_at", "sector_static"} <= cols:
        n = snap.execute("SELECT count(*) FROM company_industry").fetchone()[0]
        nsec = snap.execute("SELECT count(*) FROM company_industry WHERE sector IS NULL").fetchone()[0]
        unknown = snap.execute("SELECT count(*) FROM company_industry WHERE lower(sector)='unknown'").fetchone()[0]
        raise AssertionError(
            f"F04: company_industry lacks label_pit/known_at/sector_static + unlabelled_entities. Old state: {n} rows, "
            f"{nsec} NULL sector (audit 2055/14, no effective dates), {unknown} 'unknown'. Panel entities={panel_ents} "
            f"(audit: 747 unlabelled). Expected dated PIT labels, equity-only, no 'unknown'.")
    n, nulls, unknown, nonequit = snap.execute("""
        SELECT count(*),
               count(*) FILTER (WHERE sector IS NULL OR trim(sector)=''),
               count(*) FILTER (WHERE lower(sector)='unknown'),
               count(*) FILTER (WHERE substr(isin,8,2) <> '01')
        FROM company_industry""").fetchone()
    assert n >= 2000, f"F04: only {n} labelled rows (blanked output must fail; full universe ~7k equity ISINs)"
    assert nulls == 0, f"F04: {nulls} NULL/blank sectors"
    assert unknown == 0, f"F04: {unknown} rows still sector='unknown' (D3)"
    assert nonequit == 0, f"F04: {nonequit} non-equity ISINs carry equity labels (D3)"
    bad_pit = snap.execute("""
        SELECT count(*) FROM company_industry WHERE label_pit = 1
          AND (known_at IS NULL OR CAST(effective_from AS DATE) <> CAST(known_at AS DATE))""").fetchone()[0]
    assert bad_pit == 0, f"F04: {bad_pit} label_pit=1 rows lack known_at/effective_from=known_at (D1)"
    # R2/R5: an all-pit0 labelling (static scrapes only) must fail — dated evidence is held.
    n_pit1 = snap.execute("SELECT count(*) FROM company_industry WHERE label_pit = 1").fetchone()[0]
    assert n_pit1 >= 500 and n_pit1 >= n // 10, \
        f"F04: only {n_pit1} pit=1 labelled ISINs of {n} (all-static output must fail; R2a dated segment/BSE evidence held)"
    caps = snap.execute("""
        SELECT count(*) FROM (SELECT upper(sector) u FROM company_industry GROUP BY 1
                              HAVING count(DISTINCT sector) > 1)""").fetchone()[0]
    assert caps == 0, f"F04: {caps} sectors still have casing-duplicate forms"
    panel_ent_set = {r[0] for r in panel_con.execute("SELECT DISTINCT entity_id FROM panel").fetchall()}
    labelled_ents = {r[0] for r in snap.execute("SELECT DISTINCT entity_id FROM company_industry").fetchall()}
    unlab_ents = {r[0] for r in snap.execute("SELECT DISTINCT entity_id FROM unlabelled_entities").fetchall()}
    # Every unlabelled row carries a reason (R2c: kept in unlabelled_entities, never dropped).
    noreason = snap.execute("""SELECT count(*) FROM unlabelled_entities
                               WHERE reason IS NULL OR trim(reason)=''""").fetchone()[0]
    assert noreason == 0, f"F04: {noreason} unlabelled_entities rows lack a reason"
    # Entities whose ISINs are all non-equity (chars 9-10 <> '01', e.g. INE0410/INE0GGX in
    # the panel) are outside the equity label universe by design (builder equity-only rule).
    try:
        nonequity_ents = {r[0] for r in snap.execute("""
            SELECT entity_id FROM isin_entity GROUP BY entity_id
            HAVING max(CASE WHEN substr(isin,8,2)='01' THEN 1 ELSE 0 END) = 0""").fetchall()}
    except Exception:
        nonequity_ents = set()
    truly_unlabelled = panel_ent_set - labelled_ents - unlab_ents - nonequity_ents
    assert not truly_unlabelled, \
        f"F04: {len(truly_unlabelled)} panel entities in neither labelled nor unlabelled tables"
    # R2: entity-level coverage >= 99% of panel entities must be LABELLED. This FAILS until
    # the BSE industry master is supplied via --bse-industry-master (csv: ISIN|scrip_code,
    # industry, sector, group, as_of_date): R2a dated held sources alone reach ~91%.
    covered = len(panel_ent_set & labelled_ents)
    coverage = covered / max(1, len(panel_ent_set))
    assert coverage >= 0.99, \
        f"F04: panel-entity label coverage {coverage:.3f} ({covered}/{len(panel_ent_set)}) < 99%; " \
        f"{len(panel_ent_set & unlab_ents)} panel entities unlabelled — supply --bse-industry-master " \
        f"(ISIN or scrip code, industry, sector, group, as_of_date) to fill them as pit=0 bse_master labels"
