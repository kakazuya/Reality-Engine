"""F15 (high): non-equity ISINs admitted by the loose equity regex.

Audit (findings F15 on truth_2026-12-08): EQUITY_ISIN_RE accepts any 2 digits at
positions 8-9, admitting 3,124 non-equity ISINs into isin_entity (2,108 type 07,
532 type 20, 334 type 08, 63 type 09, 39 type 04, 19 type 13) and 12,109 non-'01'
rows into px_daily, including 1,714 rows of the dummy INE111111111. The one kept
exception is security type 13 rows of an issuer that also has a '01' line (HDFC's
423 NSE rows under INE001A13049, ordinary shares with a mis-typed ISIN; WF-01).
"""
from __future__ import annotations


def test_F15_no_dummy_or_non_equity_rows_in_px_daily(snap):
    dummy = snap.execute(
        "SELECT count(*) FROM px_daily WHERE isin = 'INE111111111'"
    ).fetchone()[0]
    non_equity = snap.execute("""
        SELECT count(*) FROM px_daily
        WHERE substr(isin, 8, 2) <> '01' AND substr(isin, 8, 2) NOT IN ('13')
    """).fetchone()[0]
    ent20 = snap.execute(
        "SELECT count(*) FROM px_daily WHERE substr(isin, 8, 2) = '20'"
    ).fetchone()[0]
    assert dummy == 0 and non_equity == 0 and ent20 == 0, (
        f"F15: px_daily still carries dummy INE111111111 rows={dummy} (audit 1714), "
        f"non-'01'/non-'13' rows={non_equity} (audit 12109-423=11686), sec_type 20 rows={ent20}"
    )


def test_F15_isin_entity_is_equity_only(snap):
    have = snap.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_name = 'isin_entity'"
    ).fetchone()
    if not have:
        return
    bad = snap.execute("""
        SELECT count(*) FROM isin_entity
        WHERE isin = 'INE111111111' OR substr(isin, 8, 2) IN ('07', '08', '09', '20', '23', '25')
    """).fetchone()[0]
    assert bad == 0, (
        f"F15: isin_entity still maps {bad} debenture/debt/rights/REIT ISINs "
        "(audit: 2108 type07 + 532 type20 + 334 type08 + 63 type09 + 11 type23 + 4 type25)"
    )
