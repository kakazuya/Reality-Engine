"""F40 (T-307): delisted series joined to later listings; factor errors on resumption.

Found by the W3W5 placebo run on truth_2026-12-11 (38 daily tr_close moves >+100% or
<-60% since Dec 2020; worst DHFL INE202B01012 Rs16.6 in 2021 joined to PIRAMALFIN
INE202B01038 Rs1,323 in 2025, a 79x fake gain). Classification of all 38 rows (A relisting
join / B factor error / C genuine resumption, with evidence per row):
``F40_anomaly_classification.csv`` beside this file; the 12 class-C rows are allow-listed
in ``F40_allowlist.csv``. Must FAIL on truth_2026-12-11 and PASS on the rebuilt Silo A
(prices_2026-12-12) and on the assembled truth_2026-12-12.
"""
from __future__ import annotations

import csv
from pathlib import Path

HERE = Path(__file__).resolve().parent
GAP_SESSIONS = 180


def _allowlist() -> set[tuple[str, str]]:
    with open(HERE / "F40_allowlist.csv", newline="", encoding="utf-8") as f:
        return {(r["entity_id"], r["date"][:10]) for r in csv.DictReader(f)}


def test_F40_no_entity_spans_relisting_gap_over_180_sessions(snap):
    have = snap.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_name = 'px_daily'"
    ).fetchone()
    assert have, "F40: no px_daily table in the data under test"
    has_sih = snap.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_name = 'symbol_isin_history'"
    ).fetchone()
    # a gap >180 sessions whose far side carries a different ISIN with no linking record:
    # no split/bonus/consolidation/restructure corp action between the trades, and not the
    # same symbol carrying both ISINs in symbol_isin_history (when that table is present).
    rows = snap.execute(f"""
    WITH cal AS (
        SELECT date, row_number() OVER (ORDER BY date) - 1 AS idx
          FROM (SELECT DISTINCT date FROM px_daily)
    ), s AS (
        SELECT p.entity_id, p.date, p.isin, c.idx,
               lag(p.date) OVER w AS prev_date, lag(p.isin) OVER w AS prev_isin,
               lag(c.idx) OVER w AS prev_idx
          FROM px_daily p JOIN cal c USING (date)
        WINDOW w AS (PARTITION BY p.entity_id ORDER BY p.date)
    )
    SELECT entity_id, CAST(prev_date AS VARCHAR), CAST(date AS VARCHAR), prev_isin, isin, idx - prev_idx
      FROM s
     WHERE prev_idx IS NOT NULL AND idx - prev_idx > {GAP_SESSIONS} AND isin <> prev_isin
       AND NOT EXISTS (SELECT 1 FROM corp_action c
                        WHERE c.entity_id = s.entity_id
                          AND c.kind IN ('split', 'bonus', 'consolidation', 'restructure')
                          AND CAST(c.ex_date AS DATE) > prev_date
                          AND CAST(c.ex_date AS DATE) <= s.date)
    ORDER BY entity_id, date
    """).fetchall()
    bad = list(rows)
    if has_sih and bad:
        linked = set()
        for ent, _pd, _d, pisin, isin, _gap in bad:
            hit = snap.execute(
                "SELECT 1 FROM symbol_isin_history WHERE isin IN (?, ?) "
                "GROUP BY symbol HAVING count(DISTINCT isin) = 2 LIMIT 1",
                [pisin, isin]).fetchone()
            if hit:
                linked.add((ent, _pd, _d))
        bad = [r for r in bad if (r[0], r[1], r[2]) not in linked]
    assert not bad, (
        f"F40: {len(bad)} entity series span a >{GAP_SESSIONS}-session gap into a different, "
        f"unlinked ISIN (a delisted series joined to a later listing under the shared issuer "
        f"prefix); first cases (entity, prev_date, date, prev_isin, isin, gap_sessions): "
        f"{bad[:8]}; classification in F40_anomaly_classification.csv"
    )


