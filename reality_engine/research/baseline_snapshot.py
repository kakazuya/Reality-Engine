"""Read-only baseline price adapter. The audit entry point only counts and describes."""
import csv
from argparse import ArgumentParser
from bisect import bisect_right
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from math import isfinite
from pathlib import Path

import duckdb

from .baseline_inputs import Bar, INDEX_NAMES, local
from .baseline_replay import BlockedReturn, from_levels

FIRST = date(2019, 1, 1)
LAST = date(2026, 12, 31)
ADJUSTED = ("adj_open", "adj_high", "adj_low", "adj_close", "adj_volume", "tr_close")
REQUIRED = {
    "px_daily": {"entity_id": "VARCHAR", "isin": "VARCHAR", "date": "DATE",
                 "volume": "BIGINT", "value_inr": "DOUBLE",
                 **dict.fromkeys(ADJUSTED, "DOUBLE")},
    "index_tri": dict(index_name="VARCHAR", date="VARCHAR", tri="DOUBLE", method="VARCHAR"),
}
ACTION_FIELDS = {"entity_id", "trade_date", "kind", "factor"}


@contextmanager
def snapshot(path):
    with duckdb.connect(str(Path(path).resolve(strict=True)), read_only=True,
                        config={"threads": 1, "memory_limit": "256MB", "enable_external_access": False}) as db:
        yield db


def has_builtin_breaks(db) -> bool:
    """True when the snapshot was built with built-in price-break handling (table ``main.price_break``)."""
    return bool(
        db.execute(
            "SELECT 1 FROM duckdb_tables() WHERE database_name = current_database() AND table_name = 'price_break' LIMIT 1"
        ).fetchone()
    )


def read_actions_from_snapshot(db) -> dict:
    """Read built-in ``break`` dates from ``main.price_break`` (no factor multiplication)."""
    breaks = defaultdict(set)
    for entity, day in db.execute("SELECT entity_id, trade_date FROM main.price_break WHERE kind = 'break'").fetchall():
        breaks[str(entity).strip()].add(day)
    return {e: Actions({}, frozenset(days)) for e, days in breaks.items()}


def schema_counts(path, actions=None):
    """The only CLI operation. No price projection, aggregation of values or joins."""
    report = {}
    with snapshot(path) as db:
        for table, required in REQUIRED.items():
            columns = {r[0]: r[1] for r in db.execute(f"DESCRIBE main.{table}").fetchall()}
            if not required.items() <= columns.items():
                raise ValueError(f"incompatible schema for {table}")
            report[table] = db.execute(f"SELECT count(*) FROM main.{table}").fetchone()[0]
        builtin = has_builtin_breaks(db)
        if builtin:
            if actions is not None:
                raise ValueError("snapshot already has built-in price_break; do not pass external price_breaks.csv")
            report["price_breaks"] = db.execute("SELECT count(*) FROM main.price_break").fetchone()[0]
            if not report["px_daily"] or not report["index_tri"]:
                raise ValueError("empty input")
            return report
    if actions is None:
        raise ValueError("external price_breaks.csv required for snapshot without built-in price_break")
    with Path(actions).open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.reader(stream)
        if not ACTION_FIELDS <= set(next(rows, ())):
            raise ValueError("incomplete action schema")
        report["price_breaks"] = sum(1 for _ in rows)
    if not all(report.values()):
        raise ValueError("empty input")
    return report


@dataclass(frozen=True)
class Actions:
    factors: dict
    breaks: frozenset


def read_actions(path):
    """An explicit break dominates a co-dated numeric factor, never multiply it."""
    factors, breaks = defaultdict(dict), defaultdict(set)
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream)
        if not ACTION_FIELDS <= set(rows.fieldnames or ()):
            raise ValueError("missing action field")
        for row in rows:
            entity = row["entity_id"].strip()
            day = date.fromisoformat(row["trade_date"])
            if not entity:
                raise ValueError("empty entity")
            if row["kind"] == "break":
                breaks[entity].add(day)
            elif row["kind"] in ("rights", "restructure"):
                factor = float(row["factor"])
                if not isfinite(factor) or factor <= 0 or day in factors[entity]:
                    raise ValueError("invalid or duplicate factor")
                factors[entity][day] = factor
            else:
                raise ValueError("unknown action")
    if not factors and not breaks:
        raise ValueError("empty actions")
    return {e: Actions({d: x for d, x in factors[e].items() if d not in breaks[e]},
                       frozenset(breaks[e])) for e in factors.keys() | breaks.keys()}


