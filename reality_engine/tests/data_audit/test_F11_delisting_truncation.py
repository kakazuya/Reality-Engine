"""F11 (high): panel entities that stop trading lose their horizon returns; no terminal-payout table.

Audit (audit_07_prices.py): 95 of 2,307 panel entities stopped trading before 2026-10-01
(67 in Prove); forward_panel has 380 Prove rows (2021-01..2024-11, 58 entities) with
ret_ex_12m NULL and 217 rows with ret_ex_6m NULL purely because the entity exited before
the horizon date. Fixed by a delisting_events table plus truncated horizon returns to exit.
"""
from __future__ import annotations


def test_F11_delisting_events_table_covers_exited_entities(snap):
    have = snap.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_name = 'delisting_events'"
    ).fetchone()
    assert have, (
        "F11: no delisting_events table in the snapshot "
        "(audit: 95 panel entities stopped before 2026-10-01, no terminal-payout table exists)"
    )
    n, entities = snap.execute(
        "SELECT count(*), count(DISTINCT entity_id) FROM delisting_events"
    ).fetchone()
    assert entities >= 90, f"F11: delisting_events covers {entities} entities, audit found 95 panel entities exited"
    row = snap.execute(
        "SELECT last_trade_date, exit_kind, terminal_price FROM delisting_events WHERE entity_id = 'INE001A'"
    ).fetchone()
    assert row and str(row[0])[:10] == "2023-07-12" and row[1] and row[2] and row[2] > 0, (
        f"F11: HDFC (INE001A) delisting row missing or wrong: {row}; audit last trade 2023-07-12 at 2724.3"
    )


def test_F11_panel_horizon_returns_not_null_for_exited_entities(panel_con):
    null12 = panel_con.execute("""
        SELECT count(*) FROM panel
        WHERE date BETWEEN DATE '2021-01-01' AND DATE '2024-11-30' AND ret_ex_12m IS NULL
    """).fetchone()[0]
    null6 = panel_con.execute("""
        SELECT count(*) FROM panel
        WHERE date BETWEEN DATE '2021-01-01' AND DATE '2025-05-31' AND ret_ex_6m IS NULL
    """).fetchone()[0]
    assert null12 <= 60 and null6 <= 60, (
        f"F11: Prove rows with NULL horizon return after truncation fix: ret_ex_12m={null12} "
        f"(audit 380), ret_ex_6m={null6} (audit 217); tolerance 60 covers the measured residual "
        "(52 ret_ex_12m / 47 ret_ex_6m on t260_v5 after truncation): entities alive after their "
        "horizon but missing the exact horizon session, whose return is genuinely unknown"
    )
