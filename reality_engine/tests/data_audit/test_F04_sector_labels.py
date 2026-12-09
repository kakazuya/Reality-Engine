"""F04: company_industry has no effective dates, ALL-CAPS duplicates, 747 panel entities unlabelled."""
from __future__ import annotations


def _tables(snap):
    return {r[0] for r in snap.execute("SELECT table_name FROM information_schema.tables").fetchall()}


def _cols(snap, t):
    return {r[0] for r in snap.execute(
        f"SELECT column_name FROM information_schema.columns WHERE table_name='{t}'").fetchall()}


def test_F04_canonical_sector_labels(snap, panel_con):
    tabs = _tables(snap)
    assert "company_industry" in tabs
    cols = _cols(snap, "company_industry")
    panel_ents = panel_con.execute("SELECT count(DISTINCT entity_id) FROM panel").fetchone()[0]
    if not {"effective_from", "effective_to", "label_source"} <= cols:
        n = snap.execute("SELECT count(*) FROM company_industry").fetchone()[0]
        nsec = snap.execute("SELECT count(*) FROM company_industry WHERE sector IS NULL").fetchone()[0]
        caps = snap.execute("""
            SELECT count(*) FROM (SELECT upper(sector) u FROM company_industry WHERE sector IS NOT NULL
                                  GROUP BY 1 HAVING count(DISTINCT sector) > 1)""").fetchone()[0]
        raise AssertionError(
            f"F04: company_industry missing effective_from/effective_to/label_source. Old state: {n} rows, "
            f"{nsec} NULL sector (audit: 2055 rows, 14 NULL, no effective dates), {caps} sectors with "
            f"casing-duplicate forms (audit ALL-CAPS vs Title Case), {panel_ents} panel entities "
            f"(audit: 747 of 2307 panel entities lack a label; 23680 panel rows sector NULL).")
    bad_caps = snap.execute("""
        SELECT count(*) FROM (SELECT upper(sector) u FROM company_industry WHERE sector IS NOT NULL
                              GROUP BY 1 HAVING count(DISTINCT sector) > 1)""").fetchone()[0]
    assert bad_caps == 0, f"F04: {bad_caps} sectors still have casing-duplicate forms"
    nulls = snap.execute("SELECT count(*) FROM company_industry WHERE sector IS NULL OR trim(sector)=''").fetchone()[0]
    assert nulls == 0, f"F04: {nulls} company_industry rows still have NULL/blank sector"
    undated = snap.execute("SELECT count(*) FROM company_industry WHERE effective_from IS NULL").fetchone()[0]
    assert undated == 0, f"F04: {undated} rows still lack effective_from"
