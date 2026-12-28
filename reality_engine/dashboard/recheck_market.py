"""Independent recompute check: 30 random Market-tab figures, straight from
the source tables with separate SQL, compared against the dashboard backend.

Run: python -m reality_engine.dashboard.recheck_market [--seed N] [--db PATH]
Exit 1 if any sampled figure disagrees. This path deliberately shares no
windowing code with market.py, so a bug there cannot hide here. The 30
figures cover every Market block: indexes (last close, day change, 3 months,
1 year, position in 3m and 1y range), FII/DII cash, NSE and BSE delivery
share, and breadth.
"""
from __future__ import annotations

import argparse
import calendar
import random
import sys
from datetime import date
from pathlib import Path

from reality_engine.dashboard import market as market_mod
from reality_engine.db.readonly import connect_ro

TABLES = {"NSE": "mkt_nse_index_daily", "BSE": "mkt_bse_index_daily"}


def _minus_months(day: str, months: int) -> str:
    d = date.fromisoformat(day)
    total = d.year * 12 + (d.month - 1) - months
    y, m0 = divmod(total, 12)
    m = m0 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1])).isoformat()


def _close_on_or_before(con, table, name, day):
    row = con.execute(
        f"SELECT close FROM {table} WHERE TRIM(index_name) = ? AND date <= ? "
        "ORDER BY date DESC LIMIT 1", (name, day)).fetchone()
    return row[0] if row else None


def _range_pos(con, table, name, as_of, months):
    target = _minus_months(as_of, months)
    row = con.execute(
        f"SELECT MAX(high), MIN(low) FROM {table} "
        "WHERE TRIM(index_name) = ? AND date > ? AND date <= ?",
        (name, target, as_of)).fetchone()
    hi, lo = row[0], row[1]
    last = _close_on_or_before(con, table, name, as_of)
    if hi is None or lo is None or hi <= lo or last is None:
        return None
    return (last - lo) / (hi - lo) * 100.0


def recheck(db_path, seed: int = 20261223, n_figures: int = 30) -> list[str]:
    snap = market_mod.get_market_snapshot(db_path)
    con = connect_ro(market_mod.resolve_db_path(db_path), timeout_s=30)
    rng = random.Random(seed)
    live = [r for r in snap.indexes if not r.stopped]
    index_pool: list[tuple[str, float, float]] = []
    for row in rng.sample(live, min(15, len(live))):
        table = row.source_table
        last_close = _close_on_or_before(con, table, row.name, row.as_of)
        index_pool.append((f"{row.exchange} {row.name} last close {row.as_of}",
                           float(row.close), float(last_close)))
        prev = con.execute(
            f"SELECT close FROM {table} WHERE TRIM(index_name) = ? AND date < ? "
            "ORDER BY date DESC LIMIT 1", (row.name, row.as_of)).fetchone()
        if prev and row.day_change_pct is not None:
            index_pool.append((f"{row.exchange} {row.name} day change",
                               row.day_change_pct, (last_close / prev[0] - 1) * 100))
        base3 = _close_on_or_before(con, table, row.name, _minus_months(row.as_of, 3))
        if base3 and row.window_3m.change_pct is not None:
            index_pool.append((f"{row.exchange} {row.name} 3m change",
                               row.window_3m.change_pct, (last_close / base3 - 1) * 100))
        base1 = _close_on_or_before(con, table, row.name, _minus_months(row.as_of, 12))
        if base1 and row.window_1y.change_pct is not None:
            index_pool.append((f"{row.exchange} {row.name} 1y change",
                               row.window_1y.change_pct, (last_close / base1 - 1) * 100))
        if row.window_3m.range_position_pct is not None:
            pos = _range_pos(con, table, row.name, row.as_of, 3)
            if pos is not None:
                index_pool.append((f"{row.exchange} {row.name} 3m range position",
                                   row.window_3m.range_position_pct, pos))
        if row.window_1y.range_position_pct is not None:
            pos = _range_pos(con, table, row.name, row.as_of, 12)
            if pos is not None:
                index_pool.append((f"{row.exchange} {row.name} 1y range position",
                                   row.window_1y.range_position_pct, pos))
    rng.shuffle(index_pool)

    other: list[tuple[str, float, float]] = []
    for row in rng.sample(snap.fii_dii, min(2, len(snap.fii_dii))):
        got = con.execute(
            "SELECT fii_net_cr, dii_net_cr FROM mkt_fii_dii_cash WHERE date = ?",
            (row.date,)).fetchone()
        other.append((f"FII net {row.date}", float(row.fii_net_cr), float(got[0])))
        other.append((f"DII net {row.date}", float(row.dii_net_cr), float(got[1])))
    for row in rng.sample(snap.delivery_bse, min(1, len(snap.delivery_bse))):
        tot = con.execute(
            "SELECT SUM(deliverable_qty), SUM(volume) FROM mkt_bse_delivery_daily "
            "WHERE date = ?", (row.date,)).fetchone()
        other.append((f"BSE delivery share {row.date}",
                      row.delivery_share_pct, tot[0] / tot[1] * 100))
    for row in rng.sample(snap.delivery_nse, min(1, len(snap.delivery_nse))):
        tot = con.execute(
            "SELECT SUM(deliverable_qty), SUM(volume) FROM mkt_nse_full_daily "
            "WHERE date = ? AND series IN ('EQ','BE')", (row.date,)).fetchone()
        other.append((f"NSE delivery share {row.date}",
                      row.delivery_share_pct, tot[0] / tot[1] * 100))
    for row in rng.sample(snap.breadth, min(2, len(snap.breadth))):
        adv = con.execute(
            "SELECT COUNT(*) FROM mkt_nse_full_daily WHERE date = ? "
            "AND series IN ('EQ','BE') AND prev_close IS NOT NULL AND close > prev_close",
            (row.date,)).fetchone()[0]
        dec = con.execute(
            "SELECT COUNT(*) FROM mkt_nse_full_daily WHERE date = ? "
            "AND series IN ('EQ','BE') AND prev_close IS NOT NULL AND close < prev_close",
            (row.date,)).fetchone()[0]
        other.append((f"breadth advances {row.date}", float(row.advances), float(adv)))
        other.append((f"breadth declines {row.date}", float(row.declines), float(dec)))

    need_index = max(0, n_figures - len(other))
    checks = (other + index_pool[:need_index])[:n_figures]
    lines = [f"seed={seed} figures_checked={len(checks)}"]
    failures = 0
    for label, got, expect in checks:
        ok = abs(got - expect) <= max(1e-6, abs(expect) * 1e-9)
        if not ok:
            failures += 1
        lines.append(f"{'PASS' if ok else 'FAIL'} {label}: dashboard={got} recomputed={expect}")
    lines.append(f"RESULT {'PASS' if failures == 0 else 'FAIL'} failures={failures}")
    con.close()
    return lines


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Recompute 30 Market figures from source tables")
    parser.add_argument("--db", default=None)
    parser.add_argument("--seed", type=int, default=20261223)
    parser.add_argument("--out", default=None, help="also write the report here")
    args = parser.parse_args(argv)
    lines = recheck(args.db, seed=args.seed)
    text = "\n".join(lines)
    print(text)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    return 0 if lines[-1].startswith("RESULT PASS") else 1


if __name__ == "__main__":
    sys.exit(main())
