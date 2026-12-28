"""Second-order investor-presentation alignment and calculation layer (side SQLite store only).

Public API:
    open_store / DEFAULT_DB / guard_side_path
    ingest_rows / ingest_labeled_jsonl / ingest_pages / ingest_pages_jsonl / ingest_ans2 / stats
    trend / delta / growth_yoy / growth_qoq / cagr
    guidance_vs_actual / quarter_diff / peer_compare / peer_rank / derived_ratio / derived_share
    calculate_tool.calculate (the engine behind `deck_ask.py`'s fifth tool, `calculate`)
    to_jsonable
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from reality_engine.scripts.deck_second_order import align, calculate_tool, calc, measures, periods, store, units
from reality_engine.scripts.deck_second_order.calc import (
    cagr,
    delta,
    derived_ratio,
    derived_share,
    growth_qoq,
    growth_yoy,
    guidance_vs_actual,
    peer_compare,
    peer_rank,
    quarter_diff,
    trend,
)
from reality_engine.scripts.deck_second_order.store import (
    DEFAULT_DB,
    ISINResolver,
    guard_side_path,
    ingest_ans2,
    ingest_deck_store,
    ingest_labeled_jsonl,
    ingest_pages,
    ingest_pages_jsonl,
    ingest_rows,
    open_store,
    stats,
)


def to_jsonable(obj):
    """Convert Decimal/date values into JSON-safe strings for CLI output."""
    if isinstance(obj, Decimal):
        return format(obj, "f")
    if isinstance(obj, (date,)):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {k: to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_jsonable(v) for v in obj]
    return obj


__all__ = [
    "DEFAULT_DB", "open_store", "guard_side_path", "ISINResolver", "ingest_rows", "ingest_labeled_jsonl",
    "ingest_pages", "ingest_pages_jsonl", "ingest_ans2", "ingest_deck_store", "stats", "trend", "delta",
    "growth_yoy", "growth_qoq", "cagr", "guidance_vs_actual", "quarter_diff", "peer_compare", "peer_rank",
    "derived_ratio", "derived_share", "to_jsonable", "align", "calculate_tool", "calc", "measures",
    "periods", "store", "units",
]
