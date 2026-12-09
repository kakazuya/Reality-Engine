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
    caps = snap.execute("""
        SELECT count(*) FROM (SELECT upper(sector) u FROM company_industry GROUP BY 1
                              HAVING count(DISTINCT sector) > 1)""").fetchone()[0]
    assert caps == 0, f"F04: {caps} sectors still have casing-duplicate forms"
    panel_ent_set = {r[0] for r in panel_con.execute("SELECT DISTINCT entity_id FROM panel").fetchall()}
    labelled_ents = {r[0] for r in snap.execute("SELECT DISTINCT entity_id FROM company_industry").fetchall()}
    unlab_ents = {r[0] for r in snap.execute("SELECT DISTINCT entity_id FROM unlabelled_entities").fetchall()}
    truly_unlabelled = panel_ent_set - labelled_ents - unlab_ents
    assert not truly_unlabelled, \
        f"F04: {len(truly_unlabelled)} panel entities in neither labelled nor unlabelled tables"
    assert len(panel_ent_set & unlab_ents) <= max(5, panel_ents // 100), \
        f"F04: {len(panel_ent_set & unlab_ents)} panel entities unlabelled exceeds 1% tolerance of {panel_ents}"