@dataclass(frozen=True)
class History:
    entity_id: str
    isins: dict
    bars: dict
    adjusted: dict


def load_history(db, actions, entity, through, known_at):
    """Load one continuous entity through a dated cutoff. Never join by ticker.

    known_at(entity, date) must supply the verified vintage timestamp.
    The action on day d belongs to the interval ending on d.
    """
    cutoff = local(through)
    last = min(cutoff.date(), LAST)
    if has_builtin_breaks(db):
        if actions is not None and any(a.factors for a in actions.values()):
            raise ValueError("snapshot already has built-in price_break; external factor list would double-apply")
        if actions is None:
            actions = read_actions_from_snapshot(db)
    elif actions is None:
        raise ValueError("external actions required for snapshot without built-in price_break")
    action = actions.get(entity, Actions({}, frozenset()))
    rows = db.execute("""
        SELECT date, isin, value_inr, volume, adj_open, adj_high, adj_low,
               adj_close, adj_volume, tr_close
        FROM main.px_daily WHERE entity_id = ? AND date BETWEEN ? AND ? ORDER BY date
    """, [entity, FIRST, last]).fetchall()
    by_day = {}
    for day, isin, value, volume, *levels in rows:
        if day in by_day:
            raise ValueError("ambiguous entity session")
        by_day[day] = (isin, value, volume, levels, local(known_at(entity, day)))
    dates = sorted(d for d in action.factors if FIRST <= d <= last)
    if any(d not in by_day for d in dates):
        raise ValueError("factor without corresponding trade")
    # Use a factor only once the actual ex-session level is available.
    factors = {d: action.factors[d] for d in dates if by_day[d][-1] <= cutoff}
    boundaries = sorted(action.breaks)
    adjusted, bars, isins = {}, {}, {}
    scale = 1.0
    for day in reversed(by_day):
        levels = by_day[day][3]
        adjusted[day] = {k: None if v is None else v * scale for k, v in zip(ADJUSTED, levels)}
        scale *= factors.get(day, 1.0)
        if not isfinite(scale) or scale <= 0:
            raise ValueError("unsafe cumulative factor")
    previous = None
    pauses = 0
    for day, (isin, value, volume, _, known) in by_day.items():
        if known > cutoff:
            del adjusted[day]
            continue
        if not isin:
            raise ValueError("missing dated ISIN")
        isins[day] = isin
        traded = volume is not None and volume > 0
        if traded:
            if previous and (day-previous).days > 30:
                pauses += 1
            previous = day
        level = adjusted[day]["tr_close"]
        valid = traded and level is not None and isfinite(level) and level > 0
        bars[day] = Bar(known, level if valid else float("nan"), value, valid,
                        bisect_right(boundaries, day), pauses, volume == 0 and value == 0,
                        volume == 0 and value != 0)
    return History(entity, isins, bars, adjusted)


def load_indices(db, through, known_at):
    aliases = {name.upper(): name for name in INDEX_NAMES}
    result = {name: {} for name in INDEX_NAMES}
    for raw, day, tri in db.execute("""
        SELECT index_name, CAST(date AS DATE), tri FROM main.index_tri
        WHERE upper(index_name) IN (SELECT unnest(?))
          AND CAST(date AS DATE) BETWEEN ? AND ?
    """, [list(aliases), FIRST, min(local(through).date(), LAST)]).fetchall():
        name = aliases[raw.upper()]
        known = local(known_at(name, day))
        if known > through:
            continue
        if day in result[name]:
            raise ValueError("ambiguous index session")
        if tri is not None:
            result[name][day] = Bar(known, tri)
    return result


def resolve_counted(counts: Counter, calendar, origin, anchor, history, indices, known_at):
    """Count each request exactly once. Combined barriers retain both reasons."""
    def record(reason):
        counts[origin.horizon, reason] += 1

    if history.isins.get(local(origin.features.cutoff).date()) != origin.features.isin:
        record("missing_or_mismatched_isin")
        return None
    try:
        result = from_levels(calendar, origin, anchor, history.bars, indices, known_at)
    except BlockedReturn as exc:
        record("+".join(exc.reasons))
        return None
    record("resolved" if result else "pending_or_missing_price")
    return result


if __name__ == "__main__":
    parser = ArgumentParser(description="Validate schema and count rows only")
    parser.add_argument("snapshot")
    parser.add_argument("actions", nargs="?", default=None)
    args = parser.parse_args()
    print(schema_counts(args.snapshot, args.actions))
