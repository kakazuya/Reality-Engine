"""F22 (+F39): ar_facts/deck_facts unit, label and synthetic-ISIN chaos.

Audit (audit_05/audit_08/F22): ar_facts 74,743 distinct unit strings, 3,603,616
NULL/blank units (11.11%), 109,226 period strings, truncated basis values
('standalone|consolida', 'standalone|-'), 5,996 synthetic-ISIN rows (4 ar_docs)
copied into DuckDB; deck_facts 105,654 distinct units, 2,908,226 '-' units.

Clean state (added during snapshot/silo build, never by editing ar_facts.db):
unit_norm + scale_mult + basis_norm + period_norm on ar_facts (unit/scale/period
on deck_facts), unit_norm non-NULL wherever a real unit was stated, no basis_norm
containing '|', and zero synthetic-ISIN rows in ar_docs/ar_facts.
"""
from __future__ import annotations


def _cols(snap, table):
    return {r[0] for r in snap.execute(
        f"SELECT column_name FROM information_schema.columns WHERE table_name='{table}'").fetchall()}


def test_F22_ar_deck_normalized_columns(snap):
    ar_cols, dk_cols = _cols(snap, "ar_facts"), _cols(snap, "deck_facts")
    synth = snap.execute("""
        SELECT (SELECT count(*) FROM ar_facts WHERE isin LIKE 'INE_AUTO%' OR isin LIKE 'PHASE5%' OR isin LIKE 'DEMO%'),
               (SELECT count(*) FROM ar_docs WHERE isin LIKE 'INE_AUTO%' OR isin LIKE 'PHASE5%' OR isin LIKE 'DEMO%'),
               (SELECT count(DISTINCT unit) FROM ar_facts),
               (SELECT count(*) FROM ar_facts WHERE unit IS NULL OR trim(unit)='')
    """).fetchone()
    need_ar = {"unit_norm", "scale_mult", "basis_norm", "period_norm"}
    need_dk = {"unit_norm", "scale_mult", "period_norm"}
    if not need_ar <= ar_cols or not need_dk <= dk_cols:
        raise AssertionError(
            f"F22: ar_facts missing {sorted(need_ar - ar_cols)}, deck_facts missing {sorted(need_dk - dk_cols)}. "
            f"Raw defects: synthetic ar_facts/doc rows={synth[0]}/{synth[1]} (audit 5996/4), "
            f"distinct ar units={synth[2]} (audit 74743), NULL/blank ar units={synth[3]} (audit 3603616). "
            f"Add canonical normalized columns during snapshot build; exclude synthetic ISINs.")
    bad_synth = snap.execute("""
        SELECT (SELECT count(*) FROM ar_facts WHERE isin LIKE 'INE_AUTO%' OR isin LIKE 'PHASE5%' OR isin LIKE 'DEMO%'),
               (SELECT count(*) FROM ar_docs WHERE isin LIKE 'INE_AUTO%' OR isin LIKE 'PHASE5%' OR isin LIKE 'DEMO%')
    """).fetchone()
    assert bad_synth == (0, 0), f"F22: synthetic-ISIN rows remain in ar_facts/ar_docs: {bad_synth}"
    unnormed = snap.execute("""
        SELECT (SELECT count(*) FROM ar_facts WHERE unit IS NOT NULL AND trim(unit)<>'' AND trim(unit)<>'-' AND unit_norm IS NULL),
               (SELECT count(*) FROM deck_facts WHERE unit IS NOT NULL AND trim(CAST(unit AS VARCHAR))<>'' AND trim(CAST(unit AS VARCHAR))<>'-' AND unit_norm IS NULL),
               (SELECT count(*) FROM ar_facts WHERE basis_norm LIKE '%|%')
    """).fetchone()
    assert unnormed[0] == 0, f"F22: {unnormed[0]} ar_facts rows have a stated unit but NULL unit_norm"
    assert unnormed[1] == 0, f"F22: {unnormed[1]} deck_facts rows have a stated unit but NULL unit_norm"
    assert unnormed[2] == 0, f"F22: {unnormed[2]} ar_facts rows keep truncated '|' basis_norm values"