def test_F40_dhfl_terminal_zero_and_series_ends_2021(snap):
    have = snap.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_name = 'delisting_events'"
    ).fetchone()
    assert have, "F40: no delisting_events table"
    row = snap.execute(
        "SELECT isin, CAST(last_trade_date AS VARCHAR), exit_kind, terminal_price, terminal_tr_close "
        "FROM delisting_events WHERE entity_id = 'INE202B' AND isin = 'INE202B01012'"
    ).fetchone()
    assert row and row[1][:10] == "2021-06-11" and row[3] == 0 and row[4] == 0, (
        f"F40: DHFL (INE202B01012) must end 2021-06-11 with terminal value 0 (equity "
        f"extinguished under the IBC resolution, shareholders got nothing); got {row}"
    )
    joined = snap.execute(
        "SELECT count(*) FROM px_daily WHERE entity_id = 'INE202B' AND isin = 'INE202B01038'"
    ).fetchone()[0]
    last = snap.execute(
        "SELECT CAST(max(date) AS VARCHAR) FROM px_daily WHERE entity_id = 'INE202B'"
    ).fetchone()[0]
    assert joined == 0 and str(last)[:10] == "2021-06-11", (
        f"F40: entity INE202B still carries DHFL prices into the PIRAMALFIN listing "
        f"(joined rows={joined}, entity last date={last}); the 2025 listing must be a "
        f"separate entity, never a continuation"
    )


def test_F40_no_unexplained_extreme_tr_moves_since_dec2020(snap, panel_con):
    # Universe = the placebo run's universe: forward-panel entities (W1_PANEL; default
    # t260_v5) with both the previous trade and the move on/after 2020-12-01. On
    # truth_2026-12-11 this reproduces the placebo's 38 rows exactly (verified 10 Dec 2026);
    # non-panel dormant microcaps have genuine >2x resumption ticks that are not F40's scope.
    total_px = snap.execute("SELECT count(*) FROM px_daily WHERE tr_close > 0").fetchone()[0]
    assert total_px >= 1_000_000, f"F40: px_daily looks empty/degenerate ({total_px} rows)"
    import pandas as pd
    ents = pd.DataFrame(
        [r[0] for r in panel_con.execute("SELECT DISTINCT entity_id FROM panel").fetchall()],
        columns=["entity_id"])
    assert len(ents) >= 1000, f"F40: panel universe unexpectedly small ({len(ents)} entities)"
    snap.register("_f40_panel_ents", ents)
    try:
        rows = snap.execute("""
        WITH s AS (
            SELECT p.entity_id, p.date, p.tr_close,
                   lag(p.tr_close) OVER w AS prev_tr, lag(p.date) OVER w AS prev_date
              FROM px_daily p JOIN _f40_panel_ents e ON e.entity_id = p.entity_id
             WHERE p.tr_close > 0
            WINDOW w AS (PARTITION BY p.entity_id ORDER BY p.date)
        )
        SELECT entity_id, CAST(date AS VARCHAR), prev_tr, tr_close, tr_close / prev_tr - 1
          FROM s
         WHERE prev_tr > 0 AND date >= DATE '2020-12-01' AND prev_date >= DATE '2020-12-01'
           AND (tr_close / prev_tr > 2.0 OR tr_close / prev_tr < 0.4)
        ORDER BY entity_id, date
        """).fetchall()
    finally:
        snap.unregister("_f40_panel_ents")
    allow = _allowlist()
    bad = [r for r in rows if (r[0], str(r[1])[:10]) not in allow]
    assert not bad, (
        f"F40: {len(bad)} daily tr_close moves >+100% or <-60% since 2020-12-01 are neither "
        f"fixed at source nor in the evidenced class-C allow-list ({len(allow)} rows in "
        f"F40_allowlist.csv); first cases (entity, date, prev_tr, tr, ret): {bad[:10]}; "
        f"classification in F40_anomaly_classification.csv"
    )
