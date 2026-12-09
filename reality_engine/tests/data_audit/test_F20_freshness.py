"""F20: snapshot freshness -- research tables lagging the snapshot date.

Audit (F20): circuit_hits/price_bands stop 2026-09-22, deck_facts 2026-09-29,
ar_docs/ar_facts 2026-10-08, cc_docs 2026-10-14, policy_events 2026-10-16,
board_meetings 2026-11-14 (audit), results_filings 2026-11-15, bse_ann 2026-11-16,
shp_index 2026-11-03, against prices through 2026-12-04.

Clean state: the snapshot builder writes a freshness table (max known_at_utc and lag
vs the newest research table) and every core research table lags by <=60 days after
one catch-up ingestion pass (commands listed in docs/research/REBUILD_2026-12.md).
"""
from __future__ import annotations

TABLES = ["results_filings", "results_key", "shp_index", "ar_docs", "ar_facts", "deck_facts",
          "cc_docs", "bse_ann", "circuit_hits", "price_bands", "policy_events", "board_meetings"]


def test_F20_snapshot_freshness(snap):
    tables = {r[0] for r in snap.execute("SELECT table_name FROM information_schema.tables").fetchall()}
    lags = {}
    for t in TABLES:
        if t in tables:
            lags[t] = snap.execute(f"SELECT max(known_at_utc) FROM {t}").fetchone()[0]
    if "freshness" not in tables:
        newest = max(v for v in lags.values() if v is not None)
        lag_days = {t: (newest - v).days for t, v in lags.items() if v is not None}
        raise AssertionError(
            f"F20: snapshot has no freshness table. Lag vs newest research table ({newest}): {lag_days}. "
            f"Audit: circuit_hits/price_bands stop 2026-09-22, deck_facts 2026-09-29, ar_* 2026-10-08. "
            f"Add freshness check to the snapshot builder and run catch-up ingesters before the rebuild.")
    rows = snap.execute("SELECT table_name, lag_days FROM freshness").fetchall()
    bad = {t: d for t, d in rows if t in TABLES and d is not None and d > 60}
    assert not bad, f"F20: tables lagging >60d in freshness table: {bad} (audit lags 19-77d vs 2026-12-08)"
