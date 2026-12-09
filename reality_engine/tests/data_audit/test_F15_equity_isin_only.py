"""F15 (high): non-equity ISINs admitted by the loose equity regex.

Audit (findings F15 on truth_2026-12-08): EQUITY_ISIN_RE accepts any 2 digits at
positions 8-9, admitting 3,124 non-equity ISINs into isin_entity (2,108 type 07,
532 type 20, 334 type 08, 63 type 09, 39 type 04, 19 type 13, 11 type 23, 10 type 03,
4 type 25, 3 type 11, 1 type 10) and 12,109 non-'01' rows into px_daily, including
1,714 rows of the dummy INE111111111. The one kept exception is security type 13 rows
of an issuer that also has a '01' line (HDFC's 423 NSE rows under INE001A13049,
ordinary shares with a mis-typed ISIN; WF-01) - bounded here at 2,000 rows / 10 issuers
so the exception cannot swallow the rule (checker defect 4). Missing tables fail.
"""
from __future__ import annotations

NON_EQUITY_TYPES = ('03', '04', '07', '08', '09', '10', '11', '20', '23', '25')
TYPE13_MAX_ROWS = 2000
TYPE13_MAX_ISSUERS = 10


def test_F15_no_dummy_or_non_equity_rows_in_px_daily(snap):
    have = snap.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_name = 'px_daily'").fetchone()
    assert have, "F15: px_daily is missing from the snapshot (dropping tables must not pass)"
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
    t13_rows, t13_issuers = snap.execute("""
        SELECT count(*), count(DISTINCT substr(isin, 1, 7)) FROM px_daily
        WHERE substr(isin, 8, 2) = '13'
    """).fetchone()
    assert dummy == 0 and non_equity == 0 and ent20 == 0 \
        and t13_rows <= TYPE13_MAX_ROWS and t13_issuers <= TYPE13_MAX_ISSUERS, (
        f"F15: px_daily still carries dummy INE111111111 rows={dummy} (audit 1714), "
        f"non-'01'/non-'13' rows={non_equity} (audit 12109-423=11686), sec_type 20 rows={ent20}, "
        f"type-13 exception rows={t13_rows} across {t13_issuers} issuers "
        f"(audit 423 rows / 1 issuer HDFC; bounds {TYPE13_MAX_ROWS}/{TYPE13_MAX_ISSUERS})"
    )

MIN_EQUITY_ISINS = 5000


def test_F15_isin_entity_is_equity_only(snap):
    have = snap.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_name = 'isin_entity'"
    ).fetchone()
    assert have, ("F15: isin_entity is missing from the snapshot "
                  "(audit: 3,124 non-equity ISINs mapped; dropping the table must not pass)")
    types = ",".join(f"'{t}'" for t in NON_EQUITY_TYPES)
    bad = snap.execute(f"""
        SELECT count(*) FROM isin_entity
        WHERE isin = 'INE111111111' OR substr(isin, 8, 2) IN ({types})
    """).fetchone()[0]
    good = snap.execute("SELECT count(*) FROM isin_entity WHERE substr(isin, 8, 2) = '01'").fetchone()[0]
    assert good >= MIN_EQUITY_ISINS, (
        f"F15: isin_entity holds only {good} equity (type 01) ISINs, minimum {MIN_EQUITY_ISINS} "
        "(old data: 7,940); an emptied or blanked table must not pass"
    )
    assert bad == 0, (
        f"F15: isin_entity still maps {bad} non-equity ISINs (types "
        f"{'/'.join(NON_EQUITY_TYPES)}; audit: 2108 type07 + 532 type20 + 334 type08 + 63 type09 "
        "+ 39 type04 + 11 type23 + 10 type03 + 4 type25 + 3 type11 + 1 type10)"
    )
