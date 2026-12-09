"""F14 (high): missing NSE sessions, rights-entitlement rows in px_nse, NSE/BSE divergence.

Audit (audit_07_prices.py, audit_13_verify_details.py on truth_2026-12-08): Monday
2022-08-08 is in NIFTY 500 but absent from NSE px_daily; weekend special sessions
2019-10-27, 2020-02-01, 2020-11-14 likewise. px_nse_adj keeps 912 rights-entitlement
(sec_type 20) rows; all 150 same-day NSE/BSE closes differing by >50% with both sides
>= Rs 1 Cr (2021+) are -RE rows priced against the ordinary share on BSE.
"""
from __future__ import annotations

SPECIAL_SESSIONS = ["2019-10-27", "2020-02-01", "2020-11-14", "2022-08-08"]


def test_F14_nse_sessions_present(snap):
    missing = []
    for d in SPECIAL_SESSIONS:
        n = snap.execute(
            f"SELECT count(*) FROM px_daily WHERE exch = 'NSE' AND date = DATE '{d}'"
        ).fetchone()[0]
        if n < 1000:
            missing.append((d, n))
    assert not missing, (
        f"F14: NSE special/missing sessions still absent or thin in px_daily: {missing}; "
        "audit found 0 NSE rows on 2019-10-27, 2020-02-01, 2020-11-14 and 2022-08-08 "
        "(all present in NIFTY 500 / BSE)"
    )


def test_F14_no_rights_entitlement_rows_in_px_nse(snap):
    for tbl in ("px_nse", "px_nse_adj"):
        have = snap.execute(
            f"SELECT 1 FROM information_schema.tables WHERE table_name = '{tbl}'"
        ).fetchone()
        if not have:
            continue
        n = snap.execute(
            f"SELECT count(*) FROM {tbl} WHERE substr(isin, 8, 2) = '20'"
        ).fetchone()[0]
        assert n == 0, f"F14: {n} sec_type='20' rights-entitlement rows remain in {tbl} (audit: 912)"


def test_F14_liquid_nse_bse_divergence_small(snap):
    have = snap.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_name = 'px_bse_adj'"
    ).fetchone()
    if not have:
        return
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
