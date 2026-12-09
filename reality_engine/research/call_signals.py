"""Concall tone/signal aggregation over deduped, quote-gated items (F18/F35).

Consumers must never count raw ``cc_items`` rows: the live store held 35,921
exact duplicate (doc_id, list_name, quote) rows, plus rows whose value or
direction the quote does not support (8,524 direction_supported=0 and
1,421 value_in_quote=0 of 646,563 checks). This module is the one served
path: deduplicate on (doc_id, list_name, quote, metric, value) and keep
only ``value_in_quote=1 AND direction_supported=1`` (the clean copy in
``silo_hygiene.build_concall_clean`` already carries both columns; against
the live store they come from the ``cc_item_checks`` join).
"""
from __future__ import annotations

from collections import Counter

DEDUP_KEY = ("doc_id", "list_name", "quote", "metric", "value")
GATE = "value_in_quote=1 AND direction_supported=1"

_SERVED_SQL = """
SELECT i.doc_id, i.list_name, i.quote, i.metric, i.value, i.isin, i.signal, i.direction
FROM cc_items i
JOIN cc_item_checks c
  ON c.doc_id = i.doc_id AND c.list_name = i.list_name AND c.idx = i.idx
WHERE coalesce(c.value_in_quote, 0) = 1 AND coalesce(c.direction_supported, 0) = 1
ORDER BY i.doc_id, i.list_name, i.quote, i.metric, i.value, i.idx
"""


def served_cc_items(con):
    """Deduplicated, quote-gated cc_items rows (dicts), one per DEDUP_KEY."""
    seen, out = set(), []
    for doc_id, list_name, quote, metric, value, isin, signal, direction in con.execute(_SERVED_SQL):
        key = (doc_id, list_name, quote, metric, value)
        if key in seen:
            continue
        seen.add(key)
        out.append({"doc_id": doc_id, "list_name": list_name, "quote": quote,
                    "metric": metric, "value": value, "isin": isin,
                    "signal": signal, "direction": direction})
    return out


def aggregate_call_signals(con):
    """Counts per (doc_id, list_name, signal) over served rows only."""
    counts = Counter()
    for row in served_cc_items(con):
        counts[(row["doc_id"], row["list_name"], row["signal"])] += 1
    return [{"doc_id": d, "list_name": ln, "signal": s, "n": n}
            for (d, ln, s), n in sorted(counts.items(), key=lambda kv: (str(kv[0][0]), kv[0][1], str(kv[0][2])))]
