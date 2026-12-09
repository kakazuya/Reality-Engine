"""F14 (high): missing NSE sessions, rights-entitlement rows in px_nse, NSE/BSE divergence.

Audit (audit_07_prices.py, audit_13_verify_details.py on truth_2026-12-08): Monday
2022-08-08 is in NIFTY 500 but absent from NSE px_daily; weekend special sessions
2019-10-27, 2020-02-01, 2020-11-14 likewise. px_nse_adj keeps 912 rights-entitlement
(sec_type 20) rows; all 150 same-day NSE/BSE closes differing by >50% with both sides
>= Rs 1 Cr (2021+) are -RE rows priced against the ordinary share on BSE.

The four sessions are NOT held in the raw tree (searched 9 Dec 2026), so from held inputs a
correct rebuild lists each in missing_nse_sessions (status 'not_held', src_file = the free
NSE archive file to restore) instead of having the rows. The sessions test passes per date
when EITHER the rows are present OR the date is explicitly listed with its needed file
(checker defect 4); it fails when a date is silently absent. Held-file backfill (e.g. the
2026-11 sec_bhavdata_full files) is exercised by the unit tests against the real layouts.
Missing px tables fail (no vacuous pass by dropping tables).
"""
from __future__ import annotations

SPECIAL_SESSIONS = {
    "2019-10-27": "cm27OCT2019bhav.csv.zip",
    "2020-02-01": "cm01FEB2020bhav.csv.zip",
    "2020-11-14": "cm14NOV2020bhav.csv.zip",
    "2022-08-08": "cm08AUG2022bhav.csv.zip",
}


def _must_have(snap, table):
    have = snap.execute(
        f"SELECT 1 FROM information_schema.tables WHERE table_name = '{table}'"
    ).fetchone()
    assert have, f"F14: table {table} is missing from the snapshot (dropping tables must not pass)"


def test_F14_nse_sessions_present(snap):
    _must_have(snap, "px_daily")
    _must_have(snap, "missing_nse_sessions")
    listed = {str(r[0])[:10]: {str(r[1]), str(r[2])} for r in snap.execute(
        "SELECT date, src_file, status FROM missing_nse_sessions").fetchall()}
    bad = []
    for d, fname in SPECIAL_SESSIONS.items():
        n = snap.execute(
            f"SELECT count(*) FROM px_daily WHERE exch = 'NSE' AND date = DATE '{d}'"
        ).fetchone()[0]
        if n >= 1000:
            continue
        entry = listed.get(d) or set()
        if fname in entry or any(fname in s for s in entry):
            continue  # explicitly not held, with the exact free archive file named
        bad.append((d, n, sorted(entry)))
    assert not bad, (
        f"F14: NSE special sessions neither present nor explicitly listed in "
        f"missing_nse_sessions with the needed file: {bad}; audit found 0 NSE rows on "
        "2019-10-27, 2020-02-01, 2020-11-14 and 2022-08-08 (all present in NIFTY 500 / BSE). "
        "Needed free files: https://nsearchives.nseindia.com/content/historical/EQUITIES/"
        "{YYYY}/{MON}/cm{DD}{MON}{YYYY}bhav.csv.zip (or sec_bhavdata_full_DDMMYYYY.csv from "
        "https://nsearchives.nseindia.com/products/content/)"
    )


def test_F14_no_rights_entitlement_rows_in_px_nse(snap):
    for tbl in ("px_nse", "px_nse_adj"):
        _must_have(snap, tbl)
        n = snap.execute(
            f"SELECT count(*) FROM {tbl} WHERE substr(isin, 8, 2) = '20'"
        ).fetchone()[0]
        rows = snap.execute(f"SELECT count(*) FROM {tbl}").fetchone()[0]
        assert rows >= 6_000_000, f"F14: {tbl} has only {rows} rows (truth_2026-12-08: 7,790,544); looks blanked"
        assert n == 0, f"F14: {n} sec_type='20' rights-entitlement rows remain in {tbl} (audit: 912)"


def test_F14_liquid_nse_bse_divergence_small(snap):
    _must_have(snap, "px_bse_adj")
    _must_have(snap, "px_nse_adj")
    n = snap.execute("""
        WITH nn AS (SELECT entity_id, date, close, value_inr FROM px_nse_adj
                    WHERE entity_id IS NOT NULL AND close > 0 AND date >= DATE '2021-01-01'),
             bb AS (SELECT entity_id, date, close, value_inr FROM px_bse_adj
                    WHERE entity_id IS NOT NULL AND close > 0)
        SELECT count(*) FROM nn JOIN bb USING (entity_id, date)
        WHERE nn.value_inr >= 1e7 AND bb.value_inr >= 1e7 AND abs(nn.close / bb.close - 1) > 0.5
    """).fetchone()[0]
    assert n <= 5, (
        f"F14: {n} liquid same-day NSE/BSE closes differ by >50% (2021+); audit found 150, "
        "all rights-entitlement (-RE) rows; tolerance 5 for genuine stale-price accidents"
    )
